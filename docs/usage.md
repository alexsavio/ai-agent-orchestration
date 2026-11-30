# AI usage

In Herdr, press `prefix+shift+u` to open AI usage. The overview shows Claude, Codex, and Gemini quota windows, reset times, projected pace, and counts of running workers.

![AI usage overview with sample quotas and worker counts](assets/ai-usage.png)

Use ← and → or keys **1**–**4** to switch between Overview, Claude, Codex, and Gemini. The provider tabs list running workers and the token count reported for each session. The Claude tab also groups recorded costs for sessions closed this week by workspace. Press **r** to refresh and **q** or **Esc** to close.

The popup shows **unknown** when a reading is missing or unavailable. To remove the binding, set `herdr.usage_popup = false` and rerun the installer.

## Weekly usage from the terminal

Run `orch-usage` to print the last reported Claude weekly quota and the recorded session costs by workspace. The quota comes from the [Claude Code status line](status-line.md). Costs come from the [closed-session ledger](architecture.md#-context-recycle).
