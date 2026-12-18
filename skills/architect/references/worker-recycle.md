# Worker recycle

Read this file before acting on `RECYCLE-WORKER-SOFT` or `RECYCLE-WORKER-HARD`. A worker never recycles itself; its owning architect runs this procedure.

The context watcher reads Claude's `~/.claude/context-usage/<session-id>.tokens`, with `.window` and `.model` written by the status line from `context_window.context_window_size` and `model.id`. A known window converts a remaining-percentage reading to tokens, using the worker soft and hard thresholds. Only with an unknown window does `recycle.pct` supply a percentage-only SOFT fallback; percentage alone cannot establish a hard token limit. Architects retain `recycle.tokens` and `recycle.pct` unchanged.

Workers use `recycle.worker_soft_tokens` (300000) and `recycle.worker_hard_tokens` (450000). With a known positive model window, effective hard is `min(configured hard, floor(0.6 × model window))`, even when it falls below soft. The actual session `.window` is the truth for every Claude tier; Opus 5.5 can report 1000000. There is no Claude model-window table. If the window is missing, unreadable or invalid, there is no clamp: hard is `max(soft, configured hard)`. The watcher logs this once per live session and prunes that warning record when the session leaves. No invented window can produce a HARD or latch one. Equal soft and hard sends HARD directly at the crossing.

For a Codex reading without a window, the watcher looks up the exact `gpt-`-prefixed model in `$CODEX_HOME/models_cache.json` (default `~/.codex/models_cache.json`) and applies the matching model's `effective_context_window_percent` when available. Claude workers and unqualified decision-helper calls use the nominal window from the default cache for GPT models. A missing, corrupt, invalid or non-matching cache supplies no clamp.

The message shape remains `context: RECYCLE-WORKER-SOFT <pane> owner=<you> <name> <amount> (start). No reply needed.` (or `RECYCLE-WORKER-HARD`). Messages use `bindings/architect-$HERDR_WORKSPACE_ID.json`, wait in the existing outbox when unbound, retry every 60 seconds and expire after an hour. Each stage fires once per session/owner crossing; HARD stays latched for that session and owner even if later readings decrease.

A limit increase clears a stage if its saved qualifying reading falls below that stage's current limit.

For Codex workers, the context watcher reads the bounded tail of the session's rollout JSONL under `$CODEX_HOME/sessions/<y>/<m>/<d>/` (default `~/.codex/sessions/<y>/<m>/<d>/`, indexed via `state_<N>.sqlite` when present) and maps the newest usable `token_count` event's `last_token_usage.total_tokens` (current context usage, never `total_token_usage` cumulative billing totals) and authoritative `model_context_window` into the same SOFT/HARD thresholds, using the model-cache fallback above when the event has no window. Malformed lines are skipped; missing, unreadable, first-line mismatched, or rollouts with no usable `token_count` produce no reading, never zero. When no reading is available, obtain current used tokens and window from the worker's native context display or ask over the native route before dispatching new work. Ask Codex through `codex queue --thread <verified-session-UUID-or-exact-name> --message <text>`; use native `SendMessage` for Claude. Verify the recipient runtime first, repair a failed route, never type into a live composer. Preserve the worker name/model tier through recycle and rebind watcher destinations with a round-trip acknowledgement.

## Soft/hard decision

1. Verify ownership and whether the PR has merged (procedure step 1). Check live slot ownership (step 2) before every ask or handoff, including HARD and NOW. A held slot always wins: record the pending stage, wait, and recheck immediately after release; never interrupt a heavy run.
2. On SOFT, ask natively: **At a clean point? Reply NOW, or FINISH <tokens needed> <what is left>**. Record the ask time and session, current reading and effective hard in your status file so a recycle preserves the pending decision. Estimates are in tokens, never time; `100k` means 100000 tokens. NOW is case-insensitive and may end with a dot. FINISH still includes what is left.
3. NOW runs the normal handoff procedure below. For FINISH, set `base = max(soft, current used tokens)`, or soft when current consumption is unknown (never zero). Continue only when `base + needed < effective hard`: wait for the worker's step-done report, then hand off. Otherwise order the next clean-point handoff, including equality. Percentage-to-token conversion uses decimal arithmetic so rounding cannot admit equality. Recheck slots at the clean point.
4. Silence for `recycle.worker_ask_timeout_s` (600) is never NOW. Record a pending re-ask and ask again only when the worker next goes idle/done. Invalid replies need a valid token estimate; they do not authorize a forced recycle.
5. HARD is the only forced stop: no ask; once any live slot releases, order handoff at the next call boundary. A HARD message supersedes a pending SOFT question or FINISH allowance.

Use the same tested decision helper with fresh sensor metadata and verified live-slot ownership. For a Codex fallback reading, pass the watcher-resolved effective window as `value.window`.

```bash
printf '%s\n' '{"value":{"tokens":310000,"window":1000000},"answer":"FINISH 10000 checks","slot":false,"elapsed":0,"idle":false,"pending":false,"hard_pending":false}' | python3 ~/.claude/coordinator/watchers/worker_recycle.py
```

Set `pending=true` after sending the ask (even at elapsed zero), and retain `hard_pending=true` after any HARD until the handoff completes. `WAIT_REPLY` waits for the original answer before timeout; `WAIT_SLOT` waits for release; `WAIT_DONE` waits for the step report; `HANDOFF_CLEAN_POINT` orders the next clean point; `HANDOFF_CALL_BOUNDARY` orders the next call boundary; `HANDOFF` proceeds now; `REASK_WHEN_IDLE` records the pending re-ask; `ASK` / `ASK_VALID_REPLY` send the question. The helper never sends messages or recycles a process itself.

