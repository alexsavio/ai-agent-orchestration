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
| `[models] gemini_worker`, `gemini_smart` (`ORCH_GEMINI_WORKER_MODEL`, `ORCH_GEMINI_SMART_MODEL`) | optional Gemini models through the `agy` CLI (for example `gemini-4-neon-medium` / `gemini-4-neon-high`); one is enough. Empty means the gemini family is off. List ids with `agy models`. Like Claude and Codex, agy runs only the shared [Bash guard](docs/bash-guard.md) |
| `[herdr] bin`, `socket` (`ORCH_HERDR_BIN`, `ORCH_HERDR_SOCKET`) | Herdr's executable and socket; needed for the watcher services |

Settings for one repo (big-repo guard, legacy scan and its rules, focus) go in that repo's `.orchestration.toml` (committed, shared), or `.orchestration.local.toml` for your own (keep it out of git). An exported `ORCH_*` variable beats both files. Restart Claude Code afterwards so it loads the hooks and skills. Every key: [`docs/settings.md`](docs/settings.md). Watcher services: [`docs/watchers.md`](docs/watchers.md).

To update, run the install command again. At session start a hook prints `ai-agent-orchestration setup out of date, run install.sh` when you are behind. Nothing updates on its own. The clone is never updated over local work: with uncommitted edits or commits that are not on origin the installer prints `REFUSED: … has local changes` and stops. It never stashes or resets. Put your changes in a PR, then run it again.

To sync and link newly shared files without changing `settings.json`, starting services, or running an env adapter, run `install.sh --links-only` after a full install. If it updates the clone, it tells you to later run `install.sh` without the flag to apply settings and service changes.

## 🚀 3. Use it

### 🧭 Start the Coordinator

There is one Coordinator per machine. Start it in its own Herdr pane:

```sh
orch-pane-title "$HERDR_PANE_ID" Coordinator &&
  CLAUDE_CODE_SESSION_NAME=Coordinator CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1 claude --remote-control Coordinator
```

In Claude Code, run:

```text
/coordinate
```

It lists the `Architect::<area>` sessions, introduces itself, tags its pane `role=coordinator`, binds itself as the inbox target (`bind-self.py`, again after every recycle) and arms one Monitor on `~/.claude/coordinator/watchers/feed-monitor.sh`. You talk to the Coordinator. It relays your orders to architects and gives you one overview. It never merges, undrafts, assigns reviewers, deploys or pushes. Details: [`skills/coordinate/SKILL.md`](skills/coordinate/SKILL.md).

### 📐 Start an architect

In the architect's Herdr pane, substitute the area and start Claude Code:

```sh
title='Architect::<area>'
orch-pane-title "$HERDR_PANE_ID" "$title" &&
  CLAUDE_CODE_SESSION_NAME="$title" CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1 claude --remote-control "$title"
```

Omit `--remote-control "$title"` when `remote_control.architects` is off. The startup commands set the name Herdr shows and preserve its blocked question indicator. `--name` and `/rename` add a divider that can hide the indicator.

Run `/architect` and give it the initiative:

```text
/architect Move the acme/webapp billing page to the new API
```

The architect splits the work into tasks. It does not edit code. For each task it opens a Herdr workspace with its own git worktree, starts a worker (Claude, Codex, pi, cursor or gemini, picked per task on the lightest allowed tier; Haiku is a Claude tier; cursor is typically Grok via the Cursor CLI; gemini runs through the `agy` CLI), tags the worker with `owner`, and pastes `~/.claude/worker-reports/machine-rules.md` into the brief. Edit the project-specific list at the end of that file first. Every worker runs `/finalize-sweep` over its complete PR diff before the PR is done: the comment and footprint sweeps per slice of at most 400 changed lines, a check of the PR title and body against the code, then validation of the findings against the PR's context. It runs again after every merge or rebase of the base into the PR branch. It posts the findings as one PR comment (`review.finalize_commands`, `review.finalize_comment`; a repo file overrides, `[]` opts out). The architect verifies every report, runs `/pr-defend` on the PR's current head before calling it ready (it explains the PR from its code and lists each soundness claim without evidence as a gap), and merges only a PR you name. Details: [`skills/architect/SKILL.md`](skills/architect/SKILL.md).

Workers get a soft recycle ask and a hard limit capped at 60% of their known model window; live heavy jobs finish before handoff. Workers, recycles and handoffs: [`docs/workers.md`](docs/workers.md).

## Features

### To-do popup

In Herdr, press `prefix+t` to answer, dismiss, or snooze to-do items. [Read more](docs/todo.md).

<a href="docs/assets/todo-popup.png"><img src="docs/assets/readme/todo-popup.png" alt="To-do popup with sample decisions and action keys" width="800"></a>

### To-do web panel

