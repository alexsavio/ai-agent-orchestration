#!/usr/bin/env python3
"""Popup showing available orchestrator, model and tool updates."""

import os
import re
import shlex
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "watchers"))
sys.path.insert(0, str(ROOT.parent / "lib"))
import doctor_tab  # noqa: E402
import orch_settings  # noqa: E402
import popup_terminal  # noqa: E402
import todo_popup  # noqa: E402
import update_check  # noqa: E402
import update_popup  # noqa: E402
from popup_terminal import ESCAPES, fit, split_input  # noqa: E402
from reminder_picker import (  # noqa: E402
    PICK_KEYS,
    RESET,
    TYPE_HINT,
    button_rows,
    edit_entry,
    entry_event,
    picker_lines,
    remind_until,
    wrap,
)

HEADING = "New version:"
POPUP_UPDATED = "Updated."
BROKEN_FILE = "Fix the settings file first."
CHECKING_ADVISOR = "Checking model and tool updates..."
ENTRY_MAX = 16
REFRESH_S = 3
BUTTONS = (
    ("u", "update", "Update now"),
    ("r", "remind", "Remind"),
    ("Esc", "later", "Later"),
)
OFFER_HINT = "u update now · r remind · Esc later"
PICK_HINT = "1-5 remind · t type · Esc back"
CLOSE_HINT = "Esc/q close"
ARROW = re.compile(r"\x1b[\[O]([AB])")
MOUSE = re.compile(r"\x1b\[<0;(\d+);(\d+)M")
DEMO_SHA = "demo-upstream-sha"
DEMO_LINES = [
    "New version: 7 new changes",
    "",
    "- feat: diagnose orchestrator health from the CLI and settings popup",
    "- fix(settings): lock and bound the popup's update",
    "- feat(settings): add update tab to the settings popup",
    "- fix(watchers): wait for exiting capture after timeout",
    "- docs(settings): clarify full-key settings search",
    "and 2 more",
]
DEMO_ADVISOR = {
    "models": [
        "models.architect: claude-opus-5-5 → claude-opus-5-6 (newer listed generation in the same tier)"
    ],
    "tools": [
        {
            "tool": "codex",
            "message": "0.9.0 → 0.10.0",
            "command": ["brew", "upgrade", "--cask", "codex"],
        },
        {
            "tool": "herdr",
            "message": "0.9.1 → 0.9.2",
            "command": ["herdr", "update", "--handoff"],
        },
    ],
}


def clean(text):
    return "".join(c if c.isprintable() else "" for c in str(text))


