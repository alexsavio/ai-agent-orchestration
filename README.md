```text
  ▄▀█ █   ▄▀█ █▀▀ █▀▀ █▄ █ ▀█▀
  █▀█ █   █▀█ █▄█ ██▄ █ ▀█  █

  █▀█ █▀█ █▀▀ █ █ █▀▀ █▀ ▀█▀ █▀█ ▄▀█ ▀█▀ █ █▀█ █▄ █
  █▄█ █▀▄ █▄▄ █▀█ ██▄ ▄█  █  █▀▄ █▀█  █  █ █▄█ █ ▀█

  one Coordinator · many architects · workers in panes you can watch

     Coordinator ─┬─ Architect ─┬─ worker  (Claude)
                  │             └─ worker  (Codex)
                  └─ Architect ─── worker  (Claude)
```

[![Validate](https://github.com/combinaut/ai-agent-orchestration/actions/workflows/validate.yml/badge.svg)](https://github.com/combinaut/ai-agent-orchestration/actions/workflows/validate.yml)
![AI Tooling](https://img.shields.io/badge/AI-Tooling-blueviolet)
![Claude Code · Codex](https://img.shields.io/badge/Claude_Code_·_Codex-orange)
[![Herdr · Radar](https://img.shields.io/badge/Herdr_·_Radar-teal)](https://github.com/combinaut/herdr-radar)
![macOS · Linux](https://img.shields.io/badge/macOS_·_Linux-lightgrey)

Run a team of Claude Code and Codex agents you can watch: one **Coordinator**, **architects** that plan, and **workers** in visible terminal panes. You talk to the Coordinator; it relays your orders to the architects, who split the work and start workers (Claude Code or Codex) in their own git worktrees. [Radar](https://github.com/combinaut/herdr-radar) groups each worker under its architect from the worker's `owner` tag. One-line install for macOS and Linux.

The installer puts the skills, watchers, hooks and status line into `~/.claude`. It starts no agent; you open those sessions yourself. The panes come from an env adapter ([`env/README.md`](env/README.md) shows how to add one). [Herdr](https://herdr.dev) is the one shipped, so the installer also sets up Herdr and Radar.

## 📦 1. Install

You need macOS or Linux, [Claude Code](https://claude.com/claude-code) with the `ListAgents`, `SendMessage` and `Monitor` tools, `git`, `jq`, Python 3.11 or newer and `curl`. `gh` (logged in with `gh auth login`) is needed for the PR watchers. Codex CLI is optional.

```bash
curl -fsSL https://raw.githubusercontent.com/combinaut/ai-agent-orchestration/main/get.sh | bash
```

Installer options go after `bash -s --`, for example `... | bash -s -- --env herdr`. A cut-off or failed download runs nothing, but the pipeline exits 0 (use `set -o pipefail` in scripts for a non-zero status). The installer asks its questions on your terminal. It clones the repo if it is missing and runs its `install.sh`, which fast-forwards an existing clone (and refuses one with local edits). `ORCH_INSTALL_DIR` picks the clone folder; otherwise the folder is the config's `repo_path` or the default. To run the installer without `get.sh`, use `s=$(curl -fsSL https://raw.githubusercontent.com/combinaut/ai-agent-orchestration/main/install.sh) && bash -c "${s:?empty download}" _`; a plain `| bash` of `install.sh` has no terminal handoff and no cut-off guard.

It clones this repo to `~/.claude/ai-agent-orchestration`, links the files into `~/.claude`, adds the hooks and status line to `~/.claude/settings.json`, and runs the env adapter, which for `herdr` installs [Herdr](https://herdr.dev) 0.9 or newer with the Radar plugin. Pick another env with `--env <name>` after `bash -s --`, or skip the env step with `env = "none"` under `[install]` in `~/.claude/orchestration.toml`. If it prints `PATH setup`, add the line it shows to your shell startup file and open a new shell.

The installer adds a marked orchestration block to `~/.claude/CLAUDE.md`. Later runs replace the text between those markers. If you already pasted the older unmarked sections, it leaves them alone and tells you how to wrap them once with the markers from [`snippets/CLAUDE.md.snippet`](snippets/CLAUDE.md.snippet); any custom text inside the markers will be replaced on the next run.

## 🔩 2. Set it up

The first run copies [`config/orchestration.toml.example`](config/orchestration.toml.example) to `~/.claude/orchestration.toml`, or converts an existing `~/.claude/orchestration.env`. On a terminal it asks for the keys below while they are empty or a `<…>` placeholder, offering a default it found; Enter takes it, `-` leaves the key empty. Without a terminal it lists the keys to fill. Set at least:

| Key (prompt) | Set it to |
|---|---|
| `[pr] author` (`ORCH_PR_AUTHOR`) | your GitHub login (`"@me"` works); the watchers find the repos from the open workspaces |
| `[models] codex_worker`, `codex_smart` (`ORCH_CODEX_WORKER_MODEL`, `ORCH_CODEX_SMART_MODEL`) | a Codex model name; one is enough, it then serves both tiers. `/coordinate` and `/architect` stop while both are empty or a placeholder. No Codex? Answer `-` to both questions and the installer writes `[providers] enabled = ["claude"]` (plus `"pi"` / `"cursor"` / `"gemini"` when a model of that family is set) when the list is empty, or set it yourself; it then stops asking |
| `[models] cursor_worker`, `cursor_smart` (`ORCH_CURSOR_WORKER_MODEL`, `ORCH_CURSOR_SMART_MODEL`) | optional Cursor CLI models (for example `grok-4.7-medium` / `grok-4.7-high`); one is enough. Empty means the cursor family is off. List ids with `cursor-agent --list-models` |
| `[models] gemini_worker`, `gemini_smart` (`ORCH_GEMINI_WORKER_MODEL`, `ORCH_GEMINI_SMART_MODEL`) | optional Gemini models through the `agy` CLI (for example `gemini-4-neon-medium` / `gemini-4-neon-high`); one is enough. Empty means the gemini family is off. List ids with `agy models` |
| `[herdr] bin`, `socket` (`ORCH_HERDR_BIN`, `ORCH_HERDR_SOCKET`) | Herdr's executable and socket; needed for the watcher services |

Settings for one repo (big-repo guard, legacy scan and its rules, focus) go in that repo's `.orchestration.toml` (committed, shared), or `.orchestration.local.toml` for your own (keep it out of git). An exported `ORCH_*` variable beats both files. Restart Claude Code afterwards so it loads the hooks and skills. Every key: [`docs/settings.md`](docs/settings.md). Watcher services: [`docs/watchers.md`](docs/watchers.md).

To update, run the install command again. At session start a hook prints `ai-agent-orchestration setup out of date, run install.sh` when you are behind. Nothing updates on its own. The clone is never updated over local work: with uncommitted edits or commits that are not on origin the installer prints `REFUSED: … has local changes` and stops. It never stashes or resets. Put your changes in a PR, then run it again.

To sync and link newly shared files without changing `settings.json`, starting services, or running an env adapter, run `install.sh --links-only` after a full install. If it updates the clone, it tells you to later run `install.sh` without the flag to apply settings and service changes.

## 🚀 3. Use it

### 🧭 Start the Coordinator

There is one Coordinator per machine. In a Herdr pane of its own, start Claude Code and run:

```text
/coordinate
```

It lists the `Architect::<area>` sessions, introduces itself, tags its pane `role=coordinator`, binds itself as the inbox target (`bind-self.py`, again after every recycle) and arms one Monitor on `~/.claude/coordinator/watchers/feed-monitor.sh`. You talk to the Coordinator. It relays your orders to architects and gives you one overview. It never merges, undrafts, assigns reviewers, deploys or pushes. Details: [`skills/coordinate/SKILL.md`](skills/coordinate/SKILL.md).

### 📐 Start an architect

When `remote_control.architects` is on (the default), start with `claude --remote-control "Architect::<area>"`; otherwise start Claude normally. Name the session `Architect::<area>`, run `/architect`, and give it the initiative:

```text
/architect Move the acme/webapp billing page to the new API
```

The architect splits the work into tasks. It does not edit code. For each task it opens a Herdr workspace with its own git worktree, starts a worker (Claude, Codex, pi, cursor or gemini, picked per task on the lightest allowed tier; Haiku is a Claude tier; cursor is typically Grok via the Cursor CLI; gemini runs through the `agy` CLI), tags the worker with `owner`, and pastes `~/.claude/worker-reports/machine-rules.md` into the brief. Edit the project-specific list at the end of that file first. Every worker runs `/finalize-sweep` over its complete PR diff before the PR is done: the comment and footprint sweeps per slice of at most 400 changed lines, a check of the PR title and body against the code, then validation of the findings against the PR's context. It runs again after every merge or rebase of the base into the PR branch. It posts the findings as one PR comment (`review.finalize_commands`, `review.finalize_comment`; a repo file overrides, `[]` opts out). The architect verifies every report, runs `/pr-defend` on the PR's current head before calling it ready (it explains the PR from its code and lists each soundness claim without evidence as a gap), and merges only a PR you name. Details: [`skills/architect/SKILL.md`](skills/architect/SKILL.md).

Workers get a soft recycle ask and a hard limit capped at 60% of their known model window; live heavy jobs finish before handoff. Workers, recycles and handoffs: [`docs/workers.md`](docs/workers.md).

### 📝 The to-do pane

The Coordinator opens a to-do pane at start, and `prefix+t` opens the same list as a popup (on by default; `todo_popup = false` turns the popup off). Every item can be answered there: select one, press `a`, then type (items with numbered choices also take a number key). Answers not delivered yet show as rows you can cancel. `todo_pane = false` turns the pane off. Details, keys and settings: [docs/todo.md](docs/todo.md).

### 🎛️ Settings popup

`prefix+shift+s` opens a popup that edits `~/.claude/orchestration.toml` and keeps your comments (on by default; `settings_popup = false` turns it off). See [docs/settings.md](docs/settings.md#-edit-in-a-popup).

### AI usage popup

`prefix+shift+u` opens the AI usage popup. Use the arrow keys or 1–4 to view Claude, Codex, and Gemini quotas, reset times, projected pace, and live workers. Press r to refresh and q or Esc to close. Set `herdr.usage_popup = false` and rerun the installer to remove the binding.

### ❓ User questions

Every question for you gets its own pane under the to-do pane, with keys to answer, dismiss it, or be reminded later. Details, keys and the feed lines: [`docs/questions.md`](docs/questions.md).

### 🔍 Review PRs

`/review-prs` lists the open PRs that request your review, bucketed by CI, conflicts and drafts. `/review-prs watch` reports each change and starts a Codex review (`ORCH_CODEX_WORKER_MODEL`, or `ORCH_CODEX_SMART_MODEL` when only that one is set) in a Herdr pane for every PR that is ready; `dispatch.sh` first reuses an acceptable author/reviewer sweep record and runs [`orch-sweep`](docs/sweep-script.md) only when evidence is missing or stale; only undisputed kept `fix` findings block APPROVE. The repo can opt out with `review.finalize_commands = []`. A PR that asks for your review again at a reviewed head is reviewed again. Codex posts the review only through `orch-sweep post-review`, which refuses APPROVE unless the sweep gate passes, and ends its turn, and the pane closes through `close-pane.sh`, so the workers watcher reports it as closed, not dead. A PR absent from one search is checked directly before it is cleared; at most 10 checks run per poll and an unconfirmed absence clears after five misses. Scope: `--repo`, `--org`, `--all`, else the current repo, else `watchers.pr_scope`. Details: [`skills/review-prs/SKILL.md`](skills/review-prs/SKILL.md).

### 🐘 Heavy jobs

Many sessions share one machine. `heavy-slot` caps how many test runs, browsers or builds run at once (`ORCH_HEAVY_SLOTS_MAX`):

```bash
heavy-slot take acme-tests --note "unit tests" -- npm test   # waits up to 1800 s for a free slot, then runs; --note names the job in list and feed lines
heavy-slot count                         # slots in use
heavy-slot list                          # names, pids, ages, notes, stale records
heavy-slot stop acme-tests               # stops that slot's job
```

If the cap stays full, `take` prints `NEED SLOT`. Details: [`docs/heavy-slot.md`](docs/heavy-slot.md).

## 🏷️ Releases

Releases are cut by [release-please](https://github.com/googleapis/release-please). Merging to `main` keeps a release PR open that bumps `version.txt` and `CHANGELOG.md` from the Conventional Commits since the last release. Merge that PR to tag the version and publish the GitHub release. The first release is 1.0.0. PR titles must be Conventional Commits (`feat`, `fix`, `chore`, `docs`, `refactor`, `test`, `ci`, `perf`, `build`, `revert`; optional scope; `!` for breaking).

PRs opened with the default `GITHUB_TOKEN` trigger no checks, so the workflow dispatches Validate on the release PR branch. Closing and reopening the PR also works.

## 📚 Docs

- [`docs/architecture.md`](docs/architecture.md): how the Coordinator, architects, workers and watchers fit together.
- [`docs/installer.md`](docs/installer.md): every installer step, the file table and a troubleshooting table.
- [`docs/settings.md`](docs/settings.md): every setting in `~/.claude/orchestration.toml` and in the repo files.
- [`docs/questions.md`](docs/questions.md): the question pane, its keys, Dismiss and Remind.
- [`docs/watchers.md`](docs/watchers.md): the watchers, running them with or without services, and the host-pressure response.
- [`docs/todo.md`](docs/todo.md): the to-do pane and the `prefix+t` popup.
- [`docs/workers.md`](docs/workers.md): workers, recycles, handoffs and owner tags.
- [`docs/heavy-slot.md`](docs/heavy-slot.md): the shared cap on heavy jobs and how slots work.
- [`docs/bash-guard.md`](docs/bash-guard.md): what the Bash guard denies and where it logs.
- [`docs/pr-tabs.md`](docs/pr-tabs.md): Orch Tabs, the Chrome extension for PR tabs (en, es, de, fr, pt): automatic architect groups (repo fallback), a repo picker for bare numbers (`pr_tabs.repos`, or `repo#123`), install, use and troubleshooting.
- [`env/README.md`](env/README.md): the env adapters (`herdr` and how to add one).
- [`docs/contributing.md`](docs/contributing.md): running the tests and sending changes.

Explicit completion, heartbeat and question commands: [worker signals](docs/workers.md#explicit-worker-signals).
