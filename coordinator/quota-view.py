#!/usr/bin/env python3
"""Show the current quota alert in a Herdr popup."""

import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "watchers"))
sys.path.insert(0, str(ROOT.parent / "lib"))

import popup_terminal  # noqa: E402
import quota_popup  # noqa: E402
from orch_settings import worker_avoidances  # noqa: E402
from reminder_picker import button_rows, wrap  # noqa: E402
from usage_data import PROVIDERS, duration  # noqa: E402

APPLY = ("a", "apply", "Apply until reset")
BUTTONS = (("r", "remind", "Remind in 1 hour"), ("i", "dismiss", "Ignore"))
MOUSE = re.compile(r"\x1b\[<0;(\d+);(\d+)M")


class App:
    def __init__(self, out, size, alert, respond, environ):
        self.out, self.size, self.alert, self.respond = out, size, alert, respond
        self.environ = environ
        self.buf = ""
        self.closing = False
        self.previous = None
        self.hits = []

    def suggestion(self, now):
        family = self.alert.get("suggestion")
        if family and family not in worker_avoidances(self.environ, now):
            return family
        return None

    def tick(self):
        width, height = self.size()
        width, height = width or 80, height or 24
        now = time.time()
        alert = self.alert
        if now >= alert["reset"]:
            self.closing = True
            return
        provider = PROVIDERS[alert["provider"]]
        suggestion = self.suggestion(now)
        label = "".join(char for char in alert["label"] if char.isprintable())
        rows = [
            *wrap(
                f"{provider} · {label} · {alert['left']:.1f}% left",
                width,
            ),
            "",
        ]
        remaining = alert["remaining"] - (now - alert["at"])
        projection = (
            f"At this pace, runs out in {duration(remaining)}."
            if remaining > 0
            else "At this pace, already out."
        )
        rows.extend(
            wrap(f"{projection} Resets in {duration(alert['reset'] - now)}.", width)
        )
        if suggestion:
            reset = datetime.fromtimestamp(alert["reset"]).strftime("%a %H:%M")
            rows.extend(
                wrap(
                    f"Suggestion: new workers use {PROVIDERS[suggestion]} instead of "
                    f"{provider} until {provider} resets ({reset}).",
                    width,
                )
            )
        rows.append("")
        buttons = (APPLY, *BUTTONS) if suggestion else BUTTONS
        controls, spans = button_rows(width, True, True, buttons)
        rows = rows[: max(0, height - len(controls))]
        self.hits = [
            (len(rows) + row + 1, first, last, action)
            for row, first, last, action in spans
            if len(rows) + row < height
        ]
        frame = "\033[H\033[2J" + "\r\n".join(
            popup_terminal.fit(row, width) for row in (rows + controls)[:height]
        )
        if frame != self.previous:
            self.out.write(frame)
            self.out.flush()
            self.previous = frame

    def choose(self, action):
        self.closing = self.respond(action)

    def feed(self, text):
        keys, self.buf = popup_terminal.split_input(self.buf + text)
        for key in keys:
            if key in ("i", "\x03", *popup_terminal.ESCAPES):
                self.choose("dismiss")
            elif key == "a" and self.suggestion(time.time()):
                self.choose("apply")
            elif key == "r":
                self.choose("remind")
            elif match := MOUSE.fullmatch(key):
                x, y = map(int, match.groups())
                for row, first, last, action in self.hits:
                    if row == y and first <= x <= last:
                        self.choose(action)
                        break
            if self.closing:
                return

    def lone_escape(self):
        if self.buf == "\x1b":
            self.choose("dismiss")


def stop(*_):
    sys.exit(143)


def main():
    env = dict(os.environ)
    alert = quota_popup.current_alert(env)
    if not alert or alert["reset"] <= time.time():
        return
    quota_popup.configure_popup()

    def make_app(out):
        app = App(
            out,
            os.get_terminal_size,
            alert,
            lambda action: quota_popup.respond(env, alert, action),
            env,
        )
        app.closing = not quota_popup.claim_alert(env, alert)
        return app

    popup_terminal.serve(make_app, "--popup" in sys.argv[1:], stop)


if __name__ == "__main__":
    main()
