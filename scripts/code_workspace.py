"""Workspace application service shared by HTTP handlers and tests."""
import fcntl
from contextlib import contextmanager
import html
import re
from urllib.parse import unquote, urlsplit
import dashboard_runtime as runtime
import pr_dashboard as dashboard
import pr_review_tracker as tracker
import workspace_github as github
import workspace_store as store
import workspace_chat as chat
import workspace_comments as comments
import ai_settings
import review_continuation
import review_markdown as review_notes
from render_review import comment_footer


FINDING = '<details class="review-finding">'
COMMENT_START = '<!-- review-comment:start -->'
COMMENT_END = '<!-- review-comment:end -->'
FINDING_ID = re.compile(r'^finding-([1-9][0-9]*)$')
MAX_FINDING = 1000
SHA = re.compile(r'^[0-9a-f]{40}$')
URL_RE = re.compile(r'https://github\.com/[^\s<>"\']+')
FOOTER_LINE = re.compile(r"^\*Posted by .{1,200} on .{1,80}'s behalf\.\*[ \t]*$", re.M)


def _finding_blocks(markdown):
    lines = str(markdown or '').replace('\r\n', '\n').split('\n')
    result = []
    fence = None
    for index, line in enumerate(lines):
        match = re.match(r'^\s*(`{3,}|~{3,})(.*)$', line)
        if match:
            token = match.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not match.group(2).strip():
                fence = None
            continue
        if fence is None and line.strip() == FINDING:
            end = review_notes.find_close(lines, index + 1, '</details>')
            if end is not None:
                result.append(lines[index:end + 1])
    return result


def _comment_body(lines):
    fence = None
    start = None
    for index, line in enumerate(lines):
        match = re.match(r'^\s*(`{3,}|~{3,})(.*)$', line)
        if match:
            token = match.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not match.group(2).strip():
                fence = None
            continue
        if fence is not None:
            continue
        if line.strip() == COMMENT_START:
            if start is not None:
                raise ValueError('A finding has nested comment drafts.')
            start = index + 1
        elif line.strip() == COMMENT_END and start is not None:
            return '\n'.join(lines[start:index]).strip()
    return None


def _finding_title(lines):
    for line in lines:
        match = re.fullmatch(r'\s*<summary>(.*?)</summary>\s*', line)
        if match:
            return html.unescape(re.sub(r'<[^>]+>', '', match.group(1))).strip()
    return ''


def _urls(text):
    for value in URL_RE.findall(str(text or '')):
        yield value.rstrip('.,;:!?`)]')


def _finding_metadata(markdown):
    """Read the compact placement metadata, excluding explanatory prose and evidence."""
    fence = None
    summary_seen = False
    for line in str(markdown or '').splitlines():
        match = re.match(r'^\s*(`{3,}|~{3,})(.*)$', line)
        if match:
            token = match.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not match.group(2).strip():
                fence = None
            continue
        if fence is not None:
            continue
        stripped = line.strip()
        if not summary_seen:
            if re.fullmatch(r'<summary>.*</summary>', stripped):
                summary_seen = True
            continue
        if stripped.startswith('**'):
            return stripped
    return ''


def _report_target(markdown, comparison):
    repository = comparison['repository'].split('/')
    if len(repository) != 2:
        raise ValueError('Invalid repository identity.')
    owner, name = repository
    pull_prefix = f'/{owner}/{name}/pull/{comparison["number"]}'
    for value in _urls(markdown):
        parsed = urlsplit(value)
        if parsed.path == pull_prefix:
            match = re.fullmatch(r'(?:discussion_r|pullrequestreviewcomment-)([1-9][0-9]*)', parsed.fragment)
            if match:
                return {'mode': 'reply', 'in_reply_to': int(match.group(1)),
                        'url': value, 'label': f'Reply to the existing GitHub review thread · {value}'}
    for value in _urls(markdown):
        parsed = urlsplit(value)
        parts = parsed.path.strip('/').split('/')
        if len(parts) < 5 or parts[:3] != [owner, name, 'blob'] or not SHA.fullmatch(parts[3]):
            continue
        line_match = re.fullmatch(r'L([1-9][0-9]*)(?:-L([1-9][0-9]*))?', parsed.fragment)
        if not line_match or parts[3] not in (comparison['base'], comparison['head']):
            continue
        path = unquote('/'.join(parts[4:]))
        if not path or path.startswith('/') or any(item in ('.', '..') for item in path.split('/')):
            continue
        start, end = int(line_match.group(1)), int(line_match.group(2) or line_match.group(1))
        if start > end:
            continue
        side = 'LEFT' if parts[3] == comparison['base'] else 'RIGHT'
        return {'mode': 'inline', 'path': path, 'line': end,
                'start_line': start if start != end else None, 'side': side,
                'commit_id': comparison['head'], 'url': value,
                'label': f'New inline review thread · {path}:{start}' + (f'–{end}' if start != end else '')}
    return {'mode': 'conversation', 'label': 'New comment in the pull request conversation'}


