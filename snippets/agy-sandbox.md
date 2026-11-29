---
trigger: always_on
---
# Terminal sandbox (ai-agent-orchestration)

Run these with `BypassSandbox: true` on the first try; they cannot work inside the terminal sandbox:

- `orch-signal-agy` (heartbeat, ask, done): it talks to the herdr socket. Where a brief or skill says `orch-signal` for these three, run this instead, as its own command with no pipe or redirect. Write its path in full, your home folder then `/.local/bin/orch-signal-agy`, with no `~` or `$HOME`; only that form runs without a prompt. It takes only these forms, with the flags in this order: `heartbeat [--new-job]`, `ask --question <text> --options <list> [--timeout <whole seconds>]`, `done --outcome succeeded|failed --report <path> --summary <text>`. No text, list or path value may start with `-`.
- Stage, commit and push separately with `git add -- <files>`, `git commit -m '<message>'`, then `git push -u origin HEAD` from your feature branch. These routine commands run automatically and can run the repository’s Git hooks and configured programs. Use trusted checkouts and Git configuration.
- Use `github-write [--timeout <seconds>] pr create|comment|edit` for PR writes, including edits to labels. For creation, pass `--head <your-pushed-branch>` and either a title and body or `--fill`. Keep body files inside your checkout. For an inline reply, use `github-write api repos/OWNER/REPO/pulls/NUMBER/comments/ID/replies -f body=<text>` with a single-line body.
- Use `docker build [-t <tag>] <context>`, `docker buildx build [-t <tag>] <context>` or `docker run [--rm] <image> [args...]` with a local Docker context and its default builder. Keep build contexts inside your worktree.
- `gh` reads, `git fetch`, `git ls-remote` and `herdr` also need the network or a Unix socket. The hook checks their subcommands. Git fetch and ls-remote require approval.

For a command outside the sandbox, run one command per line with no redirects, pipes, chaining, expansion or environment assignments. Deploys, PR merges, force pushes, hard resets, Git clean and writes beyond the folders granted by the sandbox require approval outside the sandbox. The hook also prompts for recognized forms inside the sandbox on a best-effort basis. Main/master pushes are subject to the shared Bash guard.

Run test runners, `mise exec` and `heavy-slot take` for tests inside the sandbox. Mise requires installed tools and trusted configuration. Use your file tools to write reports. The sandbox grants the worktree, your report folder and the heavy-slot directory for writes.
