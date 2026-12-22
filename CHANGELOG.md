# Changelog

Notable changes to the PR review dashboard and skill, newest first. Each pull
request gets its own section, and the pull request shows when it merged. Older
sections also carry their merge day. Changes that went to `main` without a pull
request are grouped by day.

## #51 · Offer Claude Opus 5.6

- Claude presets include `claude-opus-5-6`, with reasoning up to `max`. It replaces Opus 5.5 as the preset for Claude reviews; Opus 5.5 stays available and saved settings don't change.
- Checks before automatic posting, and `prq.py check`, use Claude Opus 5.6 alongside Codex instead of Opus 5.5.

## #50 · Offer GPT-6.3 Astra and update runtime dependencies

- Codex presets include `gpt-6.3-astra`, with reasoning up to `ultra`. Codex review now defaults to it instead of GPT-6.2 Astra; saved settings don't change.
- Review report diagrams render with Mermaid 12 (was 11). Diagram output looks the same; labels and supported diagram kinds don't change.

## #49 · Ship the review-these skill with pr-review

- The `review-these` skill now ships in `skills/review-these`: paste text that mentions PRs to start reviews for all of them and get an approvable verdict per PR. Link it into your skills folder to use it (see README, Companion skills).

## #48 · Measure reviews against shipped bugs, and check sibling paths and repeated mistakes

- Reviews read review rules written for other tools (`REVIEW.md`, `.cursor/BUGBOT.md`, `.cursor/rules/`, Copilot instructions, review checklists) and the templates in folders a PR adds files to, as they were before the PR.
- When a PR changes behavior in one place, reviews check the sibling paths that need the same change, and a fix applied to only one of them is a finding.
- Reviews look for other instances of each confirmed mistake and report them together in one comment.
- `scripts/review_eval.py` replays reviews of old PRs whose bugs were fixed later and reports how many of those bugs the reviews catch, to check a skill change before shipping it.

## #46 · Refuse iOS app runs that launch the app with its console attached

- Fixed: an iOS app run that launches the app with its console attached (`simctl launch --console` or `--console-pty`) is refused at once with the command to use instead. Before, it waited for the app to exit and held the simulator until the run timed out.

## #45 · Draw data bugs as the data, and stop outside devices from blocking app runs

- Explanations draw size, truncation and buffer bugs as the data itself: a proportional strip with the limit at its true position and the lost part hatched. Measured values replace illustrative ones once a review has them, and before/after step lists quote the real log line at the failing step.
- Fixed: a simulator or emulator left booted outside the reviews, such as an agent's device or a paired watch, no longer blocks every review's app run until it is shut down. It still counts toward the free memory and load checks, and the waiting reason names it.

## #43 · Control the dashboard from an agent and post checked findings automatically

- `scripts/prq.py` drives the dashboard from an agent chat such as T3 Code: list the inbox or My reviews (back to me, in progress, up next, waiting), start and follow AI reviews, hide PRs or a whole repository, move PRs in My reviews, read a report's findings and post them.
- Settings, Repositories has **Post findings automatically**: when a review of a listed repository completes, Codex and Claude Opus 5.5 each check every draft comment, and the ones both accept are posted as written. The rest are held for you with their reasons.
- Settings, Repositories has **Comments without the on-behalf footer**, applied whenever a comment is posted, including older reports.
- A finding is posted at most once per report, and a post that timed out is not repeated until you check the PR.

## #42 · Trace lifecycle states and cross-boundary paths in reviews

- Reviews follow each timer, async callback and lifecycle hook through the states it can run in, such as hidden or backgrounded, and check documented behavior in each of them.
- Older code that a pull request deprecates, re-documents or wraps is reviewed for its behavior, not only its wording.
- A path that crosses layers, such as script code calling native code, is reviewed by one reviewer instead of being split between them.
- App runs also try a changed option's non-default value and keep the app hidden long enough for timers to fire.

## #41 · Run the app in reviews and leave out minor comments

- AI reviews of UI changes run the app: a web page in Chrome, a mobile app on an Android emulator or iOS simulator, or an SDK's example app. They run outside the reviewer's sandbox, only for repositories trusted under Settings, Repositories.
- Reviews running at the same time share the Mac: by default two browsers and one emulator or simulator in total, only while enough memory and CPU are free. A waiting review says in its activity which review has the device.
- Settings, Repositories has **How to run each app**: a note per repository, such as which example app or local stack to use, that new reviews follow.
- Reports say when the app was not run, and why.
- Reviews check that the tests guarding a change fail without it; a test that still passes becomes an optional finding.
- Reports for changes you can see or trigger end with short **Try it yourself** steps: how to start it, where to go, what to look for.
- Reviews set a comment bar from who uses the code: higher for SDKs, public APIs and schemas, lower for internal leaf UI. Supported concerns below the bar go to a collapsed "Not worth raising" list instead of becoming comments.

## #38 · Run Codex reviews with the GPT-6.2 models

- Fixed: Codex reviews and chats with GPT-6.2 Astra, GPT-6.2 Sol and GPT-6.1 Terra failed because the bundled Codex runtime was too old. Reinstall `requirements-triage.txt` into `.venv` and restart the dashboard.

## #37 · Offer the GPT-6.2 Codex models

- GPT-6.2 Astra, GPT-6.2 Sol and GPT-6.1 Terra are offered for Codex.
- Codex review now defaults to GPT-6.2 Astra and Codex chat to GPT-6.2 Sol; saved settings don't change.

## #35 · Keep the AI review open when asking about an excerpt

- Ask AI on a code excerpt in the AI review opens the chat beside the report instead of switching to Code changes.