def _review_markdown(directory, input_data):
    source = directory / 'review.md'
    try:
        if source.is_file():
            return source.read_text()
    except OSError as error:
        raise ValueError('The saved review finding is unavailable.') from error
    review = input_data.get('review') if isinstance(input_data, dict) else None
    markdown = review.get('markdown') if isinstance(review, dict) else None
    if not isinstance(markdown, str):
        raise ValueError('The saved review finding is unavailable.')
    return markdown


def target_key(target, comparison=None):
    """Where a comment lands, independent of which URL or (renamed) path named it."""
    target = target or {}
    if target.get('mode') == 'reply':
        return f"reply:{target.get('in_reply_to')}"
    if target.get('mode') == 'inline':
        path = target.get('path')
        for item in (comparison or {}).get('files', []):
            if path in (item.get('path'), item.get('previous')):
                path = item['path']  # GitHub places comments on the new path, as comments.post does.
                break
        return f"inline:{path}:{target.get('start_line')}:{target.get('line')}:{target.get('side')}"
    return 'conversation'


def _job_footer(run_id):
    """The footer for a report written while the footer was off, from the review's own provider and model."""
    import review_context
    import review_jobs
    job = review_jobs.read_job(run_id) or {}
    tool, person = review_context.TOOLS.get(job.get('provider', '')), review_context.person_name()
    if not tool or not person:
        return ''
    try:
        return comment_footer({'comment_attribution': {'tool': tool, 'model': job.get('model', ''), 'person': person}})
    except ValueError:
        return ''


def footer_allowed(url):
    _, repo, _ = github.identity(url)
    return dashboard.footer_enabled(repo)


def apply_footer_policy(url, body, footer=''):
    """Settings decide at send time, so older reports and edited drafts follow them too."""
    if not footer_allowed(url):
        return FOOTER_LINE.sub('', body).rstrip()
    if footer and footer not in body:
        return body.rstrip() + '\n\n' + footer
    return body


def _report_blocks(url, head, version):
    info = review(url, head)
    artifact = info.get('artifact') or {}
    if not artifact or artifact.get('version') != version:
        raise ValueError('This review finding is no longer available. Reload the AI review tab.')
    run_id = artifact.get('run_id')
    if not isinstance(run_id, str) or not run_id:
        raise ValueError('This review finding has no saved source.')
    directory = tracker.run_dir(run_id)
    return artifact, _finding_blocks(_review_markdown(directory, tracker.read_json(directory / 'input.json', required=False)))


def _finding_artifact(url, head, version, finding_id):
    match = FINDING_ID.fullmatch(str(finding_id or ''))
    if not match:
        raise ValueError('Invalid review finding.')
    info = review(url, head)
    artifact = info.get('artifact') or {}
    if not artifact or artifact.get('version') != version:
        raise ValueError('This review finding is no longer available. Reload the AI review tab.')
    report_head = artifact.get('head_sha')
    if not isinstance(report_head, str) or not SHA.fullmatch(report_head):
        raise ValueError('This review finding has no pinned revision.')
    run_id = artifact.get('run_id')
    if not isinstance(run_id, str) or not run_id:
        raise ValueError('This review finding has no saved source.')
    directory = tracker.run_dir(run_id)
    input_data = tracker.read_json(directory / 'input.json', required=False)
    markdown = _review_markdown(directory, input_data)
    blocks = _finding_blocks(markdown)
    index = int(match.group(1)) - 1
    if index < 0 or index >= MAX_FINDING or index >= len(blocks):
        raise ValueError('This review finding is no longer available. Reload the AI review tab.')
    block = blocks[index]
    body = _comment_body(block)
    footer = comment_footer(input_data) if isinstance(input_data, dict) else ''
    if not footer and footer_allowed(url):
        footer = _job_footer(run_id)
    if body:
        body = apply_footer_policy(url, body, footer)
    return {'title': _finding_title(block) or f'Finding {index + 1}', 'body': body or '', 'footer': footer,
            'markdown': '\n'.join(block), 'head': report_head,
            'artifact': artifact, 'target': None}


