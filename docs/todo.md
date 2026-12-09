# The to-do pane

Architects keep a `## Waits on the user` list in `~/.claude/coordinator/status/<architect>.md`. The user-todo watcher merges those lists into `~/.claude/coordinator/user-todo.md`. To show it in a pane:

```bash
python3 ~/.claude/coordinator/user-todo.py --follow
```

`user-todo.py` without `--follow` writes the file once. In the pane, press a number then Enter (or click) to jump to the item. `n` and `p` change page. A jump removes the item from the list. An empty list reads `Nothing waits on you.`

For buttons instead, run `python3 ~/.claude/coordinator/user-todo-view.py` (`--demo` shows sample items). Clicking an item's architect heading or pressing Enter on its selected item focuses that architect's pane. Each item has Dismiss, Reminder and Answer buttons (click, or `d` `r` `a` on the selected item; see "Answer an item" below for Answer; `↑↓` or a number selects). Dismiss hides the item for good: it returns only when the architect writes a new or changed item. One `todo: TODO DISMISSED <architect>: <text> (start)` line goes to the feed for the record; it is not an action line, and the action itself stays wanted. Reminder asks when (`1`-`5` for 15m, 1h, 2h, 4h, tomorrow 9:00; `t` types `30m` or `3h`) and hides the item until then; reminders are listed under `s` and come back marked `reminder:`; on a reminder item the button reads Cancel reminder. The top line reads `<n> open · <m> on reminder`. The `[s]` toggle and the `s show reminders` footer hint appear only while at least one reminder exists; the list closes when the last one goes. State is in `~/.claude/coordinator/user-todo-state.json` (not the generator's `user-todo.state.json`); it stores `dismissed`, and an old `ignored` key is still read.

An item is stale when its `-> <target>` is one GitHub PR or issue URL (`github.com/<owner>/<repo>/pull|issues/<n>`, with `http://`, `https://` or no scheme, with or without `www.`, in any letter case; looked up and cached as one lowercase `https://` URL) and that PR is merged or closed, or that issue is closed. URLs in the item text are ignored. An item with answer choices (any `[<n>:` marker in the text, valid or not), or with any other target (an architect, a pane, a non-GitHub URL), is never stale. One item per PR or issue: an item closes when its target resolves, whatever its text says, so a wait that must outlive the PR (a follow-up after a merge, a question about it) points at a session name instead. The watcher then writes one `todo: TODO AUTO-CLOSED <architect>: <text> (<url> merged|closed) (start)` line to the feed, naming the target and its state; it is not an action line. The item is dismissed in the generator's `user-todo.state.json` (the state a jump uses, not the Dismiss file) only after that line is handed off; a failed hand-off keeps the item and repeats the line next cycle. An open target or a failed lookup keeps the item. It returns when the architect writes a new or changed item whose target is not resolved, or when its target is reopened after a `closed` auto-close. Lookups use `gh api`, at most 5 and 10 seconds in total per cycle; never-checked and least recently checked links go first, and links left over count as not stale until the next cycle. Only `merged` is cached for good. `open` and failed states are checked again after 300 seconds. A `closed` state is never served to an item that is still shown, so a rewritten or new item sees a reopened PR or issue at once. An item auto-closed on `closed` has its target checked again after 300 seconds and returns when the PR or issue is open. The cache is the `links` key in `user-todo.state.json`.

To open it as a Herdr popup on `prefix+t`, pass `--popup` so `Esc` or `q` closes it (the footer then shows `Esc/q close`; Herdr sets no popup marker). Without the flag nothing closes it, so the Coordinator's to-do pane stays up. `Esc` while the reminder choices show only cancels them, and `q` is typed as text in the `t` entry.

```toml
[[keys.command]]
key = "prefix+t"
type = "popup"
command = "python3 ~/.claude/coordinator/user-todo-view.py --popup"
description = "to-do list"
width = "80%"
height = "80%"
```

The Coordinator opens this view itself at start, in a pane labelled `To-do` beside its own (`~/.claude/coordinator/todo-pane.sh`). A recycled Coordinator moves a pane with that label into its tab and opens no second one. It runs without `--popup`, so `Esc` and `q` do not close it. If you only want the popup, set `todo_pane = false` under `[herdr]` (or untick it in the [settings popup](settings.md#-edit-in-a-popup)). The script then opens no pane, closes every pane labelled `To-do` and exits 0 (1 when a close fails); this applies at the next Coordinator start or recycle. The `prefix+t` popup does not change. The to-do count in the pane metadata and tab bar comes from a running to-do view, so with the pane off it is not kept up to date.

![The to-do view in the popup, with demo items](assets/todo-popup.png)

`install.sh` (herdr env) also makes `prefix+t` open the buttons view as a popup titled "Your to-do". It links the Herdr plugin in `env/herdr/todo-plugin` and adds a marked `[[keys.command]]` block to Herdr's `config.toml`. To turn the popup off, set `todo_popup = false` under `[herdr]` in `~/.claude/orchestration.toml` and run `install.sh`; that removes both. See [docs/settings.md](settings.md).

The questions panel (`ask-user-question`) is the Coordinator's only; architects ask inline with `AskUserQuestion`. Question panes open below the caller pane using `HERDR_PANE_ID`; a missing or vanished caller falls back to the last question pane, then `To-do` (label or `todo` token), then the pane tagged `role=coordinator`.

## Answer an item

Architects can add consecutive numbered choices, from 1 to 9, before the target:

```markdown
## Waits on the user
- Deploy the release? [1: deploy now] [2: wait until tomorrow] -> Architect::Tooling
```

Every item takes an answer. Select it with the existing number keys or arrows in
the buttons view, then press **a** (or click **Answer**). An item with choices
opens in choice mode: press its choice number, or **t** to type a free-text
answer. An item without choices opens in text mode. **Enter** sends. **Esc** cancels the
answer; in a popup it stays open. The simple `user-todo.py --follow` list also
supports `a`: type the item number, press `a`, then choose or type. Outside answer
mode, number/Enter jumps, n/p paging, mouse clicks, Dismiss and Reminder keep their
existing behavior. In text mode, letters such as q, n and p are answer text. If the item disappears or changes while you type, press Esc to leave the canceled answer; buffered text cannot act on another item.

The queued answer removes the item using the same dismissal state as a successful
jump. It returns only when the architect changes or re-adds the status item.
Dismiss still emits `TODO DISMISSED`; answering emits `TODO ANSWER` instead. The
message goes to the architect whose status file owns the line, through the
existing to-do producer, native architect binding and notifier outbox. The target
after `->` still controls normal jumps. An unavailable architect keeps the answer
queued and raises a to-do read warning; it is never sent by typing into a pane.

| Resource | Bound |
|---|---|
| Choices | Consecutive 1–9; each label at most 512 characters |
| Answer text | 1–512 characters; editor buffer stops at 512 |
| Typing preview | Last four wrapped lines; the full answer is retained |
| Pending answers | One per item, at most 200 records machine-wide |
| Queue retention | Undelivered answers persist until native delivery or status-item change; delivered duplicate tombstones expire after 3600 seconds |
| UI lock wait | At most 2 seconds for the existing answers lock |
| Native delivery | Existing 200-entry outbox, 60-second retries, 3600-second expiry |

Runtime queue records live under `~/.claude/coordinator/todo-answers/`. Accepted
delivered records are retained for the retention window to prevent a second stale view
from submitting the same item again. The ordinary dismissal state preserves
removal after that window.

A queued answer that is not delivered and not discarded shows in the buttons view
as its own row: the architect, the item, your answer, "not delivered yet" with the
queue time, and the `failure` reason when the record has one. It disappears once
delivered. If its status item changes or goes away first, the record is marked
discarded and the row leaves without a delivery. Select it and press **c** (or
click **Cancel answer**) to remove the record and bring the item back unanswered;
an answer delivered in the meantime stays. On that row **d**, **r**, **a** and
**Enter** do not act; the status line points to **c**. The `--follow` list shows
one line per undelivered, non-discarded answer, with no cancel.

Undelivered answers retry through the same notifier after its outbox retention window.
A status-item change includes a new `first_seen` generation when an identical line
is removed and re-added. Pruning compares the saved generation with the existing
to-do state and preserves records when that state is unreadable.
Dropping an undelivered answer after a status-item change also removes its dismissal
and emits one `TODO READFAIL answer discarded:` notice with the affected item and answer.
Pending discard notices share the existing 200-record queue cap and leave the queue on collection.
An answer that cannot be delivered stays queued with `failure` (one line, at most 200 characters: the Herdr error, `no live architect named <name>` or `ambiguous: …`) and `failed_at` (first failure) on its record; delivery clears both. The watcher writes `TODO READFAIL answer:<architect>: <reason>` once, repeats it as `… (repeat <n>)` every `ORCH_WAIT_REPEAT_S` (default 1800) seconds while the answer stays undelivered, and writes `TODO READ RECOVERED answer:<architect>: <reason>` when the answer stops failing (delivered, discarded or no longer listed). An answer to an architect whose name contains `: ` is refused when submitted, because the `TODO READFAIL answer:<architect>: <reason>` line could not tell the name from the reason. A reason that changes between repeats is not announced; the next `(repeat <n>)` line carries the current reason. Every watcher service runs with `HERDR_BIN_PATH`, `HERDR_ENV=1` and `HERDR_SOCKET_PATH` so it can find the live architects; re-run `install.sh` to apply this to installed services.
Unavailable status files retain the answer. The legacy answer editor ignores whole CSI
key sequences, including arrows, so they cannot cancel or insert text into an answer.
Incomplete CSI sequences stay buffered across reads, including modifier sequences
split after `ESC[1;`.

Each answer editor captures the item's `first_seen` generation when it opens. Submit
validates that captured generation, queues the answer, and dismisses the item while
holding the queue and to-do state locks (queue first). If an identical wait was
removed and re-added, it rejects the stale answer with one visible error line and
leaves the replacement decision visible. Escape and reopen Answer to respond to it.

A complete Escape cancels answer mode before the next key in the same terminal read
is processed. A trailing incomplete Escape still waits for its existing timeout,
so split control sequences retain their normal handling.

## Answering from a claude.ai panel

![To-do web panel with a demo choice and a free-text item](assets/todo-web-panel.png)

`/todo-panel` (run by the Coordinator) publishes the to-do list as a private claude.ai
Artifact. Each item shows its text and an answer control: option buttons for an item with
`[n: label]` choices, a text box (at most 512 characters) for any other item. One Submit
button sends every item that has an answer; those items leave the panel. The panel only
answers: Dismiss and reminders stay in the terminal view.

Files:

| File | Role |
|---|---|
| `coordinator/todo-panel.py` | `render` writes the page data; `apply <file>` queues submitted answers |
| `coordinator/todo-panel.html`, `coordinator/todo-panel.js` | The fixed page; no build step |
| `~/.claude/coordinator/todo-panel/` | Local state: `manifest.json`, `items.json`, `errors.json`, `applied.json`, `panel.json` |

Flow:

1. `render` lists the items the terminal view shows (no dismissed or snoozed items). Each
   gets a key, a hash of owner, text and the `first_seen` generation captured at render.
   The manifest maps key to owner, text and generation and stays on disk. `items.json`
   holds only the render time, and per item the key, owner name, display text, choices and the last error.
2. The first publish declares the `artifact` and `comments` capabilities. Submit publishes only `answers.json`
   (`{"answers": [{"id", "key", "answer"}]}`), merged with answers already pending, and
   hides those items at once. A publish starts no turn, so the page then sends a comment to Claude
   (`comments` capability, `sendToClaude`: "N answers submitted on the to-do panel. Run /todo-panel.").
   That comment reaches the session that watches the artifact. If sending is not available, the
   answers stay saved and the next `/todo-panel` run applies them.
3. The Coordinator reads `answers.json` to a local file and runs `apply`. Each entry needs a
   known key and an answer of 1-512 characters, and for a choice item one of its choices (sent
   as the label, as the view does). `apply` calls `answer_from_view` with the manifest
   generation, so an item that changed since the render is rejected as stale.
4. A queued item is dismissed by the same call and is gone from the next render. A failed
   answer keeps its reason, shown on the item after the next render, except a stale one: the
   changed item has a new key, so it comes back without the reason (apply prints it). An answer id among
   the latest 1,000 applied is skipped, so it is not queued again.
5. `render` and a files publish with `answers.json: null` replace the panel data.

Free text for an item without choices is queued like a choice answer.

Page logic that needs no browser (`todo-panel.js`) is tested with `node --test tests/todo-panel.test.js`.
