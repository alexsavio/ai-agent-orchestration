#!/usr/bin/env python3
"""Show AI usage in a terminal or a Herdr popup."""

import os
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "watchers"))
sys.path.insert(0, str(ROOT.parent / "lib"))

import popup_terminal  # noqa: E402
import todo_popup  # noqa: E402
import usage_data as data  # noqa: E402
from popup_terminal import ESCAPES, fit, split_input  # noqa: E402
from reminder_picker import RESET, SGR, cells  # noqa: E402

TABS = ("Overview", *data.PROVIDERS.values())
REFRESH_INTERVAL = 120
VALUE_COLUMN = 13
PERCENT_WIDTH = len("100.0% left")
PALETTE = {
    "claude": "\033[38;2;184;87;58m",
    "codex": "\033[38;2;0;125;139m",
    "gemini": "\033[38;2;56;128;74m",
    "good": "\033[38;2;56;128;74m",
    "tight": "\033[38;2;151;110;16m",
    "short": "\033[38;2;202;67;63m",
    "secondary": "\033[38;2;117;117;117m",
    "divider": "\033[2m",
    "active": "\033[1;7m",
    "heading": "\033[1m",
}
ARROWS = {
    f"\x1b{lead}{key}": name
    for lead in ("[", "O")
    for key, name in zip("ABCD", ("up", "down", "right", "left"))
}


def style(text, shade, color):
    return PALETTE[shade] + text + RESET if color else text


def clean(value):
    return "".join(char if char.isprintable() else "�" for char in str(value))


def pace(window, now):
    if (
        window.used is None
        or window.reset is None
        or window.reset <= now
        or window.duration is None
        or window.observed is None
    ):
        return "unknown", None
    if window.used >= 100:
        return "short", 0
    elapsed = window.observed - (window.reset - window.duration)
    if elapsed <= 0:
        return "unknown", None
    if not window.used:
        return "good", None
    rate = window.used / elapsed
    depletion = window.observed + (100 - window.used) / rate
    if depletion < window.reset:
        return "short", max(0, depletion - now)
    if (depletion - window.reset) * rate <= 10:
        return "tight", depletion - now
    return "good", depletion - now


