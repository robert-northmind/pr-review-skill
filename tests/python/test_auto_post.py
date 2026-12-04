"""Per-repository posting policy, the shared post ledger and automatic posting after two checks."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import auto_post
import code_workspace
import pr_dashboard as dashboard
import pr_review_tracker as tracker
import review_context
import review_jobs
import workspace_comments as comments
import workspace_github as github
import workspace_store as store

URL = 'https://github.com/example/repo/pull/1'
BASE, HEAD = 'a' * 40, 'b' * 40
REV = BASE + '-' + HEAD
RUN = 'run-auto'
FOOTER = "*Posted by Codex (gpt-6.2-astra) on Robert's behalf.*"


def comparison(author='alex', state='open'):
    return {'url': URL, 'repository': 'example/repo', 'number': 1, 'title': 'Test', 'author': author,
            'prState': state, 'baseBranch': 'main', 'base': BASE, 'head': HEAD, 'revision': REV, 'files': []}


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'PR_REVIEW_TRACKER_HOME': self.temp.name})
        self.env.start()
        tracker.atomic_write(store.directory(URL) / (REV + '.json'), comparison())
        self.directory = tracker.tracker_root() / 'runs' / RUN
        self.directory.mkdir(parents=True)
        tracker.atomic_write(self.directory / 'run.json', {'pr_url': URL, 'run_id': RUN})
        tracker.atomic_write(self.directory / 'input.json', {'comment_attribution': {
            'tool': 'Codex', 'model': 'gpt-6.2-astra', 'person': 'Robert'}})
        findings = ''.join(
            f'<details class="review-finding">\n<summary>P2 · Finding {n}</summary>\n\n'
            '**P2 · Comment · Source-verified** · General PR comment\n\n'
            f'<!-- review-comment:start -->\nDraft {n}\n<!-- review-comment:end -->\n</details>\n' for n in (1, 2))
        (self.directory / 'review.md').write_text(findings)
        self.review = patch.object(code_workspace, 'review', return_value={
            'artifact': {'run_id': RUN, 'head_sha': HEAD, 'version': 'v1'}})
        self.review.start()

    def tearDown(self):
        self.review.stop()
        self.env.stop()
        self.temp.cleanup()


class Policy(Base):
    def test_footer_follows_repository_settings_at_send_time(self):
        self.assertIn(FOOTER, code_workspace.finding(URL, REV, 'v1', 'finding-1')['body'])
        dashboard.set_posting_repo('no_footer_repos', 'example/*', True)
        self.assertEqual(code_workspace.finding(URL, REV, 'v1', 'finding-1')['body'], 'Draft 1')
        # An edited body that still carries the footer loses it too.
        self.assertEqual(code_workspace.apply_footer_policy(URL, 'Edited\n\n' + FOOTER), 'Edited')
        self.assertTrue(dashboard.footer_enabled('other/repo'))

    def test_review_prompt_leaves_out_attribution_for_no_footer_repositories(self):
        with patch.object(review_context, 'person_name', return_value='Robert'):
            job = {'provider': 'codex', 'model': 'gpt-6.2-astra'}
            self.assertIn('comment_attribution', review_context.attribution_note(job, URL))
            dashboard.set_posting_repo('no_footer_repos', 'example/repo', True)
            self.assertEqual(review_context.attribution_note(job, URL), '')

    def test_auto_post_needs_an_exact_repository(self):
        with self.assertRaises(dashboard.DashboardError):
            dashboard.set_posting_repo('auto_post_repos', 'example/*', True)
        dashboard.set_posting_repo('auto_post_repos', 'Example/Repo', True)
        self.assertTrue(dashboard.auto_post_enabled('example/repo'))
        self.assertTrue(auto_post.eligible(URL))
        dashboard.set_posting_repo('auto_post_repos', 'example/repo', False)
        self.assertFalse(auto_post.eligible(URL))


class Ledger(Base):
    def post(self, **request):
        return code_workspace.post_finding(URL, {'revision': REV, 'version': 'v1', 'finding': 'finding-1', **request})

    def test_a_finding_is_posted_once(self):
        with patch.object(github, 'api', return_value={'state': 'open', 'head': {'sha': HEAD}}), \
                patch.object(comments, 'post', return_value={'posted': True, 'url': 'https://github.com/c/1'}) as send:
            self.post()
            with self.assertRaisesRegex(ValueError, 'already posted: https://github.com/c/1'):
                self.post()
        send.assert_called_once()
        listing = code_workspace.findings(URL, REV, 'v1')
        self.assertEqual(listing['findings'][0]['posted']['state'], 'posted')
        self.assertIsNone(listing['findings'][1]['posted'])

    def test_an_unconfirmed_post_blocks_reposting_until_explicitly_retried(self):
        with patch.object(github, 'api', return_value={'state': 'open', 'head': {'sha': HEAD}}), \
                patch.object(comments, 'post', side_effect=comments.PostUnconfirmed('timed out')):
            with self.assertRaises(comments.PostUnconfirmed):
                self.post()
        with patch.object(github, 'api', return_value={'state': 'open', 'head': {'sha': HEAD}}), \
                patch.object(comments, 'post', return_value={'posted': True}) as send:
            with self.assertRaisesRegex(ValueError, 'not confirmed'):
                self.post()
            send.assert_not_called()
            self.post(retry_unconfirmed=True)
            send.assert_called_once()

    def test_a_server_error_from_github_is_treated_as_maybe_posted(self):
        import subprocess
        failure = subprocess.CompletedProcess([], 1, b'', b'gh: Server Error (HTTP 502)\n')
        with patch.object(github, 'api', return_value={'state': 'open', 'head': {'sha': HEAD}}), \
                patch('subprocess.run', return_value=failure):
            with self.assertRaises(comments.PostUnconfirmed):
                self.post()
        self.assertEqual(code_workspace.posted(URL)['v1:finding-1']['state'], 'sending')

    def test_a_rejected_post_can_be_retried(self):
        with patch.object(github, 'api', return_value={'state': 'open', 'head': {'sha': HEAD}}), \
                patch.object(comments, 'post', side_effect=[ValueError('GitHub rejected this comment.'), {'posted': True}]) as send:
            with self.assertRaisesRegex(ValueError, 'rejected'):
                self.post()
            self.post()
        self.assertEqual(send.call_count, 2)


class Parse(unittest.TestCase):
    def test_parse_is_strict(self):
        good = '```json\n{"findings":[{"id":"finding-1","verdict":"accept","reason":"ok","suggested_body":null}]}\n```'
        self.assertEqual(auto_post.parse(good, ['finding-1'])['finding-1']['verdict'], 'accept')
        for answer, ids in [('no json', ['finding-1']), (good, ['finding-1', 'finding-2']),
                            (good.replace('accept', 'post'), ['finding-1']), (good, ['finding-2']),
                            ('{"findings":[{"id":"finding-1","verdict":"accept"},{"id":"finding-1","verdict":"accept"}]}', ['finding-1'])]:
            with self.subTest(answer=answer[:40], ids=ids), self.assertRaises(ValueError):
                auto_post.parse(answer, ids)

    def test_ambiguous_answers_never_count_as_acceptance(self):
        accept = '{"findings":[{"id":"finding-1","verdict":"accept","reason":"ok","suggested_body":null}]}'
        reject = accept.replace('accept', 'reject')
        for answer in ['```json\n' + reject + '\n```\n```json\n' + accept + '\n```',
                       'Looks fine.\n```json\n' + accept + '\n```',
                       accept.replace('null', '"Better wording"'),
                       accept.replace('}]}', '}], "extra": true}')]:
            with self.subTest(answer=answer[:50]), self.assertRaises(ValueError):
                auto_post.parse(answer, ['finding-1'])
        for answer in ['{"findings":[{"id":"finding-1","verdict":"reject","verdict":"accept","reason":"x","suggested_body":null}]}',
                       '{"findings":[], "findings":[{"id":"finding-1","verdict":"accept","reason":"x","suggested_body":null}]}']:
            with self.subTest(duplicate=answer[:60]), self.assertRaises(ValueError):
                auto_post.parse(answer, ['finding-1'])
        self.assertEqual(auto_post.parse(accept, ['finding-1'])['finding-1']['verdict'], 'accept')


class Discussion(unittest.TestCase):
    def data(self, **changes):
        comment = {'author': 'sam', 'body': 'Looks good', 'truncated': False, 'url': 'https://github.com/c/1'}
        thread = {'path': 'a.py', 'line': 3, 'resolved': True, 'outdated': False, 'hidden_comments': 0, 'comments': [dict(comment)]}
        value = {'incomplete': False, 'threads': [thread], 'conversation': [{**comment, 'kind': 'comment', 'url': 'https://github.com/c/2'}]}
        for change in changes.values():
            change(value)
        return value

    def test_partial_discussions_are_never_checked(self):
        for name, change in [('paged', lambda v: v.update(incomplete=True)),
                             ('hidden replies', lambda v: v['threads'][0].update(hidden_comments=1)),
                             ('long thread comment', lambda v: v['threads'][0]['comments'][0].update(truncated=True)),
                             ('long conversation comment', lambda v: v['conversation'][0].update(truncated=True))]:
            with self.subTest(name), patch.object(comments, 'load', return_value=self.data(change=change)), \
                    self.assertRaisesRegex(ValueError, 'too long to check'):
                auto_post.discussion(URL)
        with patch.object(comments, 'load', return_value=self.data()):
            self.assertIn('"resolved": true', auto_post.discussion(URL))

    def test_own_posts_do_not_count_as_new_discussion(self):
        before = self.data()
        after = self.data(add=lambda v: (v['conversation'].append({'author': 'me', 'kind': 'comment', 'body': 'Mine',
                                                                     'truncated': False, 'url': 'https://github.com/c/mine'}),
                                          v['threads'].append({'path': 'b.py', 'line': 1, 'resolved': False, 'outdated': False,
                                                               'hidden_comments': 0, 'comments': [{'author': 'me', 'body': 'Inline',
                                                               'truncated': False, 'url': 'https://github.com/c/inline'}]})))
        own = {'https://github.com/c/mine': 'Mine', 'https://github.com/c/inline': 'Inline'}
        edited = self.data(add=lambda v: v['conversation'].append({'author': 'me', 'kind': 'comment', 'body': 'Mine, and the second point',
                                                                    'truncated': False, 'url': 'https://github.com/c/mine'}))
        with patch.object(comments, 'load', side_effect=[before, after, after, edited]):
            first = auto_post.discussion(URL)
            self.assertEqual(auto_post.discussion(URL, own), first)
            self.assertNotEqual(auto_post.discussion(URL), first)
            # Editing a comment this run posted is new discussion.
            self.assertNotEqual(auto_post.discussion(URL, own), first)


class Process(Base):
    def setUp(self):
        super().setUp()
        dashboard.set_posting_repo('auto_post_repos', 'example/repo', True)
        tracker.atomic_write(self.directory / 'dashboard-launch.json', {'kind': 'review', 'auto_post': True, 'auto_post_login': 'Robert'})
        tracker.atomic_write(review_jobs.path(RUN), {'status': 'completed', 'created_at': tracker.utc_now()})
        self.patches = [patch.object(dashboard, 'current_login', return_value='robert'),
                        patch.object(github, 'manifest', return_value=comparison()),
                        patch('workspace_checkout.prepare', return_value=Path(self.temp.name)),
                        patch.object(auto_post, 'discussion', return_value='{"threads": [], "conversation": []}'),
                        patch.object(auto_post, 'verifier_configs', return_value={'codex': {}, 'claude': {}}),
                        patch.object(github, 'api', return_value={'state': 'open', 'head': {'sha': HEAD}})]
        for item in self.patches:
            item.start()
        self.sent = []
        self.comment = patch.object(comments, 'post', side_effect=lambda url, request: self.sent.append(request['body']) or {
            'posted': True, 'url': f'https://github.com/c/{len(self.sent)}'})
        self.comment.start()

    def tearDown(self):
        self.comment.stop()
        for item in self.patches:
            item.stop()
        super().tearDown()

    def verifier(self, verdicts):
        def check(name, config, comparison, checkout, candidates, existing):
            return {f['finding']: {'verdict': verdicts[name].get(f['finding'], 'accept'), 'reason': f'{name} says so',
                                   'suggested_body': None} for f in candidates}
        return check

    def test_posts_only_what_both_checks_accept_exactly_as_checked(self):
        state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {'finding-2': 'revise'}}))
        self.assertEqual(state['status'], 'held')
        self.assertEqual(state['findings']['finding-1']['state'], 'posted')
        self.assertEqual(state['findings']['finding-2']['state'], 'held')
        self.assertIn('Claude Opus 5.5: revise', state['findings']['finding-2']['reason'])
        self.assertEqual(self.sent, ['Draft 1\n\n' + FOOTER])
        self.assertEqual(state['message'], 'Posted 1 of 2 findings; 1 held for you.')
        # Settled runs are never processed again.
        self.assertEqual(auto_post.pending(), [])

    def test_a_failed_check_holds_everything(self):
        def check(name, *args):
            if name == 'codex':
                raise ValueError('Codex did not finish its check.')
            return self.verifier({'claude': {}})(name, *args)
        state = auto_post.run(RUN, check)
        self.assertEqual(state['status'], 'held')
        self.assertEqual(self.sent, [])
        self.assertIn('Codex did not finish', state['findings']['finding-1']['reason'])

    def test_nothing_is_posted_to_own_prs_gapped_reviews_or_disabled_repositories(self):
        cases = [
            (lambda: github.manifest.__setattr__('return_value', comparison(author='Robert')), 'skipped', 'your own'),
            (lambda: tracker.atomic_write(review_jobs.path(RUN), {'status': 'completed-with-gaps', 'created_at': tracker.utc_now()}), 'held', 'gaps'),
            (lambda: dashboard.set_posting_repo('auto_post_repos', 'example/repo', False), 'skipped', 'off for'),
            (lambda: github.manifest.__setattr__('return_value', comparison(state='closed')), 'skipped', 'no longer open'),
        ]
        for change, status, message in cases:
            with self.subTest(message=message):
                tracker.atomic_write(review_jobs.path(RUN), {'status': 'completed', 'created_at': tracker.utc_now()})
                dashboard.set_posting_repo('auto_post_repos', 'example/repo', True)
                github.manifest.return_value = comparison()
                auto_post.state_path(RUN).unlink(missing_ok=True)
                change()
                state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
                self.assertEqual(state['status'], status)
                self.assertIn(message, state['message'])
                self.assertEqual(self.sent, [])

    def test_a_newer_report_or_new_commits_stop_posting(self):
        code_workspace.review.return_value = {'artifact': {'run_id': 'newer', 'head_sha': HEAD, 'version': 'v2'}}
        state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
        self.assertEqual(state['status'], 'skipped')
        self.assertEqual(self.sent, [])

    def test_an_interrupted_post_is_never_guessed(self):
        auto_post.write(RUN, status='posting', findings={
            'finding-1': {'title': 'Finding 1', 'state': 'sending'}, 'finding-2': {'title': 'Finding 2', 'state': 'verified'}})
        state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
        self.assertEqual(state['status'], 'held')
        self.assertEqual(state['findings']['finding-1']['state'], 'unconfirmed')
        self.assertEqual(self.sent, [])

    def test_a_footer_change_after_the_check_holds_the_comment(self):
        def check(name, config, comparison, checkout, candidates, existing):
            dashboard.set_posting_repo('no_footer_repos', 'example/repo', True)
            return self.verifier({'codex': {}, 'claude': {}})(name, config, comparison, checkout, candidates, existing)
        state = auto_post.run(RUN, check)
        self.assertEqual(self.sent, [])
        self.assertIn('changed after it was checked', state['findings']['finding-1']['reason'])

    def test_a_check_that_never_answers_holds_everything(self):
        import threading
        never = threading.Event()
        def check(name, *args):
            if name == 'claude':
                never.wait(5)
            return self.verifier({'codex': {}, 'claude': {}})(name, *args)
        with patch.object(auto_post, 'VERIFY_SECONDS', 0.2):
            state = auto_post.run(RUN, check)
        never.set()
        self.assertEqual(self.sent, [])
        self.assertIn('did not finish its check in time', state['findings']['finding-1']['reason'])

    def test_a_restart_while_posting_keeps_decisions_and_links(self):
        auto_post.write(RUN, status='posting', version='v1', revision=REV, base_branch='main',
                        discussion=auto_post.fingerprint('{"threads": [], "conversation": []}'), findings={
            'finding-1': {'title': 'Finding 1', 'state': 'posted', 'url': 'https://github.com/c/9', 'body': 'Draft 1\n\n' + FOOTER},
            'finding-2': {'title': 'Finding 2', 'state': 'verified', 'body': 'Draft 2\n\n' + FOOTER, 'target_key': 'conversation'}})
        state = auto_post.run(RUN, lambda *a: self.fail('decisions are not checked again'))
        self.assertEqual(state['status'], 'done')
        self.assertEqual(state['findings']['finding-1']['url'], 'https://github.com/c/9')
        self.assertEqual(self.sent, ['Draft 2\n\n' + FOOTER])

    def test_a_held_decision_is_not_reconsidered_after_a_restart(self):
        auto_post.write(RUN, status='posting', version='v1', revision=REV, findings={
            'finding-1': {'title': 'Finding 1', 'state': 'held', 'reason': 'Codex: reject.', 'body': 'Draft 1'},
            'finding-2': {'title': 'Finding 2', 'state': 'sending', 'body': 'Draft 2'}})
        state = auto_post.run(RUN, lambda *a: self.fail('decisions are not checked again'))
        self.assertEqual(self.sent, [])
        self.assertEqual(state['findings']['finding-1']['state'], 'held')
        self.assertEqual(state['findings']['finding-2']['state'], 'unconfirmed')

    def test_new_discussion_during_the_check_holds_the_comments(self):
        texts = iter(['{"threads": [], "conversation": []}', '{"threads": [], "conversation": [{"body": "Same issue"}]}'])
        with patch.object(auto_post, 'discussion', side_effect=lambda *a, **k: next(texts, '{"changed": true}')):
            state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
        self.assertEqual(self.sent, [])
        self.assertIn('discussion changed', state['findings']['finding-1']['reason'])

    def test_a_retargeted_pr_holds_the_comments(self):
        retargeted = {**comparison(), 'base': 'c' * 40, 'revision': 'c' * 40 + '-' + HEAD}
        github.manifest.side_effect = [comparison(), retargeted, retargeted]
        state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
        self.assertEqual(self.sent, [])
        self.assertIn('base or head changed', state['findings']['finding-1']['reason'])

    def test_a_pr_moved_to_another_branch_with_the_same_merge_base_holds_the_comments(self):
        moved = {**comparison(), 'baseBranch': 'release'}
        github.manifest.side_effect = [comparison(), moved, moved]
        state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
        self.assertEqual(self.sent, [])
        self.assertIn('base or head changed', state['findings']['finding-1']['reason'])

    def test_the_last_checks_run_inside_the_posting_lock(self):
        order = []
        real = code_workspace._post_lock
        from contextlib import contextmanager
        @contextmanager
        def lock(url):
            order.append('lock')
            with real(url):
                yield
        texts = iter(['{"a": 1}'])
        def discussion(*args, **kwargs):
            order.append('discussion')
            return next(texts, '{"a": 1}')
        with patch.object(code_workspace, '_post_lock', lock), patch.object(auto_post, 'discussion', side_effect=discussion):
            auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
        # The first read feeds the checks; every later one happens after taking the lock.
        self.assertEqual(order[:3], ['discussion', 'lock', 'discussion'])
        self.assertEqual(len(self.sent), 2)

    def test_two_findings_with_the_same_comment_post_once(self):
        (self.directory / 'review.md').write_text(''.join(
            f'<details class="review-finding">\n<summary>P2 · Finding {n}</summary>\n\n'
            '**P2 · Comment · Source-verified** · General PR comment\n\n'
            '<!-- review-comment:start -->\nSame draft\n<!-- review-comment:end -->\n</details>\n' for n in (1, 2)))
        state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
        self.assertEqual(len(self.sent), 1)
        self.assertIn('same comment', state['findings']['finding-2']['reason'])

    def test_the_final_text_is_decided_inside_the_posting_lock(self):
        order = []
        real_lock, real_finding = code_workspace._post_lock, code_workspace.finding
        from contextlib import contextmanager
        @contextmanager
        def lock(url):
            order.append('lock')
            with real_lock(url):
                yield
        def finding(*args):
            order.append('preview')
            return real_finding(*args)
        with patch.object(code_workspace, '_post_lock', lock), patch.object(code_workspace, 'finding', side_effect=finding), \
                patch.object(github, 'api', return_value={'state': 'open', 'head': {'sha': HEAD}}):
            code_workspace.post_finding(URL, {'revision': REV, 'version': 'v1', 'finding': 'finding-1'})
        self.assertEqual(order, ['lock', 'preview'])

    def test_replies_to_the_same_thread_match_whatever_link_named_it(self):
        self.assertEqual(code_workspace.target_key({'mode': 'reply', 'in_reply_to': 123, 'url': 'x#discussion_r123'}),
                         code_workspace.target_key({'mode': 'reply', 'in_reply_to': 123, 'url': 'x#pullrequestreviewcomment-123'}))
        self.assertNotEqual(code_workspace.target_key({'mode': 'reply', 'in_reply_to': 123}),
                            code_workspace.target_key({'mode': 'reply', 'in_reply_to': 124}))
        (self.directory / 'review.md').write_text(''.join(
            f'<details class="review-finding">\n<summary>P2 · Finding {n}</summary>\n\n'
            f'**P2 · Comment · Source-verified** · [Reply](https://github.com/example/repo/pull/1#{anchor})\n\n'
            '<!-- review-comment:start -->\nSame reply\n<!-- review-comment:end -->\n</details>\n'
            for n, anchor in ((1, 'discussion_r123'), (2, 'pullrequestreviewcomment-123'))))
        state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
        self.assertEqual(len(self.sent), 1)
        self.assertIn('same comment', state['findings']['finding-2']['reason'])

    def test_a_switched_github_account_holds_the_comments(self):
        data = {'head': HEAD, 'viewer': 'robert', 'incomplete': False, 'threads': [], 'conversation': []}
        self.patches[3].stop()
        try:
            with patch.object(comments, 'load', side_effect=[data, {**data, 'viewer': 'robert-personal'}]):
                state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
        finally:
            self.patches[3].start()
        self.assertEqual(self.sent, [])
        self.assertIn('changed after the checks', state['findings']['finding-1']['reason'])
        with patch.object(comments, 'load', return_value={**data, 'viewer': 'someone-else'}), \
                self.assertRaisesRegex(ValueError, 'account in use changed'):
            self.patches[3].stop()
            try:
                auto_post.discussion(URL, viewer='robert')
            finally:
                self.patches[3].start()

    def test_a_report_without_attribution_gets_the_footer_from_its_review(self):
        tracker.atomic_write(self.directory / 'input.json', {})
        tracker.atomic_write(review_jobs.path(RUN), {'status': 'completed', 'created_at': tracker.utc_now(),
                                                    'provider': 'codex', 'model': 'gpt-6.2-astra'})
        with patch.object(review_context, 'person_name', return_value='Robert'):
            self.assertEqual(code_workspace.finding(URL, REV, 'v1', 'finding-1')['body'], 'Draft 1\n\n' + FOOTER)

    def test_comments_only_go_out_under_the_account_the_review_started_with(self):
        for launched_as in ('robert-personal', ''):
            with self.subTest(launched_as=launched_as):
                auto_post.state_path(RUN).unlink(missing_ok=True)
                tracker.atomic_write(self.directory / 'dashboard-launch.json',
                                     {'kind': 'review', 'auto_post': True, 'auto_post_login': launched_as})
                state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
                self.assertEqual(state['status'], 'held')
                self.assertIn('differs from the one this review started with', state['message'])
        self.assertEqual(self.sent, [])

    def test_a_renamed_file_is_one_place(self):
        renamed = {'files': [{'path': 'new.py', 'previous': 'old.py'}]}
        inline = {'mode': 'inline', 'line': 3, 'start_line': None, 'side': 'RIGHT'}
        self.assertEqual(code_workspace.target_key({**inline, 'path': 'old.py'}, renamed),
                         code_workspace.target_key({**inline, 'path': 'new.py'}, renamed))

    def test_a_target_that_changed_after_the_check_holds_the_comment(self):
        def check(name, config, comparison, checkout, candidates, existing):
            if name == 'codex':  # One writer; both checks run at once.
                (self.directory / 'review.md').write_text((self.directory / 'review.md').read_text().replace(
                    'General PR comment', '[Reply](https://github.com/example/repo/pull/1#discussion_r77)'))
            return self.verifier({'codex': {}, 'claude': {}})(name, config, comparison, checkout, candidates, existing)
        state = auto_post.run(RUN, check)
        self.assertEqual(self.sent, [])
        self.assertIn('somewhere other than where it was checked', state['findings']['finding-1']['reason'])

    def test_new_commits_seen_by_the_discussion_refresh_hold_the_comment(self):
        data = {'head': HEAD, 'viewer': 'robert', 'incomplete': False, 'threads': [], 'conversation': []}
        moved = {**data, 'head': 'f' * 40}
        self.patches[3].stop()  # Use the real discussion read for this test.
        try:
            with patch.object(comments, 'load', side_effect=[data, moved, moved]):
                state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
        finally:
            self.patches[3].start()
        self.assertEqual(self.sent, [])
        self.assertIn('changed after the checks', state['findings']['finding-1']['reason'])

    def test_a_finished_check_is_not_overwritten_by_a_late_poll(self):
        tracker.atomic_write(auto_post.check_path(URL), {'status': 'running', 'started_at': '2026-01-01T00:00:00+00:00'})
        real = auto_post._check_claim
        from contextlib import contextmanager
        @contextmanager
        def claim(url):
            # The worker saves its result just before the poll gets the lock.
            tracker.atomic_write(auto_post.check_path(URL), {'status': 'done', 'result': {'findings': []}})
            with real(url):
                yield
        with patch.object(auto_post, '_check_claim', claim):
            self.assertEqual(auto_post.check_status(URL)['status'], 'done')
        self.assertEqual(auto_post.check_status(URL)['status'], 'done')

    def test_a_dead_check_worker_is_reported(self):
        tracker.atomic_write(auto_post.check_path(URL), {'status': 'running', 'started_at': '2026-01-01T00:00:00+00:00'})
        self.assertEqual(auto_post.check_status(URL)['status'], 'failed')

    def test_a_footer_the_report_cannot_provide_holds_the_comment(self):
        tracker.atomic_write(self.directory / 'input.json', {})
        state = auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))
        self.assertEqual(self.sent, [])
        self.assertIn('no attribution', state['findings']['finding-1']['reason'])
        dashboard.set_posting_repo('no_footer_repos', 'example/repo', True)
        auto_post.state_path(RUN).unlink()
        code_workspace._ledger_path(URL).unlink(missing_ok=True)
        self.assertEqual(auto_post.run(RUN, self.verifier({'codex': {}, 'claude': {}}))['status'], 'done')
        self.assertEqual(self.sent, ['Draft 1', 'Draft 2'])

    def test_check_runs_in_its_own_worker_and_records_the_result(self):
        with patch.object(auto_post.subprocess, 'Popen') as popen:
            self.assertEqual(auto_post.start_check(URL)['status'], 'running')
        self.assertEqual(popen.call_args.args[0][-2:], ['check', URL])
        self.assertEqual(auto_post.check_status(URL)['status'], 'running')
        auto_post.run_check(URL, self.verifier({'codex': {}, 'claude': {}}))
        status = auto_post.check_status(URL)
        self.assertEqual(status['status'], 'done')
        self.assertTrue(all(f['both_accept'] for f in status['result']['findings']))
        self.assertEqual(self.sent, [])

    def test_check_reports_both_verdicts_and_posts_nothing(self):
        result = auto_post.check(URL, self.verifier({'codex': {}, 'claude': {'finding-2': 'reject'}}))
        self.assertEqual(result['version'], 'v1')
        self.assertEqual([f['both_accept'] for f in result['findings']], [True, False])
        self.assertEqual(result['findings'][1]['checks']['Claude Opus 5.5']['verdict'], 'reject')
        self.assertEqual(self.sent, [])
        self.assertEqual(auto_post.read(RUN), {})

    def test_a_worker_that_keeps_dying_is_given_up(self):
        with patch.object(auto_post, 'spawn') as spawn:
            for _ in range(auto_post.MAX_STARTS + 1):
                auto_post.reconcile()
        self.assertEqual(spawn.call_count, auto_post.MAX_STARTS)
        self.assertEqual(auto_post.read(RUN)['status'], 'failed')
        self.assertEqual(auto_post.pending(), [])

    def test_only_runs_launched_with_auto_post_are_pending(self):
        self.assertEqual(auto_post.pending(), [RUN])
        tracker.atomic_write(self.directory / 'dashboard-launch.json', {'kind': 'review'})
        self.assertEqual(auto_post.pending(), [])
        self.assertIsNone(auto_post.summary(RUN))


if __name__ == '__main__':
    unittest.main()
