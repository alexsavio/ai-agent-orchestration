"""Local quota readings and the closed-session usage ledger."""

import csv
import json
import math
from pathlib import Path

FRESH_S = 6 * 3600


class LedgerUnreadable(Exception):
    """The usage ledger could not be read or parsed."""


def mapping(value):
    return value if isinstance(value, dict) else {}


def array(value):
    return value if isinstance(value, list) else []


def number(value):
    return type(value) is int or isinstance(value, float) and math.isfinite(value)


def quota_sample(usage_dir, now, prefix="seven_day"):
    """The highest usage in the newest quota window sampled in the last six hours."""
    latest = None
    for path in Path(usage_dir).glob("*.usage"):
        try:
            mtime = path.stat().st_mtime
            if not 0 <= now - mtime <= FRESH_S:
                continue
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and number(data.get(prefix + "_pct")):
            resets = data.get(prefix + "_resets_at")
            sample = (
                resets if number(resets) else -math.inf,
                data[prefix + "_pct"],
                mtime,
            )
            if latest is None or sample > latest:
                latest = sample
    return latest


def cost_of(text):
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def ledger_sessions(ledger):
    """The last ledger row for each session."""
    last = {}
    try:
        with open(ledger, newline="", errors="replace") as handle:
            for row in csv.DictReader(handle, delimiter="\t", quoting=csv.QUOTE_NONE):
                session = row.get("session_id")
                if session and row.get("closed_at") != "closed_at":
                    last[session] = row
    except FileNotFoundError:
        return None
    except (OSError, csv.Error) as error:
        raise LedgerUnreadable from error
    return last.values()
