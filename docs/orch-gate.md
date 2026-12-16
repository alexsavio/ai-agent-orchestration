# Pull request acceptance gate

Run `orch-gate check <pr-url>` from any directory. The command reads the PR,
its committed base settings, and the merge base for published sweep evidence
from GitHub. It prints one PASS or FAIL line for each requirement.

- **Independent review.** The author of a PR opened under the configured
  `pr.author` login (`ORCH_PR_AUTHOR`, also accepts `@me`) runs
  `orch-gate record-author <pr-url> --head <pushed-sha>` after opening the PR
  and after pushing each new head.
  After recovery or recycle, the successor author runs it again for the current
  head from the new pane.
  The reviewer submits approval with `orch-sweep post-review`, which records
  the review's GitHub ID and the reviewer's Herdr identity. On a confirmed GitHub
  self-approval HTTP 422, it submits a COMMENT review beginning with
  `Verdict: APPROVE` on the same commit. The reviewer session must differ from
  every recorded author session. Two sessions can use the same agent family.
  A PR opened under a different login can pass without an author session record.
  If either login is unavailable, the author record is required. Every PR still
  needs a recorded approval on its exact head.
- **Finalize sweep.** The gate uses the published full `orch-sweep run` record
  and the same exact-head, live merge-base, and fix-dispute checks as
  `orch-sweep-record gate`. An outside PR's sweep must be published under the
  configured `pr.author` login. If resolving that setting fails, the gate
  reports the error under independent review and marks the sweep as unchecked.
  An empty `review.finalize_commands` list in the
  committed live base skips this requirement. [Sweep script](sweep-script.md)
- **PR defense.** `/pr-defend` calls `orch-gate record-defend <pr-url> --head
  <sha>` after confirming its report still covers the live head and base.

The local JSON files live under
`~/.claude/coordinator/gates/<owner>/<repo>/<pr-number>/<head>/`. The author
and defense records are `author.json` and `defend.json`. Review records use
`reviews/<github-review-node-id>.json`. Each record includes the head,
agent kind, and worker identity. Claude, Codex, Gemini and Cursor use Herdr
session IDs. When Herdr omits a Gemini session ID, the gate derives a key from
the verified pane ID. Herdr reports a pi session as a file path, so the gate
checks the pane and derives a key from the exact path string that Herdr reports.
A Cursor pane without a session ID, and a pi session without an absolute path,
cannot record. Run the record-writing commands on the same machine as the gate
from the pane that performed the work. Missing evidence fails the corresponding
check.

Use `github-write --timeout 60 pr ready <pr-url>` to mark the PR ready and
`github-write --timeout 60 pr merge <pr-url> --squash` to merge it. A failed
gate prevents the write. The write's timeout includes the gate's GitHub reads.
A repository can opt out of these wrapper checks
by committing `[review]` with `acceptance_gate = false` to its base branch.
