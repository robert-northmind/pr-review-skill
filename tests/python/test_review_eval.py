"""Eval replay harness: case sampling, the discussion cut, finding parsing and GitHub blocking."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dashboard_reviews as reviews
import review_eval as e
import pr_review_tracker as t
from test_dashboard import Isolated


def case(repo, pr, visible='yes', confidence='high', bug='bug'):
    return {'repo': repo, 'original_pr': pr, 'original_url': f'https://github.com/{repo}/pull/{pr}',
            'original_head_sha': 'a' * 40, 'bug': bug, 'fixing_prs': [pr + 1], 'visible_in_diff': visible,
            'confidence': confidence}


class Sampling(unittest.TestCase):
    def test_bugs_of_one_pr_become_one_case_scored_on_each(self):
        groups = e.group_cases([case('o/a', 1, 'partial', bug='x'), case('o/a', 1, 'yes', bug='y'), case('o/b', 2)])
        self.assertEqual([g['id'] for g in groups], ['o/a#1', 'o/b#2'])
        self.assertEqual([b['bug'] for b in groups[0]['bugs']], ['x', 'y'])
        self.assertEqual(groups[0]['visibility'], 'yes')  # the most visible bug decides the stratum

    def test_sample_is_stratified_capped_per_repo_and_reproducible(self):
        cases = [case('o/big', n) for n in range(30)] + [case('o/small', 100 + n) for n in range(5)]
        cases += [case('o/big', 200 + n, 'partial') for n in range(3)] + [case('o/p', 250 + n, 'partial') for n in range(20)] + [case('o/c', 300 + n, 'no') for n in range(5)]
        picked = e.choose(e.group_cases(cases), 20, seed=3)
        self.assertEqual(picked, e.choose(e.group_cases(cases), 20, seed=3))
        visibility = [g['visibility'] for g in picked]
        self.assertEqual((visibility.count('yes'), visibility.count('partial'), visibility.count('no')), (11, 7, 2))
        self.assertLessEqual(sum(g['repo'] == 'o/big' for g in picked), e.REPO_CAP)
        self.assertEqual(sum(g['repo'] == 'o/small' for g in picked), 5)

    def test_confident_cases_come_first_within_a_stratum(self):
        cases = [case('o/a', 1, confidence='medium'), case('o/b', 2, confidence='high')]
        self.assertEqual([g['id'] for g in e.choose(e.group_cases(cases), 1, seed=1)], ['o/b#2'])


class Discussion(unittest.TestCase):
    def test_cut_keeps_only_what_existed_at_the_head_and_hides_later_resolution(self):
        before, after = '2026-01-01T10:00:00Z', '2026-01-03T10:00:00Z'
        data = {'head': 'h', 'incomplete': True, 'threads': [
            {'id': 't1', 'resolved': True, 'outdated': True, 'hidden_comments': 3,
             'comments': [{'created_at': before, 'body': 'early'}, {'created_at': after, 'body': 'fixed in #9'}]},
            {'id': 't2', 'resolved': True, 'outdated': False, 'hidden_comments': 0, 'comments': [{'created_at': after}]}],
            'conversation': [{'created_at': before, 'body': 'lgtm'}, {'created_at': after, 'body': 'this broke prod'}]}
        cut = e.cut_discussion(data, '2026-01-02T00:00:00Z')
        self.assertEqual([t['id'] for t in cut['threads']], ['t1'])
        self.assertEqual([c['body'] for c in cut['threads'][0]['comments']], ['early'])
        self.assertFalse(cut['threads'][0]['resolved'] or cut['threads'][0]['outdated'] or cut['incomplete'])
        self.assertEqual([c['body'] for c in cut['conversation']], ['lgtm'])


class Findings(Isolated):
    def test_findings_are_read_from_the_review_notes(self):
        run = self.create_run()
        blob = f'https://github.com/o/r/blob/{"a" * 40}/src/zip.ts#L10-L12'
        markdown = ('<details class="review-finding">\n<summary>P2 · ZIP header fields swapped</summary>\n\n'
                    f'**P2 · [src/zip.ts:10-12]({blob})**\n\nThe flags and method are written in the wrong order.\n'
                    '</details>\n\n<details class="review-finding">\n<summary>P3 · Missing test</summary>\n\nNo test.\n</details>')
        t.atomic_write(t.run_dir(run) / 'input.json', {'review': {'markdown': markdown}})
        found = e.findings(run)
        self.assertEqual([(f['severity'], f['title']) for f in found], [('P2', 'ZIP header fields swapped'), ('P3', 'Missing test')])
        self.assertEqual(found[0]['locations'], ['src/zip.ts:10-12'])
        self.assertIn('wrong order', found[0]['body'])

    def test_replay_runs_keep_their_frozen_discussion(self):
        run = self.create_run()
        t.atomic_write(t.run_dir(run) / e.REPLAY_FILE, {'replay': True})
        worker = reviews.ReviewWorker(run, {'status': 'starting', 'created_at': 'x', 'updated_at': 'x'}, lambda: None,
                                      discussion=lambda run_id: self.fail('a replay must not read the live discussion'))
        with patch.object(worker.activity, 'emit') as emit:
            worker.save_discussion()
        self.assertIn('frozen', emit.call_args.args[1])


class Offline(unittest.TestCase):
    def test_reviewer_environment_has_no_github_credentials(self):
        with tempfile.TemporaryDirectory() as home, patch.object(e, 'EVAL_HOME', Path(home)):
            env = e.offline_env()
            self.assertEqual(Path(env['GIT_CONFIG_GLOBAL']).read_text(), '')
            self.assertEqual(list(Path(env['GH_CONFIG_DIR']).iterdir()), [])
        self.assertEqual(env['GIT_CONFIG_NOSYSTEM'], '1')
        self.assertEqual(env['GH_TOKEN'], 'replay-offline')

    def test_leak_pattern_flags_github_reads_but_not_local_git(self):
        hits = ['gh pr view 12 --repo o/r', 'curl https://api.github.com/repos/o/r', 'git fetch origin', 'git -C repo fetch https://github.com/o/r main',
                'open https://github.com/o/r/pull/13']
        misses = ['git log --oneline pr-base..pr-head', 'git blame src/a.ts', 'grep -rn github README.md',
                  'git clone -q --no-hardlinks $C/repo $C/runtime/head',
                  "printf '- open thread by cursor (https://github.com/o/r/pull/1#discussion_r1)'",
                  'python3 - <<EOF\nPR = "https://github.com/o/r/pull/12"\nEOF']
        self.assertTrue(all(e.GITHUB_ACCESS.search(text) for text in hits))
        self.assertFalse(any(e.GITHUB_ACCESS.search(text) for text in misses))


if __name__ == '__main__':
    unittest.main()
