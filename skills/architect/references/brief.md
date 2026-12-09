# What every worker brief carries

Read this file before you write a worker brief. [dispatch.md](dispatch.md) holds the start commands and the signal rules; this file holds the rules the brief itself passes on.

## Guardrails

- Workers do not call the `advisor` tool; architects and the Coordinator keep it. Each call re-reads the whole transcript uncached on the advisor model.
- `/goal` is not part of the default worker brief. It is not shown to help yet; keep it for a long job whose worker is known to stop early, and write the condition for all the work you will send to that pane.
- The goal is checked only when a turn ends. A prompt sent to a busy pane joins the running turn, so a goal set for one task is checked after all of them; once met it clears.
- Prove the test **fails first**. The author runs the mutants, one guard at a time, and tables them: per guard the exact mutation (a one-line diff or the sed/edit used), the test that turned red, and the raw failing line. A report without that table is not done. A test that stays green under its own mutation pins nothing. Also check that every test has a kill no other test has: a test with no unique kill is a redundancy finding. Find a mutation only it catches, or merge it into the test that covers it, keeping its distinct inputs and assertions. Drop it only when it is a duplicate by the footprint skill's rule: same setup and inputs, assertions a subset of the other's. In a pure refactor, report the finding as a follow-up instead of editing the spec. A spec moved or ported in a refactor commit gets its mutation run again on the new code; a kill from the old code does not carry over. The reviewer checks the table and never changes the reviewed tree; its rules are in [reviewer.md](reviewer.md).
- Run the linter **and** the formatter. Passing lint is not passing CI.
- A pure refactor edits **no spec**, and the test count matches before and after.
- **"Done" means the checks were actually run** — not that the file looks right. For anything deployable, the acceptance test is a real request against a real dependency.
- For repos whose repo settings turn `legacy.scan` on, run `legacy-scan.sh` on your own diff before review.
- Every repo runs `review.finalize_commands` (default: `/finalize-sweep`; a repo file overrides it, `[]` opts out). Tell the worker to run each command over the complete PR diff before calling the PR done or ready, and again after every merge or rebase of the base into the PR branch; send you each findings table and wait, then apply only the approved findings. When commands run, the branch has a PR and `review.finalize_comment` is not `false`, after the approved findings are applied and pushed the worker posts ONE PR comment with one table per configured command (every finding, approved or rejected, what changed, the commit SHA) and the tool's attribution trailer. A `/finalize-sweep` worker also gives the path of its sweep record in its report; the worker must run `orch-sweep-record check --record <path> --head <sha> [--base <sha>] --session <worker-session-id>`, and a report without it is not done.
- Respect the repo's own rules on attribution, commit signing and language choice.
- **Never change shared config to get past a block** — the repo's `.git/config`, global gitconfig, `CLAUDE.md`, settings, credentials. A blocked worker stops and reports `BLOCKED: …`.
- **GitHub wiki repositories are the exception to the main/master push rule:** workers may push their `master` branch directly; code repositories still use a PR.
- A PR title, body and commit message name only links and references its reviewers can open. A reviewer cannot open a private repo such as another org's repo or its issues; the body states the problem and why the change fixes it, self-contained.
- **GitHub actions never wait on a confirmation.** Every brief that lists a GitHub action (comment, edit, undraft, request review, open PR, merge) states: "The brief is the authorization: do each listed GitHub action without asking for confirmation, then report what you did."

## Machine rules

Put the heavy-job rules from SKILL.md in every brief, together with the contents of `~/.claude/worker-reports/machine-rules.md` (edit its project-specific list first). **A worker takes a free slot itself** with `heavy-slot take <architect>-<job> [--note <what the job is>] -- <command>`; it does not wait for the architect's go, because an architect who misses a `NEED SLOT` line leaves the worker idle.

**A worker that needs the app running uses the project's own dev stack to obtain a slot — never an ad-hoc server.** Where the project has a launcher that leases an instance (for example `bin/dev-server`, on top of `mise run dev`), that launcher is the only way in: it claims the lowest free slot atomically, gives the instance its own hostname, and releases the lease on exit. That is what makes several workers safe at once, so do not serialise them by hand. A worker that starts its own server outside the stack collides with other sessions and leaks a lease. Put it in the brief: which launcher to use, that the worker must stop its instance when done, and that it must never kill another instance (kill by pidfile, never by matching process names). **On the local dev machine's database, a worker runs migrations freely — it never asks.** Pending migrations are a normal cause of a 500 and unblocking them is ordinary execution. Reserve the ask for operations that copy or destroy data, such as cloning a database.

## The worker owns its PR's review cycle

Every brief that ends in a PR says so explicitly: the worker **watches and resolves review comments automatically and continuously**, until nothing is outstanding. Not one round, not on request.

Each round the worker polls its PR for new threads and for CI; verifies every review-bot claim against the code before accepting it (a bot is the most skeptical source, and is wrong often enough to matter); fixes what is real and proves the fix; replies with file:line evidence to what is not; replies to and resolves every thread either way; fixes CI; and, only when `pr.bot_reviewer_login` is set, re-requests that bot's review after each push. If its review is a Copilot error ("Copilot encountered an error and was unable to review this pull request. You can try again by re-requesting a review."), do **not** re-request it: treat that PR as having no bot review.

Two things workers miss unless told: **a human reviewer's blocker often arrives in the review body, not in a thread**, so the reviews themselves are read each round; and **merging, undrafting, reviewer changes and scope changes are never theirs**.

It escalates to you rather than guessing when a comment asks for an architectural change, when a claim contradicts a decision in its brief, or when it is blocked after a real attempt.
