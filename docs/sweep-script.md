# The sweep script

`orch-sweep` (`lib/sweep_run.py`) runs [`/finalize-sweep`](../skills/finalize-sweep/SKILL.md) as a script: it cuts the slices, starts every agent as its own headless process, checks the tree, runs the validators, writes the sweep record and posts the findings comment.

```bash
orch-sweep run --pr <url> --head <sha> --base-ref <remote>/<base branch> \
  [--runtime codex|claude] [--model <model>] [--concurrency 4] [--max-slices 25] \
  [--agent-timeout 900] [--timeout 3600] [--record <path>] [--no-comment] [--no-transcripts]
orch-sweep plan --base <rev> [--head <rev>]   # the slice plan as JSON
orch-sweep tree                               # the five tree values and the untracked map's hash, as JSON
```

Run it inside a clean checkout whose `HEAD` is `--head`. It stops with one `ERROR:` line and exit 1 when `HEAD` differs, the tree is dirty, or `--record` or the record cache resolves inside the checkout.

The transcript check catches skipped sweeps and evidence reused from another head, run or worker; it does not defend against a worker deliberately forging a CLI session, matching the legacy subagent path's trust boundary. At run time the script reads the live worker session from Herdr and puts that session, the swept SHA, base, PR URL and a fresh nonce in every sweep agent's and validator's initial real user message; the checker uses the architect-supplied `--session`, requires matching persisted transcripts newer than the commit for every sweep agent (including zero-finding records) and validator, checks the complete, indexed sweep job set and its aggregate findings, and compares every recorded finding with the initial brief and every verdict, class and reason with the validator's final answer. Without a live worker session the run fails unless `--no-transcripts` explicitly selects CI attestation, which cannot satisfy the transcript gate.

For a manual record, an agy validator's id is its conversation id. One of two sources must pass, and its file must not be older than the swept commit. The first is the full JSONL transcript under `AGY_HOME/brain/<id>/.system_generated/logs/transcript_full.jsonl` (default `~/.gemini/antigravity-cli`): a subagent `SYSTEM_MESSAGE` binds `sender=<worker-session-id>` with the validator marker and swept SHA, while a standalone `USER_INPUT` binds the validator marker, the swept SHA and the exact line `session: <worker-session-id>`. The second is the conversation database under `AGY_CONVERSATIONS_DIR`: its initial brief (a user message or the step-zero system message) must contain the validator marker, the swept SHA and the exact line `session: <worker-session-id>`. Manual records, like the other legacy transcript formats, do not verify a structured final answer.

`orch-sweep-record check` also accepts `runtime: "agy"` script records, verifying each sweep agent and validator against `AGY_HOME/brain/<id>/.system_generated/logs/transcript_full.jsonl` with the same binding header, freshness and structured answer (`finish` tool call or final JSON `PLANNER_RESPONSE`) rules as `claude` and `codex`. `gate` accepts a published `runtime: "agy"` record, and like every runtime it reads no transcripts. Spawning `agy` agents from `orch-sweep run` is not yet wired.

An automated dispatcher inherits its invoking worker's Herdr pane context. Run `/review-prs` from a live Herdr worker so `run` can resolve that worker's session; a plain shell with no owning agent cannot supply transcript evidence. `--no-transcripts` remains CI attestation and cannot replace that session at the architect gate.

For a Gemini worker, use the verified pane's Herdr session ID for `--session`. When Herdr omits the session ID, use `agy-pane-` followed by the lowercase SHA-256 hex digest of the pane ID's UTF-8 bytes. The worker can use either supported sweep-agent runtime.

For a pi worker, pass `--session pi-session-<hex>`, where `<hex>` is `printf %s "$session_path" | shasum -a 256 | cut -d' ' -f1` and `$session_path` is `.result.agent.agent_session.value` from `herdr agent get "$HERDR_PANE_ID"`.

`ORCH_HERDR_SESSION_TIMEOUT_S` is how many seconds that Herdr session lookup may take; the default is 10, and it must be an integer from 1 to 86400.

## Agents

Each slice starts one `finalize-code-comments` agent and one `finalize-change-footprint` agent; one more agent checks the PR title and body. Then one validator per 40 findings (at least 1 with findings, at most 12) gives each finding a verdict and a class, `fix` or `nit`. The prompts carry the sub-skill text and the report-only rules; when the repo sets `guard.big_repo = true` (or `ORCH_BIG_REPO=1`), every agent prompt also tells the agent to search with `rg` scoped to the directories the diff touches and never run `git grep` or whole-tree `git cat-file` batch reads.

