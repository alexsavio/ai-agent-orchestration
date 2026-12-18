"""Lifecycle marks and inactivity tiers for one Herdr session."""

from dataclasses import dataclass

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
MARKS = {
    "done": "✓",
    "blocked": "?",
    "unknown": "◌",
}
FRAME_SECONDS = 0.2


@dataclass
class Activity:
    changed: float
    status: str = "unknown"
    seen: bool = False
    completion: int | None = None

    def update(self, agent, now, options):
        current = agent["agent_status"]
        completion = agent.get("completion_seq")
        if completion and completion != self.completion and current in ("idle", "done"):
            self.status = "done"
            self.changed = now
            self.seen = False
        self.completion = completion
        if current == "working":
            self.changed = now
            self.seen = False
            self.status = current
        elif current == "blocked":
            self.status = "blocked"
        elif (
            self.status == "blocked"
            and options["hold_question"]
            and current in ("idle", "unknown")
        ):
            return "blocked"
        elif self.status == "working" and current == "idle":
            if now - self.changed < options["grace"]:
                return "working"
            self.status = "done"
            self.changed = now
        elif current == "done" and self.status != "done":
            self.status = "done"
            self.changed = now
        elif self.status != "done":
            self.status = current

        if self.status == "done":
            self.seen |= agent.get("focused", False)
            hold = options["hold_done"]
            if not self.seen and (hold == "until seen" or now - self.changed < hold):
                return "done"
        elif self.status != "idle":
            return self.status
        elapsed = (now - self.changed) / 60
        if elapsed < options["fresh"]:
            return "fresh"
        return "stale" if elapsed >= options["stale"] else "idle"


def mark(status, now, options):
    if not options["marks"]:
        return ""
    if status == "working":
        step = int(now / FRAME_SECONDS) if options["animate"] else 0
        return SPINNER[step % len(SPINNER)]
    return MARKS.get(status, "")
