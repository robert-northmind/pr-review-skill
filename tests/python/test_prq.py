"""The agent CLI drives a real dashboard server over its authenticated loopback actions."""
import contextlib
import copy
import io
import json
import threading
from unittest.mock import patch

import pr_dashboard as d
import prq
import test_dashboard

OTHER = 'https://github.com/example/repo/pull/2'
ELSEWHERE = 'https://github.com/else/where/pull/3'


class CLI(test_dashboard.Isolated):
    def setUp(self):
        super().setUp()
        self.server = test_dashboard.s.Server(('127.0.0.1', 0))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        data = d.load_dashboard()
        base = data['prs'][test_dashboard.URL]
        data['prs'][OTHER] = {**copy.deepcopy(base), 'number': 2, 'title': 'Second'}
        data['prs'][ELSEWHERE] = {**copy.deepcopy(base), 'owner': 'else', 'repository': 'where', 'number': 3, 'title': 'Elsewhere'}
        d.save_dashboard(data)

    def cli(self, *argv):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = prq.main(['--port', str(self.server.server_port), *argv])
        return code, output.getvalue()

    def test_list_and_hide_a_whole_repository(self):
        code, output = self.cli('--json', 'list', 'inbox')
        self.assertEqual(code, 0)
        self.assertEqual(sorted(r['ref'] for r in json.loads(output)['inbox']),
                         ['else/where#3', 'example/repo#1', 'example/repo#2'])
        code, output = self.cli('hide', '--repo', 'example/repo', '--dry-run')
        self.assertIn('Would hide 2', output)
        self.assertFalse(d.load_dashboard()['prs'][OTHER].get('hidden'))
        code, output = self.cli('hide', '--repo', 'Example/Repo')
        self.assertEqual(code, 0)
        prs = d.load_dashboard()['prs']
        self.assertTrue(prs[test_dashboard.URL]['hidden'] and prs[OTHER]['hidden'])
        self.assertFalse(prs[ELSEWHERE].get('hidden'))
        _, output = self.cli('--json', 'list', 'hidden')
        self.assertEqual(len(json.loads(output)['hidden']), 2)
        self.cli('unhide', 'example/repo#2')
        self.assertFalse(d.load_dashboard()['prs'][OTHER]['hidden'])

    def test_review_starts_the_dashboard_review(self):
        with patch.object(test_dashboard.r, 'start_launch', return_value={'run_id': 'run-1', 'existing': False}) as launch:
            code, output = self.cli('review', 'example/repo#1', '--guidance', 'Docs only', '--no-auto-post')
        self.assertEqual(code, 0)
        self.assertIn('Started run run-1', output)
        self.assertEqual(launch.call_args.kwargs['guidance'], 'Docs only')
        self.assertIs(launch.call_args.kwargs['auto_post'], False)

    def test_an_already_running_auto_posting_review_is_disclosed(self):
        with patch.object(test_dashboard.r, 'start_launch', return_value={'run_id': 'run-1', 'existing': True, 'auto_post': True}):
            _, output = self.cli('review', 'example/repo#1', '--no-auto-post')
        self.assertIn('WARNING: this already-running review posts its checked findings automatically', output)
        self.assertIn('cancel it to opt out', output)

    def test_settings_change_posting_policy(self):
        self.cli('settings', 'auto-post', 'add', 'example/repo')
        code, output = self.cli('settings', 'no-footer', 'add', 'example/*')
        self.assertEqual(code, 0)
        self.assertIn('Auto-post findings (after Codex + Claude Opus 5.5 both accept): example/repo', output)
        self.assertIn('No on-behalf footer: example/*', output)
        self.assertEqual(d.load_config()['auto_post_repos'], ['example/repo'])
        self.cli('settings', 'auto-post', 'remove', 'example/repo')
        self.assertEqual(d.load_config()['auto_post_repos'], [])

    def test_queue_actions_send_the_current_revision(self):
        with patch.object(test_dashboard.r.queue, 'start_fetch'):
            self.assertEqual(self.cli('queue', 'add', 'example/repo#1')[0], 0)
            self.assertEqual(self.cli('queue', 'note', 'example/repo#1', '--text', 'Check retries')[0], 0)
        _, output = self.cli('--json', 'list', 'up-next')
        self.assertEqual(json.loads(output)['up-next'][0]['note'], 'Check retries')

    def test_check_asks_the_dashboard_and_waits_for_its_result(self):
        import auto_post
        result = {'version': 'v1', 'errors': {}, 'findings': [{'finding': 'finding-1', 'title': 'Retry', 'both_accept': False,
                  'checks': {'Codex': {'verdict': 'accept', 'reason': 'ok'}, 'Claude Opus 5.5': {'verdict': 'revise', 'reason': 'wording',
                             'suggested_body': 'Better'}}}]}
        with patch.object(auto_post, 'start_check', return_value={'started': True}) as start, \
                patch.object(auto_post, 'check_status', return_value={'status': 'done', 'result': result}):
            code, output = self.cli('check', 'example/repo#1')
        self.assertEqual(code, 0)
        start.assert_called_once_with(test_dashboard.URL)
        self.assertIn('Claude Opus 5.5: revise. wording', output)
        self.assertIn('Better', output)

    def test_errors_are_reported_without_a_traceback(self):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            self.assertEqual(self.cli('post', 'not-a-pr', 'finding-1', '--report', 'v1')[0], 2)
        self.assertIn('Expected a PR URL', errors.getvalue())


if __name__ == '__main__':
    import unittest
    unittest.main()
