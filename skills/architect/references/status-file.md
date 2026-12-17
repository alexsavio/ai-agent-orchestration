# Status file

Read this file before you write `~/.claude/coordinator/status/<architect-name>.md` for the first time in a session, and before you add or close a wait on the user.

Rewrite the file on every state change, and keep its `## Closed workers` section: `close-worker.sh` writes it, and its lines are the only place that holds a closed worker's resume id.

- `## Open PRs`: only open PRs, each by its full GitHub URL, because Orch Tabs groups it by that URL.
- `## Waits on the user`: kept current, one `- <what> -> <session name or GitHub URL>` per item. A target that is one GitHub PR or issue URL closes the item once that PR merges or closes, whatever the text says, unless the item has `[<n>:` answer choices; a wait that must outlive the PR (a follow-up after a merge, a question about it) targets a session name instead, and one item covers one PR or issue.
- The user can answer every item with free text (`a`, then type). A question item gives choices, `- <what> [1: <choice>] [2: <choice>] -> <target>` (consecutive 1–9, labels at most 512 characters), so the user answers with one key; never ask them to "say <word>".
- A `TODO ANSWER` can arrive for any item. It goes to you, the status-file owner; act on it and remove or update the wait.
- The Coordinator derives the immediate user list from these files; never hand-maintain it.
