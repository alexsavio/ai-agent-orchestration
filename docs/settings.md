# Settings

Settings come from three places. Each setting has one scope and lives in only one of them:

- **Global** settings (machine-wide: watchers, heavy slots, models, paths, Herdr) live in `~/.claude/orchestration.toml`. `ORCH_CONFIG=/path` selects another file; a selected path that is not a regular file is an error. The installer copies [`config/orchestration.toml.example`](../config/orchestration.toml.example) there on the first run.
- **Repo** settings (big-repo guard, legacy scan, focus report, merge gate checks) live at the root of each repo: `.orchestration.toml` is committed and shared, `.orchestration.local.toml` is personal. [`config/repo.orchestration.toml.example`](../config/repo.orchestration.toml.example) lists them.
- `review.finalize_commands` and `review.finalize_comment` are repo settings the global file also accepts. The global value is the default for every repo, a repo file overrides it, and `finalize_commands = []` opts a repo out.
- When the resolved `review.finalize_commands` names `/finalize-change-footprint` or `/finalize-code-comments` and not `/finalize-sweep`, `orch-settings` and the repo loader print one `WARNING:` line on stderr naming the file (or the `ORCH_REVIEW_FINALIZE_COMMANDS` variable) that set it. `/finalize-sweep` replaces those commands. The warning goes to stderr only; it does not affect the exit code or stdout.
- The settings loader gives **exported** `ORCH_*` variables precedence over both files. The acceptance gate reads its repository policy from the committed live base and the GitHub login from global `pr.author` or `ORCH_PR_AUTHOR`.

A repo key in the global file (except the two `review.*` keys above), a global key in a repo file, an unknown key, a value of the wrong type, a list entry that is empty or contains its separator (whitespace, `,`, `|` or `:`) and invalid TOML are errors that name the file and the key. A script that lacks a setting or a command prints `ERROR: …` and exits with status 2. Reading TOML needs Python 3.11 or newer: the loader takes `ORCH_PYTHON3` from the environment, then `python3` on `PATH`, then the Homebrew paths.

## 📋 Print the resolved settings

`orch-settings` prints every resolved global setting as one `ORCH_NAME=value` line: the built-in default, then the global file (`ORCH_CONFIG` or `~/.claude/orchestration.toml`), then an exported variable. With no argument, a missing default file prints the defaults; a missing `ORCH_CONFIG` file, an explicit file that does not exist, an argument that starts with `-` and a value with a control character are errors (exit 2). Sessions run it at startup instead of reading the commented TOML. `orch-agents` is its companion for Herdr: one line per agent (name, pane, kind, status, workspace, owner, role, cwd), for a session that would otherwise read the `herdr agent list` JSON; it exits 2 with herdr's own message when herdr fails or answers in an unexpected shape. The installer links both into `~/.local/bin`.

## 🎛 Edit in a popup

With the herdr env, `prefix+shift+s` opens a popup titled "Settings Orchestrator" that edits the global file. `herdr.settings_popup = false` plus a run of `install.sh` removes the key and the plugin; `python3 ~/.claude/coordinator/settings-view.py` runs the same editor in any terminal.

The popup opens on **Sidebar**. Use ← and → to switch tabs. Each global setting shows its short name, description and when a change takes effect. A value marked `default` comes from the built-in defaults. The Sidebar tab also saves architect order, colours and display preferences. Edit repository settings in the repository’s TOML files.

![Sidebar tab with the Coordinator first and three architect groups](assets/settings-popup.png)

