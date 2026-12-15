# Workers, recycles and handoffs

- A **worker** does one task in its own pane and worktree, and writes a report to the path in its brief. You can watch it and type into its pane.
- Every worker carries an `owner` tag naming its architect. Herdr groups panes by repo, so without the tag a worker shows under the wrong architect. Radar groups workers under their architects from the tags.
- A **recycle** replaces a session that has used `ORCH_RECYCLE_TOKENS` tokens. An architect edits its `initiative_<initiative>.md` big-picture page and writes a bounded handoff file to its memory (linking its "Rules that bit us" files and append-only `decisions_<initiative>.md`), a fresh session reads the initiative page, then the handoff, then those linked files (rules and decisions log) and `~/.claude/coordinator/notes.md` in order, re-checks read-only any architect-made, predecessor-made, or worker-made decision it is about to build on (user decisions stand as given) and notes the result, and the watchers keep sending to the new session once it runs `bind-self.py` again. A worker never recycles itself: its owning architect gets `RECYCLE-WORKER-SOFT` (300k) to ask NOW or FINISH in tokens, then `RECYCLE-WORKER-HARD` (450k, capped at 60% of a known model window) to order a handoff at the next call boundary. An unknown window leaves hard unclamped and never below soft. Silence means re-ask at idle/done; a live heavy slot delays even HARD until release. The architect orders the handoff to `<report dir>/<name>-handoff.md` and starts the successor ([`worker-recycle.md`](../skills/architect/references/worker-recycle.md)); workers do not bind. With `ORCH_PARK_IDLE="1"`, an idle architect validates its handoff, sends `PARKED <path>`, waits for the Coordinator's ack and exits; the Coordinator restarts it from that validated path when work arrives ([`recycle.md`](../skills/coordinate/references/recycle.md), "Parked architect").
- A worker that is done is closed by its architect with `close-worker.sh`, which leaves a recovery line (pane, task, report, branch, worktree, and the resume command of its agent: `claude --resume <id>`, `codex resume <id>`, `cursor-agent --resume <id>`, `agy --conversation <id>`, else `session <id>`) in the architect's status file. After `workers.idle_s` seconds (2 h) idle or done with no open PR, the architect gets `WORKER IDLE <pane> owner=<workspace>` and checks the worker ([`worker-close.md`](../skills/architect/references/worker-close.md)).
- Claude worker and reviewer panes set `CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false` before the start, so they show no prompt suggestions; architect and Coordinator sessions keep theirs.
- To switch models, recycle onto the new model. A live session is never switched.
- A worker runs each `review.finalize_commands` command (by default the shipped `/finalize-sweep`) over the complete PR diff before calling its PR done or ready, and again after every merge or rebase of the base into the PR branch. It sends the architect each findings table, waits for approval, and applies only the approved findings. With commands set, a PR, and `review.finalize_comment` not `false`, it then posts one PR comment with one table per configured command (every finding, approved or rejected, what changed, the commit SHA) ending with the tool's attribution trailer (left out when `review.attribution_trailer` is `false`). `/finalize-sweep` writes a record with `head`, `base`, `findings`, and `validator_ids`; the worker reports its path and `orch-sweep-record check --record <path> --head <sha> [--base <sha>] --session <worker-session-id>` must pass. Its validator contract is defined in `/finalize-sweep` sections 5 (Validate) and 6 (Report, steps 4–5). The session id is `.result.agent.agent_session.value` from `herdr agent get "$HERDR_PANE_ID"`. `--no-transcripts` is CI attestation only. A worker can use `orch-sweep` for the headless script flow described in [the sweep script](sweep-script.md); its script record is checked in full, including every sweep-agent transcript even when there are no findings.
- After opening a draft PR or pushing a new head, record the author from the writing pane with `orch-gate record-author <pr-url> --head <pushed-sha>`. See the [acceptance gate command](orch-gate.md).

How the roles fit together: [`architecture.md`](architecture.md).

## Explicit worker signals

