"""Refuse an architect handoff whose initiative page or handoff was not written in the architect's current session.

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
    page = args.handoff.with_name(f"initiative_{match.group(1)}.md")
    if not page.is_file():
        print(f"REFUSE: {page} is missing")
        return 1
    if page.stat().st_mtime <= started:
        since = datetime.fromtimestamp(started).isoformat(timespec="seconds")
        print(f"REFUSE: {page.name} not touched since the session started at {since}")
        return 1
    try:
        handoff = args.handoff.read_text()
        handoff_mtime = args.handoff.stat().st_mtime
    except OSError as error:
        print(f"REFUSE: cannot read {args.handoff}: {error}")
        return 1
    if handoff_mtime <= started:
        print(f"REFUSE: {args.handoff.name} not rewritten since the session started")
        return 1
    if not big_picture_filled(handoff):
        print(
            f"REFUSE: {args.handoff.name} lacks a filled 'Big picture changes since last handoff:' line"
        )
        return 1
    print(f"OK {page.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
