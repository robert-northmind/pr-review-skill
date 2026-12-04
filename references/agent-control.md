# Agent control

`scripts/prq.py` drives the running dashboard from a terminal or an agent chat
such as T3 Code. Each command calls the dashboard server's own actions, so it
does exactly what the matching button does, with the same checks. The server
must be running (`python3 scripts/pr_server.py`, or the macOS service); `prq.py`
says so when it is not. Use `--port` or `PR_REVIEW_PORT` for another port.

Run it as `python3 ~/.agents/skills/pr-review/scripts/prq.py …`. PRs can be given
as URLs or `owner/repo#123`. Add `--json` before the command for structured
output. Summarize results for the user; don't paste long listings verbatim.

## Commands

| Ask | Command |
|---|---|
| What's back to me / in progress / up next / waiting | `prq.py list back-to-me` (or `in-progress`, `up-next`, `waiting`, `snoozed`, `reviews`) |
| Show my inbox | `prq.py list inbox` (`--repo owner/repo`, `--group requested\|watching\|mine`) |
| Everything at once | `prq.py list` |
| One PR and its review runs | `prq.py show owner/repo#123` |
| Review this PR now | `prq.py review owner/repo#123` (`--guidance "Docs only"`, `--update` after new commits, `--no-auto-post`) |
| Tell me when it's done | `prq.py wait RUN_ID` (or the PR) |
| What did it find | `prq.py findings owner/repo#123` (`--brief` without comment text) |
| Have Codex and Opus check them | `prq.py check owner/repo#123` (posts nothing; takes minutes) |
| Post finding 2 | `prq.py post owner/repo#123 finding-2 --report VERSION` |
| Hide PRs / a whole repository | `prq.py hide owner/repo#1 owner/repo#2`, `prq.py hide --repo owner/repo` (`--dry-run` first) |
| Bring them back | `prq.py unhide …` (same arguments) |
| Move a PR in My reviews | `prq.py queue add\|start\|pause\|hand-back\|remove\|restore\|move-up PR`, `queue snooze PR --days 1\|3\|7`, `queue unsnooze PR`, `queue remind PR --days N`, `queue note PR --text "…"` |
| Sync GitHub | `prq.py sync --wait` |
| Steer or stop a running review | `prq.py message RUN "Focus on retries"`, `prq.py message RUN --wrap-up`, `prq.py cancel RUN` |
| Posting settings | `prq.py settings`, `prq.py settings auto-post add\|remove owner/repo`, `prq.py settings no-footer add\|remove owner/repo\|owner/*` |

`review` adds a PR that isn't in the dashboard to My reviews first. It returns at
once with a run ID. A review takes many minutes: run `prq.py wait RUN_ID` as a
background command with a timeout of at least two hours, and tell the user
you'll report when it finishes, rather than polling. If the command's timeout is
shorter, pass a smaller `--timeout` and run `wait` again when it returns. `wait` returns after the review and any automatic posting have
finished, and exits with 3 if its `--timeout` passed first.

`hide --repo` hides every inbox PR of that repository, including snoozed ones,
and lists what it hid. For bulk changes, run it with `--dry-run`, show the user
the list, and then run it for real. `unhide` reverses it.

## Findings and posting

`findings` lists the current report's findings: id (`finding-N`), title,
severity line, target (new inline thread, reply to an existing thread, or PR
conversation), status, and the exact comment that would be posted, footer
included. Its last line gives the report version. `post` takes that version and
refuses if a newer report replaced it.

Posting is outward-facing. Post only findings the user asked you to post, after
showing them the text. When the user wants the findings checked first, run
`prq.py check PR`: Codex and Claude Opus 5.5 each check every unposted draft
against the code and the whole PR discussion, exactly as automatic posting does,
and report accept, revise or reject with a reason and any suggested text. Add
your own read of the code where they disagree, then let the user decide. If the wording should change, write the new text to a file, show it,
and post it with `--body-file`. The footer follows the repository's settings
whatever the body says.

A finding is posted at most once per report. `post` refuses when it was already
posted, and when an earlier post timed out without an answer from GitHub. In
that case check the PR, and only if the comment is missing post again with
`--retry-unconfirmed`. Posting also refuses when the PR has closed or has new
commits since the report.

## Automatic posting

For repositories in **Settings → Repositories → Post findings automatically**
(`settings auto-post add owner/repo`, exact names only), a review started from
then on posts its findings when it completes:

1. The run is checked again: it must have completed without gaps, the PR must
   still be open, not yours, at the reviewed head, this report must be the
   current one, and `gh` must still be logged in as the account the review
   started with. Otherwise nothing is posted and the reason is recorded.
2. Codex (the AI review's Codex model) and Claude Opus 5.5 each check every
   draft comment independently, read-only, against the pinned code and the PR
   discussion, without web access. Each answers accept, revise or reject.
3. A comment is posted exactly as checked, at the place that was checked, only
   when both accept it. Revisions, rejections and failed checks hold the comment
   for the user, with each model's reason. Held findings stay in `findings` and
   can be posted by hand.
4. Right before each comment is sent, the PR is read again. New commits, a new
   base, any new or edited comment by anyone, a different `gh` account, or the
   repository being removed from the list hold the remaining comments. The same
   comment at the same place is posted once, and a discussion too long to read
   in full holds everything.

`prq.py show`, `wait` and the dashboard's run details show the outcome, such as
"Posted 3 of 5 findings; 2 held for you", with each finding's state and link.
Whether a run posts automatically is fixed when it launches, so adding a
repository never posts older reviews. Use `review --no-auto-post` to opt one run
out. A posting that was interrupted mid-write is never retried automatically;
that finding is marked unconfirmed.

## On-behalf footer

Draft and posted comments end with an on-behalf footer such as
`*Posted by Codex (gpt-6.2-astra) on Robert's behalf.*`, except in repositories
listed under **Comments without the on-behalf footer**
(`settings no-footer add owner/repo` or `owner/*`). The setting applies when a
comment is posted, so it also covers older reports and edited text. A report
written while the footer was off gets one built from its review's provider and
model when the footer is turned back on.
