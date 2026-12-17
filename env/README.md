# Env adapters

`install.sh --env <name>` runs `env/<name>/install.sh` after the shared files are linked. Without `--env` it uses `install.env` (`ORCH_ENV`) from `~/.claude/orchestration.toml`, else `herdr`. `ORCH_ENV="none"` skips it.

## Contract

`env/<name>/install.sh` is sourced by `install.sh` in a subshell, with `set -eu`. It defines two functions, which `install.sh` calls in this order:

| Function | Does |
|---|---|
| `env_check` | Checks prerequisites and changes nothing. A missing one ends the run through `die` with a fix to apply by hand. Uses the selected platform adapter for printed fixes. |
| `env_install` | Installs, updates or repairs what the env owns. Idempotent: a second run changes nothing and says so. |

Available to both:

| Name | Value |
|---|---|
| `ORCH_REPO` | The clone, e.g. `~/.claude/ai-agent-orchestration` |
| `ENV_DIR` | `$ORCH_REPO/env/<name>` |
| `CLAUDE_DIR`, `CONFIG`, `STAMP`, `BACKUP_DIR` | `~/.claude`, the personal config file, the backup timestamp, `~/.claude/backups/<timestamp>` |
| `backup_name <path>` | A free path under `BACKUP_DIR` mirroring `<path>`; its parent directory exists |
| `say <status> <text>` | One output line, e.g. `say "linked" "$dest"` |
| `die <message>` | Prints `ERROR: <message>` and exits 1 |
| `config_value <KEY>` | The environment's value, else the config file's, else empty |
| `link_entry <source> <dest>` | Symlinks `dest` to `source`; anything else in the way is backed up |
| `refuse_local_changes <dir> <label>` | Exits when a git checkout has uncommitted edits or commits not on `origin` |

## Open work

`env/<name>/open_work.py` defines `open_work(command)`, which the watchers call through `coordinator/watchers/discovery.py`; watcher code never asks the env directly. `command(*argv)` runs a command and returns its output, raising on failure. It returns:

| Key | Rows |
|---|---|
| `workspaces` | `id`, `label`, `owner` (the architect's workspace id), `status`, `checkout` (the checked-out directory), `repo_root` (the main clone), `gone` (true when the directory the checkout came from no longer exists, or its worktree lost its main clone) |
| `panes` | `workspace`, `pane`, `title`, `role`, `agent`, `status`, `cwd` |

An env without the file, or `install.env = "none"`, has no open work: the watchers use the last saved set.

## herdr

- `env_check`: checks `curl` and `python3`, with fixes for macOS or Linux.
- `env_install`: keeps an installed Herdr 0.9 or newer, refuses an older or unreadable one outside `~/.local/bin` with a fix, and installs missing (or upgrades old managed) Herdr through [Herdr’s official installer](https://herdr.dev/docs/install/).
- Unless `herdr.todo_popup` is `false`, links `env/herdr/todo-plugin` as `combinaut.todo` (a popup pane titled `Your to-do` running `~/.claude/coordinator/user-todo-view.py --popup`, plus the `open` action) and keeps a `# >>> ai-agent-orchestration to-do key` block in Herdr's `config.toml` (written through a symlinked file) that binds `prefix+t` to `combinaut.todo.open`, then reloads Herdr's config. Off unlinks the plugin and removes the block. A current block stays where it is in the file.

- Unless `herdr.settings_popup` is `false`, does the same for `env/herdr/settings-plugin` as `combinaut.settings` (a popup pane titled `Settings Orchestrator` running `~/.claude/coordinator/settings-view.py --popup`) with its own `# >>> ai-agent-orchestration settings key` block that binds `prefix+shift+s`.

- Unless `herdr.usage_popup` is `false`, links `env/herdr/usage-plugin` as `combinaut.usage` (a popup pane titled `AI usage` running `~/.claude/coordinator/usage-view.py --popup`). Its `# >>> ai-agent-orchestration AI usage key` block binds `prefix+shift+u`. Each keyed popup can be switched independently. An unpaired key marker stops the install before changing any popup plugin or key block.

- Unless `herdr.update_popup` is `false`, links `env/herdr/update-plugin` as `combinaut.update` (a popup pane titled `Update Orchestrator` running `~/.claude/coordinator/update-view.py --popup`, with no key binding); `false` unlinks it.
- Unless `herdr.quota_popup` is `false`, links `env/herdr/quota-plugin` as `combinaut.quota` with no key binding. Setting it to `false` unlinks the plugin.

- `open_work.py`: one `herdr workspace list` and one `herdr pane list`; a workspace without a Herdr worktree takes the checkout of its first pane's directory.

### Fixed agent order

`combinaut.agents` needs Herdr 0.9.5 or newer and a `python3` command running Python 3.11 or newer in the Herdr server’s environment. The installer installs the [icon font](herdr/agents-plugin/font/THIRD_PARTY_NOTICES.md) and starts one Python renderer per session. It adds marked layout sections to Herdr’s config and keeps existing custom sections. The renderer checks for the icon font at startup and uses vendor names if it cannot confirm a match. If you see boxes, choose Text in the [Sidebar tab](../docs/settings.md#sidebar). macOS checks the Herdr Sidebar Icons font without Fontconfig. If the terminal has cached its font list, restart it and Herdr. Terminals with manual font mapping can use U+102000–U+102012 and the Font option.

If Herdr is offline, the renderer starts when Herdr opens. For a pending managed Radar cleanup, open Herdr and rerun the installer.

The first run saves the current architect order with the Coordinator first. New architects join at the bottom. The plugin stores workspace IDs and preferences in `~/.claude/agent-order-<socket hash>.json`. Bind `combinaut.agents.up` and `combinaut.agents.down` as Herdr plugin actions to move the focused architect or a worker’s group. Herdr’s grouped/priority toggle is unavailable while fixed ordering is active.

## PR tab ownership

The native host calls `coordinator/watchers/discovery.branch_owners`, using the same `open_work` adapter contract, workspace/pane snapshot and GitHub-origin parser as repository discovery. No separate PR-tabs adapter is required. It resolves architect labels and checked-out branches, omitting conflicting owners for one repository/branch. The host bounds the whole scan to five seconds.

Results are cached for 30 seconds in one identity-checked `owners.json`; retired per-config caches are removed. Failed scans return `owners: null` so Chrome retains its last good map; a successful empty map clears ownership. Failures are also cached for 30 seconds. An absent adapter uses repository groups.

Adapters that support to-do answers also expose `architect_owners(command, ambiguous_out=None)`: saved architect names mapped to workspace IDs, omitting ambiguous names; a set passed as `ambiguous_out` receives the omitted names. The to-do producer uses this mapping for the existing native architect bindings.
