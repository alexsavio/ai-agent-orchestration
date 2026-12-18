"""Architect order and display preferences in the settings popup."""

from collections import Counter

import agent_order
import sidebar_layout
import sidebar_rows as rows
from reminder_picker import RESET

UNSAVED = "Unsaved sidebar changes"
HINT = "↑↓ select · Shift+↑↓ move · c colour · e display · s save · r reset · ←→ tab · q close"
DISPLAY_HINT = (
    "↑↓ select · Space change · e order · s save · r reset · ←→ tab · q close"
)


def colour(name, symbol="█"):
    rgb = bytes.fromhex(rows.SWATCHES[name][1:])
    return f"\033[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m{symbol}{RESET}"


def next_value(choices, value):
    return choices[(choices.index(value) + 1) % len(choices)]


def safe(text):
    return "".join(c for c in text if c.isprintable())


def order_labels(groups):
    snapshot = groups.snapshot
    tabs = {tab["tab_id"]: tab["label"] for tab in snapshot.get("tabs", [])}
    agents = {agent["pane_id"]: agent for agent in snapshot.get("agents", [])}
    labels = {key: groups.labels[key] for key in groups.order}
    tagged = agent_order.pane_roles(snapshot["panes"])
    for pane in snapshot["panes"]:
        key = pane["workspace_id"]
        role = pane.get("tokens", {}).get("role")
        if key not in labels or role != tagged.get(key):
            continue
        agent = pane | agents.get(pane.get("pane_id"), {})
        title = rows.session_title(
            agent, tabs.get(agent.get("tab_id")), pane.get("label"), groups.labels[key]
        )
        if title and (role == "architect" or title.startswith(("Architect::", "PR::"))):
            labels[key] = title
    return labels


class SidebarTab:
    def __init__(self):
        self.groups = None
        self.dirty = False
        self.display = False
        self.index = 0

    def open(self, app):
        if self.dirty:
            app.status = UNSAVED
        else:
            self.key("r", app)

    def set_groups(self, groups):
        groups.options = rows.settings(groups.options)
        groups.reset_edits()
        self.groups = groups
        self.labels = order_labels(groups)
        self.dirty = False

    def load(self, env):
        self.index = 0
        if not env.get("HERDR_SOCKET_PATH"):
            return "Open settings in Herdr to edit the sidebar."
        self.set_groups(agent_order.load(agent_order.order_path()))
        return ""

    def save(self):
        self.set_groups(agent_order.apply(edited=self.groups))
        if sidebar_layout.configure(self.groups.options):
            agent_order.call("server.reload_config")
        if not self.display:
            self.index = min(self.index, max(0, len(self.groups.order) - 1))
        return "Order saved"

    def key(self, token, app):
        try:
            if token == "r":
                app.status = self.load(app.environ)
            elif not self.groups:
                return False
            elif token == "s":
                app.status = self.save()
            elif token == "e":
                self.display = not self.display
                self.index = 0
            elif token in ("up", "down"):
                count = len(rows.OPTIONS if self.display else self.groups.order)
                self.index = max(
                    0, min(self.index + (1 if token == "down" else -1), count - 1)
                )
            elif self.change(token):
                self.dirty = True
                app.status = UNSAVED
            else:
                return False
        except (OSError, RuntimeError, ValueError) as error:
            app.status = f"Sidebar: {error}"
        return True

    def change(self, token):
        if self.display:
            if token not in (" ", "\r", "\n"):
                return False
            key = list(rows.OPTIONS)[self.index]
            choices = rows.OPTIONS[key][1]
            values = self.groups.options
            values[key] = next_value(choices, values[key])
            return True
        if not self.groups.order:
            return False
        key = self.groups.order[self.index]
        if token == "c":
            name = next_value(list(rows.SWATCHES), rows.swatch(self.groups, key))
            self.groups.choose_colors({key: name})
            return True
        step = {"shift_up": -1, "shift_down": 1}.get(token)
        if step and agent_order.move(self.groups.order, key, step):
            self.index += step
            return True
        return False

    def band(self, key):
        if not self.groups or not self.groups.options["bands"]:
            return ""
        return colour(rows.swatch(self.groups, key)) + " "

    def body(self):
        if self.groups and self.display:
            return self.display_body()
        coordinator = (
            self.groups.pinned[0] if self.groups and self.groups.pinned else None
        )
        lines = [
            f"\033[1mArchitect order (Coordinator always first){RESET}",
            f"{self.band(coordinator)}  Coordinator",
        ]
        if not self.groups:
            return lines, 0, {}
        counts = Counter(self.groups.owners.values())
        for index, key in enumerate(self.groups.order):
            count = counts[key]
            workers = f"  {count} worker{'s' if count != 1 else ''}" if count else ""
            label = safe(self.labels[key])
            cursor = ">" if index == self.index else " "
            lines.append(f"{self.band(key)}{cursor} {index + 1}. {label}{workers}")
        if not self.groups.order:
            lines.append("No architects detected")
        lines.extend(
            [
                "",
                "Workers always sit under their architect.",
                "A new architect joins at the bottom.",
            ]
        )
        return lines, self.index + 2, {}

    def display_body(self):
        values = self.groups.options
        lines = [f"\033[1mSidebar display{RESET}"]
        for index, (key, (name, _)) in enumerate(rows.OPTIONS.items()):
            value = values[key]
            if isinstance(value, bool):
                value = "On" if value else "Off"
            lines.append(f"{'>' if self.index == index else ' '} {name:<35} {value}")
        lines.insert(
            self.index + 2, "  " + preview(values, list(rows.OPTIONS)[self.index])
        )
        return lines, self.index + 2, {}


def preview(values, key):
    if key in ("path", "branch", "extras"):
        path = {"Off": "", "Compact": "shop", "Full": "~/Projects/shop"}[values["path"]]
        return (
            " · ".join(
                filter(
                    None,
                    [
                        path,
                        "main" if values["branch"] else "",
                        "To-do 3" if values["extras"] else "",
                    ],
                )
            )
            or "Tab bar hidden"
        )
    if key in ("fresh", "stale"):
        return f"Fresh {values['fresh']} min · Idle · \033[2mFaded at {values['stale']} min{RESET}"
    mark = "✓ " if values["marks"] else ""
    agent = dict(name="Worker::Search", agent="codex")
    label = rows.row_name(agent["name"], "Docs", "Index", values)
    icon = rows.icon(agent, values["icons"])
    stripe = colour("Blue", "▎") if values["bands"] else ""
    return " · ".join(filter(None, [stripe, icon, mark + label]))
