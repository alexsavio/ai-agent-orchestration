# Claude Code status line

The installer configures the included status line when Claude Code has no status-line command. It shows the model, remaining context percentage, context tokens in use, and the current directory or repository. In a Git checkout it shows the branch or linked worktree. It also shows the output style when you use a custom one, followed by the `orch-usage --line --color` AI usage summary when cached usage is available (coloured with the AI usage popup palette; respects `NO_COLOR`).

![Claude Code status line showing Sonnet, context use, an example repository and branch, and the output style](assets/status-line.png)

In a terminal that supports hyperlinks, the repository name links to its configured remote. The branch or worktree links to its tracked branch when a web link is available.

The visible blocks and their order are controlled by `statusline.blocks` in `~/.claude/orchestration.toml` (`ORCH_STATUSLINE_BLOCKS` overrides it as a comma-separated list; unknown entries are ignored with a warning in `orch-settings` and duplicates are dropped). The installer adds `statusline.blocks` with the default order (`model`, `context`, `repo`, `worktree`, `branch`, `style`, `usage`) when the key is absent and leaves any existing value untouched. To avoid starting Python on every render, the status line reads a derived cache at `~/.claude/coordinator/statusline-blocks` (a `# <mtime> <size>` source stamp followed by one block name per line), regenerating it atomically through `orch-settings` (bounded by a 1-second timeout) only when the cache is missing, unreadable, or its stamp differs from `orchestration.toml`, and falling back to the default order if reading fails or times out. Branch stays hidden inside a linked worktree and output style stays hidden when set to `default`. Edit the blocks and preview the line in the Advanced tab of the [settings popup](settings.md#-edit-in-a-popup); saving there writes `statusline.blocks` and refreshes the cache for the default config.

The status line records readings for the [AI usage popup](usage.md) and [worker context checks](architecture.md#-context-recycle).
