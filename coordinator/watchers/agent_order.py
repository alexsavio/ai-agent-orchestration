"""Fixed workspace groups for the Herdr Agents panel."""

import fcntl
import hashlib
import json
import os
import sys
from pathlib import Path

import popup_terminal
import todo_popup
from question_remind import atomic_write

PLUGIN = "combinaut.agents"
VIEW = {
    "source": f"plugin:{PLUGIN}",
    "label": "fixed",
    "sort": [
        {"field": field, "order": "asc"}
        for field in ("workspace_order", {"token": "role"}, "tab_order", "pane_order")
    ],
}


def order_path():
    session = hashlib.sha256(os.environ["HERDR_SOCKET_PATH"].encode()).hexdigest()[:16]
    return Path.home() / ".claude" / f"agent-order-{session}.json"


def call(method, **params):
    reply = todo_popup.rpc(method, params)
    if "error" in reply:
        raise RuntimeError(f"{method}: {reply['error']}")
    return reply["result"]


def move(order, workspace, step):
    if workspace not in order:
        return False
    index = order.index(workspace)
    target = index + step
    if not 0 <= target < len(order):
        return False
    order[index], order[target] = order[target], order[index]
    return True


def pane_roles(panes):
    roles = {}
    for pane in panes:
        key = pane["workspace_id"]
        role = pane.get("tokens", {}).get("role")
        if role == "coordinator" or (role == "architect" and key not in roles):
            roles[key] = role
    return roles


class Groups:
    def __init__(self, snapshot, saved):
        spaces = snapshot["workspaces"]
        self.ids = [w["workspace_id"] for w in spaces]
        self.labels = {
            w["workspace_id"]: w.get("label") or w["workspace_id"] for w in spaces
        }
        roles = pane_roles(snapshot["panes"])
        self.owners = {}
        self.pinned = []
        previous = saved.get("order", [])
        architects = set()
        for space in spaces:
            key = space["workspace_id"]
            role = roles.get(key)
            owner = space.get("tokens", {}).get("owner")
            if not role and not owner:
                owner = saved.get("owners", {}).get(key)
                if key in saved.get("pinned", []):
                    role = "coordinator"
            if role == "coordinator":
                self.pinned.append(key)
            elif role == "architect":
                architects.add(key)
            elif owner in self.labels and owner != key:
                self.owners[key] = owner
            elif key in previous:
                architects.add(key)
        self.order = [
            key for key in dict.fromkeys([*previous, *self.ids]) if key in architects
        ]

    def state(self):
        return dict(order=self.order, pinned=self.pinned, owners=self.owners)

    def spaces(self):
        groups = {key: [key] for key in self.pinned + self.order}
        others = []
        for key in self.ids:
            if key not in groups:
                groups.get(self.owners.get(key), others).append(key)
        return [key for group in groups.values() for key in group] + others

    def shift(self, step):
        key = os.environ.get("HERDR_WORKSPACE_ID")
        return move(self.order, self.owners.get(key) or key, step)


def load(path):
    saved = json.loads(path.read_text()) if path.exists() else {}
    return Groups(call("session.snapshot")["snapshot"], saved)


def apply(step=0, edited=None):
    path = order_path()
    automatic = not step and edited is None
    if automatic and not path.exists():
        return
    with path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if automatic else 0))
        except BlockingIOError:
            return
        groups = load(path)
        if edited is not None:
            groups.order = [key for key in edited if key in groups.order] + [
                key for key in groups.order if key not in edited
            ]
        if step and not groups.shift(step):
            return
        call("agent.view.set", **VIEW)
        try:
            save(groups, path)
        except (OSError, RuntimeError, ValueError):
            if not path.exists():
                call("agent.view.clear", source=VIEW["source"])
            raise


def save(groups, path):
    desired = groups.spaces()
    if desired != groups.ids:
        call("workspace.move_block", workspace_ids=desired)
    text = json.dumps(groups.state()) + "\n"
    if not path.exists() or path.read_text() != text:
        atomic_write(path, text)


def watch_pass():
    if os.environ.get("HERDR_SOCKET_PATH"):
        apply()


class Editor:
    def __init__(self, out):
        self.out = out
        self.groups = load(order_path())
        self.order = self.groups.order
        self.index = 0
        self.closing = False
        self.buf = ""
        self.status = "↑/↓ select   k/j move   Enter save   Esc cancel"

    def tick(self):
        width, height = os.get_terminal_size()
        count = max(1, height - 2)
        first = max(0, self.index - count + 1)
        lines = ["Architects"]
        for i in range(first, min(first + count, len(self.order))):
            label = self.groups.labels[self.order[i]]
            safe = "".join(c for c in label if c.isprintable())
            lines.append(f"{'>' if i == self.index else ' '} {i + 1}. {safe}")
        if not self.order:
            lines.append("No architects detected")
        lines.append(self.status)
        self.out.write(
            "\033[H\033[2J"
            + "\r\n".join(popup_terminal.fit(line, width - 1) for line in lines)
        )
        self.out.flush()

    def lone_escape(self):
        if self.buf == "\x1b":
            self.closing = True

    def feed(self, text):
        keys, self.buf = popup_terminal.split_input(self.buf + text)
        for key in keys:
            if key in ("q", *popup_terminal.ESCAPES):
                self.closing = True
                return
            if key in ("\r", "\n"):
                try:
                    apply(edited=self.order)
                    self.closing = True
                except (OSError, RuntimeError, ValueError):
                    self.status = "Could not apply order. Enter retries."
                return
            if key in ("k", "j", "\x1b[A", "\x1b[B") and self.order:
                step = -1 if key in ("k", "\x1b[A") else 1
                if key in ("k", "j"):
                    move(self.order, self.order[self.index], step)
                self.index = max(0, min(len(self.order) - 1, self.index + step))


def main(action):
    todo_popup.configure(
        __file__, PLUGIN, "ORCH_AGENT_ORDER_TOKEN", "agent-order", "agent order"
    )
    if action == "open":
        return todo_popup.open_popup(keep_existing=True)
    if action == "--popup":
        return popup_terminal.serve(Editor, True, lambda *_: sys.exit())
    apply(step={"up": -1, "down": 1, "apply": 0}[action])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
