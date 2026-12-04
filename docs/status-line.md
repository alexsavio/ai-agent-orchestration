# Claude Code status line

The installer configures the included status line when Claude Code has no status-line command. It shows the model, remaining context percentage, context tokens in use, and the current directory or repository. In a Git checkout it shows the branch or linked worktree. It also shows the output style when you use a custom one, followed by the plain-text `orch-usage --line` AI usage summary when cached usage is available.

![Claude Code status line showing Sonnet, context use, an example repository and branch, and the output style](assets/status-line.png)

In a terminal that supports hyperlinks, the repository name links to its configured remote. The branch or worktree links to its tracked branch when a web link is available.

The status line records readings for the [AI usage popup](usage.md) and [worker context checks](architecture.md#-context-recycle).
