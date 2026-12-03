"""Read the quota, cost and live worker records for the AI usage popup."""

import heapq
import json
import os
import select
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from usage_records import (
    FRESH_S,
    LedgerUnreadable,
    array,
    cost_of,
    ledger_sessions,
    mapping,
    number,
    quota_sample,
)

WEEK = 7 * 86400
FIVE_HOURS = 5 * 3600
OUTPUT_MAX = 1024 * 1024
PROBE_TIMEOUT = 6
TAIL_BYTES = 256 * 1024
ROLLOUTS_MAX = 48
PROVIDERS = {"claude": "Claude", "codex": "Codex", "gemini": "Gemini"}
OVERVIEW = {
    "claude": ("Weekly",),
    "codex": ("Weekly",),
    "gemini": ("5-hour", "Weekly"),
}
AGY_USAGE = ("agy", "-p", "/usage", "--output-format", "json")


@dataclass(frozen=True)
class Window:
    label: str
    used: float | None = None
    reset: float | None = None
    duration: float | None = None
    observed: float | None = None
    bucket_id: str | None = None
    quota_group: str | None = None


@dataclass
class Snapshot:
    limits: dict = field(default_factory=dict)
    costs: list | None = None
    workers: list | None = None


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


def epoch(value):
    if number(value):
        return value if 0 < value < 253402300799 else None
    try:
        stamp = datetime.fromisoformat(value)
        return epoch(stamp.timestamp()) if stamp.tzinfo is not None else None
    except (OverflowError, ValueError, TypeError):
        return None


def window(label, used, reset, duration, observed, *, bucket_id=None, quota_group=None):
    used = used if number(used) and 0 <= used <= 100 else None
    return Window(label, used, epoch(reset), duration, observed, bucket_id, quota_group)


def claude_limits(home, now):
    directory = home / ".claude/context-usage"
    limits = []
    for label, prefix, duration in (
        ("5-hour", "five_hour", FIVE_HOURS),
        ("Weekly", "seven_day", WEEK),
        ("Gateway spend", "spend_limit", None),
    ):
        sample = quota_sample(directory, now, prefix)
        if sample:
            reset, used, observed = sample
            limits.append(window(label, used, reset, duration, observed))
        elif prefix == "seven_day":
            limits.append(Window(label))
    return limits


def read_chunks(proc, deadline, cancelled):
    size = 0
    fd = proc.stdout.fileno()
    while True:
        remaining = deadline - time.monotonic()
        if cancelled() or remaining <= 0:
            raise TimeoutError
        if not select.select([fd], [], [], min(0.2, remaining))[0]:
            continue
        chunk = os.read(fd, min(65536, OUTPUT_MAX + 1 - size))
        if not chunk:
            return
        size += len(chunk)
        if size > OUTPUT_MAX:
            raise ValueError("quota output exceeded limit")
        yield chunk


def stop_child(proc):
    if proc.poll() is None:
        proc.kill()