Open the private Claude panel published by the Coordinator with `/todo-panel` to submit answers to to-do items. [Read more](docs/todo.md#answering-from-a-claudeai-panel).

<a href="docs/assets/todo-web-panel.png"><img src="docs/assets/readme/todo-web-panel.png" alt="Web panel with a selected answer and a text box" width="800"></a>

### Settings popup

Press `prefix+shift+s` in Herdr to edit global settings and see when changes take effect. [Read more](docs/settings.md#-edit-in-a-popup).

<a href="docs/assets/settings-popup.png"><img src="docs/assets/readme/settings-popup.png" alt="Settings popup with the Herdr tab selected" width="800"></a>

### AI usage popup

Press `prefix+shift+u` in Herdr to check AI quotas, reset times, and active worker counts. [Read more](docs/usage.md).

<a href="docs/assets/ai-usage.png"><img src="docs/assets/readme/ai-usage.png" alt="AI usage overview with demo quotas and worker counts" width="800"></a>

### Update popup

When enabled, the popup opens automatically in Herdr when an update is available and no other popup is open. Review the changes, then update or set a reminder. [Read more](docs/settings.md#standalone-update-popup).

<a href="docs/assets/update-popup.png"><img src="docs/assets/readme/update-popup.png" alt="Update popup with sample changes and update controls" width="800"></a>

### Doctor

Open the Doctor tab in the Settings popup or run `orch-doctor` to check the installation, watchers, and agent tools. [Read more](docs/settings.md#doctor).

<a href="docs/assets/doctor.png"><img src="docs/assets/readme/doctor.png" alt="Doctor tab with sample check results" width="800"></a>

### Q panel

When an architect asks a question, open its `Q:` pane in Herdr to answer, dismiss it, or set a reminder. [Read more](docs/questions.md).

<a href="docs/assets/question-reminders.png"><img src="docs/assets/readme/question-reminders.png" alt="Question pane with the reminder picker open" width="800"></a>

### Claude Code status line

Look at the bottom of a Claude Code session to see the model, remaining context, and current branch or worktree. [Read more](docs/status-line.md).

<a href="docs/assets/status-line.png"><img src="docs/assets/readme/status-line.png" alt="Claude Code status line for an example checkout" width="800"></a>

### Orch Tabs

Click the Orch Tabs button on the Chrome toolbar to browse grouped PRs and jump to the matching Herdr pane. [Read more](docs/pr-tabs.md).

<a href="docs/assets/orch-tabs.png"><img src="docs/assets/readme/orch-tabs.png" alt="Orch Tabs popup with three demo pull requests" width="800"></a>

### Radar

Open Herdr’s Agents panel to see worker activity grouped by architect. [Read more](docs/architecture.md#radar).

<a href="docs/assets/readme/radar.png"><img src="docs/assets/readme/radar.png" alt="Radar Agents panel in active order with two demo architects, their workers, and a Coordinator" width="800"></a>

**To get this view**

- Use a terminal Nerd Font such as JetBrainsMono Nerd Font Mono and set `variant = "font"` in Radar’s `config.toml`. Run `herdr plugin action invoke hhdebb.herdr-radar.install-font` to install the provider glyphs and map them in existing Ghostty or kitty configs. Other terminals may need explicit codepoint mapping or Radar’s patched `dist/JetBrainsMonoHerdr-Regular.ttf` font.
- From a Herdr pane, run `node <radar-checkout>/bin/agent-view.js --active` to group sessions by recent activity.
- Give each worker workspace an `owner` token set to its architect’s workspace ID. Use `role=architect` and `role=coordinator` on the corresponding panes. See [workspace and pane tags](docs/architecture.md#-roles).
- In `$(herdr plugin config-dir hhdebb.herdr-radar)/config.toml`, set `group_colors = true`, `group_gap = true`, `group_headers = false`, `group_indent = 0`, and `row_label = "title"`. After editing, run `herdr plugin action invoke hhdebb.herdr-radar.state-stop`, then `herdr plugin action invoke hhdebb.herdr-radar.state-start`.
- For the purple background and selected row, set `sidebar_bg = "#291b47"` and `active_row_bg = "#483b70"` in your own Herdr `[theme.custom]` table. If Radar already supplies that table, move it outside Radar’s managed markers first. Your table takes precedence.

### How it works

- [Coordinator and architects](docs/architecture.md#-roles). Talk to the Coordinator while architects split and track work.
- [Workers](docs/workers.md). Follow agents in their own panes and worktrees as they report progress or hand off work.
- [PR reviews](docs/pr-reviews.md). Find PRs waiting for your review, dispatch reviews, and check the evidence behind a PR.
- [Finalize sweep](docs/sweep-script.md). Check a PR’s diff and description, validate findings, and record the reviewed head.
- [Heavy slots](docs/heavy-slot.md). Share a cap on concurrent test runs, browsers, and builds with automatic cleanup of dead slot records.
- [Watchers](docs/watchers.md). Get updates when PRs change, workers need attention, or the machine is under pressure.
- [Bash guard](docs/bash-guard.md). Block risky shell commands in agent sessions.
- [Installer](docs/installer.md). Set up or update the skills, hooks, services, and Herdr integration.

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
