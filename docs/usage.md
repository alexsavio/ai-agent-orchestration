# AI usage

In Herdr, press `prefix+shift+u` to open AI usage. The overview shows Claude, Codex, and Gemini quota windows, reset times, projected pace, and counts of running workers.

![AI usage overview with sample quotas and worker counts](assets/ai-usage.png)

Use ← and → or keys **1**–**4** to switch between Overview, Claude, Codex, and Gemini. The provider tabs list running workers and the token count reported for each session. The Claude tab also groups recorded costs for sessions closed this week by workspace. Press **r** to refresh and **q** or **Esc** to close.

The popup shows **unknown** when a reading is missing or unavailable. To remove the binding, set `herdr.usage_popup = false` and rerun the installer.

## Quota alerts in Herdr

The quota alert opens when a Claude, Codex, or Gemini weekly or 5-hour limit has less than 25% left and the AI usage pace projects that it will run out before reset. It waits for other popups to close. Each limit window alerts once. **Remind** lets it alert again after one hour if the quota still qualifies. **Ignore** or **Esc** silences the window until reset. When another enabled family has quota headroom, **Apply until reset** asks the architect to avoid the affected family for new workers and reviewers. The AI usage overview shows each active preference through its reset. `orch-settings` lists the avoided families and reset times as comma-separated values in matching order in `ORCH_WORKER_AVOID` and `ORCH_WORKER_AVOID_UNTIL`. AGY quota groups inform worker preferences only when a configured worker model uses the group. Set `herdr.quota_popup = false` and restart the answers watcher to turn alerts off. The installer links or unlinks the Herdr plugin according to this setting.

## Weekly usage from the terminal

Run `orch-usage` to print the last reported Claude weekly quota and the recorded session costs by workspace. The quota comes from the [Claude Code status line](status-line.md). Costs come from the [closed-session ledger](architecture.md#-context-recycle).