| Tab | Sections |
|---|---|
| Sidebar | [Architect order and display](#sidebar) |
| Herdr | `herdr`, `user_todo`, `user_questions`, `remote_control` |
| Source control | Pull requests (`pr`), PR tabs (`pr_tabs`), Audits (`audit`), Legacy check (`legacy`) |
| Models | `providers`, `models`, `pi` |
| Doctor | [Doctor checks and advice](#doctor) |
| Update | [Orchestrator updates](#-update-from-the-popup) |
| Advanced | `workers`, `recycle`, `heavy_slots`, `review`, `guard`, `focus`, `watchers`, `architects`, `alerts`, `hog`, `host`, `install`, `doctor`, `statusline` |

Source control and Advanced group settings under section headings. Guard and Focus point to the repository’s `.orchestration.toml`, where those settings belong. Advanced shows the settings file path at the top and the Status line editor at the bottom. Use `/` to jump to a full key such as `workers.idle_s` or `architects.idle_s`.

Enter edits a value in its row or opens the list editor. Enter confirms a value, `s` confirms a list, and Esc cancels the field or list edit. Confirmed changes stay in the popup until Apply writes them to the file. An on/off setting or a fixed set of values shows `‹ value ›`, and ← and → change it.

| Setting type | How to change it |
|---|---|
| on/off | Enter, ← or →, Enter. Space switches the value directly |
| a fixed set of values (effort levels) | Enter, ← or →, Enter. Space selects the next value |
| a list of fixed values (providers) | Enter, Space to tick, `s` to confirm |
| text and numbers | Enter, type, Enter. Ctrl-U clears the field |
| other lists | Enter, then `a` add, Enter edit, `x` delete, `J`/`K` move, `s` confirm |
| status line (`statusline.blocks`) | On the Advanced tab: ↑ and ↓ select, Space toggles on/off, Shift+↑ and Shift+↓ move, `s` saves, `r` resets to the default order |

On a selected setting, `u` selects its default. `/` matches the full key (for example, `models.codex_worker`) across all tabs and groups matches by tab and section. Clearing the filter shows the tab of the selected match. Esc leaves a field, then a list, then the filter. Opening Settings again keeps an existing popup and its edits. Esc or `q` from the settings list closes the popup immediately when it is clean. With unsaved changes, `a` applies and closes, `s` discards and closes, and Esc returns to the editor. Clicking a row selects it, and clicking its value opens the editor for that setting.

- A value is checked before it is written: its type, its allowed values, and that the whole file still loads. The popup also checks number ranges (finite and not negative; `audit.page_prs` and `audit.page_nodes` 1-100; `alerts.escalate_ratio` above 1; `workers.wait_repeat_s` at least 60; `host.pressure_min_pct` and `recycle.pct` at most 100; `heavy_slots.max`, `audit.packs_max`, `audit.worktrees_max`, `legacy.scans_max`, `legacy.reads_max`, `workers.ask_timeout_s` and `doctor.timeout_s` at least 1) and refuses control characters.
- Only the changed value is rewritten. Comments, other lines, line endings, the file mode and a symlink stay. Comments inside a multi-line list you change move above its key. A key written in a form that cannot be changed in place (such as an inline table) is refused; edit it by hand.
- A file that does not load is not edited. It is shown with its error, unless the installed settings code changed (below). Apply creates a missing default file from the example. A missing `ORCH_CONFIG` file is an error.
- A setting overridden by an `ORCH_*` variable shows that value and cannot be changed. The editor sees only its own environment (in the popup, the one Herdr runs it in): a variable exported in another shell or service is not shown.
- **Apply.** The footer counts changes still waiting to be applied. `a` checks for a running Feed Monitor with a heartbeat at most 180 seconds old, writes confirmed changes together, and appends one `SETTINGS APPLY <key>, <key> ...` line to the Coordinator's feed. The Coordinator handles any follow-up steps for the changed settings ([the rule](../skills/coordinate/SKILL.md)). If a staged edit conflicts with a value on disk, select its row and press `r` to discard that edit before applying the rest.
- If notification fails after the write, the saved values stay on disk. On the close prompt, `a` applies any new edits and retries the notification, then closes on success. Press `s` to discard new edits, drop the notification, and close. Esc returns to the editor.

When the installed settings code changes after the popup opened, every tab shows the reopen line in place of settings file errors, and the popup starts no check or update and saves or applies no edit until it is reopened; an editor that is already open still takes typing. An update this popup ran keeps its steps and result on screen. While that update still runs, the tabs show its progress, and the reopen line appears after it ends.

Limits: file 1 MiB, text field 4096 characters, list 200 entries, filter 64 characters, 3 write attempts when another program changes the file. One settings popup per Herdr session.

## ⬆️ Update from the popup

Each time the `update` tab opens, unless the installed settings code changed under the popup (see above), it runs `git fetch` in the background in the clone `install.repo_path` names and compares the checked-out commit with its upstream. It shows `Checking for updates...`, then one of:

- `Orchestrator is up to date.`
- `Update available: N new changes.`, the subjects of up to 8 commits that affect installed files, newest first, and `and N more`.
- Why it cannot update: a branch other than `main`, local changes, or commits that are not upstream.
- `Could not check for updates:` and the reason.
- `An update is already running.` while an update, started from this or another popup, has not finished.
- `Fix the settings file first.` when the settings file does not load and `ORCH_REPO_PATH` is not set. Nothing is checked or updated until it loads.
- `The code on disk changed. Close and reopen this popup.` when the installed settings code changed after the popup opened, or `Updated. Close and reopen this popup to use the new version.` when this popup's own update succeeded.

When an update is available, `u` runs `git pull --ff-only` in the clone and then its `./install.sh`, and shows `Updated` or the error in one line. It never forces, resets or stashes. On Doctor, `u` previews pending tool updates. On a selected setting, including filter matches, `u` selects its default. Apply writes the default to the file. The update runs in its own session with no terminal, so `install.sh` asks no questions.

While `install.sh` runs, the tab and the update popup list its steps, each `waiting`, `running`, `done` or `failed`. The list stays above the result, so a failed step shows with its error line. With `ORCH_INSTALL_PROGRESS=1`, `install.sh` prints one `@step <plan|running|done|failed> <name>` line per step change. A popup opened before an update that adds these lines shows no list during that update.

A lock file in the clone's git directory allows one update per clone. Closing the popup stops a check that is still running; a started update keeps going.

Limits, per open popup: one check or one update at a time; `git fetch` 60 seconds, `git pull` 120 seconds, other git commands 15 seconds. A git command that runs out of time is stopped with its child processes. `install.sh` has no time limit, because stopping it partway leaves the links half made. If it fails after the pull, the next popup reports the clone as up to date: run `./install.sh` in the clone.

### Standalone update popup

![Update popup with sample changes and controls to update or defer](assets/update-popup.png)

With the herdr env and `herdr.update_popup = true`, the answers watcher also checks the clone in the background and opens a popup titled "Update Orchestrator" when new commits on `main` affect installed files and no other popup is open. It shows `New version: N new changes`, up to 5 commit subjects and `and K more`, plus any newer models and pending tool updates from `orch-doctor --json`. `u` updates the orchestrator, appends `- <date time>: orch updated to <version>: N changes` to `~/.claude/coordinator/notes.md`, sends the same line to the Coordinator, and runs pending tool updates in the same step. Press `r` to open the shared reminder picker to reopen at the chosen time. A newer commit affecting installed files reopens the popup early. Press `Esc` to dismiss the offer until a newer commit affecting installed files arrives. When the installed settings code changes after the popup opened, it shows `The code on disk changed. Close and reopen this popup.` (after its own successful update, `Updated. Close and reopen this popup to use the new version.`) and offers nothing; the steps and result of its own update stay on screen. Changes to `herdr.update_popup` take effect after the watchers restart. Run `install.sh` to link or unlink the popup plugin.

## 📁 Repo files

Order, lowest first: the built-in default, `.orchestration.toml`, `.orchestration.local.toml`, an exported variable. A later file replaces a key of an earlier one; a list is replaced, not merged.

- A tool acting in a checkout (the Bash guard, the focus report for the repo an architect works in) reads the two files at the root of that checkout, found from its working directory.
- A tool acting on a PR (the audit and `legacy-scan.sh`) reads `.orchestration.toml` from the PR's base branch, then `.orchestration.local.toml` from your clone of that repo when an open workspace has one (matched by its GitHub `origin` remote, or its `upstream` remote when no clone has the repo as `origin`).
- A linked worktree also reads the `.orchestration.local.toml` of its main checkout; its own local file wins over it.
- No file means the built-in defaults: every repo feature is off.

> ⚠️ **Do not commit `.orchestration.local.toml`.** Add it to the repo's `.gitignore`, or to `.git/info/exclude` of your clone. A tracked local file is still read, with a warning that says how to untrack it.

## 🧩 Worker families

`[providers] enabled` turns worker families on and off. `claude` must be in the list: the Coordinator and the architects run on it. Left empty, it means `claude` and `codex`, plus `pi`, `cursor` or `gemini` when a model of that family (including `models.pi_models` for pi) is set. `orch-settings` prints the resolved list as `ORCH_PROVIDERS`.

| Family | Model settings | Needed when on |
|---|---|---|
| `claude` | `models.coordinator`, `models.architect` | both |
| `codex` | `models.codex_worker`, `models.codex_smart` | at least one; it then serves both tiers, and `orch-settings` prints it for both |
| `pi` | `models.pi_worker`, `models.pi_smart`, `models.pi_models` | none of them; an empty tier is not used |
| `cursor` | `models.cursor_worker`, `models.cursor_smart` | at least one; it then serves both tiers, and `orch-settings` prints it for both. Off until a model is set (unlike codex) |
| `gemini` | `models.gemini_worker`, `models.gemini_smart` | at least one; it then serves both tiers, and `orch-settings` prints it for both. Off until a model is set (unlike codex) |

A family left out is never started: the installer does not ask for its models, architects do not pick it (a review falls back to a fresh Sonnet pane of the author's family (Opus for an Opus author), a stronger allowed tier only for credentials, security, deploy, shared config, money, installer, Bash guard, agy adapter or watchers, or a HIGH finding; with no stronger allowed tier, a fresh pane of the strongest allowed tier that did not write the code; a Gemini-written PR goes to Claude or Codex, on a strong tier for credentials, security, deploy, installer, Bash guard or agy adapter), `/review-prs` dispatches no Codex review, and `pi-start.sh` / `cursor-start.sh` / `gemini-start.sh` refuse. Its model settings may stay empty. On a terminal run with `providers.enabled` empty, answering `-` to both Codex model questions writes `enabled = ["claude"]` (plus `"pi"` / `"cursor"` / `"gemini"` when a model of that family is set). A new family is one more entry in `PROVIDERS` in `lib/orch_settings.py`, with its model settings.

`[providers] claude` lists the Claude worker tiers the architects may start: `haiku`, `sonnet`, `opus`, `fable` (the default is all four). Only these names, at least one; anything else stops with an `ERROR:`. The architects pick Claude tiers only from the list, and `orch-settings` prints it as `ORCH_CLAUDE_TIERS`. The Coordinator and architect models are their own settings.

## Sidebar

In Herdr 0.9.5 or later, press **prefix+shift+s** to open **Sidebar**. The Coordinator stays first. Use ↑↓ to select an architect, Shift+↑↓ to move the whole group and **c** to cycle its colour. Press **s** to save the order in Agents and Spaces. This changes Space numbers. Press **r** to discard unsaved edits.

Each architect keeps its colour when moved or restarted. New architects get an unused colour, or the least-used colour when all are taken. Manual choices take precedence.

A solid block marks each architect. A thin line in the same colour runs beside its workers. Idle workers have grey titles and icons.

System appearance follows the terminal’s light or dark theme. The default icon style uses vendor names when the renderer cannot detect the icon font. Select Text to force names or Font to force logos.

Press **e** to switch between the order and display controls. Select a setting with ↑↓ and press Space to cycle its values. Choose titles or tab labels, icon style, group spacing, headings, state marks, idle thresholds, appearance and the path, branch and to-do segments of the tab bar. Press **s** to save. Order and row preferences belong to the Herdr session. The theme and layout use Herdr’s shared config. Hand-written theme, sidebar and tab bar settings take precedence.

## Doctor

![Doctor tab with sample check results](assets/doctor.png)

Run `./orch-doctor` from a checkout, or `orch-doctor` after installation. It prints a line for each check. Exit status 0 means all checks passed, 1 means a problem was found, and 2 means the doctor failed. Use `--json` for scripts. The Doctor tab runs the same checks in the background when opened. Its install check runs `git fetch` in the configured clone. The watcher check reads producer heartbeats. The Codex rules check reads the [rules block and skill links](workers.md#codex-global-rules-and-skills).

The model checks use the Claude and Codex CLI catalogs and the model listings of enabled providers. Each suggestion names the setting and reason. For a configured scalar model with no environment override, press **m**, select the change and press **Enter** to confirm it, and press **a** to apply it to the global file. Suggestions for lists such as `models.pi_models` and for environment overrides appear as text. The checks also compare installed tools against their release sources. Press **u** to preview the exact update commands and **Enter** to run the batch. Herdr uses handoff. The batch runs sequentially, continues when the popup closes, and gives each command ten minutes. Press **l** to read output and exit statuses, including after reopening the popup.

Press **i** or run `orch-doctor --ai` to ask Claude for advice. It uses the first enabled Claude worker tier and the configured worker effort. The request contains check outcomes, numeric settings, and enumerated choices. Free-text settings are represented by whether they are configured. Paths, slot notes, binding files and raw command output stay local. Set `doctor.ai = false` to disable the request. `doctor.timeout_s` defaults to 60 seconds.

## Global settings

| Key | Variable | Default | Meaning |
|---|---|---|---|
| `doctor.ai` | `ORCH_DOCTOR_AI` | `true` | Enable Ask AI in the Doctor tab and orch-doctor --ai |
| `doctor.timeout_s` | `ORCH_DOCTOR_TIMEOUT_S` | `60` | Maximum seconds for the Claude advice request |
| `statusline.blocks` | `ORCH_STATUSLINE_BLOCKS` | `["model", "context", "repo", "worktree", "branch", "style", "usage"]` | Status line blocks to show, in display order (model, context, repo, worktree, branch, style, usage) |
| `pr.author` | `ORCH_PR_AUTHOR` | empty | GitHub login used by the acceptance gate and required by the audit watcher ("@me" works) |
| `pr.since` | `ORCH_PR_SINCE` | empty | Only PRs updated on or after this date (YYYY-MM-DD); empty means no date filter |
| `pr.bot_reviewer_login` | `ORCH_BOT_REVIEWER_LOGIN` | empty | Optional bot whose "Needs a closer look" review raises a COPILOT line; empty disables bot-review events |
| `audit.packs_max` | `ORCH_PACKS_MAX` | `50` | Pack files in a clone of the open work before a PACKS line |
| `audit.worktrees_max` | `ORCH_WORKTREES_MAX` | `40` | Worktrees in a clone of the open work before a WORKTREES line |
| `audit.page_prs` | `ORCH_AUDIT_PAGE_PRS` | `80` | PR search page size (1-100) |
| `audit.page_nodes` | `ORCH_AUDIT_PAGE_NODES` | `100` | Nested GitHub query page size (1-100); a cut-off result prints TRUNCATED |
| `legacy.scans_max` | `ORCH_LEGACY_SCANS_MAX` | `10` | PRs scanned for legacy code per audit pass; the rest wait for the next pass |
| `legacy.reads_max` | `ORCH_LEGACY_READS_MAX` | `20` | File reads per PR scan for files GitHub returns without a patch |
| `legacy.map_repo` | `ORCH_LEGACY_MAP_REPO` | empty | Clone the daily legacy-map job reads; empty picks, at install time, the clone of the open work whose repo settings turn legacy.scan on |
| `heavy_slots.max` | `ORCH_HEAVY_SLOTS_MAX` | `4` | Most heavy jobs at once on the machine |
| `heavy_slots.dir` | `ORCH_HEAVY_SLOTS_DIR` | empty | Slot directory; empty means ~/.claude/heavy-slots |
| `heavy_slots.kill_grace` | `ORCH_HEAVY_SLOTS_KILL_GRACE` | `10` | Seconds a stopped job gets before it is killed |
| `heavy_slots.long_run` | `ORCH_HEAVY_SLOTS_LONG_RUN` | `1800` | Seconds a heavy job runs before one RUNLONG line reaches the feed; 0 turns it off |
| `providers.enabled` | `ORCH_PROVIDERS` | empty | Worker families this machine uses (claude, codex, pi, cursor, gemini); claude is required, the Coordinator and the architects run on it. Empty means claude and codex, plus pi, cursor or gemini when a model of that family is set. A family left out is never started or asked for, and its model settings may stay empty |
| `providers.claude` | `ORCH_CLAUDE_TIERS` | `["haiku", "sonnet", "opus", "fable"]` | Claude worker tiers the architects may pick (haiku, sonnet, opus, fable); at least one. The Coordinator and architect models are their own settings |
| `models.coordinator` | `ORCH_COORDINATOR_MODEL` | `"claude-opus-5-5"` | Model of the Coordinator |
| `models.architect` | `ORCH_ARCHITECT_MODEL` | `"claude-opus-5-5"` | Model of the architects |
| `models.coordinator_effort` | `ORCH_COORDINATOR_EFFORT` | empty | Claude effort level of the Coordinator, passed as --effort at every start and recycle; empty passes no --effort, so the level saved in ~/.claude/settings.json or the model default applies, and a value overrides it |
| `models.architect_effort` | `ORCH_ARCHITECT_EFFORT` | empty | Claude effort level of the architects, passed as --effort at every start and recycle; empty passes no --effort, so the level saved in ~/.claude/settings.json or the model default applies, and a value overrides it |
| `models.worker_effort` | `ORCH_WORKER_EFFORT` | empty | Claude effort level of Claude workers (the architect may pick another level per dispatch), passed as --effort at every start and recycle; empty passes no --effort, so the level saved in ~/.claude/settings.json or the model default applies, and a value overrides it |
| `models.reviewer_effort` | `ORCH_REVIEWER_EFFORT` | empty | Claude effort level of Claude reviewers, passed as --effort at every start and recycle; empty passes no --effort, so the level saved in ~/.claude/settings.json or the model default applies, and a value overrides it |
| `models.codex_worker` | `ORCH_CODEX_WORKER_MODEL` | `"<codex-worker-model>"` | Codex model for routine work; empty or a placeholder means codex_smart serves it too. With codex on, set at least one of the two |
| `models.codex_smart` | `ORCH_CODEX_SMART_MODEL` | `"<codex-smart-model>"` | Codex model for hard work; empty or a placeholder means codex_worker serves it too. With codex on, set at least one of the two |
| `models.codex_smart_reasoning_effort` | `ORCH_CODEX_SMART_REASONING_EFFORT` | `"medium"` | Reasoning effort for smart Codex worker starts and resumes: one lowercase word (such as low, medium or high), passed as -c model_reasoning_effort=<value> |
| `models.codex_worker_reasoning_effort` | `ORCH_CODEX_WORKER_REASONING_EFFORT` | `"medium"` | Reasoning effort for routine Codex workers, passed as -c model_reasoning_effort=<value> |
| `models.codex_review_reasoning_effort` | `ORCH_CODEX_REVIEW_REASONING_EFFORT` | `"high"` | Reasoning effort for Codex reviewers, passed as -c model_reasoning_effort=<value> |
| `models.pi_worker` | `ORCH_PI_WORKER_MODEL` | empty | pi model for routine work as provider/model-id; empty means pi is not used on this machine |
| `models.pi_smart` | `ORCH_PI_SMART_MODEL` | empty | pi model for hard work as provider/model-id; empty means pi is not used on this machine |
| `models.pi_models` | `ORCH_PI_MODELS` | empty | More pi models as provider/model-id that the architect may pick per task, besides pi_worker and pi_smart; any of the three set turns pi on |
| `models.cursor_worker` | `ORCH_CURSOR_WORKER_MODEL` | empty | Cursor CLI model for routine work (for example grok-4.7-medium); empty or a placeholder means cursor_smart serves it too. With cursor on, set at least one of the two |
| `models.cursor_smart` | `ORCH_CURSOR_SMART_MODEL` | empty | Cursor CLI model for hard work (for example grok-4.7-high); empty or a placeholder means cursor_worker serves it too. With cursor on, set at least one of the two |
| `models.gemini_worker` | `ORCH_GEMINI_WORKER_MODEL` | empty | Gemini model for routine work through the agy CLI (for example gemini-4-neon-medium); empty or a placeholder means gemini_smart serves it too. With gemini on, set at least one of the two |
| `models.gemini_smart` | `ORCH_GEMINI_SMART_MODEL` | empty | Gemini model for hard work through the agy CLI (for example gemini-4-neon-high); empty or a placeholder means gemini_worker serves it too. With gemini on, set at least one of the two |
| `remote_control.architects` | `ORCH_REMOTE_CONTROL_ARCHITECTS` | `true` | Give architect sessions Remote Control on start and recycle |
| `recycle.tokens` | `ORCH_RECYCLE_TOKENS` | `300000` | Tokens used at which RECYCLE fires |
| `recycle.worker_soft_tokens` | `ORCH_WORKER_SOFT_TOKENS` | `300000` | Worker tokens at which the architect asks for a clean point |
| `recycle.worker_hard_tokens` | `ORCH_WORKER_HARD_TOKENS` | `450000` | Worker hard limit: known window clamps to 60 percent; unknown window uses at least soft |
| `recycle.worker_ask_timeout_s` | `ORCH_WORKER_ASK_TIMEOUT_S` | `600` | Seconds before deferring a worker re-ask until idle or done |
| `recycle.pct` | `ORCH_RECYCLE_PCT` | `55` | Context percentage used when the token sensor is absent |
| `recycle.park_idle` | `ORCH_PARK_IDLE` | `false` | Park architects that have no open PR, worker or watcher |
| `install.repo_path` | `ORCH_REPO_PATH` | empty | The clone install.sh keeps up to date and links into ~/.claude; empty means ~/.claude/ai-agent-orchestration |
| `install.env` | `ORCH_ENV` | empty | Env adapter install.sh runs without --env (a directory under env/); empty means herdr, "none" skips the env step |
| `watchers.service` | `ORCH_WATCHERS_SERVICE` | `false` | Register the watchers as launchd or systemd user services; needs herdr.bin and herdr.socket |
| `watchers.python3` | `ORCH_PYTHON3` | `"python3"` | Interpreter for the watcher scripts (3.11 or newer); services get it, or the installer's Python 3.11+ when it is older |
| `watchers.pr_scope` | `ORCH_WATCHERS_PR_SCOPE` | empty | GitHub search scope for the PR watchers, for example "org:acme" |
| `watchers.worker_model` | `ORCH_WATCHERS_WORKER_MODEL` | empty | Model label in dispatch records; empty leaves it out |
| `watchers.primary_repo` | `ORCH_WATCHERS_PRIMARY_REPO` | empty | Primary owner/name repo in dispatch records |
| `watchers.path` | `ORCH_PATH` | `["~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]` | PATH entries given to services and to the Chrome host |
| `watchers.closed_dir` | `ORCH_CLOSED_DIR` | empty | Where close-pane.sh marks a pane as closed on purpose; empty means ~/.claude/coordinator/watchers/prod-context/closed. The workers watcher reads <state-dir>/closed, so a custom folder needs that --state-dir |
| `herdr.bin` | `ORCH_HERDR_BIN` | empty | Absolute path of the Herdr executable |
| `herdr.socket` | `ORCH_HERDR_SOCKET` | empty | Absolute path of the Herdr socket |
| `herdr.todo_popup` | `ORCH_HERDR_TODO_POPUP` | `true` | install.sh links a Herdr plugin that opens the to-do view in a popup titled "Your to-do" on prefix+t, with a marked `[[keys.command]]` block in Herdr's `config.toml`; `false` removes both. Needs the herdr env |
| `herdr.todo_pane` | `ORCH_HERDR_TODO_PANE` | `true` | The Coordinator opens a to-do pane beside its own at start and after a recycle; `false` makes `todo-pane.sh` open none and close every pane labelled To-do. The to-do popup is separate |
| `herdr.settings_popup` | `ORCH_HERDR_SETTINGS_POPUP` | `true` | install.sh links a Herdr plugin that opens a settings editor for this file in a popup on prefix+shift+s, with a marked `[[keys.command]]` block in Herdr's `config.toml`; `false` removes both. Needs the herdr env |
| `herdr.usage_popup` | `ORCH_HERDR_USAGE_POPUP` | `true` | install.sh links the AI usage popup on prefix+shift+u in the herdr env; `false` removes the key and plugin |
| `herdr.usage_auto_refresh` | `ORCH_HERDR_USAGE_AUTO_REFRESH` | `true` | Automatically refresh AI usage in the background watcher and while the popup is open. With `false`, the usage watcher skips collection and the popup refreshes only on open and r. `herdr.quota_popup` probes independently. Disable both settings to stop automatic provider probes |
| `herdr.update_popup` | `ORCH_HERDR_UPDATE_POPUP` | `true` | install.sh links a Herdr plugin that opens a popup titled "Update Orchestrator" when a new orchestrator version is available; `false` unlinks the plugin and stops opening the popup. Needs the herdr env |
| `herdr.quota_popup` | `ORCH_HERDR_QUOTA_POPUP` | `true` | Shows a Herdr popup when a weekly or 5-hour AI quota has under 25% left and is projected to run out before reset |
| `user_todo.status_dir` | `ORCH_USER_TODO_STATUS_DIR` | empty | To-do status directory; empty means ~/.claude/coordinator/status |
| `user_todo.output` | `ORCH_USER_TODO_OUTPUT` | empty | To-do output file; empty means ~/.claude/coordinator/user-todo.md |
| `user_todo.state` | `ORCH_USER_TODO_STATE` | empty | To-do state file; empty means ~/.claude/coordinator/user-todo.state.json |
| `user_questions.dir` | `ORCH_USER_QUESTIONS_DIR` | empty | Question directory; empty means ~/.claude/coordinator/questions |
| `host.pressure_min_pct` | `ORCH_HOST_PRESSURE_MIN_PCT` | `20` | Host watcher: lowest free memory percentage |
| `host.swap_max_mb` | `ORCH_HOST_SWAP_MAX_MB` | `1024` | Host watcher: most swap used, in MB |
| `host.procs_max` | `ORCH_HOST_PROCS_MAX` | `1300` | Host watcher: most processes |
| `host.files_max` | `ORCH_HOST_FILES_MAX` | `150000` | Host watcher: most open files |
| `host.load_max` | `ORCH_HOST_LOAD_MAX` | `40` | Host watcher: highest load average |
| `alerts.escalate_ratio` | `ORCH_ALERT_ESCALATE_RATIO` | `1.5` | Feed: ratio between severity steps; greater than 1 |
| `alerts.digest_s` | `ORCH_ALERT_DIGEST_S` | `1800` | Feed: seconds between digest lines |
| `alerts.quiet_s` | `ORCH_ALERT_QUIET_S` | `1800` | Feed: seconds a condition stays clear before its clear line |
| `hog.gb` | `ORCH_HOG_GB` | `3` | Hog watcher: process size in GB |
| `hog.git_gb` | `ORCH_HOG_GIT_GB` | `2` | Hog watcher: git process size in GB |
| `hog.git_age_s` | `ORCH_HOG_GIT_AGE_S` | `180` | Hog watcher: git process age in seconds |
| `workers.ask_timeout_s` | `ORCH_ASK_TIMEOUT_S` | `1800` | Maximum seconds a worker question waits for an answer |
| `workers.wait_s` | `ORCH_WAIT_S` | `600` | Seconds idle or done before WORKER WAITING |
| `workers.wait_repeat_s` | `ORCH_WAIT_REPEAT_S` | `1800` | Seconds between repeated waiting alerts and to-do answer failure alerts (minimum 60) |
| `workers.idle_s` | `ORCH_WORKER_IDLE_S` | `7200` | Seconds idle or done before WORKER IDLE (no open PR) |
| `architects.idle_s` | `ORCH_ARCHITECT_IDLE_S` | `1800` | Seconds idle or done before ARCHITECT IDLE |
| `pr_tabs.org` | `ORCH_PR_TABS_ORG` | empty | Organization the PR tabs extension manages; empty turns org actions off |
| `pr_tabs.default_repo` | `ORCH_PR_TABS_DEFAULT_REPO` | empty | Repo name for bare PR numbers; number jumps are off when pr_tabs.repos is empty too |
| `pr_tabs.repos` | `ORCH_PR_TABS_REPOS` | empty | Repo names in pr_tabs.org the popup can send a bare PR number to, besides default_repo; the popup shows a picker when there are two or more |
| `pr_tabs.open_all` | `ORCH_PR_TABS_OPEN_ALL` | empty | GitHub search behind the Open all button; empty turns it off |
| `pr_tabs.terminal_app` | `ORCH_PR_TABS_TERMINAL_APP` | empty | macOS app the popup's go to pane button brings to the front after focusing the Herdr pane; empty leaves the windows as they are |
| `review.finalize_commands` | `ORCH_REVIEW_FINALIZE_COMMANDS` | `["/finalize-sweep"]` | Slash commands workers run before calling a PR done or ready, and again after every merge or rebase of the base; empty skips this step. The global file sets it for every repo; a repo file overrides it |
| `review.finalize_comment` | `ORCH_REVIEW_FINALIZE_COMMENT` | `true` | After the approved findings are applied and pushed, the worker posts one PR comment with every finding. The global file sets it for every repo; a repo file overrides it |

## Repo settings

| Key | Variable | Default | Meaning |
|---|---|---|---|
| `guard.big_repo` | `ORCH_BIG_REPO` | `false` | Broad Git reads (git grep, cat-file over all objects) are blocked in this repo, and orch-sweep prompts steer agents to directory-scoped rg |
| `audit.merge_gate_checks` | `ORCH_MERGE_GATE_CHECKS` | empty | Check names that only run on a full CI run; an approved PR on a non-default base reports "full CI ran" or "full CI not run" |
| `review.acceptance_gate` | `ORCH_REVIEW_ACCEPTANCE_GATE` | `true` | Require acceptance evidence before github-write marks a PR ready or merges it. The wrapper reads the setting from the committed live base. |
| `review.finalize_commands` | `ORCH_REVIEW_FINALIZE_COMMANDS` | `["/finalize-sweep"]` | Slash commands workers run before calling a PR done or ready, and again after every merge or rebase of the base; empty skips this step. The global file sets it for every repo; a repo file overrides it |
| `review.finalize_comment` | `ORCH_REVIEW_FINALIZE_COMMENT` | `true` | After the approved findings are applied and pushed, the worker posts one PR comment with every finding. The global file sets it for every repo; a repo file overrides it |
| `legacy.scan` | `ORCH_LEGACY_SCAN` | `false` | Open PRs of this repo are scanned for added lines that legacy.rules count (LEGACY line) |
| `legacy.rules` | `ORCH_LEGACY_RULES` | empty | Legacy rules ([[legacy.rules]]: kind, paths, optional pattern and exclude); the first rule that counts a line names its kind. No rules: nothing is scanned or mapped |
| `legacy.exempt` | `ORCH_LEGACY_EXEMPT` | empty | Path globs no legacy rule counts |
| `focus.pattern` | `ORCH_FOCUS_PATTERN` | empty | Case-insensitive regex matched against the labels of the workers of an architect working in this repo; empty turns the focus check off |
| `focus.architect` | `ORCH_FOCUS_ARCHITECT` | empty | Architect name never listed as lacking a focus worker |
| `pi.deepseek` | `ORCH_PI_DEEPSEEK` | `false` | pi workers may run on the DeepSeek API in this repo; off unless set to true in the personal .orchestration.local.toml (a committed .orchestration.toml cannot turn it on); the pi start step refuses DeepSeek otherwise |

### 🥧 pi workers

`models.pi_worker` and `models.pi_smart` are `provider/model-id`, for example `lmstudio/qwen/qwen3.6-35b-a3b`; pi's `--model` accepts that form (`provider/id`, the model id may itself contain slashes). Check ids with `pi --list-models <provider>`. `models.pi_models` is a list of more such ids (`pi_models = ["lmstudio/a", "lmstudio/b"]`; `ORCH_PI_MODELS` is comma-separated) that the architect may pick per task: `pi-start.sh` starts a model id only when it is exactly one entry of the list, and the DeepSeek rule below applies to it too. All three default to empty, and empty means pi is not used on this machine; `install.sh` does not ask for them and the architect does not stop on them.

### 🖱️ cursor workers (Grok)

`models.cursor_worker` and `models.cursor_smart` are Cursor CLI model ids, for example `grok-4.7-medium` and `grok-4.7-high`. Check ids with `cursor-agent --list-models`. Both default to empty; empty means the cursor family is off. With at least one set (and `providers.enabled` empty, or `"cursor"` in the list), architects start workers with `~/.claude/coordinator/cursor-start.sh <name> <pane> <worker|smart>`, which passes `--model` and, unless `--no-trust` is requested for a foreign PR review, `--trust`. One filled model serves both tiers, like Codex.

### ♊ gemini workers (agy)

`models.gemini_worker` and `models.gemini_smart` are agy model ids, for example `gemini-4-neon-medium` and `gemini-4-neon-high`. Check ids with `agy models`. Both default to empty; empty means the gemini family is off. Per agy's docs, agy sends the code a worker reads and the prompts it gets to Google, and there is no per-repo opt-in like `[pi] deepseek`: once a gemini model is set, every repo may use Gemini, so set one only if you accept that. With at least one set (and `providers.enabled` empty, or `"gemini"` in the list), architects start workers with `~/.claude/coordinator/gemini-start.sh <name> <pane> <worker|smart> <report-dir> [--add-dir <directory>]...`, which runs `herdr agent start --kind agy` with `--model` and `--mode accept-edits`, and refuses while the agy plugin `install.sh` builds is missing (see `docs/workers.md`). One filled model serves both tiers, like Codex. The installed plugin runs the shared Bash guard through the agy adapter. The adapter auto-approves commands the guard passes, which skips default command permission prompts. Antigravity loads native permissions from `~/.gemini/antigravity-cli/settings.json`. The installer leaves these permissions unchanged.

DeepSeek sends the code to a remote API, so it is off for every repo. A repo opts in with `[pi] deepseek = true` in its personal `.orchestration.local.toml` (the main checkout's file also applies to its linked worktrees). The key in a committed `.orchestration.toml` is ignored with a warning, because a committed file would opt in every clone. The same key in a git-tracked `.orchestration.local.toml` is ignored too, and so is it when git cannot say whether the file is tracked (a broken index or a timeout), with a warning. DeepSeek counts as named when `deepseek` appears, in any case, in the provider or in the model id (`openrouter/deepseek/…`); every other provider, LM Studio included, needs no opt-in. `coordinator/pi-start.sh` enforces this when it starts a pi worker: it refuses an empty provider, ignores an exported `ORCH_PI_DEEPSEEK` and `GIT_*` variables, and its refusal tells the session to ask the user rather than edit the file. The Bash guard denies the ways around it; `docs/bash-guard.md` lists what stays open.

## 🧱 Legacy rules

Legacy code is the patterns a repo is phasing out, which agents must not extend. The tool ships no rules: each repo lists its own under `[legacy]`, and with none the scan and the map do nothing and say so in one line.

Each `[[legacy.rules]]` has a `kind` (one word), `paths` (globs: `*`, `?`, `**`, `{a,b}`; a trailing `/` means everything below), an optional `pattern` (a [ripgrep](https://github.com/BurntSushi/ripgrep) regex, matched in time linear in the line, so no look-around or backreferences; searched in the first 2000 characters of a line; `(?i)` for case-insensitive) and optional `exclude` globs. A line counts under the first rule whose `paths` cover its file, whose `exclude` does not, and whose `pattern` matches it; a rule without a `pattern` counts every line it covers. `legacy.exempt` lists files no rule counts. The scan reads the rules of the PR's base branch and your clone's `.orchestration.local.toml`, whose rules replace the committed ones; `legacy-map.sh` reads them from `origin/main` and the clone.

Example for a Rails app moving off jQuery:

```toml
[legacy]
scan = true
exempt = ["scripts/legacy-guard.mjs"]

[[legacy.rules]]
kind = "JSERB"
paths = ["**/*.js.erb"]

[[legacy.rules]]
kind = "LEGACY"
paths = ["app/assets/javascripts/**"]
exclude = ["**/*.md"]

[[legacy.rules]]
kind = "JQUERY"
pattern = '\$\(|jQuery|\$\.ajax|rails-ujs|data-remote|remote: *true|select2'
paths = ["**/*.{js,coffee,erb,haml,rb}"]
exclude = ["spec/**"]
```

## 🌱 Environment only

These are read from the environment and never from a file.

| Variable | Default | Meaning |
|---|---|---|
| `ORCH_CONFIG` | `~/.claude/orchestration.toml` | The global file |
| `ORCH_LEGACY_MAP_OUT` | `~/.claude/coordinator/legacy-map.tsv` | Where `legacy-map.sh` writes. The skills set it for a per-task map |
| `ORCH_REPO_URL` | empty | Git URL the installer clones instead of `https://github.com/combinaut/ai-agent-orchestration.git` (for forks and tests) |
| `ORCH_PYTHON_FALLBACKS` | `/opt/homebrew/bin/python3 /usr/local/bin/python3` | Absolute interpreters the loader and the installer try after `python3` on `PATH`; empty tries none |
| `ORCH_LAUNCHD_WAIT_TRIES`, `ORCH_LAUNCHD_WAIT_SLEEP` | `40`, `0.5` | macOS: how often and how long (seconds) the installer waits for launchd to unload a job |
| `ORCH_HERDR_SESSION_TIMEOUT_S` | `10` | Seconds `orch-sweep run` waits for Herdr to give the worker session. Must be an integer from 1 to 86400 |

## 🚚 Moving from `orchestration.env`

When `~/.claude/orchestration.toml` is missing and `~/.claude/orchestration.env` exists, `install.sh` converts the old file once, keeps its comments where they sit above a key, and renames it to `orchestration.env.bak`. When both exist, the TOML file wins and the installer warns. The old `ORCH_V2_*` names are converted to their `ORCH_WATCHERS_*` names.

Repo values in the old file are not written to the global file. `ORCH_BIG_REPO_REMOTES` becomes `guard.big_repo = true` and `ORCH_LEGACY_REPOS` becomes `legacy.scan = true` for each listed repo, `ORCH_LEGACY_EXTRA_PATTERN` one `LEGACY` rule over every path and `ORCH_LEGACY_EXEMPT_PATHS` `legacy.exempt`; `ORCH_MERGE_GATE_CHECKS` goes to each `ORCH_PR_REPOS` repo; `ORCH_FOCUS_PATTERN` and `ORCH_FOCUS_ARCHITECT` go to `ORCH_WATCHERS_PRIMARY_REPO`. For a repo with a clone in `ORCH_GIT_WATCH_REPOS` they are written to that clone's `.orchestration.local.toml`, and the file is added to the clone's `.git/info/exclude` unless Git already ignores it. An existing local file is never overwritten. Every other repo gets a snippet in `~/.claude/orchestration-repo-snippets/<owner>/<repo>.toml` to commit as `.orchestration.toml` or keep as `.orchestration.local.toml`.

The removed `legacy.extra_pattern` and `legacy.exempt_paths` keys are errors. `install.sh` rewrites them, before it drops `audit.git_watch_repos`, in the `.orchestration.local.toml` of each clone of the open work, of the `legacy.map_repo` clone, of each clone `audit.git_watch_repos` still lists, of their main checkouts, and in the snippets, keeping every other line: `extra_pattern` becomes one `LEGACY` rule over every path, `exempt_paths` becomes `exempt`. The built-in jQuery rules are gone, so add the rules the repo needs.

## 🔭 Repos and architects from the open work

The audit and pulls watchers watch the open PRs of `pr.author` in the GitHub repos of the open workspaces (the `origin` and the `upstream` of each workspace's repo root; `upstream` is the base repo of a fork), and check those clones for PACKS and WORKTREES. The env adapter reports the workspaces (`env/<name>/open_work.py`, see [env/README.md](../env/README.md)). When it cannot, the watchers use the last set saved in `~/.claude/coordinator/open-work.json` and say so in their log.

`pr.repos`, `audit.git_watch_repos` and `focus.skip_architects` are not settings. `install.sh` drops them from an existing file and prints one `dropped` line; one it cannot remove in place (an inline table) gets a `warning` line to edit it by hand. Until then the readers skip them with a warning. To leave an architect out of the focus report, see the pause line in [watchers.md](watchers.md#-focus-report).
