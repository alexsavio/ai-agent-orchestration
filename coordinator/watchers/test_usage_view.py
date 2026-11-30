import importlib.util
import io
import json
import os
import re
import sqlite3
import tempfile
import time
import uuid
from concurrent.futures import Future
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_support import IsolatedTestCase

from reminder_picker import SGR, cells

spec = importlib.util.spec_from_file_location(
    "usage_view", Path(__file__).resolve().parents[1] / "usage-view.py"
)
view = importlib.util.module_from_spec(spec)
spec.loader.exec_module(view)
data = view.data


class UsageViewTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_linear_pace(self):
        window = data.Window("Weekly", 50, 1800, 3600, 0)
        self.assertEqual(view.pace(window, 0), ("tight", 1800))
        self.assertEqual(view.pace(window, 300), ("tight", 1500))
        self.assertEqual(
            view.pace(data.Window("Weekly", 75, 1800, 3600, 0), 0), ("short", 600)
        )
        self.assertEqual(
            view.pace(data.Window("Weekly", 20, 1800, 3600, 0), 0), ("good", 7200)
        )

    def test_missing_or_reset_data_is_unknown(self):
        self.assertEqual(view.pace(data.Window("Weekly"), 0), ("unknown", None))
        self.assertIn(
            "unknown",
            " ".join(view.limit_lines(data.Window("Weekly"), 0, "codex", False)),
        )
        self.assertIn(
            "unknown",
            " ".join(
                view.limit_lines(data.Window("Weekly", 20, 1, 10, 0), 2, "codex", False)
            ),
        )

    def test_short_bar_and_no_color(self):
        window = data.Window("Weekly", 75, 1800, 3600, 0)
        colored = " ".join(view.limit_lines(window, 0, "codex", True))
        plain = " ".join(view.limit_lines(window, 0, "codex", False))
        self.assertIn(view.PALETTE["short"] + "▎", colored)
        self.assertIn(view.PALETTE["codex"] + "█", colored)
        self.assertEqual(SGR.sub("", colored), plain)
        self.assertIn("runs out in", plain)

    def test_keys_refresh_and_close(self):
        calls = []
        out = io.StringIO()

        def refresh():
            calls.append(True)
            result = Future()
            result.set_result(data.Snapshot())
            return result

        app = view.App(
            out, refresh, lambda: os.terminal_size((80, 30)), {"NO_COLOR": "1"}
        )
        app.tick()
        self.assertEqual(len(calls), 1)
        self.assertFalse(SGR.search(out.getvalue()))
        app.feed("\x1b[D")
        self.assertEqual(app.tab, 3)
        app.feed("\x1b[C")
        self.assertEqual(app.tab, 0)
        app.feed("3")
        self.assertEqual(app.tab, 2)
        app.feed("r")
        app.tick()
        self.assertEqual(len(calls), 2)
        app.feed("\x1b")
        app.lone_escape()
        self.assertTrue(app.closing)

    def test_pending_refresh_does_not_queue_another_probe(self):
        pending = Future()
        calls = []

        def refresh():
            calls.append(True)
            return pending

        app = view.App(
            io.StringIO(),
            refresh,
            lambda: os.terminal_size((30, 10)),
            {"NO_COLOR": "1"},
        )
        app.tick()
        app.feed("rrrr2")
        app.tick()
        self.assertEqual(len(calls), 1)
        self.assertEqual(app.tab, 1)
        app.feed("q")
        self.assertTrue(app.closing)

    def test_cost_table_aligns_currency_and_truncates_names_without_color(self):
        costs = [
            ("Short", 9.5, 0),
            ("東京", 0.0, 0),
            ("Research and development workspace", 1234.56, 2),
            ("Unpriced", None, 1),
        ]
        result = Future()
        result.set_result(data.Snapshot(costs=costs))
        width = 100
        app = view.App(
            io.StringIO(),
            lambda: result,
            lambda: os.terminal_size((width, 30)),
            {"NO_COLOR": "1"},
        )
        app.feed("2")
        app.tick()
        for width in (100, 44):
            with self.subTest(width=width):
                app.tick()
                self.assertFalse(SGR.search(app.previous))
                short, wide, longest, unknown = [
                    next(
                        line
                        for line in app.previous.splitlines()
                        if line.startswith("   " + label)
                    )
                    for label in ("Short", "東京", "Research", "Unpriced")
                ]
                if width == 100:
                    self.assertEqual(
                        longest,
                        "   Research and development workspace (2 unpriced)  $1,234.56",
                    )
                else:
                    self.assertIn("… (2 unpriced)", longest)
                end = cells(longest)
                self.assertLessEqual(end, width)
                for line, amount in (
                    (short, "$    9.50"),
                    (wide, "$    0.00"),
                    (longest, "$1,234.56"),
                ):
                    self.assertTrue(line.endswith(amount), line)
                    self.assertEqual(cells(line[: line.rindex("$")]), end - 9, line)
                    self.assertEqual(cells(line[: line.rindex(".")]), end - 3, line)
                self.assertTrue(unknown.endswith("unknown"))
                self.assertEqual(cells(unknown), end)

    def test_automatic_refresh_waits_120_seconds_and_stops_on_close(self):
        now = 500
        starts = []

        def refresh():
            starts.append(now)
            result = Future()
            if len(starts) == 1:
                result.set_result(data.Snapshot())
            return result

        app = view.App(
            io.StringIO(),
            refresh,
            lambda: os.terminal_size((80, 30)),
            {"NO_COLOR": "1"},
        )
        with patch.object(view.time, "monotonic", side_effect=lambda: now):
            app.tick()
            now = 619.9
            app.tick()
            self.assertEqual(starts, [500])
            now = 620
            app.tick()
            self.assertEqual(starts, [500, 620])
            now = 740
            app.tick()
            self.assertEqual(starts, [500, 620])
            app.pending.set_result(data.Snapshot())
            app.feed("q")
            app.tick()
            app.tick()
            self.assertEqual(starts, [500, 620])

    def test_overview_separates_provider_sections(self):
        width = 55
        rule = "─" * width
        result = Future()
        result.set_result(data.Snapshot())
        for no_color in ("", "1"):
            with self.subTest(no_color=bool(no_color)):
                app = view.App(
                    io.StringIO(),
                    lambda: result,
                    lambda: os.terminal_size((width, 30)),
                    {"NO_COLOR": no_color},
                )
                app.tick()
                plain = SGR.sub("", app.previous)
                self.assertEqual(plain.splitlines().count(rule), 3)
                for provider in ("Codex", "Gemini"):
                    self.assertIn(f"Workers    unknown\r\n{rule}\r\n {provider}", plain)
                if no_color:
                    self.assertFalse(SGR.search(app.previous))
                else:
                    self.assertEqual(app.previous.count("\x1b[2m" + rule), 2)

    def test_value_and_bar_columns_align_across_tabs(self):
        now = 1_900_000_000
        weekly = data.Window("Weekly", 55, now + data.WEEK // 2, data.WEEK, now)
        five_hour = data.Window("5-hour", 95, now + 3600, data.FIVE_HOURS, now)
        gateway = data.Window("Gateway spend", 0, observed=now)
        result = Future()
        result.set_result(
            data.Snapshot(
                {
                    "claude": [weekly, five_hour, gateway],
                    "codex": [weekly, five_hour],
                    "gemini": [weekly, five_hour],
                },
                workers=[],
            )
        )
        app = view.App(
            io.StringIO(),
            lambda: result,
            lambda: os.terminal_size((100, 40)),
            {"NO_COLOR": "1"},
        )
        with patch.object(view.time, "time", return_value=now):
            for tab in "1234":
                with self.subTest(tab=tab):
                    app.feed(tab)
                    app.tick()
                    lines = app.previous.splitlines()
                    values = [
                        (line, match.start())
                        for line in lines
                        if (match := re.search(r"\d+\.\d% left", line))
                    ]
                    self.assertIn("5.0% left", app.previous)
                    self.assertIn("45.0% left", app.previous)
                    self.assertTrue(values)
                    for line, start in values:
                        self.assertEqual(start, 13, line)
                        self.assertEqual(re.search(r"[█░▎]", line).start(), 26, line)
                    pace = [
                        line
                        for line in lines
                        if line.lstrip().startswith(
                            ("runs out", "lasts", "pace unknown")
                        )
                    ]
                    self.assertEqual(len(pace), len(values))
                    for line in pace:
                        self.assertEqual(len(line) - len(line.lstrip()), 13, line)
                    if tab == "1":
                        self.assertIn("  Workers    0 running", lines)

    def test_refresh_keeps_missing_detail_windows_as_unknown(self):
        now = 1_900_000_000
        known = data.Snapshot(
            {
                "codex": [
                    data.Window("5-hour", 25, now + 3600, data.FIVE_HOURS, now),
                    data.Window("Weekly", 15, now + 86400, data.WEEK, now),
                ],
                "claude": [data.Window("Gateway spend", 25, observed=now)],
            }
        )
        partial = data.Snapshot(
            {"codex": [data.Window("Weekly", 30, now + 86400, data.WEEK, now)]}
        )
        snapshots = iter((known, partial, data.Snapshot(), known))

        def refresh():
            future = Future()
            future.set_result(next(snapshots))
            return future

        app = view.App(
            io.StringIO(),
            refresh,
            lambda: os.terminal_size((80, 30)),
            {"NO_COLOR": "1"},
        )
        with patch.object(view.time, "time", return_value=now):
            app.feed("3")
            app.tick()
            self.assertRegex(app.previous, r"5-hour\s+75\.0% left")
            app.feed("2")
            app.tick()
            self.assertRegex(app.previous, r"Gateway spend\s+75\.0% left")

            for expected_weekly in (r"70\.0% left", "unknown"):
                app.feed("3r")
                app.tick()
                self.assertRegex(app.previous, r"5-hour\s+unknown")
                self.assertRegex(app.previous, rf"Weekly\s+{expected_weekly}")
                app.feed("2")
                app.tick()
                self.assertRegex(app.previous, r"Gateway spend\s+unknown")
                self.assertNotIn("% left", app.previous)

            app.feed("r")
            app.tick()
            self.assertRegex(app.previous, r"Gateway spend\s+75\.0% left")

    def test_claude_five_hour_needs_a_sample_and_survives_empty_refresh(self):
        now = 1_900_000_000
        sensor = self.home / ".claude/context-usage/session.usage"

        def refresh():
            result = Future()
            result.set_result(
                data.Snapshot({"claude": data.claude_limits(self.home, now)})
            )
            return result

        app = view.App(
            io.StringIO(),
            refresh,
            lambda: os.terminal_size((80, 30)),
            {"NO_COLOR": "1"},
        )
        with patch.object(view.time, "time", return_value=now):
            app.feed("2")
            app.tick()
            self.assertRegex(app.previous, r"Weekly\s+unknown")
            self.assertNotIn("5-hour", app.previous)

            sensor.parent.mkdir(parents=True)
            sensor.write_text(json.dumps({"five_hour_pct": 25}))
            os.utime(sensor, (now, now))
            app.feed("r")
            app.tick()
            self.assertRegex(app.previous, r"5-hour\s+75\.0% left")

            sensor.unlink()
            app.feed("r")
            app.tick()
            self.assertRegex(app.previous, r"5-hour\s+unknown")
            self.assertRegex(app.previous, r"Weekly\s+unknown")

    def test_gemini_uses_measured_windows_and_leaves_missing_reset_unknown(self):
        groups = [
            {
                "name": "Gemini Models",
                "buckets": [
                    {
                        "window": "5h",
                        "remaining_fraction": 0.75,
                        "reset_time": "2030-01-01T00:00:00Z",
                    },
                    {"window": "weekly", "remaining_fraction": "0.5"},
                ],
            },
            {
                "name": "Claude and GPT models",
                "buckets": [
                    {
                        "window": "weekly",
                        "remaining_fraction": 1,
                        "reset_time": "1970-01-01T00:00:00Z",
                    }
                ],
            },
        ]
        report = {
            "status": "SUCCESS",
            "command": {"name": "usage", "data": {"groups": groups}},
        }
        five, weekly, other = data.gemini_windows(report, 30)
        self.assertEqual(
            (five.label, five.used, five.reset), ("5-hour", 25, 1_893_456_000)
        )
        self.assertIsNone(weekly.used)
        self.assertIsNone(weekly.reset)
        self.assertEqual(
            (other.label, other.used, other.reset),
            ("Claude and GPT models Weekly", 0, None),
        )
        self.assertEqual(
            data.gemini_windows({"status": "ERROR", "command": report["command"]}, 30),
            [],
        )

    def test_gemini_tab_only_shows_non_gemini_groups_with_activity(self):
        now = 1_900_000_000

        def snapshot(remaining=1, reset=None):
            full = {"window": "weekly", "remaining_fraction": 1}
            groups = [
                {"name": "Gemini Models", "buckets": [full]},
                {
                    "name": "Claude and GPT models",
                    "buckets": [
                        {
                            "window": "weekly",
                            "remaining_fraction": remaining,
                            "reset_time": reset,
                        },
                        {"window": "5h", "remaining_fraction": 1},
                    ],
                },
            ]
            report = {
                "status": "SUCCESS",
                "command": {"name": "usage", "data": {"groups": groups}},
            }
            return data.Snapshot({"gemini": data.gemini_windows(report, now)})

        cases = [
            (snapshot(reset="1970-01-01T00:00:00Z"), False),
            (data.Snapshot(), False),
            (snapshot(0.75), True),
            (data.Snapshot(), True),
            (snapshot(), False),
            (snapshot(reset=now + 3600), True),
            (snapshot(), False),
        ]
        snapshots = iter(snap for snap, _ in cases)

        def refresh():
            result = Future()
            result.set_result(next(snapshots))
            return result

        app = view.App(
            io.StringIO(),
            refresh,
            lambda: os.terminal_size((100, 30)),
            {"NO_COLOR": "1"},
        )
        app.feed("4")
        with patch.object(view.time, "time", return_value=now):
            for index, (_, visible) in enumerate(cases):
                with self.subTest(refresh=index):
                    app.feed("r")
                    app.tick()
                    self.assertRegex(
                        app.previous, r"(?m)^  Weekly\s+(100\.0% left|unknown)"
                    )
                    for window in ("Weekly", "5-hour"):
                        self.assertEqual(
                            f"Claude and GPT models {window}" in app.previous,
                            visible,
                        )

    def test_codex_prefers_live_weekly_and_falls_back_on_failure(self):
        live = {
            "rateLimits": {
                "primary": {
                    "usedPercent": 18,
                    "windowDurationMins": 10080,
                    "resetsAt": 500,
                }
            }
        }
        fallback = [data.Window("Weekly", 24, 500, data.WEEK, 99)]
        with (
            patch.object(data.time, "time", return_value=100),
            patch.object(data, "codex_rpc", side_effect=[live, {}]),
            patch.object(data, "rollout_limits", return_value=fallback) as rollout,
        ):
            result = data.codex_limits(Path("."), lambda: False)
            self.assertEqual(result, [data.Window("Weekly", 18, 500, data.WEEK, 100)])
            rollout.assert_not_called()
            self.assertEqual(data.codex_limits(Path("."), lambda: False), fallback)
            rollout.assert_called_once()

    def test_codex_fallback_merges_a_bucket_with_its_live_display_name(self):
        now = 1_900_000_000
        home = self.home
        day = (
            home
            / "sessions"
            / datetime.fromtimestamp(now, timezone.utc).strftime("%Y/%m/%d")
        )
        day.mkdir(parents=True)
        for bucket in ("codex", "codex_extra"):
            rollout = day / f"rollout-{bucket}.jsonl"
            self.write_rollout(rollout, bucket, now)
        live = {
            "rateLimitsByLimitId": {
                "codex_extra": {
                    "limitName": "Extra",
                    "primary": {
                        "usedPercent": 12,
                        "windowDurationMins": 10080,
                        "resetsAt": now + 3600,
                    },
                },
            },
        }
        with (
            patch.object(data.time, "time", return_value=now),
            patch.object(data, "codex_rpc", return_value=live),
        ):
            limits = data.codex_limits(home, lambda: False)
        self.assertCountEqual(
            [(limit.label, limit.used) for limit in limits],
            [("Weekly", 40), ("Extra Weekly", 12)],
        )

    def test_codex_fallback_reads_recent_turns_from_older_threads(self):
        now = 1_900_000_000
        home = self.home
        started = datetime.fromtimestamp(now, timezone.utc) - timedelta(days=3)
        old = home / "sessions" / started.strftime("%Y/%m/%d") / "rollout-old.jsonl"
        old.parent.mkdir(parents=True)
        self.write_rollout(old, "codex", now)
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
            db.execute(
                "CREATE TABLE threads (rollout_path TEXT, updated_at INTEGER, archived INTEGER)"
            )
            db.execute("INSERT INTO threads VALUES (?, ?, 0)", (str(old), now - 1))
            db.commit()
        self.assertEqual([limit.used for limit in data.rollout_limits(home, now)], [40])

    def write_rollout(self, path, bucket, now):
        path.write_text(
            json.dumps(
                {
                    "timestamp": datetime.fromtimestamp(
                        now - 1, timezone.utc
                    ).isoformat(),
                    "payload": {
                        "type": "token_count",
                        "rate_limits": {
                            "limit_id": bucket,
                            "primary": {
                                "used_percent": 40,
                                "window_minutes": 10080,
                                "resets_at": now + 3600,
                            },
                        },
                    },
                }
            )
            + "\n"
        )
        os.utime(path, (now, now))

    def test_weekly_costs_include_only_claude_sessions_closed_this_week(self):
        now = datetime(2030, 1, 3, 12).astimezone()
        ledger = self.home / "usage-ledger.tsv"
        ledger.write_text(
            "closed_at\tworkspace_label\tsession_id\tmodel\tcost_usd\n"
            f"{now.isoformat()}\tClaude work\ta\tclaude-sonnet-5-5\t1.25\n"
            f"{now.isoformat()}\tClaude work\tb\tclaude-opus-5-5\t\n"
            f"{now.isoformat()}\tOther work\tc\tgpt-6.1-sol\t\n"
            f"{now.isoformat()}\tUnknown work\td\t\t\n"
            f"{(now - timedelta(days=7)).isoformat()}\tOld Claude\te\tclaude-sonnet-5-5\t10\n"
        )
        self.assertEqual(
            data.weekly_costs(ledger, now.timestamp()), [("Claude work", 1.25, 1)]
        )

    def test_probe_output_is_capped(self):
        fd, writer = os.pipe()
        os.write(writer, b"0123456789")
        os.close(writer)
        with os.fdopen(fd, "rb") as stream, patch.object(data, "OUTPUT_MAX", 8):
            with self.assertRaisesRegex(ValueError, "exceeded"):
                list(
                    data.read_chunks(
                        SimpleNamespace(stdout=stream),
                        time.monotonic() + 1,
                        lambda: False,
                    )
                )

    def test_gemini_worker_reads_model_and_context_tokens(self):
        from usage_workers import gemini_worker

        session = "11111111-1111-4111-8111-111111111111"
        home = self.home
        store = home / ".gemini/antigravity-cli/conversations"
        store.mkdir(parents=True)
        model = b"\x9a\x01\x04neon"
        context = b"\x4a\x04\x52\x02\x08\x2a"
        blob = b"\x0a\x0d" + model + context
        with closing(sqlite3.connect(store / f"{session}.db")) as db:
            db.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)")
            db.execute("INSERT INTO gen_metadata VALUES (1, ?)", (blob,))
            db.commit()
        result = gemini_worker(home, session, None, time.monotonic() + 1)
        self.assertEqual(result, ("neon", 42))

    def test_gemini_worker_can_match_a_workspace_in_a_store_over_100_sessions(self):
        from usage_workers import gemini_worker

        home = self.home
        store = home / ".gemini/antigravity-cli/conversations"
        store.mkdir(parents=True)
        folder = Path("/example/unique-worktree")
        uri = folder.as_uri().encode()
        metadata = b"\x0a" + bytes([len(uri)]) + uri
        for index in range(101):
            session = uuid.UUID(int=index)
            with closing(sqlite3.connect(store / f"{session}.db")) as db:
                db.execute("CREATE TABLE trajectory_metadata_blob (data BLOB)")
                if index == 100:
                    db.execute(
                        "INSERT INTO trajectory_metadata_blob VALUES (?)", (metadata,)
                    )
                    db.execute(
                        "CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)"
                    )
                    db.execute(
                        "INSERT INTO gen_metadata VALUES (1, ?)",
                        (b"\x0a\x07\x9a\x01\x04neon",),
                    )
                db.commit()
        self.assertEqual(
            gemini_worker(home, None, folder, time.monotonic() + 2), ("neon", None)
        )