def json_command(args, cancelled, **kwargs):
    if cancelled():
        return None
    deadline = time.monotonic() + PROBE_TIMEOUT
    try:
        with subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **kwargs,
        ) as proc:
            try:
                raw = b"".join(read_chunks(proc, deadline, cancelled))
                if proc.wait(timeout=max(0, deadline - time.monotonic())) == 0:
                    return json.loads(raw)
            finally:
                stop_child(proc)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def codex_rpc(cancelled):
    if cancelled():
        return {}
    deadline = time.monotonic() + PROBE_TIMEOUT
    try:
        with subprocess.Popen(
            ["codex", "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc:

            def send(**message):
                proc.stdin.write(
                    json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n"
                )
                proc.stdin.flush()

            try:
                send(
                    id=1,
                    method="initialize",
                    params={"clientInfo": {"name": "orch-usage", "version": "1"}},
                )
                pending = b""
                for chunk in read_chunks(proc, deadline, cancelled):
                    *lines, pending = (pending + chunk).split(b"\n")
                    for line in lines:
                        reply = mapping(json.loads(line))
                        if reply.get("id") == 1:
                            if "result" not in reply:
                                return {}
                            send(method="initialized")
                            send(id=2, method="account/rateLimits/read")
                        elif reply.get("id") == 2:
                            return mapping(reply.get("result"))
            finally:
                stop_child(proc)
    except (OSError, ValueError):
        pass
    return {}


def codex_windows(bucket, observed, limit_id, *, rollout=False):
    name = bucket.get("limit_name" if rollout else "limitName") or limit_id
    prefix = "" if limit_id == "codex" else f"{name} "
    limits = []
    for key in ("primary", "secondary"):
        entry = mapping(bucket.get(key))
        minutes = entry.get("window_minutes" if rollout else "windowDurationMins")
        if not number(minutes) or not 0 < minutes <= 525600:
            continue
        label = {300: "5-hour", 10080: "Weekly"}.get(minutes, f"{minutes:g}-minute")
        limits.append(
            window(
                prefix + label,
                entry.get("used_percent" if rollout else "usedPercent"),
                entry.get("resets_at" if rollout else "resetsAt"),
                minutes * 60,
                observed,
                bucket_id=None if limit_id == "codex" else limit_id,
            )
        )
    return limits


def indexed_rollouts(codex_home, cutoff):
    uri = (codex_home / "state_5.sqlite").absolute().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as conn:
            conn.set_progress_handler(lambda: 1, 1_000_000)
            return {
                Path(path)
                for (path,) in conn.execute(
                    "SELECT rollout_path FROM threads WHERE archived = 0 AND updated_at >= ? "
                    "ORDER BY updated_at DESC LIMIT ?",
                    (cutoff, ROLLOUTS_MAX),
                )
                if path
            }
    except sqlite3.Error:
        return set()


def recent_rollouts(codex_home, now):
    current = datetime.fromtimestamp(now, timezone.utc)
    cutoff = now - FRESH_S
    store = (codex_home / "sessions").absolute()
    indexed = indexed_rollouts(codex_home, cutoff)

    def paths():
        yield from indexed
        dates = {
            stamp.strftime("%Y/%m/%d")
            for moment in (current, current - timedelta(seconds=FRESH_S))
            for stamp in (moment, moment.astimezone())
        }
        for day in dates:
            yield from (
                path
                for path in (store / day).glob("rollout-*.jsonl")
                if path not in indexed
            )

    def candidates():
        root = store.resolve()
        for path in paths():
            try:
                if (
                    path.resolve().is_relative_to(root)
                    and (stamp := path.stat().st_mtime) >= cutoff
                ):
                    yield stamp, path
            except (OSError, RuntimeError):
                continue

    return heapq.nlargest(ROLLOUTS_MAX, candidates())


def rollout_limits(codex_home, now):
    latest = {}
    for _, path in recent_rollouts(codex_home, now):
        try:
            with path.open("rb") as stream:
                stream.seek(0, 2)
                stream.seek(max(0, stream.tell() - TAIL_BYTES))
                rows = stream.read(TAIL_BYTES).splitlines()
        except OSError:
            continue
        for row in reversed(rows):
            if b'"rate_limits"' not in row:
                continue
            try:
                event = mapping(json.loads(row))
            except ValueError:
                continue
            payload = mapping(event.get("payload"))
            rates = mapping(payload.get("rate_limits"))
            stamp = epoch(event.get("timestamp"))
            if (
                payload.get("type") != "token_count"
                or not rates
                or stamp is None
                or not 0 <= now - stamp <= FRESH_S
            ):
                continue
            bucket = rates.get("limit_id") or "codex"
            if isinstance(bucket, str) and stamp > latest.get(bucket, (0, {}))[0]:
                latest[bucket] = stamp, rates
    return [
        limit
        for bucket, (stamp, rates) in sorted(latest.items())
        for limit in codex_windows(rates, stamp, bucket, rollout=True)
    ]


def codex_limits(codex_home, cancelled):
    result = codex_rpc(cancelled)
    observed = time.time()
    buckets = mapping(result.get("rateLimitsByLimitId"))
    if not buckets:
        buckets = {"codex": result.get("rateLimits")}
    limits = [
        limit
        for key, bucket in buckets.items()
        for limit in codex_windows(mapping(bucket), observed, key)
    ]
    if not cancelled() and not any(
        limit.label == "Weekly"
        and limit.bucket_id is None
        and limit.used is not None
        and limit.reset
        and limit.reset > observed
        for limit in limits
    ):
        fallback = {
            (limit.bucket_id, limit.duration): limit
            for limit in rollout_limits(codex_home, observed)
        }
        fallback.update(
            {
                (limit.bucket_id, limit.duration): limit
                for limit in limits
                if (limit.bucket_id, limit.duration) not in fallback
                or (limit.used is not None and limit.reset and limit.reset > observed)
            }
        )
        return list(fallback.values())
    return limits


def gemini_limits(cancelled):
    with tempfile.TemporaryDirectory(prefix="orch-agy-usage-") as directory:
        path = Path(directory)
        for launcher in ("open", "xdg-open"):
            (path / launcher).symlink_to(
                "/usr/bin/false" if Path("/usr/bin/false").exists() else "/bin/false"
            )
        report = json_command(
            AGY_USAGE,
            cancelled,
            cwd=directory,
            env={
                **os.environ,
                "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
                "BROWSER": str(path / "open"),
                "PATH": directory + os.pathsep + os.environ.get("PATH", os.defpath),
            },
        )
    return gemini_windows(report, time.time())


def gemini_windows(report, now):
    report = mapping(report)
    command = mapping(report.get("command"))
    if report.get("status") != "SUCCESS" or command.get("name") != "usage":
        return []
    limits = []
    for group in array(mapping(command.get("data")).get("groups")):
        group = mapping(group)
        name = group.get("name")
        if not isinstance(name, str) or not name:
            continue
        quota_group = None if name == "Gemini Models" else name
        for bucket in array(group.get("buckets")):
            bucket = mapping(bucket)
            cadence = bucket.get("window")
            label, duration = {
                "5h": ("5-hour", FIVE_HOURS),
                "weekly": ("Weekly", WEEK),
            }.get(str(cadence), (None, None))
            if label is None:
                continue
            remaining = bucket.get("remaining_fraction")
            used = (
                (1 - remaining) * 100
                if number(remaining) and 0 <= remaining <= 1
                else None
            )
            if quota_group is not None:
                label = f"{name} {label}"
            limits.append(
                window(
                    label,
                    used,
                    bucket.get("reset_time"),
                    duration,
                    now,
                    quota_group=quota_group,
                )
            )
    return limits


def weekly_costs(path, now):
    try:
        rows = ledger_sessions(path)
    except LedgerUnreadable:
        return None
    if rows is None:
        return None
    today = datetime.fromtimestamp(now).astimezone().date()
    monday = datetime.combine(
        today - timedelta(days=today.weekday()), datetime.min.time()
    ).timestamp()
    totals = {}
    for row in rows:
        if not (row.get("model") or "").startswith("claude-"):
            continue
        stamp = epoch(row.get("closed_at"))
        if stamp is None or not monday <= stamp <= now:
            continue
        label = row.get("workspace_label") or "unknown"
        cost = cost_of(row.get("cost_usd") or "")
        values = totals.setdefault(label, [])
        values.append(cost)
    result = []
    for label, costs in totals.items():
        known = [cost for cost in costs if cost is not None]
        result.append((label, sum(known) if known else None, len(costs) - len(known)))
    return sorted(result, key=lambda row: (-(row[1] or 0), row[0]))


def collect_limits(home, codex_home, cancelled, now):
    return {
        "claude": claude_limits(home, now),
        "codex": codex_limits(codex_home, cancelled),
        "gemini": gemini_limits(cancelled),
    }


def collect(cancelled):
    from usage_workers import live_workers

    home = Path.home()
    codex_home = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    now = time.time()
    return Snapshot(
        collect_limits(home, codex_home, cancelled, now),
        weekly_costs(home / ".claude/coordinator/usage-ledger.tsv", now),
        live_workers(
            home, codex_home, lambda args: json_command(args, cancelled), cancelled
        ),
    )
