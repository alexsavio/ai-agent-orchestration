"""Fixed workspace groups for the Herdr Agents panel."""

import fcntl
import hashlib
import json
import os
import sys
import threading
from pathlib import Path

import sidebar_colors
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
        self.snapshot = snapshot
        spaces = snapshot["workspaces"]
        self.ids = [w["workspace_id"] for w in spaces]
        self.labels = {
            w["workspace_id"]: w.get("label") or w["workspace_id"] for w in spaces
        }
        self.options = saved.get("options", {})
        self.worktrees = {}
        primary = {}
        for space in spaces:
            tree = space.get("worktree")
            if tree:
                target = self.worktrees if tree["is_linked_worktree"] else primary
                target[space["workspace_id"]] = tree["repo_key"]
        roots = {repo: key for key, repo in primary.items()}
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
            elif self.worktrees.get(key) in roots:
                self.owners[key] = roots[self.worktrees[key]]
        self.order = [
            key for key in dict.fromkeys([*previous, *self.ids]) if key in architects
        ]
        self.colors = {
            key: value
            for key, value in saved.get("colors", {}).items()
            if key in architects and value in sidebar_colors.SWATCHES
        }
        self.chosen = self.colors.keys() & saved.get("chosen_colors", self.colors)
        sidebar_colors.assign_colors(self.order, self.colors, self.pinned)
        self.reset_edits()

    def reset_edits(self):
        self.initial_order = self.order.copy()
        self.initial_options = self.options.copy()
        self.initial_colors = self.colors.copy()
        self.color_edits = {}

    def choose_colors(self, edits):
        self.color_edits.update({k: v for k, v in edits.items() if k in self.colors})
        selected = set(self.color_edits.values())
        self.colors = {
            key: value
            for key, value in self.initial_colors.items()
            if key in self.chosen or value not in selected
        }
        self.colors.update(self.color_edits)
        self.chosen.update(self.color_edits)
        sidebar_colors.assign_colors(self.order, self.colors, self.pinned)

    def merge(self, edited):
        for key, value in edited.options.items():
            if value != edited.initial_options.get(key):
                self.options[key] = value
        if edited.order != edited.initial_order:
            self.order = [key for key in edited.order if key in self.order] + [
                key for key in self.order if key not in edited.order
            ]
        if edited.color_edits:
            self.choose_colors(edited.color_edits)
        self.reset_edits()

    def state(self):
        return dict(
            order=self.order,
            pinned=self.pinned,
            owners=self.owners,
            options=self.options,
            colors=self.colors,
            chosen_colors=sorted(self.chosen),
        )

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


def read_state(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def load(path):
    return Groups(call("session.snapshot")["snapshot"], read_state(path))


def apply(step=0, edited=None):
    path = order_path()
    automatic = not step and edited is None
    with path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if automatic else 0))
        except BlockingIOError:
            return
        groups = load(path)
        if edited is not None:
            groups.merge(edited)
        if step and not groups.shift(step):
            return
        call("agent.view.set", **VIEW)
        try:
            save(groups, path)
            return groups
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


_recovery = None


def watch_pass():
    global _recovery
    if not os.environ.get("HERDR_SOCKET_PATH") or (_recovery and _recovery.is_alive()):
        return
    import sidebar

    _recovery = threading.Thread(target=sidebar.recover, daemon=True)
    try:
        _recovery.start()
    except RuntimeError:
        _recovery = None


if __name__ == "__main__":
    apply(step={"up": -1, "down": 1, "apply": 0}[sys.argv[1]])
