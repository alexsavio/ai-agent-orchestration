---
trigger: always_on
---
# Terminal sandbox (ai-agent-orchestration)

Run these with `BypassSandbox: true` on the first try; they cannot work inside the terminal sandbox:

- `orch-signal-agy` (heartbeat, ask, done): it talks to the herdr socket. Where a brief or skill says `orch-signal` for these three, run this instead, as its own command with no pipe or redirect. Write its path in full, your home folder then `/.local/bin/orch-signal-agy`, with no `~` or `$HOME`; only that form runs without a prompt. It takes only these forms, with the flags in this order: `heartbeat [--new-job]`, `ask --question <text> --options <list> [--timeout <whole seconds>]`, `done --outcome succeeded|failed --report <path> --summary <text>`. No text, list or path value may start with `-`.
- `git commit`, `git push`, and any git command that writes to `.git`: the sandbox keeps `.git` read-only.
- `gh`, `github-write`, `git fetch`, `git ls-remote` and anything else that needs the network: the sandbox has none.
- `herdr` and anything else that needs a Unix socket: the sandbox cannot open one.

Outside the sandbox, the guard blocks a command it denies and prompts the user for every other command except one simple command from this list (how to call `orch-signal-agy` is above; the guard also accepts the orch tools by bare name or by their full path in the orch checkout or in `~/.local/bin` written out; any other path prompts): `orch-signal-agy`, `orch-signal`, `github-write [--timeout <n>] <listed gh arguments>`, `heavy-slot count|list|stop`, `heavy-slot take <name> [--wait-max <n>] [--note <text>] -- <a listed command other than heavy-slot>` (plain words before `--`), `herdr pane get|list|read|layout|current|id|report-metadata`, `herdr workspace get|list|report-metadata`, `herdr tab list`, `herdr agent list|get|read|wait`, `git add`, `git commit`, `git push`, `gh pr`, `gh issue`, `gh api`, and `gh run list|view|watch`. Write it alone on one line: no unquoted `>`, `>>`, `|`, `;`, `&&`, `||`, `&`, `<`, `( )`, `{ }` or `#`, no `$` or backtick outside single quotes (put values in single quotes), no newline, carriage return or backslash, no `-c` or `-e` argument, no `VAR=value` in front, and no `~` or `$HOME` in the program path. Quote a `gh api` path with `{owner}` in it. Agy's own Auto check can still prompt for a listed command. Any other command outside the sandbox (`git fetch` and `git ls-remote` too) waits for the user, so keep those rare. Run `heavy-slot take` for tests inside the sandbox.

Run everything else in the sandbox. It can read the orch checkout, your git config, the repo's git dir and `~/.claude/worker-reports`, and write the heavy-slot folder and your own report folder: the subfolder of `~/.claude/worker-reports` that your brief names for the report. Write reports there with your file tools.