## 2026-11-10 · no pull request

- Fixed: GitHub sync no longer stops at 100 PRs per source and warns, which happened once team review requests passed 100.

## #34 · Hand-drawn explainer visuals

- Review reports draw their explainer pictures by hand for each PR: a before/after under the outcome, the mechanism in the change section, and the main problem.
- Reports add an "Is this the right approach?" section with a verdict, the right rule and prior art.
- The report check fails diagram labels that spill out of their box or the drawing.

## #33 · Copyable finding handoff prompts

- Review findings can be handed to a local coding agent with the file, line and
  feedback in one plain-text prompt.

## #26 · Safer finding actions

- Fixed: reloading or restoring a tab opened from a finding link no longer asks the AI again or reopens the post dialog.
- Fixed: posting a finding is refused if the pull request has closed or has new commits since the workspace loaded.
- Fixed: when GitHub rejects a posted comment, for example a line outside the diff, the message says so instead of blaming access.

## #23 · Finding actions from saved reports

- Saved report findings can open the trusted workspace directly for Ask AI or an explicitly confirmed draft post, including replies to existing threads.
- Fixed: cancelled browser requests no longer produce a server traceback while loading dashboard assets.
- Fixed: finding posts now use only the finding’s placement metadata, not unrelated links in its explanation.
- Fixed: abandoned legacy reviews now show no recent activity instead of blocking a new review forever.
- Fixed: finding links in an older saved report no longer ask about or post the newest report's finding with the same number.
- Fixed: posting an emptied comment box is refused instead of posting the original AI draft.
- Fixed: if a new report arrives while the post dialog is open, posting now asks you to reload instead of using the new report's target.

## #22 · Snooze in My reviews · 2026-10-20

- **Snooze** (1 day, 3 days, 1 week) on PRs in Up next and In progress sets
  them aside in a new **Snoozed** section. They come back to you when the
  snooze ends, or sooner on new commits, replies, mentions or a review
  re-request.
- A snoozed review in progress continues from the commit it started at.

## #21 · Explain why a PR exists before what it changes · 2026-10-17

- Review reports are one scrolling page: a sourced "Why this PR exists" lead,
  the outcome, At a glance with findings and rare "Needs your judgment"
  questions, a background with a where-it-sits map for unfamiliar repositories,
  the change with a visual that fits its kind, key code inline and the blast
  radius.
- **Settings → AI settings → Repositories I know well**: listed repositories
  skip introductory background in their reports.
- **In-depth explanation** checkbox in **Run with guidance…** for a Deep
  explainer.
- Fixed: code-walk file badges come from Git, so unchanged context files are no
  longer shown as changed or new.
- Fixed: wrapped Mermaid labels keep the space between words for screen readers
  and search.
- Fixed: an earlier review's verdict no longer reads like the current one.

## #20 · Review context selection and inbox filter presets · 2026-10-16

- Guided reviews can include selected private notes or Ask AI conversations.
- Inbox filter presets.

## 2026-10-10 · no pull request

- Claude Haiku 5.5 is offered and is the default Claude triage model.

## #19 · On-behalf footer for draft comments · 2026-10-06

- Draft review comments end with an on-behalf footer.

## #18 · Reports rendered outside the Codex sandbox · 2026-10-06

- AI review reports are rendered and checked outside the Codex sandbox.

## #17 · Review workspace polish · 2026-10-05

- Loading progress, a scroll-synced file list and clearer chat questions.

## #16 · Row actions fit · 2026-10-05

- Row actions stack so the repository name and PR number fit.

## 2026-10-02 · no pull request

- The review load badge no longer overlaps the AI review column.

## #15 · Review load, list view and walk reports · 2026-10-01

- Review load estimates, a list view and walk-style review reports.

## #14 · Cancelled reviews stop their checks · 2026-10-01

- Cancelling a review stops the check command it is running.

## #13 · More PR checks run locally · 2026-09-30

- Sandbox presets, a fetch step and trusted host runs.

## #12 · GPT-6.1 Sol for Codex · 2026-09-30

- GPT-6.1 Sol is offered for Codex and used for Codex Chat.

## #11 · AI review cost · 2026-09-30

- Each AI review shows what it cost.

## #10 · Approval verdict · 2026-09-30

- AI reviews open with an approval verdict.

## #9 · Faster GitHub sync · 2026-09-30

- GitHub sync is faster; GPT-6 Sol and Luna work in Codex.

## #8 · GPT-6 Codex models · 2026-09-29

- GPT-6 Codex models are offered; security reviewers stay at the lead
  reviewer's tier.

## #7 · Sonnet 5.5 for Claude Code · 2026-09-29

- Sonnet 5.5 replaces Sonnet 5.

## #6 · Update an AI review · 2026-09-29

- After small follow-up commits, update a review instead of redoing it.

## #5 · Cleanup no longer blocked · 2026-09-28

- Abandoned review runs no longer block storage cleanup.

## #4 · Hardened workspace chat · 2026-09-25

- Hardened Codex workspace chat and wider GitHub reads for both chats.

## #3 · PR discussion and storage cleanup · 2026-09-25

- Reviews read the PR discussion first; storage cleanup; chats point at the
  review.

## #2 · Continue a review in an agent · 2026-09-25

- Continue a finished AI review in Claude Code or Codex.

## #1 · Diagrams and step-by-step findings · 2026-09-25

- PR explanations with diagrams, and findings taught step by step.

## 2026-09-24 · no pull request

- Ask, steer and wrap up a running AI review.
- The dashboard restores instantly when going back from the workspace.
