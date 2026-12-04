#!/usr/bin/env python3
"""Drive the running PR review dashboard from a terminal or an AI agent.

Every command goes through the dashboard server's own HTTP actions, so it does
exactly what the matching button does. Start the server first
(python3 scripts/pr_server.py). PRs can be given as URLs or owner/repo#123.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_PORT = 8765
SECTIONS = {
    'inbox': 'Inbox: review requests, watched repositories and your PRs (not hidden or snoozed)',
    'back-to-me': 'My reviews: back to you (new commits, replies, due reminders)',
    'in-progress': 'My reviews: in progress',
    'up-next': 'My reviews: up next',
    'waiting': 'My reviews: waiting for the author',
    'snoozed': 'Snoozed (My reviews and inbox)',
    'hidden': 'Hidden from the inbox',
    'reviews': 'All of My reviews',
}
BUCKETS = {'back-to-me': 'attention', 'in-progress': 'reviewing', 'up-next': 'up_next', 'waiting': 'waiting'}
ACTIVE = {'starting', 'queued', 'running', 'stopping'}
QUEUE_ACTIONS = {'add': 'enqueue', 'start': 'start', 'pause': 'stop', 'hand-back': 'wait', 'remove': 'remove',
                 'restore': 'restore', 'snooze': 'snooze', 'unsnooze': 'snooze', 'note': 'note',
                 'move-up': 'move_up', 'remind': 'remind'}
PR_REF = re.compile(r'^([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+)#([1-9][0-9]*)$')


class CliError(Exception):
    pass


class Client:
    def __init__(self, port):
        self.base = f'http://127.0.0.1:{port}'
        self.token = None

    def _open(self, request, timeout=60):
        try:
            with urlopen(request, timeout=timeout) as response:
                return response.read()
        except HTTPError as error:
            try:
                message = json.loads(error.read()).get('error') or str(error)
            except ValueError:
                message = str(error)
            raise CliError(message) from None
        except (URLError, ConnectionError, TimeoutError) as error:
            raise CliError(f'The dashboard is not reachable at {self.base}. Start it with '
                           f'python3 {Path(__file__).with_name("pr_server.py")} ({error}).') from None

    def get(self, path, **query):
        suffix = ('?' + urlencode(query)) if query else ''
        return json.loads(self._open(Request(self.base + path + suffix), timeout=180))

    def post(self, path, payload):
        if self.token is None:
            # The server hands its action token to its own loopback page; same-user local access only.
            page = self._open(Request(self.base + '/')).decode()
            match = re.search(r'<meta name="csrf-token" content="([^"]+)">', page)
            if not match:
                raise CliError('Could not read the dashboard action token.')
            self.token = match.group(1)
        request = Request(self.base + path, data=json.dumps(payload).encode(), method='POST', headers={
            'Content-Type': 'application/json', 'Origin': self.base, 'X-CSRF-Token': self.token})
        return json.loads(self._open(request, timeout=180) or b'{}')


def canonical(value):
    value = value.strip()
    match = PR_REF.match(value)
    if match:
        return f'https://github.com/{match[1]}/{match[2]}/pull/{match[3]}'
    match = re.match(r'^https://github\.com/([^/]+)/([^/]+)/pull/([1-9][0-9]*)', value)
    if not match:
        raise CliError(f'Expected a PR URL or owner/repo#123, got {value!r}.')
    return f'https://github.com/{match[1]}/{match[2]}/pull/{match[3]}'


def ref(pr):
    return f"{pr.get('owner')}/{pr.get('repository')}#{pr.get('number')}"


def repo_of(pr):
    return f"{pr.get('owner')}/{pr.get('repository')}".lower()


def in_section(pr, section):
    workflow = pr.get('workflow') or {}
    if section in BUCKETS:
        return workflow.get('bucket') == BUCKETS[section]
    if section == 'reviews':
        return workflow.get('bucket') in ('attention', 'reviewing', 'up_next', 'waiting', 'snoozed')
    if section == 'snoozed':
        return workflow.get('bucket') == 'snoozed' or (pr.get('discovered') is not False and bool(pr.get('snoozed_until')) and not pr.get('hidden'))
    if section == 'hidden':
        return pr.get('discovered') is not False and bool(pr.get('hidden'))
    # inbox
    return pr.get('discovered') is not False and not pr.get('hidden') and not pr.get('snoozed_until')


def run_line(run):
    if not run:
        return 'no AI review'
    text = run['status']
    progress = run.get('progress') or {}
    if run['status'] in ACTIVE and progress.get('percent') is not None:
        text += f" {progress['percent']}%"
    post = run.get('auto_post')
    if post:
        text += f" · auto-post {post.get('status')}"
    return text


def row(pr):
    workflow = pr.get('workflow') or {}
    triage = pr.get('triage') or {}
    reasons = ', '.join(r['label'] for r in workflow.get('reasons', []))
    size = f"+{pr.get('additions', '?')}/-{pr.get('deletions', '?')}"
    load = triage.get('effort', '') if triage.get('status') == 'completed' else ''
    return {'ref': ref(pr), 'url': pr['url'], 'title': pr.get('title', ''), 'author': pr.get('author_login', ''),
            'group': pr.get('group', ''), 'draft': bool(pr.get('is_draft')), 'size': size, 'review_load': load,
            'my_reviews': workflow.get('bucket', ''), 'why': reasons, 'participation': pr.get('participation', ''),
            'ai_review': run_line(pr.get('run')), 'run_id': (pr.get('run') or {}).get('run_id'),
            'note': workflow.get('note') or ''}


def state(client):
    return client.get('/api/state')


def find(client, value, data=None):
    url = canonical(value)
    data = data or state(client)
    pr = next((p for p in data['prs'] if p['url'] == url), None)
    return url, pr, data


def emit(args, value, text):
    if args.json:
        print(json.dumps(value, indent=1))
    else:
        print(text)


def cmd_list(client, args):
    data = state(client)
    sections = list(SECTIONS) if args.section == 'all' else [args.section]
    sections = [s for s in sections if not (args.section == 'all' and s in ('reviews', 'hidden'))]
    result = {}
    for section in sections:
        prs = [p for p in data['prs'] if in_section(p, section)
               and (not args.repo or repo_of(p) == args.repo.lower())
               and (not args.group or p.get('group') == args.group)]
        prs.sort(key=lambda p: ((p.get('workflow') or {}).get('position') or 0, p.get('pr_updated_at') or ''))
        result[section] = [row(p) for p in prs]
    lines = []
    for section, rows in result.items():
        lines.append(f'## {SECTIONS[section]} ({len(rows)})')
        for r in rows:
            extra = ' · '.join(x for x in (r['why'], f"load {r['review_load']}" if r['review_load'] else '',
                                          'draft' if r['draft'] else '') if x)
            lines.append(f"- {r['ref']} {r['title']} — @{r['author']} {r['size']} · {r['ai_review']}" + (f' · {extra}' if extra else ''))
        if not rows:
            lines.append('- (none)')
    warnings = data.get('warnings') or []
    if warnings:
        lines.append(f'Warnings: {len(warnings)} (see the dashboard)')
    lines.append(f"Last GitHub sync: {data.get('last_github_refresh_at') or 'never'}")
    emit(args, result, '\n'.join(lines))


def cmd_show(client, args):
    url, pr, _ = find(client, args.pr)
    if not pr:
        raise CliError(f'{url} is not in the dashboard. Sync, or add it with: prq.py queue add {url}')
    history = [{k: r.get(k) for k in ('run_id', 'status', 'mode', 'created_at', 'head_sha', 'message', 'auto_post')}
               for r in pr.get('history', [])]
    value = {**row(pr), 'head_sha': pr.get('head_sha'), 'runs': history,
             'report': {name: a.get('path') for name, a in (pr.get('artifacts') or {}).items()},
             'freshness': pr.get('artifact_freshness')}
    lines = [f"{value['ref']} {value['title']}", f"Author @{value['author']} · {value['size']} · {value['group']} · My reviews: {value['my_reviews'] or 'not tracked'}"]
    lines += [f"Run {h['run_id']}: {h['status']} ({h['mode']}, {h['created_at']})" +
              (f" · auto-post {h['auto_post']['status']}: {h['auto_post'].get('message', '')}" if h.get('auto_post') else '')
              for h in history]
    if value['report']:
        lines.append(f"Report ({value['freshness']}): {value['report'].get('review-html') or next(iter(value['report'].values()))}")
    emit(args, value, '\n'.join(lines))


def cmd_review(client, args):
    url, pr, _ = find(client, args.pr)
    if not pr:
        client.post('/queue', {'url': url, 'action': 'enqueue'})
        for _ in range(30):  # The server fetches the PR in the background after enqueue.
            url, pr, _ = find(client, url)
            if pr and pr.get('head_sha'):
                break
            time.sleep(2)
    payload = {'url': url, 'mode': 'update' if args.update else 'full', 'retry': args.retry,
               'guidance': args.guidance or ''}
    if args.no_auto_post:
        payload['auto_post'] = False
    result = client.post('/regenerate-review', payload)
    text = (f"Already running: run {result['run_id']}" if result.get('existing') else f"Started run {result['run_id']}")
    if result.get('existing') and result.get('auto_post'):
        text += (' WARNING: this already-running review posts its checked findings automatically'
                 + (' (--no-auto-post cannot change a running review; cancel it to opt out)' if args.no_auto_post else '') + '.')
    emit(args, {'url': url, **result}, text + f' for {url}. Follow it with: prq.py wait {result["run_id"]}')


def resolve_run(client, value):
    if value.startswith('http') or PR_REF.match(value):
        _, pr, _ = find(client, value)
        if not pr or not pr.get('run'):
            raise CliError('This PR has no AI review run.')
        return pr['run']['run_id']
    return value


def cmd_wait(client, args):
    run_id = resolve_run(client, args.run)
    deadline = time.monotonic() + args.timeout
    while True:
        review = client.get('/api/review', run_id=run_id)
        post = client.get('/api/auto-post', run_id=run_id)['auto_post']
        review_done = review.get('status') not in ACTIVE
        post_done = not post or post.get('status') in ('done', 'held', 'skipped', 'failed')
        if (review_done and post_done) or time.monotonic() > deadline:
            break
        time.sleep(args.interval)
    value = {'run_id': run_id, 'status': review.get('status'), 'message': review.get('message', ''),
             'auto_post': post, 'timed_out': not (review_done and post_done)}
    lines = [f"Run {run_id}: {value['status']} · {value['message']}"]
    if post:
        lines.append(f"Auto-post: {post.get('status')} · {post.get('message', '')}")
        for fid, item in (post.get('findings') or {}).items():
            lines.append(f"- {fid} {item.get('state')}: {item.get('title', '')}" +
                         (f" → {item['url']}" if item.get('url') else '') + (f" ({item['reason']})" if item.get('reason') else ''))
    if value['timed_out']:
        lines.append('Still running; wait again to keep following it.')
    emit(args, value, '\n'.join(lines))
    return 3 if value['timed_out'] else 0


def report_context(client, url):
    workspace = client.get('/api/workspace', url=url)
    artifact = (workspace.get('review') or {}).get('artifact')
    if not artifact:
        raise CliError('This PR has no AI review report yet.')
    return workspace['revision'], artifact['version'], workspace


def cmd_findings(client, args):
    url = canonical(args.pr)
    revision, version, _ = report_context(client, url)
    data = client.get('/api/workspace-findings', url=url, revision=revision, version=version)
    lines = [f"Report {version} (run {data['run_id']}, head {str(data['head'])[:12]}"
             + (', OLDER than the PR head' if data['head'] != data['current_head'] else '') + ')']
    for item in data['findings']:
        state = 'posted ' + (item['posted'].get('url') or '') if item.get('posted') and item['posted'].get('state') == 'posted' else (
            'post unconfirmed' if item.get('posted') else 'ready' if item['can_post'] else 'no draft' if not item['body'] else 'stale')
        lines.append(f"\n### {item['finding']} · {item['title']}\n{item['summary']}\nTarget: {(item.get('target') or {}).get('label', '')}\nStatus: {state}")
        if item['body'] and not args.brief:
            lines.append('Comment:\n' + item['body'])
    lines.append(f"\nPost one with: prq.py post {args.pr} FINDING --report {version}")
    emit(args, data, '\n'.join(lines))


def cmd_check(client, args):
    """The dashboard runs the check with its own runtime; it reads GitHub and posts nothing."""
    url = canonical(args.pr)
    client.post('/check-findings', {'url': url})
    deadline = time.monotonic() + args.timeout
    while True:
        status = client.get('/api/finding-check', url=url)
        if status.get('status') != 'running' or time.monotonic() > deadline:
            break
        time.sleep(5)
    if status.get('status') == 'running':
        raise CliError('The check is still running; run prq.py check again to keep waiting for it.')
    if status.get('status') != 'done':
        raise CliError(status.get('message') or 'The check did not finish.')
    result = status['result']
    lines = [f"Report {result['version']}: Codex and Claude Opus 5.5 checked {len(result['findings'])} draft comment(s)."]
    lines += [f'{name} failed: {text}' for name, text in result['errors'].items()]
    for item in result['findings']:
        lines.append(f"\n### {item['finding']} · {item['title']} — {'both accept' if item['both_accept'] else 'not both accepting'}")
        for name, verdict in item['checks'].items():
            lines.append(f"- {name}: {verdict['verdict']}. {verdict['reason']}")
            if verdict.get('suggested_body'):
                lines.append(f"  Suggested text:\n{verdict['suggested_body']}")
    if not result['findings']:
        lines.append('No unposted draft comments.')
    lines.append(f"\nPost one with: prq.py post {args.pr} FINDING --report {result['version']}")
    emit(args, result, '\n'.join(lines))


def cmd_post(client, args):
    url = canonical(args.pr)
    revision, version, _ = report_context(client, url)
    if args.report != version:
        raise CliError(f'The current report is {version}, not {args.report}. List findings again before posting.')
    payload = {'url': url, 'revision': revision, 'version': version, 'finding': args.finding}
    if args.body_file:
        payload['body'] = Path(args.body_file).read_text()
    if args.retry_unconfirmed:
        payload['retry_unconfirmed'] = True
    result = client.post('/workspace-comment', payload)
    emit(args, result, f"Posted {args.finding} as {result.get('target')}: {result.get('url', '')}")


def cmd_hide(client, args, hide=True):
    data = state(client)
    if args.repo:
        if args.prs:
            raise CliError('Give PRs or --repo, not both.')
        targets = [p for p in data['prs'] if repo_of(p) == args.repo.lower() and p.get('discovered') is not False
                   and bool(p.get('hidden')) != hide]
    else:
        targets = []
        for value in args.prs:
            url, pr, _ = find(client, value, data)
            if not pr:
                raise CliError(f'{url} is not in the inbox.')
            targets.append(pr)
    if not targets:
        emit(args, {'changed': []}, 'Nothing to change.')
        return
    changed, failed = [], []
    for pr in targets:
        if args.dry_run:
            changed.append(ref(pr)); continue
        try:
            client.post('/hide' if hide else '/unhide', {'url': pr['url']})
            changed.append(ref(pr))
        except CliError as error:
            failed.append({'pr': ref(pr), 'error': str(error)})
    verb = ('Would ' if args.dry_run else '') + ('hide' if hide else 'restore') + ('' if args.dry_run else 'd')
    lines = [f'{verb.capitalize()} {len(changed)}:'] + [f'- {r} {next(p.get("title", "") for p in targets if ref(p) == r)}' for r in changed]
    lines += [f"Failed {f['pr']}: {f['error']}" for f in failed]
    emit(args, {'changed': changed, 'failed': failed, 'dry_run': args.dry_run}, '\n'.join(lines))
    return 1 if failed else 0


def cmd_queue(client, args):
    url, pr, _ = find(client, args.pr)
    action = QUEUE_ACTIONS[args.action]
    payload = {'url': url, 'action': action}
    if action != 'enqueue':
        workflow = (pr or {}).get('workflow')
        if not workflow:
            raise CliError('Add this PR to My reviews first: prq.py queue add ' + args.pr)
        payload['revision'] = workflow['revision']
        if action == 'start' and workflow.get('observed'):
            payload['observed'] = workflow['observed']
    if args.action == 'unsnooze':
        payload['days'] = 0
    elif action in ('snooze', 'remind'):
        if args.days is None:
            raise CliError('Choose --days 1, 3 or 7.')
        payload['days'] = args.days
    if action == 'note':
        payload['note'] = args.text or ''
    client.post('/queue', payload)
    emit(args, {'ok': True, 'url': url, 'action': args.action}, f'{args.action}: {url}')


def cmd_sync(client, args):
    client.post('/refresh', {})
    if not args.wait:
        emit(args, {'started': True}, 'GitHub sync started.')
        return
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        time.sleep(3)
        refresh = state(client).get('refresh') or {}
        if refresh.get('status') != 'running':
            emit(args, refresh, f"GitHub sync {refresh.get('status', 'finished')}" + (f": {refresh['message']}" if refresh.get('message') else '.'))
            return 0 if refresh.get('status') != 'failed' else 1
    raise CliError('GitHub sync is still running.')


def cmd_cancel(client, args):
    result = client.post('/review-cancel', {'run_id': resolve_run(client, args.run)})
    emit(args, result, f"Review {result.get('status')}.")


def cmd_message(client, args):
    result = client.post('/review-message', {'run_id': resolve_run(client, args.run), 'text': args.text or '', 'wrap_up': args.wrap_up})
    emit(args, result, f"Message {result.get('status')}.")


def cmd_settings(client, args):
    if args.setting:
        key = {'auto-post': 'auto_post_repos', 'no-footer': 'no_footer_repos'}[args.setting]
        if not args.change or not args.repo:
            raise CliError(f'Use: prq.py settings {args.setting} add|remove owner/repo')
        result = client.post('/posting-policy', {'setting': key, 'repo': args.repo, 'enabled': args.change == 'add'})
        if not args.json:
            print(f"{'Added' if args.change == 'add' else 'Removed'} {result['repo']} ({args.setting}).")
    config = state(client)['config']
    ai = state(client)['ai']['settings']
    value = {'auto_post_repos': config.get('auto_post_repos', []), 'no_footer_repos': config.get('no_footer_repos', []),
             'watched_repos': config.get('watched_repos', []), 'review': ai['review']}
    review = ai['review']['profiles'][ai['review']['provider']]
    emit(args, value, '\n'.join([
        f"AI review: {ai['review']['provider']} {review.get('model') or 'default'} {review.get('effort') or ''}".rstrip(),
        'Auto-post findings (after Codex + Claude Opus 5.5 both accept): ' + (', '.join(value['auto_post_repos']) or 'none'),
        'No on-behalf footer: ' + (', '.join(value['no_footer_repos']) or 'none (footer everywhere)'),
        'Watched: ' + (', '.join(value['watched_repos']) or 'none')]))


def parser():
    p = argparse.ArgumentParser(prog='prq.py', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--port', type=int, default=int(os.environ.get('PR_REVIEW_PORT', DEFAULT_PORT)))
    p.add_argument('--json', action='store_true', help='machine-readable output')
    sub = p.add_subparsers(dest='command', required=True)
    s = sub.add_parser('list', help='list PRs by section')
    s.add_argument('section', nargs='?', default='all', choices=[*SECTIONS, 'all'])
    s.add_argument('--repo'); s.add_argument('--group', choices=('requested', 'watching', 'mine'))
    s = sub.add_parser('show', help='one PR with its review runs'); s.add_argument('pr')
    s = sub.add_parser('review', help='start an AI review, as Generate AI review does')
    s.add_argument('pr'); s.add_argument('--guidance'); s.add_argument('--update', action='store_true', help='update the last review after new commits')
    s.add_argument('--retry', action='store_true'); s.add_argument('--no-auto-post', action='store_true', help='do not auto-post this run even if the repo allows it')
    s = sub.add_parser('wait', help='wait for a review (and its auto-post) to finish')
    s.add_argument('run', help='run ID or PR'); s.add_argument('--timeout', type=float, default=7200); s.add_argument('--interval', type=float, default=10)
    s = sub.add_parser('findings', help="the current report's findings and draft comments")
    s.add_argument('pr'); s.add_argument('--brief', action='store_true', help='leave out comment text')
    s = sub.add_parser('check', help='have Codex and Claude Opus 5.5 check the draft comments; posts nothing')
    s.add_argument('pr'); s.add_argument('--timeout', type=float, default=3000)
    s = sub.add_parser('post', help="post one finding's draft comment (outward-facing)")
    s.add_argument('pr'); s.add_argument('finding', help='finding-N'); s.add_argument('--report', required=True, help='report version from findings')
    s.add_argument('--body-file', help='post this text instead of the draft'); s.add_argument('--retry-unconfirmed', action='store_true')
    for name in ('hide', 'unhide'):
        s = sub.add_parser(name, help=f'{name} PRs in the inbox')
        s.add_argument('prs', nargs='*'); s.add_argument('--repo', help='every inbox PR of owner/repo'); s.add_argument('--dry-run', action='store_true')
    s = sub.add_parser('queue', help='move a PR in My reviews')
    s.add_argument('action', choices=QUEUE_ACTIONS); s.add_argument('pr'); s.add_argument('--days', type=int); s.add_argument('--text')
    s = sub.add_parser('sync', help='sync GitHub'); s.add_argument('--wait', action='store_true')
    s = sub.add_parser('cancel', help='stop a running review'); s.add_argument('run')
    s = sub.add_parser('message', help='ask or steer a running review'); s.add_argument('run'); s.add_argument('text', nargs='?'); s.add_argument('--wrap-up', action='store_true')
    s = sub.add_parser('settings', help='show or change posting settings')
    s.add_argument('setting', nargs='?', choices=('auto-post', 'no-footer')); s.add_argument('change', nargs='?', choices=('add', 'remove')); s.add_argument('repo', nargs='?')
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    client = Client(args.port)
    commands = {'list': cmd_list, 'show': cmd_show, 'review': cmd_review, 'wait': cmd_wait, 'findings': cmd_findings, 'check': cmd_check,
                'post': cmd_post, 'hide': cmd_hide, 'unhide': lambda c, a: cmd_hide(c, a, hide=False), 'queue': cmd_queue,
                'sync': cmd_sync, 'cancel': cmd_cancel, 'message': cmd_message, 'settings': cmd_settings}
    try:
        return commands[args.command](client, args) or 0
    except CliError as error:
        print(f'error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