`orch-signal` works for Claude, Codex, pi and cursor; Gemini workers call it through `orch-signal-agy` using its full installed path (see the Gemini workers section). The Herdr env adapter
verifies the caller's process ancestry against live pane foreground processes,
then reads the pane's workspace and its `owner` token. Inherited pane IDs only
prioritize the lookup: cached shell environments and session IDs can belong to
another terminal after a restart or concurrent session resume. A corrected pane
is logged and preserved as `recovered_from` in the signal record. Neither a
matching working directory nor a live inherited pane proves caller identity.
All commands, including architect `answer` and `list`, require a verified caller;
an unverifiable caller fails without writing a signal. If the sandbox blocks
process inspection, run the command escalated. Tool shells must descend from
the pane's foreground process (Codex workers start with `--no-daemon`). A command
started with `&` or a `( ... &)` subshell (also with `nohup`) is
detached from its pane, so `orch-signal ask` fails with `cannot verify caller
pane from live foreground processes`; run it in the foreground (Claude Code: the
Bash tool's `run_in_background`).

`orch-signal` writes `~/.claude/coordinator`, outside the Codex sandbox. Codex
workers run every `orch-signal` command as an escalated command, like
`heavy-slot`. When a write or lock is denied, it exits 73 with
`orch-signal: cannot write <dir> (sandbox?); run this command escalated`.

Gemini workers call [`orch-signal-agy`](#orch-signal-agy) by its full path, not
plain `orch-signal`, for `heartbeat`, `ask` and `done`.

```bash
orch-signal heartbeat --new-job  # first command in every dispatched job
orch-signal ask --question "Which API?" --options "v1,v2" --timeout 600
orch-signal done --outcome succeeded --report /path/report.md --summary "Checks passed"
# In the owning architect workspace:
orch-signal list
orch-signal answer signal-<id> "v2"
```

An architect-owned worker question never opens the Q panel. The owning architect asks
the user from its own pane, then returns the answer with `orch-signal answer <id>
"<text>"`. `orch-signal answer <id> --to-user` is unsupported for worker questions; ask the user in the architect's pane instead.

A **current job** begins with `heartbeat --new-job` and ends with `done`; every
follow-up brief in a reused pane must begin a new job. Identical done calls are
idempotent and print a no-op notice to stderr. A changed report, summary or outcome
creates a new completion even without a reset. A done record suppresses WORKER WAITING
until a post-completion idle/done observation is followed by working; a heartbeat
within 300 seconds also suppresses it. Workers that send neither retain the old
alerts. WORKER IDLE remains independent. Long jobs can send heartbeat periodically;
calls less than 30 seconds apart are ignored. Ordinary heartbeats cannot undo done.

Completion and question messages go through the workers producer, shared notifier,
`bindings/architect-<owner>.json` and its existing outbox. Delivery is normally
within one workers poll (60 seconds). There is no second notifier or cursor.
Codex workers must keep polling a running `exec_command` session with `write_stdin`
and empty input until `ask` exits; never end the turn while it runs. The tool
yielding a session ID does not mean the command completed.
Claude workers run `ask` with `run_in_background` or a Bash timeout above the
command's `--timeout`. SIGTERM/SIGINT/SIGHUP cancel the question under the answers lock;
a re-ask replaces a record whose recorded asker PID is dead. `answer` refuses a dead asker with `asker is gone`.
For Codex answers, a bounded receipt survives CLI consumption until the workers
poll observes the model working or sends one native wake-up to its verified live
session while idle/done. The wake-up names the ask ID and tells the worker to read
its running session output; it includes the answer for recovery if the tool
session is no longer readable after a restart. A worker that already read the
answer ignores the wake-up. No pane input is injected. Failed native sends are
reported on stderr and retried by the next workers poll; receipt retention ends
at the question deadline. At most one wake-up is attempted per workers poll;
failed attempts rotate behind other pending receipts. The CLI remains the normal
answer channel.
Codex subagent waits are also bounded: `No agents completed yet` or a wait
timeout does not establish completion. Check `list_agents` and keep calling
`wait_agent` until the required children finish; never end the turn with pending
children. As a fallback, the workers poll reads only a verified idle worker's own
session metadata and child completion events, then sends a native wake-up for
new child completions after the parent's idle turn ended. Active parents and old
completions do not trigger it. Receipts are scoped to the live parent session,
bounded to 64 recent children, and pruned when the pane closes.
The Codex SQLite/rollout store is undocumented and may change. Unknown schemas or
rollout shapes disable this fallback and log once per failure episode;
`test_codex_store_shape_wakes_idle_parent_once` in `test_codex_subagents.py` pins
the supported shape. Subagent answers remain in their native threads.

An owner answers a question directly.
If `orch-signal` fails, a worker must finish with `DONE: <report path>`
or ask with `QUESTION: <text>` so its owner can recover the result; plain
`QUESTION:` is also the fallback when `ask` times out. `NEED SLOT:` is
unchanged. No picker opens in the worker pane.

| Resource | Bound |
|---|---|
| Pending questions | One per pane; at most 200 question records machine-wide; further asks fail clearly |
| Ask wait | `workers.ask_timeout_s` / `ORCH_ASK_TIMEOUT_S`, default 1800 seconds; positive finite override `--timeout` |
| Waiting ask polling | At most once per second, last sleep capped by remaining time |
| Heartbeats | One accepted per 30 seconds; fresh for 300 seconds |
| Pane records | One per live pane; removed after a successful snapshot confirms pane closed or owner changed |
| Question/answer files | Worker consumption returns immediately. Removed when consumed (Codex receipts remain until wake-up, observed working, or deadline), replaced, closed, or at deadline + 3600 seconds; live askers wait for cleanup, while dead askers can be replaced |
| Completion handoff | Latest 200 completions per pane for 3600 seconds; oldest dropped beyond cap; remaining events are emitted once before pruning a closed or re-tagged pane |
| Q-panel cleanup | At most one close attempt per workers poll, 2-second execution timeout with bounded process-group teardown; failed attempts rotate behind other pending panels |
| Signal dedupe state | IDs from retained live completions and unexpired pending questions |
| Native outbox | Existing 200 entries; merge overflow by target, drop oldest beyond cap; retry every 60 seconds, expire after 3600 seconds |

Files live under `~/.claude/coordinator/worker-signals/`, never in the repo.
Pruning uses a validated pane snapshot through the env adapter, preserves records when
the snapshot is unreadable, and does not prune records newer than the snapshot cutoff.
Pruning uses the existing answers lock, so answer publication cannot race cancellation. A
successful `ask` prints only its answer to stdout; timeout exits nonzero with one
clear line. The architect should use `list` to recover pending IDs after recycle.

Codex workers are watched by the context watcher via the newest usable `token_count` in their `$CODEX_HOME/sessions/` rollout tail (`last_token_usage.total_tokens` and `model_context_window`, with `$CODEX_HOME/models_cache.json` fallback for `gpt-`-prefixed models; both default to `~/.codex/`); asks go through `codex queue`. Model-window lookup and the complete decision procedure are in [`worker-recycle.md`](../skills/architect/references/worker-recycle.md).

## Codex global rules and skills

Codex gets the same global rules and orch skills as agy.

- **Rules.** `install.sh` keeps one marked block in `$CODEX_HOME/AGENTS.md` (default `~/.codex/AGENTS.md`) with a copy of your `~/.claude/CLAUDE.md` and each `~/.claude/rules/<name>.md` without `paths:` (a top-level key of its closed frontmatter; agy follows the same rule). It is a copy because Codex has no include syntax. Every install or update run, `--links-only` too, rebuilds the block; run `install.sh` after editing those files. Starting a Codex worker does not rebuild it.
- **Your text.** Every line outside the block stays. The file is backed up before a change and keeps its mode; a symlinked `AGENTS.md` stays a link. Edits inside the block are replaced. The installer prints a `skipped` line and leaves the file as it is when its markers are incomplete or repeated or are not whole lines ending in LF or CRLF, when a copied file holds a marker line, or when `AGENTS.md` is your `CLAUDE.md` or one of the `~/.claude/rules` files, also through a link to a missing file.
- **Override.** Codex ignores `AGENTS.md` when `AGENTS.override.md` beside it has text; the installer prints a `warning` line.
- **Skills.** Codex reads `~/.agents/skills`, linked folders included, where `install.sh` links every orch skill (see the [installer](installer.md#-what-the-installer-does)). A name that another skill already holds there stays as it is (`collision` line), and `orch-doctor` reports it. Nothing is added under `$CODEX_HOME/skills`.
- **Size.** The installer prints no size warning for the block: codex-cli 0.172.0 loads a 40,000-byte global `AGENTS.md` whole.

While Codex is enabled, `orch-doctor` checks the override, the skill links and that the block has one ordered marker pair. It does not check the block's content, and skips the marker check when `AGENTS.md` is your `CLAUDE.md`.

## Gemini workers (agy)

Start each Gemini worker in its own worktree with `gemini-start.sh <name> <pane> <worker|smart> <report-dir> [--add-dir <directory>]...`. The launcher creates the report directory if needed and passes its resolved path as `--add-dir`. Pass an absolute path for each additional workspace directory.

The launcher runs `herdr agent start --kind agy` with the configured model and `--mode accept-edits`. This lets agy edit workspace files and leaves shell approvals to the plugin and user permissions. agy sends prompts and code the worker reads to Google. See [settings](settings.md).

The [Bash guard](bash-guard.md) checks shell commands and input sent to running commands. The adapter auto-approves allowed commands and blocks commands when it cannot obtain a valid decision. The installer leaves [Antigravity permissions](https://antigravity.google/docs/permissions?tab=cli) unchanged, including any existing allow, ask and deny rules.

The [file hook](bash-guard.md) auto-approves reads, writes and edits inside and outside the workspace unless a Claude user, project or project-local rule denies the path. It also denies writes and edits to protected paths such as `.git`, `.claude/settings.json`, `.gemini` and the checkout containing the installed guard. Separate linked worktrees remain writable. The launcher adds the report directory as a workspace, so its parent `.claude` directory does not block report writes. Explicit Antigravity permissions and organization policies still apply.

Use `heavy-slot take` for tests that need a slot and `github-write` for GitHub writes. Follow the shared Git and deployment rules.

For `close_worker.py`, `herdr integration install antigravity-cli` supplies the fallback session ID when local agy conversation lookup cannot decide.

At any permission prompt from a gemini worker, the user presses "Yes, run command" only for a call they want, never an "always" option.

### Plugin and workspace trust

`install.sh` builds the plugin in `~/.gemini/config/plugins/ai-agent-orchestration/`. It links the orchestration skills and `~/.claude/CLAUDE.md` and includes global Claude rules without a `paths:` scope. See the [installer file table](installer.md#-files-linked-into-claude). The launcher requires `plugin.json`, `rules/AGENTS.md` and `hooks.json`. Run `install.sh` if any are missing or dangling.

Before the start, `gemini-start.sh` adds the resolved path of the pane's folder to `trustedWorkspaces` in `~/.gemini/antigravity-cli/settings.json` (agy matches the exact path), so agy shows no trust prompt. It changes no other value, and refuses to start when that file is not a JSON object or `trustedWorkspaces` is not a list.

### `orch-signal-agy`

`install.sh` links `orch-signal-agy` to `~/.local/bin`. The launcher checks that the installed link points to the checkout’s executable wrapper.

The wrapper:

- accepts only `heartbeat [--new-job]`, `ask --question <text> --options <list> [--timeout <whole seconds>]` and `done --outcome succeeded|failed --report <path> --summary <text>`, in that flag order; anything else, or a text, list or path value that starts with `-`, exits 2 with a reason that repeats no argument.
- runs the `orch-signal` beside its own file, with the arguments unchanged.
- starts it in `/` with an empty environment plus a fixed `PATH` (system, Homebrew, then `~/.local/bin`), `HOME` taken from the path it was started as and a fixed `LANG=en_US.UTF-8`; it copies the caller's `TMPDIR`, `HERDR_ENV`, `HERDR_TAB_ID`, `HERDR_WORKSPACE_ID` and `HERDR_SOCKET_PATH`. It drops `HERDR_PANE_ID`, which `orch-signal` prints back, so the pane is found by process ancestry. An exported `ORCH_CONFIG` does not reach it: it reads `~/.claude/orchestration.toml`.