| Runtime | Command |
|---|---|
| `codex` (default when `codex` is in `providers.enabled`) | all agents use `codex exec -m <model> -C <checkout> -s read-only ...` with persistence so every recorded thread id has a transcript |
| `claude` | all agents use `claude -p ...` with persistence so every recorded session id has a transcript; structured answers are read from the persisted `StructuredOutput` tool call |

The script writes the PR diff and each slice's diff (`git diff --no-ext-diff --no-textconv`) to a temporary folder outside the checkout and names the file in each prompt; the folder is removed when the run ends. Claude agents have no shell. Codex agents have one inside the read-only sandbox: a command can run a program from the checkout (`rg --pre`), but it cannot write files or reach the network.

Without `--runtime` the run uses `codex` when `providers.enabled` includes it, else `claude`; `--runtime` always wins. When the chosen program is not on `PATH`, the error names the other runtime.

The model comes from the settings: `models.codex_worker`, else `models.codex_smart`, for Codex; `sonnet` when `providers.claude` lists it or lists no tier, else the first listed tier, for Claude. `--model` overrides it. The record names it.

## Slices

1. A test file (under `test/`, `tests/`, `spec/` or `__tests__/`, or named `test_*`, `*_spec.*`, `*_test.*`, `*.test.*`, `*.spec.*` or `*.bats`) joins the changed source file with the same stem (test markers stripped, `-` read as `_`), the one sharing the most directory names first. A deleted file joins the added or changed file with its stem. A renamed file keeps its old path for the agents.
2. The feature of a source file and the files joined to it is its directory, cut to two levels (`lib`, `skills/review-prs`).
3. Within a feature, these units pack into slices of at most 400 changed lines, largest first. A unit over 400 lines splits into its files; a file over 400 lines gets its own slice. Features never share a slice. Binary files go together in one slice named `binary`.
4. The plan is checked before any agent starts: every changed path in exactly one slice, only single-file slices over 400 lines, binary files only in the binary slice. Over `--max-slices` slices (default 25, an integer from 1 to 50; any other value is a usage error) the run stops with exit 3.

## Tree state

Before the agents start, after the sweep agents, and after the validators, the script takes five values: `HEAD`, a hash of `git status --porcelain=v1 -z --untracked-files=all`, a hash of `git diff --binary HEAD`, a hash of `git diff --binary --cached HEAD`, and, per untracked file, `<octal mode>:<sha256 of the content>` (a symlink hashes its target path). Any difference stops the run with exit 2 and writes no record.

Tree reads disable configured clean and process filters, including filters referenced by tracked `.gitattributes`, and read attributes from the empty tree. Hooks, fsmonitor, external diff and textconv are disabled for these reads.

## Every head

Every run sweeps the whole PR diff from the merge base, also after a fix push. The validators get the findings and verdicts of the latest earlier sweep comments, at most 50 comments and 8 MiB of finding JSON, newest first until one does not fit, to judge `RESPECT_DROP`: each distinct finding and verdict once, its author, file, category, summary and validator reason cut to 40, 200, 60, 300 and 500 characters, rejections first, at most 60000 characters in all with the notice of how many were left out; a finding that does not fit is skipped and later ones that fit are kept. The 60000 bound is for this history only. A sweep comment with a malformed finding counts as an ordinary comment. They also get the latest 50 other comments, review-thread comments and review summaries, each cut to 4000 characters. Nothing in the script itself stops a rejected finding from being raised again.

## Record and comment

The record holds the fields `/finalize-sweep` names, plus `tool`, `version`, `run_nonce`, `pr`, `runtime`, `model`, `kind` (`full`), `tree`, `plan`, `pr_text`, `sweep_agent_ids` (the Codex thread or Claude session id of each sweep agent), `items` (the kept findings, each `fix` or `nit`), `dropped` (the other findings, with their verdicts and reasons), `open_fix` (the count of undisputed kept `fix` findings) and `deviation`. `orch-sweep-record check` checks those fields when `tool` is `orch-sweep` (`version` 1, `deviation` null, `pr` a pull request URL, every finding typed, with an id used once, no validator id equal to a sweep agent id, and `open_fix` an integer); `--exact` also requires the record's head to be the given head.

The script writes the record to `~/.cache/review-prs/sweeps/<owner>/<repo>/<number>/<head>.json` (and `--record`), and posts one comment through `lib/github_write.py`: the marker `<!-- orch-sweep v1 -->`, the full head SHA, a table of kept findings and one of dropped findings, the record in an HTML comment, and the runtime's attribution trailer. `--no-comment` skips the post. The comment stays within GitHub's 65536 characters: the record goes in compact when the indented one does not fit, then compressed (compact JSON, zlib, base64, in an `orch-sweep-record-z` HTML comment), then the dropped table and then the kept table are left out (the comment says so, and the record still holds every finding). Readers reject a compressed record that inflates to more than 4 MiB. When the compressed record alone does not fit or passes that size, the run exits 5 without posting and keeps the record file.

