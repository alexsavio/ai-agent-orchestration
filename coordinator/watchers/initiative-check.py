"""Check an architect's handoff and initiative page for freshness and a marked plan step.

Usage: initiative-check.py --handoff <memory>/handoff_<name>.md --architect <session name>
Exit 0 OK, 1 refused (one REFUSE line on stdout), 2 usage or no live session."""

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

BIG_PICTURE = re.compile(
    r"^\W*Big picture changes since last handoff[*_`]*:(.*)$", re.M
)
MARKUP = " \t*_`"
PLACEHOLDER = "<what changed in `initiative_<initiative>.md`, or none>"
SECTION = re.compile(r"^ {0,3}(#{1,2})[ \t]+(.*?)\s*$")
SECTION_NAME = re.compile(r"^(the plan|current stage|log)\b", re.IGNORECASE)
STEP_NUMBER = r"[0-9]{1,9}[a-zA-Z]?"
ACTIVE_STEP = re.compile(
    rf"^ {{0,3}}(?:{STEP_NUMBER}[.)][ \t]+|\|?[ \t]*{STEP_NUMBER}[ \t]*\|)"
    r"(?:.*[ \t|])?[*_`]*<- WE ARE HERE[*_`]*(?=[ \t|]|$)"
)
DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
TIME = r"[0-9]{2}:[0-9]{2}"
STAGE_STAMP = re.compile(
    rf"^ {{0,3}}(?:[-*+][ \t]+)?[*_]*({DATE} {TIME})(?=[ \t:*_]|$)"
)
LOG_STAMP = re.compile(rf"^- ({DATE}(?: {TIME})?)(?=\s|:|$)")


def big_picture_filled(text):
    values = (m.group(1).strip(MARKUP) for m in BIG_PICTURE.finditer(text))
    return any(value and value != PLACEHOLDER for value in values)


def alive(pid):
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError, OverflowError):
        return False
    return True


def session_start(name):
    starts = []
    for path in (Path.home() / ".claude/sessions").glob("*.json"):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if (
            isinstance(data, dict)
            and data.get("name") == name
            and alive(data.get("pid"))
        ):
            starts.append(data.get("startedAt"))
    starts = [s for s in starts if isinstance(s, (int, float))]
    return max(starts) / 1000 if starts else None


def line_stamp(pattern, line):
    match = pattern.match(line)
    if match:
        try:
            return datetime.fromisoformat(match.group(1))
        except ValueError:
            pass
    return None


def page_refusal(text, since):
    section = ""
    has_plan = False
    active_step = False
    stage_line = ""
    log_stamps = []
    for line in text.splitlines():
        heading = SECTION.match(line)
        if heading:
            level, title = heading.groups()
            name = SECTION_NAME.match(title) if level == "##" else None
            section = name.group().lower() if name else ""
            has_plan = has_plan or section == "the plan"
        elif section == "the plan" and ACTIVE_STEP.match(line):
            active_step = True
        elif section == "current stage" and not stage_line and line.strip():
            stage_line = line
        elif section == "log":
            stamp = line_stamp(LOG_STAMP, line)
            if stamp is not None:
                log_stamps.append(stamp)

    stage = line_stamp(STAGE_STAMP, stage_line)
    if stage is None:
        return "Current stage must start with a YYYY-MM-DD HH:MM timestamp"
    session_minute = since.replace(second=0, microsecond=0)
    if stage < session_minute:
        return f"Current stage is older than the session start minute at {session_minute:%Y-%m-%d %H:%M}"
    if log_stamps and stage < max(log_stamps):
        return "Current stage is older than the newest Log entry"
    if not has_plan:
        return "is missing the '## The plan' section"
    if not active_step:
        return "'## The plan' must mark a numbered step with <- WE ARE HERE"
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--handoff", required=True, type=Path)
    parser.add_argument("--architect", required=True)
    args = parser.parse_args()
    match = re.fullmatch(r"handoff_(.+)\.md", args.handoff.name)
    if not match:
        print("--handoff must be named handoff_<initiative>.md", file=sys.stderr)
        return 2
    started = session_start(args.architect)
    if started is None:
        print(f"no live Claude session named {args.architect}", file=sys.stderr)
        return 2
    handoff_path = args.handoff.absolute()
    page = handoff_path.with_name(f"initiative_{match.group(1)}.md")
    if not page.is_file():
        print(f"REFUSE: {page} is missing")
        return 1
    since = datetime.fromtimestamp(started)
    if page.stat().st_mtime <= started:
        print(
            f"REFUSE: {page} not touched since the session started at {since.isoformat(timespec='seconds')}"
        )
        return 1
    try:
        handoff = handoff_path.read_text()
        handoff_mtime = handoff_path.stat().st_mtime
    except OSError as error:
        print(f"REFUSE: {page}: cannot read {handoff_path}: {error}")
        return 1
    if handoff_mtime <= started:
        print(
            f"REFUSE: {page}: {handoff_path.name} not rewritten since the session started"
        )
        return 1
    if not big_picture_filled(handoff):
        print(
            f"REFUSE: {page}: {handoff_path.name} lacks a filled 'Big picture changes since last handoff:' line"
        )
        return 1
    try:
        page_text = page.read_text()
    except (OSError, UnicodeError) as error:
        print(f"REFUSE: cannot read {page}: {error}")
        return 1
    refusal = page_refusal(page_text, since)
    if refusal:
        print(f"REFUSE: {page} {refusal}")
        return 1
    print(f"OK {page.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