def duration(seconds):
    minutes = max(int(seconds // 60), 0)
    if not minutes:
        return "<1m"
    days, short = divmod(minutes, 24 * 60)
    hours, minutes = divmod(short, 60)
    parts = [
        f"{value}{unit}"
        for value, unit in ((days, "d"), (hours, "h"), (minutes, "m"))
        if value
    ]
    return " ".join(parts[:2])


def limit_lines(window, now, provider, color, overview=False):
    label = f"  {clean(window.label)}"
    label_width = cells(label)
    lines = []
    indent = " " * VALUE_COLUMN
    if label_width >= VALUE_COLUMN:
        lines.append(label)
        prefix = indent
    else:
        prefix = label + " " * (VALUE_COLUMN - label_width)
    if window.reset is not None and window.reset <= now:
        return [*lines, f"{prefix}unknown"]
    reset_text = "reset unknown"
    if window.reset is not None:
        reset_text = (
            "resets in " + duration(window.reset - now)
            if overview
            else "resets "
            + datetime.fromtimestamp(window.reset).strftime("%a %d %b %H:%M")
        )
    reset = style(reset_text, "secondary", color)
    if window.used is None:
        return [*lines, f"{prefix}unknown  {reset}"]
    status, time_left = pace(window, now)
    left = 100 - window.used
    width = 20
    filled = round(width * left / 100)
    tick = None
    if status == "short":
        tick = min(width - 1, int(width * time_left / (window.reset - now)))
    bar = "".join(
        style("▎", "short", color)
        if i == tick
        else style("█", provider, color)
        if i < filled
        else style("░", "secondary", color)
        for i in range(width)
    )
    message = {
        "good": "lasts until reset",
        "tight": "tight · lasts until reset",
        "short": f"runs out in {duration(time_left)}"
        if time_left
        else "at this pace, already out",
        "unknown": "pace unknown",
    }[status]
    reading = style(message, "secondary" if status == "unknown" else status, color)
    percentage = f"{left:.1f}% left"
    return [
        *lines,
        f"{prefix}{percentage:<{PERCENT_WIDTH}}  {bar}  {reset}",
        f"{indent}{reading}",
    ]


def limits_for(snapshot, provider, overview):
    available = snapshot.limits.get(provider, [])
    wanted = data.OVERVIEW[provider]
    index = {window.label: window for window in available}
    if overview:
        return [index.get(label, data.Window(label)) for label in wanted]
    return available + [data.Window(label) for label in wanted if label not in index]


def refresh_limits(current, previous):
    def identity(window):
        return (window.bucket_id, window.duration) if window.bucket_id else window.label

    limits = current.limits.copy()
    for provider, windows in previous.limits.items():
        reported = limits.get(provider, [])
        seen = {identity(window) for window in reported}
        limits[provider] = reported + [
            replace(window, used=None, reset=None, observed=None)
            for window in windows
            if identity(window) not in seen
        ]
    if gemini := limits.get("gemini"):
        visible_groups = {
            window.quota_group
            for window in gemini
            if window.used != 0 or window.reset is not None
        }
        limits["gemini"] = [
            window
            for window in gemini
            if window.quota_group is None or window.quota_group in visible_groups
        ]
    return replace(current, limits=limits)


def cost_rows(costs, width):
    amounts = [
        f"${cost:,.2f}" if cost is not None else "unknown" for _, cost, _ in costs
    ]
    amount_width = max(map(len, amounts))
    number_width = min(width, amount_width) - 1
    amounts = [
        "$" + amount[1:].rjust(number_width) if amount.startswith("$") else amount
        for amount in amounts
    ]
    indent = " " * min(3, max(0, width - amount_width - 3))
    name_width = width - len(indent) - 2 - amount_width
    if name_width < 1:
        for amount in amounts:
            yield amount.rjust(width) if len(amount) <= width else "…"
        return
    labels = []
    for label, cost, missing in costs:
        label = clean(label)
        note = f" ({missing} unpriced)" if cost is not None and missing else ""
        if len(note) >= name_width:
            note = ""
        label_width = name_width - len(note)
        if cells(label) > label_width:
            label = fit(label, label_width - 1).removesuffix(RESET).rstrip() + "…"
        labels.append(label + note)
    column_width = max(map(cells, labels))
    for label, amount in zip(labels, amounts):
        padding = " " * (column_width - cells(label) + 2)
        yield f"{indent}{label}{padding}{amount:>{amount_width}}"


def content(snapshot, tab, now, color, width):
    overview = tab == 0
    providers = list(data.PROVIDERS) if overview else [list(data.PROVIDERS)[tab - 1]]
    lines = []
    for provider in providers:
        workers = [
            worker for worker in snapshot.workers or [] if worker.provider == provider
        ]
        limits = limits_for(snapshot, provider, overview)
        if overview:
            stamp = max(
                (limit.observed for limit in limits if limit.observed is not None),
                default=None,
            )
            age = (
                "  "
                + style("updated " + duration(now - stamp) + " ago", "secondary", color)
                if stamp is not None
                else ""
            )
            lines.append(" " + style(data.PROVIDERS[provider], provider, color) + age)
        for limit in limits:
            lines.extend(limit_lines(limit, now, provider, color, overview))
        if overview:
            counts = Counter(
                clean(worker.model or "unknown model") for worker in workers
            )
            by_model = ", ".join(
                f"{count} {name}" for name, count in sorted(counts.items())
            )
            count = "unknown" if snapshot.workers is None else f"{len(workers)} running"
            models = "  " + style(by_model, "secondary", color) if by_model else ""
            divider = (
                style("─" * width, "divider", color)
                if provider != providers[-1]
                else ""
            )
            lines.extend([f"  {'Workers':<{VALUE_COLUMN - 2}}{count}{models}", divider])
            continue
        lines.extend(
            [
                "",
                " "
                + style(
                    "Cumulative costs of sessions closed this week", "heading", color
                ),
            ]
        )
        costs = snapshot.costs if provider == "claude" else None
        if costs:
            lines.extend(cost_rows(costs, width))
        else:
            lines.append("   unknown" if costs is None else "   No closed sessions")
        lines.extend(["", " " + style("Running now", "heading", color)])
        if not workers:
            lines.append("   unknown" if snapshot.workers is None else "   No workers")
        for worker in workers:
            tokens = f"{worker.tokens:,}" if worker.tokens is not None else "unknown"
            lines.append(
                f"   {clean(worker.workspace)}  {clean(worker.name)}  {clean(worker.model or 'unknown model')}  {tokens} tokens"
            )
    return lines


class App:
    def __init__(self, out, refresh, size, environ):
        self.out, self.refresh, self.size = out, refresh, size
        self.color = not environ.get("NO_COLOR")
        self.buf = ""
        self.closing = False
        self.tab = self.scroll = 0
        self.snapshot = data.Snapshot()
        self.pending = None
        self.refresh_requested = True
        self.next_refresh = 0
        self.previous = ""

    def tick(self):
        if self.closing:
            return
        now = time.monotonic()
        if self.pending is None and (
            self.refresh_requested or now >= self.next_refresh
        ):
            self.pending = self.refresh()
            self.refresh_requested = False
            self.next_refresh = now + REFRESH_INTERVAL
        if self.pending is not None and self.pending.done():
            self.snapshot = refresh_limits(self.pending.result(), self.snapshot)
            self.pending = None
        self.draw()

    def feed(self, text):
        keys, self.buf = split_input(self.buf + text)
        for key in keys:
            if key in ESCAPES or key in ("q", "\x03"):
                self.closing = True
                break
            arrow = ARROWS.get(key)
            if arrow in ("left", "right"):
                self.tab = (self.tab + (1 if arrow == "right" else -1)) % len(TABS)
                self.scroll = 0
            elif key in ("1", "2", "3", "4"):
                self.tab = int(key) - 1
                self.scroll = 0
            elif arrow in ("up", "down"):
                self.scroll = max(0, self.scroll + (1 if arrow == "down" else -1))
            elif key == "r" and self.pending is None:
                self.refresh_requested = True

    def lone_escape(self):
        if self.buf == "\x1b":
            self.closing = True

    def draw(self):
        width, height = self.size()
        hint = "←→/1–4 tab · ↑↓ scroll · r refresh · q close"
        title = (
            " "
            + style("AI usage", "heading", self.color)
            + "   "
            + style(hint, "secondary", self.color)
        )
        tabs = []
        for idx, tab in enumerate(TABS):
            if idx == self.tab:
                tabs.append(style(f"[{tab}]", "active", self.color))
            else:
                shade = list(data.PROVIDERS)[idx - 1] if idx else "secondary"
                tabs.append(style(f" {tab} ", shade, self.color))
        divider = style("─" * width, "secondary", self.color)
        body = content(self.snapshot, self.tab, time.time(), self.color, width)
        if self.pending is not None:
            body.insert(0, " Refreshing…")
        room = max(0, height - 3)
        self.scroll = min(self.scroll, max(0, len(body) - room))
        lines = [
            title,
            " " + " ".join(tabs),
            divider,
            *body[self.scroll : self.scroll + room],
        ]
        rows = "\r\n".join(fit(line, width) for line in lines[:height])
        if not self.color:
            rows = SGR.sub("", rows)
        if rows != self.previous:
            self.out.write("\033[H\033[2J" + rows)
            self.out.flush()
            self.previous = rows


def stop(*_):
    sys.exit(143)


def main():
    todo_popup.configure(
        __file__,
        "combinaut.usage",
        "ORCH_USAGE_POPUP_TOKEN",
        "usage-popup",
        "AI usage popup",
    )
    if "--open-popup" in sys.argv[1:]:
        return todo_popup.open_popup(keep_existing=True)
    stop_refresh = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:

        def refresh():
            return pool.submit(data.collect, stop_refresh.is_set)

        try:
            popup_terminal.serve(
                lambda out: App(out, refresh, os.get_terminal_size, os.environ),
                "--popup" in sys.argv[1:],
                stop,
            )
        finally:
            stop_refresh.set()


if __name__ == "__main__":
    sys.exit(main())