def finding(url, revision, version, finding_id):
    canonical, _, _ = github.identity(url)
    comparison = github.cached(canonical, revision)
    item = _finding_artifact(canonical, comparison['head'], version, finding_id)
    target = _report_target(_finding_metadata(item['markdown']), comparison)
    stale = item['head'] != comparison['head']
    return {'finding': str(finding_id), 'title': item['title'], 'body': item['body'], 'footer': item['footer'],
            'target': target, 'stale': stale, 'can_post': bool(item['body']) and not stale,
            'head': item['head'], 'current_head': comparison['head'], 'version': version,
            'notice': ('This finding is from an older commit. Ask AI can still explain it, '
                       'but posting is disabled until the report is current.') if stale else ''}


def _require_live_head(url, head):
    """The workspace comparison is cached, so check GitHub right before posting."""
    _, repo, number = github.identity(url)
    pr = github.api(f'repos/{repo}/pulls/{number}')
    live = pr.get('head') if isinstance(pr, dict) else None
    if not isinstance(live, dict) or not SHA.fullmatch(str(live.get('sha') or '')):
        raise ValueError('GitHub returned invalid pull request data.')
    if pr.get('state') != 'open':
        raise ValueError('This pull request is no longer open. Reload the workspace before posting.')
    if live['sha'] != head:
        raise ValueError('This pull request has new commits. Reload the workspace before posting.')


def _ledger_path(url):
    return store.directory(url) / 'posted-findings.json'


def posted(url):
    """Findings posted from saved reports, keyed 'report version:finding id'."""
    return tracker.read_json(_ledger_path(url), required=False)