## The gate

The gate reads only a PR comment that holds an `orch-sweep run` record. A `/finalize-sweep` record file or a plain table comment is not evidence for it. When sweep checks are on, `orch-sweep post-review --event APPROVE` needs a passing gate, so an approval needs such a record. `orch-sweep-record gate --pr <url> --head <sha>` checks the exact live PR head and the newest full record published by a trusted login. For an outside PR, only the configured `pr.author` login is trusted. For a PR opened under that login, or when `pr.author` is empty, the gate accepts a sweep from the PR author or the current reviewer. The gate does not verify transcripts or check the run nonce against an actual run, and it makes no collaborator-permission check. It validates the record's schema (including nonce format), Git ancestry, the merge base using GitHub's live `base.sha` and undisputed fix findings. Missing base objects or GitHub/Git failures exit 2; fetch the base and retry later. The reviewer's independent judgement is the guard against untruthful records; the reviewer also reads the current PR title and body independently. No local cache equality is required. A record with more than 50 slices is refused; split the PR.

The gate emits `RECORD_COMMENT <id>` for its selected validated comment, including when open fixes prevent approval. `RECORD_REUSABLE` distinguishes that refusal from missing or stale evidence. Both lines are flushed before the `ERROR:` diagnostic, so combined output keeps the reason last.

A new sweep carries disputes from approved reviews by owners, members and collaborators. A self-approval posted as a comment counts when its first line is `Verdict: APPROVE`. The review must name a kept fix from a sweep comment on this PR at the reviewed commit. The comment must come from an owner, member, collaborator or the PR author. The file path and summary must match, ignoring whitespace runs in the summary. The line and finding ID may change. The new record keeps the validator verdict and marks the fix with its original `dispute` reference. It does not count toward `open_fix`.

Disputes are visible review-body lines: `Sweep dispute <sweep-comment-id>/<finding-id>: <specific code reason>`. List markers and indentation are accepted; fenced code, blockquotes and HTML comments are skipped. Reasons without a letter or digit, different sweep comments and reviews of other heads do not count. `post-review` evaluates only the body it is sending with APPROVE; dispute lines in a REQUEST_CHANGES, COMMENT or earlier review do not count toward it. Later gate checks read the reviewer's latest submitted review at that head.

`review.finalize_commands = []` in the committed live base skips record checks, while review posting still pins and checks the requested head. Dispatch checks for reusable evidence before starting agents, does not rerun a sweep merely because its findings need assessment. The independent review supplies that assessment.

`orch-sweep post-review` reads `{body, comments}` on stdin, gates APPROVE and pins `commit_id` to `--head`. An undisputed-fix refusal exits 3, posts nothing and ends its ERROR line with `undisputed: <sweep-comment-id>/<finding-id>, ...`; process/evidence refusals exit 1 and mean NOT POSTED, not REQUEST_CHANGES. Tool failures exit 2. When the response confirms a posted review and a failed local save, report the review URL and the missing local record. Leave an uncertain POST for outcome verification.

## Capacity

| Bound | Value |
|---|---|
| Agents per sweep | `2 x slices + 1` sweep agents, then `ceil(findings / 40)` validators, at most 12; at the default limit of 25 slices, at most 63 agent jobs and with retries 88 agent processes; at the ceiling of 50 slices, at most 113 and 163 |
| Agents at once | `--concurrency`, default 4, a bounded pool of at most 8 |
| Per agent | `--agent-timeout`, default 900 s, cut to what is left of the sweep; when the agent exits or times out, its process group gets SIGTERM, then SIGKILL after at most 5 s for whatever is left |
| Per sweep | `--timeout`, default 3600 s; no agent starts after it |
| Retries | a failed first attempt retries once when the shared budget of `slices` retries has one left; the first job that fails for good (its retry failed, or no retry was left) stops new jobs, and the run exits 4 |
| GitHub reads | 45 s and 32 MiB each, with the deadline on the read itself; `gh` runs in its own process group, which is killed at the time limit and after the read; a child that leaves the group is not waited for; a larger or slower read stops the run with exit 1 |
| Stopping | SIGINT, SIGTERM or SIGHUP sends SIGTERM to every running agent's process group at once, then SIGKILL to what is left after 5 s, inside heavy-slot's 10 s grace; the run exits 128 + the signal |

Run it as one heavy job: `heavy-slot take <name>-sweep --note "orch sweep" -- orch-sweep run ...`.

## Exit codes

`0` record written (and the comment posted, unless `--no-comment`); `1` usage, checkout or GitHub error; `2` the tree changed; `3` over `--max-slices` slices; `4` an agent failed after its retry; `5` the record does not fit in one comment; `128 + n` stopped by signal `n`.
