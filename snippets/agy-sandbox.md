---
trigger: always_on
---
# Terminal sandbox (ai-agent-orchestration)

The same shared Bash guard checks shell commands in Gemini, Claude and Codex. Gemini forwards the guard's decision inside and outside the terminal sandbox. Antigravity also applies its native permissions and sandbox rules.

Run test runners, `mise exec` and `heavy-slot take` for tests inside the sandbox. Mise needs its tools installed and its configuration already trusted. The installer adds write rules for the worker reports and worker-signals directories to the user's Antigravity settings. The installer adds a heavy-slot write rule only when the configured or default slot path is absolute after home-directory expansion.

Use `BypassSandbox: true` for commands that need the network, Docker or Herdr sockets, or access to Git metadata outside the worktree, including Git index writes. Run the installed `github-write` with `BypassSandbox: true` to reach its admission lock and GitHub. Follow the shared Git and deployment rules.

Call the installed `orch-signal-agy` by its full path under your home folder at `.local/bin/orch-signal-agy` when a brief calls for `orch-signal` heartbeat, ask or done. Use `BypassSandbox: true` so it can reach the Herdr socket. The accepted forms are `heartbeat [--new-job]`, `ask --question <text> --options <list> [--timeout <whole seconds>]` and `done --outcome succeeded|failed --report <path> --summary <text>` in that flag order. A text, list or path value cannot start with `-`.