@contextmanager
def _post_lock(url):
    with (store.directory(url) / 'posted-findings.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _record_post(url, key, entry):
    ledger = posted(url)
    if entry is None:
        ledger.pop(key, None)
    else:
        ledger[key] = entry
    tracker.atomic_write(_ledger_path(url), ledger)


def post_finding(url, request, source='manual', before_send=None):
    """Post one finding's draft; each finding of a report is posted at most once."""
    if not isinstance(request, dict):
        raise ValueError('Expected a comment request.')
    revision = request.get('revision')
    version = request.get('version')
    finding_id = request.get('finding')
    canonical, _, _ = github.identity(url)
    with _post_lock(canonical):
        # Everything that decides the text is read inside the lock: a post waiting on another
        # never sends a draft that a newer report or a footer setting has replaced meanwhile.
        preview = finding(canonical, revision, version, finding_id)
        if not preview['can_post']:
            raise ValueError(preview['notice'] or 'This finding has no copyable draft.')
        body = request.get('body', preview['body'])
        if not isinstance(body, str) or not body.strip():
            raise ValueError('Comment must contain text.')
        body = apply_footer_policy(canonical, body, preview['footer'])
        expected = request.get('expect_body')
        if expected is not None and footer_allowed(canonical) and not preview['footer']:
            raise ValueError('This repository uses the on-behalf footer, but the report has no attribution for it, so it was not posted.')
        if expected is not None and (body != expected or preview['body'] != expected):
            # Automatic posts send only the exact text both checks accepted.
            raise ValueError('The comment changed after it was checked (for example the footer setting), so it was not posted.')
        if request.get('expect_target') is not None and request['expect_target'] != target_key(preview['target'], github.cached(canonical, revision)):
            raise ValueError('The comment would land somewhere other than where it was checked, so it was not posted.')
        key = f'{version}:{preview["finding"]}'
        previous = posted(canonical).get(key) or {}
        if previous.get('state') == 'posted':
            raise ValueError('This finding is already posted' + (f': {previous["url"]}' if previous.get('url') else '.'))
        if previous.get('state') == 'sending' and request.get('retry_unconfirmed') is not True:
            raise ValueError('An earlier post of this finding was not confirmed. Check the pull request on GitHub; '
                             'post again only if the comment is missing.')
        _require_live_head(canonical, preview['current_head'])
        if before_send:
            # Inside the lock, so no other post from this dashboard lands between the last check and the write.
            before_send()
        # Saved before the write: a crash or timeout leaves "sending", never a silent repost.
        _record_post(canonical, key, {'state': 'sending', 'at': tracker.utc_now(), 'source': source})
        try:
            result = comments.post(canonical, {'revision': revision, 'body': body, 'target': preview['target']})
        except comments.PostUnconfirmed:
            raise
        except Exception:
            _record_post(canonical, key, None)
            raise
        _record_post(canonical, key, {'state': 'posted', 'at': tracker.utc_now(), 'source': source,
                                      'url': result.get('url', ''), 'title': preview['title']})
    return {**result, 'finding': preview['finding'], 'target': preview['target']['mode']}


def findings(url, revision, version):
    """Every finding of one saved report, for agents that post from outside the browser."""
    canonical, _, _ = github.identity(url)
    comparison = github.cached(canonical, revision)
    artifact, blocks = _report_blocks(canonical, comparison['head'], version)
    ledger = posted(canonical)
    result = []
    for index in range(min(len(blocks), MAX_FINDING)):
        item = finding(canonical, revision, version, f'finding-{index + 1}')
        markdown = '\n'.join(blocks[index])
        result.append({**item, 'summary': _finding_metadata(markdown), 'markdown': markdown,
                       'target_key': target_key(item.get('target'), comparison),
                       'posted': ledger.get(f'{version}:finding-{index + 1}')})
    return {'url': canonical, 'revision': revision, 'version': version, 'run_id': artifact.get('run_id'),
            'head': artifact.get('head_sha'), 'current_head': comparison['head'], 'findings': result}


def review(url, head):
    runs, _ = tracker.load_all_runs(dashboard.STALE_RUN_HOURS)
    runs = [r for r in runs if r['pr_url'] == url]
    artifacts = runtime.collect_artifacts(runs, head)
    artifact = artifacts.get('review-html') or artifacts.get('review-markdown')
    latest = max(runs, key=lambda r: r.get('created_at', ''), default=None)
    # Continue the session that wrote the shown report, not a newer failed run.
    source = next((r for r in runs if artifact and r['run_id'] == artifact['run_id']), None)
    return {'artifact': artifact, 'run': runtime.summarize_run(latest, head) if latest else None,
            'update_check': update_check(url, head, runs),
            'continuation': review_continuation.continuation(
                source, runtime.summarize_run(source)['status']) if source else None}


def artifact_for_head(url, report_head):
    """Find the saved review artifact for an explicitly selected report revision."""
    if not SHA.fullmatch(str(report_head or '')):
        return None
    runs, _ = tracker.load_all_runs(dashboard.STALE_RUN_HOURS)
    runs = [r for r in runs if r.get('pr_url') == url]
    for run in sorted(runs, key=lambda r: r.get('created_at', ''), reverse=True):
        artifacts = runtime.collect_artifacts([run], report_head)
        for name in ('review-html', 'review-markdown'):
            artifact = artifacts.get(name)
            if artifact and artifact.get('head_sha') == report_head:
                return artifact
    return None


def update_check(url, head, runs):
    import dashboard_triage
    import review_update
    prior = review_update.prior_reviews(runs).get(url)
    return dashboard_triage.update_view(url, {'head_sha': head}, prior)


def load(url, rev=None, progress=None):
    comparison = github.cached(url, rev) if rev else github.manifest(url, progress)
    if rev:
        private = store.ensure_note_metadata(url)
    else:
        store.reconcile(url, comparison)
        private = store.ensure_note_metadata(url)
    return {**comparison, 'chat_config': ai_settings.selected('chat'), 'saved': {**private, 'viewed': [f['path'] for f in comparison['files'] if private['viewed'].get(f['path']) == f['fingerprint']], 'threads': chat.conversations(url)},
            'review': review(comparison['url'], comparison['head'])}


def save(url, request):
    comparison = github.cached(url, request.get('revision'))
    state = store.save(url, comparison, request)
    return {'version': state['version']}