class DemoUpdater:
    """In-memory updater for live preview without touching repositories or installers."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lines = list(DEMO_LINES)
        self.offer = True
        self.update_sha = DEMO_SHA
        self.ran = False
        self.started_at = None
        self.with_tools = False

    def close(self):
        pass

    def busy(self):
        return self.started_at is not None

    def seed(self, _repo, environ=None):
        return True

    def check(self, _repo):
        pass

    def update(
        self, _repo, commands=None, state_folder=None, notify=False, environ=None
    ):
        if not self.offer:
            return
        self.offer, self.ran = False, True
        self.with_tools = bool(commands)
        self.started_at = self.clock()
        self.lines = [update_check.PULLING]

    def poll(self):
        if self.started_at is None:
            return
        elapsed = self.clock() - self.started_at
        if elapsed < 0.5:
            self.lines = [update_check.PULLING]
        elif elapsed < 1.0:
            self.lines = [update_check.INSTALLING]
        elif self.with_tools and elapsed < 1.5:
            self.lines = [update_check.UPDATING_TOOLS]
        else:
            self.started_at = None
            self.lines = [POPUP_UPDATED]


class App:
    """Screen state for the update popup, driven by feed(), lone_escape() and tick()."""

    def __init__(
        self,
        environ,
        out,
        size,
        updates=None,
        advisor=None,
        doctor_fn=update_popup.doctor_advice,
        clock=time.time,
    ):
        self.environ, self.out, self.size = dict(environ), out, size
        self.clock, self.doctor_fn = clock, doctor_fn
        self.updates = updates or update_check.Updater(
            heading=HEADING,
            tail="",
            shown=update_check.POPUP_SHOWN,
            updated=POPUP_UPDATED,
        )
        self.doctor_runs = update_check.Runs()
        self.doctor_thread, self.doctor_found, self.check_found = None, None, None
        self.check_token = None
        self.checked_clone, self.offered_clone = None, None
        self.pending_update = False
        self.fixed_advisor = advisor
        self.advisor = (
            dict(advisor) if advisor is not None else {"models": [], "tools": []}
        )
        self.advisor_loaded = advisor is not None
        self.closing = False
        self.buf, self.status, self.error = "", "", ""
        self.picker = None
        self.scroll, self.hits = 0, []
        self.values, self.path = {}, ""
        # The imported schema cannot judge a file written for newer code.
        self.code_changed = update_check.file_watch(orch_settings.__file__)
        self.outdated = False
        self.last_refresh, self.shown_size, self.shown_state = None, None, None
        self.tool_log = ""
        self.folder = doctor_tab.state_folder(self.environ)
        self.load()
        self.start_checks()
        self.render()

    def close(self):
        self.doctor_runs.close()
        self.updates.close()

    def load(self):
        values = self.values
        self.values, self.error = {}, ""
        try:
            self.path = orch_settings.config_path(self.environ)
            data = orch_settings.read_bytes(self.path)
            if data is not None:
                self.values = orch_settings.read_file(self.path, "global")
                orch_settings.check_resolves(self.path, self.path)
        except (orch_settings.ConfigError, OSError) as error:
            self.error = f"ERROR: {error}"
        if self.code_changed():
            self.outdated = True
            self.values, self.error = values, ""
            self.picker, self.pending_update, self.check_token = None, False, None
        self.last_refresh = time.monotonic()

    def clone(self):
        setting = orch_settings.BY_KEY["install.repo_path"]
        path = self.environ.get(setting.env, self.values.get(setting, setting.default))
        home = Path(self.environ.get("HOME") or Path.home())
        return str(
            Path(path).expanduser() if path else home / ".claude/ai-agent-orchestration"
        )

    def clone_unknown(self):
        setting = orch_settings.BY_KEY["install.repo_path"]
        return bool(self.error) and setting.env not in self.environ

    def start_checks(self):
        if self.outdated or self.clone_unknown():
            return
        repo = self.clone()
        self.doctor_runs.close()
        runs = update_check.Runs()
        self.doctor_runs = runs
        token = object()
        self.check_token = token
        self.checked_clone = repo
        self.offered_clone = None
        self.pending_update = False
        self.picker = None
        self.check_found = None
        self.doctor_found = None
        self.updates.offer = False
        self.updates.update_sha = ""
        self.advisor = (
            dict(self.fixed_advisor)
            if self.fixed_advisor is not None
            else {"models": [], "tools": []}
        )
        self.advisor_loaded = self.fixed_advisor is not None
        seeded = self.updates.seed(repo, environ=self.environ)
        if seeded:
            self.offered_clone = repo
            if self.updates.update_sha:
                update_popup.mark_shown(self.updates.update_sha, self.environ)
        if seeded and not self.advisor_loaded:
            cached = update_popup.cached_advice(
                self.environ, self.updates.update_sha, self.clock(), repo
            )
            if cached is not None:
                self.advisor = cached
                self.advisor_loaded = True
        if seeded and self.advisor_loaded:
            return
        if not seeded:
            self.updates.lines, self.updates.offer = [update_check.CHECKING], False

        def work():
            offer = seeded
            sha = self.updates.update_sha
            if not seeded:
                info = update_check.inspect_clone(
                    repo,
                    runs,
                    fetch=True,
                    shown=update_check.POPUP_SHOWN,
                    environ=self.environ,
                )
                lines, offer = update_check.format_status(
                    info, HEADING, "", update_check.POPUP_SHOWN
                )
                sha = info["update_sha"]
                self.check_found = (token, repo, lines, offer, sha)
            # The popup can go stale during the fetch.
            if (
                offer
                and not self.advisor_loaded
                and token is self.check_token
                and not self.code_changed()
            ):
                cached = update_popup.cached_advice(
                    self.environ, sha, self.clock(), repo
                )
                found = (
                    cached if cached is not None else self.doctor_fn(self.environ, runs)
                )
                self.doctor_found = (token, found)

        self.doctor_thread = threading.Thread(target=work, daemon=True)
        self.doctor_thread.start()

    def offered(self):
        return (
            self.updates.offer
            and self.offered_clone is not None
            and not self.pending_update
            and not self.clone_unknown()
            and not self.outdated
        )

    def tool_commands(self):
        return [
            list(item["command"])
            for item in self.advisor.get("tools", ())
            if item.get("command")
        ]

    def poll(self):
        self.updates.poll()
        if self.check_found is not None:
            token, repo, lines, offer, sha = self.check_found
            self.check_found = None
            self.check_code()
            if token is self.check_token:
                self.updates.lines, self.updates.offer = lines, offer
                self.updates.update_sha = sha if offer else ""
                self.offered_clone = repo if offer else None
                if offer and sha:
                    update_popup.mark_shown(sha, self.environ)
        if self.doctor_thread and not self.doctor_thread.is_alive():
            self.doctor_thread = None
            if self.doctor_found is not None:
                token, found = self.doctor_found
                self.doctor_found = None
                if token is self.check_token:
                    self.advisor = found
                    self.advisor_loaded = True
            else:
                self.advisor_loaded = True
            if self.pending_update:
                self.pending_update = False
                self._launch_update()
        if self.updates.ran and self.updates.lines[:1] == [update_check.UPDATING_TOOLS]:
            try:
                with (self.folder / "updates.log").open("rb") as stream:
                    stream.seek(max(0, stream.seek(0, os.SEEK_END) - 8192))
                    self.tool_log = stream.read().decode(errors="replace")
            except OSError:
                self.tool_log = ""

    def state_snapshot(self):
        return (
            list(self.updates.lines),
            self.updates.offer,
            self.offered_clone,
            self.pending_update,
            self.advisor,
            self.doctor_thread is not None,
            self.tool_log,
            self.outdated,
        )

    def _launch_update(self):
        self.load()
        if (
            self.outdated
            or self.clone_unknown()
            or not self.updates.offer
            or not self.offered_clone
            or self.clone() != self.offered_clone
        ):
            if not self.clone_unknown() and self.clone() != self.checked_clone:
                self.start_checks()
            return
        update_popup.clear_remind(self.environ)
        if self.updates.update_sha:
            update_popup.mark_shown(self.updates.update_sha, self.environ)
        self.updates.update(
            self.offered_clone,
            commands=self.tool_commands(),
            state_folder=self.folder,
            notify=True,
            environ=self.environ,
        )

    def start_update(self):
        self.load()
        if self.clone_unknown() or not self.offered():
            return
        if self.clone() != self.offered_clone:
            self.start_checks()
            return
        self.picker, self.status, self.scroll = None, "", 0
        if self.doctor_thread is not None and not self.advisor_loaded:
            self.pending_update = True
            return
        self._launch_update()

    def remind(self, until):
        update_popup.schedule_remind(self.updates.update_sha, until, self.environ)
        self.picker = None
        self.closing = True

    def later(self):
        self.pending_update = False
        if (
            not self.updates.ran
            and not self.outdated
            and self.updates.offer
            and self.offered_clone == self.checked_clone
            and self.updates.update_sha
        ):
            update_popup.dismiss(self.updates.update_sha, self.environ)
        self.closing = True

    def action(self, name):
        if name == "update":
            self.start_update()
        elif name == "remind" and self.offered():
            self.picker = {"mode": "pick", "entry": ""}
            self.status = ""
        elif name == "later":
            self.later()
        elif name == "type" and self.picker:
            self.picker["mode"] = "type"
            self.status = ""
        elif name in PICK_KEYS.values() and self.picker:
            until = remind_until(name, self.clock())
            if until is not None:
                self.remind(until)

    def check_code(self):
        """Input can arrive before the next refresh notices new code."""
        if not self.outdated and self.code_changed():
            self.load()

    def key(self, token):
        self.check_code()
        arrow = ARROW.fullmatch(token)
        if arrow:
            if not (self.picker and self.picker["mode"] == "type"):
                self.scroll = max(0, self.scroll + (1 if arrow[1] == "B" else -1))
            return
        if len(token) != 1:
            return
        if self.picker:
            if self.picker["mode"] == "type":
                event = entry_event(token)
                if not event:
                    return
                if event[0] == "submit":
                    until = remind_until(self.picker["entry"], self.clock())
                    if until is None:
                        self.status = TYPE_HINT
                    else:
                        self.remind(until)
                    return
                if event[0] == "char" and len(self.picker["entry"]) >= ENTRY_MAX:
                    return
                self.picker["entry"] = edit_entry(self.picker["entry"], *event)
                self.status = ""
            elif token in PICK_KEYS:
                self.action(PICK_KEYS[token])
            return
        if token == "u" and self.offered():
            self.start_update()
        elif token == "r" and self.offered():
            self.action("remind")
        elif token == "q":
            self.later()

    def escape(self):
        self.check_code()
        if self.picker:
            self.picker, self.status = None, ""
        else:
            self.later()

    def click(self, column, line):
        self.check_code()
        for row, first, last, name in self.hits:
            if row == line and first <= column <= last:
                self.action(name)
                return

    def feed(self, data):
        tokens, self.buf = split_input(self.buf + data)
        for token in tokens:
            clicked = MOUSE.fullmatch(token)
            if token in ESCAPES:
                self.escape()
            elif clicked:
                self.click(int(clicked[1]), int(clicked[2]))
            else:
                self.key(token)
            if self.closing:
                return
            self.render()

    def lone_escape(self):
        if self.buf == "\x1b":
            self.buf = ""
            self.escape()
            if not self.closing:
                self.render()

    def tick(self):
        size = self.size()
        stale = (
            self.last_refresh is None
            or time.monotonic() - self.last_refresh > REFRESH_S
        )
        if stale:
            self.load()
            if (
                not self.clone_unknown()
                and not self.updates.ran
                and not self.pending_update
                and self.doctor_thread is None
                and self.clone() != self.checked_clone
            ):
                self.start_checks()
        self.poll()
        snapshot = self.state_snapshot()
        if stale or size != self.shown_size or snapshot != self.shown_state:
            self.shown_size = size
            self.render()

    def body_lines(self, width):
        if self.outdated and not self.updates.ran:
            raw = [update_check.CODE_CHANGED]
        elif self.clone_unknown():
            raw = [BROKEN_FILE]
        elif self.pending_update:
            raw = [CHECKING_ADVISOR]
        else:
            raw = list(self.updates.lines)
            if self.offered():
                models = self.advisor.get("models") or []
                tools = self.advisor.get("tools") or []
                if models:
                    raw += ["", "Newer models:"]
                    raw += [f"- {entry}" for entry in models]
                if tools:
                    raw += ["", "Tool updates (included in Update now):"]
                    for item in tools:
                        raw.append(f"- {item['tool']}: {item['message']}")
                        raw.append(f"    $ {shlex.join(item['command'])}")
                if self.doctor_thread is not None and not models and not tools:
                    raw += ["", CHECKING_ADVISOR]
            elif self.tool_log and self.updates.lines[:1] == [
                update_check.UPDATING_TOOLS
            ]:
                raw += ["", *self.tool_log.splitlines()[-8:]]
        if self.outdated and self.updates.ran and not self.updates.busy():
            if raw[-1:] == [POPUP_UPDATED]:
                raw[-1] = update_check.UPDATED
            else:
                raw += ["", update_check.reopen_line(self.updates)]
        out = []
        for line in raw:
            if line == "":
                out.append("")
            elif line.startswith(f"{HEADING} "):
                out.extend(f"\033[1m{row}{RESET}" for row in wrap(clean(line), width))
            elif line in ("Newer models:", "Tool updates (included in Update now):"):
                out.extend(
                    f"\033[1;38;5;141m{row}{RESET}" for row in wrap(clean(line), width)
                )
            elif line.startswith("    "):
                out.extend(
                    "  " + row
                    for row in wrap(clean(line.lstrip()), max(1, width - 2), indent=2)
                )
            else:
                out.extend(wrap(clean(line), width))
        return out

    def controls(self, width, scrolled):
        lines, spans = [], []
        if self.offered():
            lines.append("")
            btn_lines, btn_spans = button_rows(width, True, True, BUTTONS)
            base = len(lines)
            for offset, first, last, name in btn_spans:
                spans.append((base + offset + 1, first, last, name))
            lines.extend(btn_lines)
            if self.picker:
                lines.append("")
                pick_rows, pick_spans = picker_lines(self.picker, width)
                pick_base = len(lines)
                for row_in_picker, first, last, name in pick_spans:
                    spans.append((pick_base + row_in_picker, first, last, name))
                lines.extend(pick_rows)
        lines.append("─" * width)
        if self.status:
            lines.extend(
                f"\033[38;5;214m{row}{RESET}"
                for row in wrap(clean(self.status), width)[:2]
            )
        if self.picker and self.picker["mode"] == "type":
            hint = ""
        elif self.picker:
            hint = PICK_HINT + (" · ↑↓ scroll" if scrolled else "")
        elif self.offered():
            hint = OFFER_HINT + (" · ↑↓ scroll" if scrolled else "")
        else:
            hint = CLOSE_HINT + (" · ↑↓ scroll" if scrolled else "")
        if hint:
            lines.extend(f"\033[2m{row}{RESET}" for row in wrap(hint, width)[:2])
        return lines, spans

    def render(self):
        self.poll()
        self.shown_state = self.state_snapshot()
        size = self.size()
        width, height = max(1, size.columns or 80), max(1, size.lines or 24)
        head = wrap(clean(self.error), width)[:3] if self.error else []
        body = self.body_lines(width)
        draft_controls, _ = self.controls(width, False)
        room = max(1, height - len(head) - len(draft_controls))
        scrolled = len(body) > room
        bottom, spans = self.controls(width, scrolled)
        room = max(1, height - len(head) - len(bottom))
        self.scroll = max(0, min(self.scroll, max(0, len(body) - room)))
        window = body[self.scroll : self.scroll + room]
        offset = len(head) + len(window)
        self.hits = [
            (offset + row, first, last, name) for row, first, last, name in spans
        ]
        lines = [fit(line, width) for line in head + window + bottom]
        self.out.write("\033[H\033[2J" + "\r\n".join(lines[:height]))
        self.out.flush()


def stop(*_):
    sys.exit(143)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    update_popup.configure_popup(__file__)
    if "--open-popup" in argv:
        return todo_popup.open_popup()
    popup = "--popup" in argv
    demo = "--demo" in argv
    scratch = tempfile.mkdtemp(prefix="orch-update-demo-") if demo else None
    env = dict(os.environ)
    if scratch:
        env["ORCH_UPDATE_POPUP_DIR"] = scratch
    app_holder = []

    def make_app(out):
        app = App(
            env,
            out,
            os.get_terminal_size,
            updates=DemoUpdater() if demo else None,
            advisor=DEMO_ADVISOR if demo else None,
        )
        app_holder.append(app)
        return app

    try:
        popup_terminal.serve(make_app, popup, stop, scratch=scratch)
    finally:
        for app in app_holder:
            app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
