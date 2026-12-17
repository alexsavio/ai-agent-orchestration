# AI usage

In Herdr, press `prefix+shift+u` to open AI usage. The overview shows Claude, Codex, and Gemini quota windows, reset times, projected pace, and counts of running workers.

![AI usage overview with sample quotas and worker counts](assets/ai-usage.png)

Use ← and → or keys **1**–**4** to switch between Overview, Claude, Codex, and Gemini. The provider tabs list running workers and the token count reported for each session. The Claude tab also groups recorded costs for sessions closed this week by workspace. Press **q** or **Esc** to close.

The open popup checks for updates about every 60 seconds. With `watchers.service = true`, the `orch.coord-watcher-usage` service also collects in the background and waits 60 seconds after each pass. Automatic collections reuse the last Gemini reading for five minutes after an attempt. The popup, background watcher, and quota alerts share one collection lock per home directory (`~/.claude/coordinator/usage-cache.lock`). If the lock is busy, they use any current readings from `~/.claude/coordinator/usage-cache.json`. Press **r** while the popup is idle to request a fresh probe of all providers. The request uses cached readings if another collector holds the lock.

Set `herdr.usage_auto_refresh = false` to stop the background watcher from collecting and refresh the popup only on open and **r**. With `herdr.quota_popup` enabled, quota alerts continue to collect independently.

The popup shows **unknown** when a reading is missing or unavailable. To remove the binding, set `herdr.usage_popup = false` and rerun the installer.

## Quota alerts in Herdr

The quota alert opens when a Claude, Codex, or Gemini weekly or 5-hour limit has less than 25% left and the AI usage pace projects that it will run out before reset. It waits for other popups to close. Each limit window alerts once. **Remind** lets it alert again after one hour if the quota still qualifies. **Ignore** or **Esc** silences the window until reset. When another enabled family has quota headroom, **Apply until reset** asks the architect to avoid the affected family for new workers and reviewers. The AI usage overview shows each active preference through its reset. `orch-settings` lists the avoided families and reset times as comma-separated values in matching order in `ORCH_WORKER_AVOID` and `ORCH_WORKER_AVOID_UNTIL`. AGY quota groups inform worker preferences only when a configured worker model uses the group. Set `herdr.quota_popup = false` and restart the answers watcher to turn alerts off. The installer links or unlinks the Herdr plugin according to this setting.

## Weekly usage from the terminal

Run `orch-usage` to print the last reported Claude weekly quota and the recorded session costs by workspace. The quota comes from the [Claude Code status line](status-line.md). Costs come from the [closed-session ledger](architecture.md#-context-recycle).

Run `orch-usage --line` for a one-line plain-text status summary such as `C 42% · X 89%↑ · G 12%` (weekly used percentage per provider; `↑` when the projected pace runs out before reset; `?` when missing, reset, or older than 6 hours). Pass `--color` (`orch-usage --line --color`) to colour the provider letters, percentages, and `↑` with the AI usage popup palette; `NO_COLOR` disables colour. It only reads `~/.claude/coordinator/usage-cache.json`, written by the AI usage collector, and never spawns provider probes. When the cache file does not exist, it prints nothing and exits 0.

The Claude Code [status line](status-line.md) appends the `orch-usage --line --color` output as its `usage` block (last by default, configurable via `statusline.blocks`) when `~/.local/bin/orch-usage` is installed and produces output, bounded by a 1-second timeout.

To show it in Herdr's tab bar status area (`~/.config/herdr/config.toml`):

```toml
[ui]
tab_bar_right = [
  { type = "command", command = "orch-usage --line", interval_seconds = 30 },
]
```

Herdr's `ui.tab_bar_right` command entries do not support click actions; use `prefix+shift+u` to open the AI usage popup.