## Procedure

1. **Check.** `herdr agent get <name>` gives the pane and `workspace_id`; `herdr workspace get <ws>` must show `tokens.owner` equal to `$HERDR_WORKSPACE_ID` (agent rows carry no owner tag). A worker whose PR has merged is closed (step 6), not recycled.
2. **Heavy slot.** `heavy-slot list`. While a `live` slot is the worker's, wait: never order a handoff mid-run. A slot is the worker's when its name carries the worker's name, or when its `pid` is the worker's process or a child of it (match the pid, because slot names follow no fixed rule). Check again at the worker's next status change.
3. **Order the handoff after the decision above permits it** through the worker's native message route (`SendMessage` for Claude, `codex queue --thread <verified-session> --message <text>` for Codex; the Messages rule in `SKILL.md`), never `herdr agent prompt`: workers are user-interactive and a person may have text in the composer. Run `touch <report dir>/<name>-order.marker` just before sending. Select the order prefix for the helper's action:
   - `HANDOFF_CLEAN_POINT`: *Reach your next clean point, making only the calls needed to get there. At that point, start no new work.* This permits additional calls while usage remains below HARD; a HARD event supersedes this order after any live heavy slot releases.
   - `HANDOFF_CALL_BOUNDARY`: *Finish your current call and start nothing new.* Use this forced stop only for current or pending HARD.
   - `HANDOFF` (NOW): *At the clean point you reported, start no new work.*
   - Append the same handoff-file requirement to the selected prefix: *Overwrite (never append) `<report dir>/<name>-handoff.md`, under 4,000 characters, with the worker handoff template in `~/.claude/skills/architect/references/worker-recycle.md`. Reply with only its path, then stop.*
   - If the native route fails, repair it; do not fall back to typing into the pane. Check `herdr agent get <name>` before resending, or you will double-order.
   - Wait for the reply with `herdr agent wait <name> --timeout <ms>` (no `--until`: it matches idle, done or blocked; a Claude worker that ends its turn shows `done`, so `--until idle` can hang) and read the handoff after it returns. Step 4 guards against an early match.
   - On `agent_blocked` the worker waits on a permission or a question and takes no prompt. Do not force it: tell the user in your user-facing line which pane is blocked, and retry from step 3 when its status changes.
4. **Read the handoff.** Accept it only if `test <handoff> -nt <marker>` is true: an older file is the last recycle's handoff. Under 4,000 characters (`wc -c`) and every field filled; ask once for what is missing. Do not start the successor while the handoff, or `heavy-slot list` (step 2), shows a slot held by the worker.
5. **Start the successor** in the same workspace and worktree, on the model in the handoff's `Model:` field:
   - `herdr pane split <old pane> --direction down --cwd <worktree> --no-focus`; the new pane is `result.pane.pane_id`. Never `herdr worktree open` the worktree again: on an open path it renames the workspace.
   - `herdr pane run <new pane> 'export CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false'`, then `herdr agent start <name>-next --kind claude --pane <new pane> -- --model <model> <effort flag> --strict-mcp-config` (`<effort flag>` is `--effort <level>` from the handoff's `Effort:` field, and nothing when that field is empty; the same choice as the first start: leave `--strict-mcp-config` out when the worker's brief needs an MCP tool) (any free name of at most 32 characters). Never `--resume` the old session: that loads its whole context again.
   - For a Codex successor, start a fresh Codex session with `~/.claude/coordinator/codex-start.sh <name>-next <new pane> <worker|smart>` on the saved tier, preserving the configured routine/smart tier and reasoning effort; never resume the exhausted transcript. Deliver the brief through `codex queue`, then rebind native watcher destinations and verify a round-trip acknowledgement.
   - Prompt it once: *Read `<handoff path>` and only that, not the old transcript; it names your brief and rules. You own the review cycle of PR <n> from here. Write your report to `<report path>`. Do not call the `advisor` tool: each call re-reads the whole transcript uncached on the advisor model.*
   - For an open PR, have the successor author run `orch-gate record-author <pr-url> --head <live-head>` from its new pane before continuing.
   - With "no PR yet" in the handoff, say instead: *Continue the task from the handoff; no PR is open yet.* in place of the PR sentence.
   - Wait until `herdr agent get <name>-next` shows it working from the handoff.
6. **Close the old pane** with `~/.claude/coordinator/watchers/close-pane.sh <old pane>`, then `herdr agent rename <name>-next <name>`, so slot names, reports and the sidebar keep one name.
7. **Record** the new pane id in your status file and handoff. The workspace and its `owner` tag stay the same, so PR events and the next worker threshold signal still come to you. The feed gets `RECYCLE-WORKER-SOFT <old pane> … cleared` (or HARD) when the old session leaves.

## Worker handoff template

Under 4,000 characters, overwritten (never appended), facts only:

- **Brief and rules:** brief path, common-rules path, report path.
- **Model:** the model id you run on.
- **Effort:** the `--effort` level of the first start, from the dispatch note (you cannot see your own level), or empty when the first start passed no `--effort`; the architect fills it in when the worker leaves it out.
- **Code:** repo, branch, worktree, head SHA, pushed to which remote.
- **PR:** number, state, CI, review decision; or "no PR yet".
- **Open review threads:** one line each: thread id or URL, what it asks, status (fixed in `<sha>`, replied, open).
- **Waits on:** the architect, CI, a bot review when `pr.bot_reviewer_login` is configured, a reviewer, or nothing.
- **Done:** one line each, with its proof (command and result).
- **Next step:** the first thing to do.
- **Decided, do not reopen:** choices made with the architect, dead ends.
- **Running:** heavy slot held (should be none), processes left running.
