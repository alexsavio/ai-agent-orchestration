import importlib.util
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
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
        self.assertIn(data.PALETTE["short"] + "▎", colored)
        self.assertIn(data.PALETTE["codex"] + "█", colored)
        self.assertEqual(SGR.sub("", colored), plain)
        self.assertIn("runs out in", plain)

    def test_palette_and_style_come_from_shared_usage_data(self):
        self.assertIs(view.style, data.style)

    def test_keys_refresh_and_close(self):
        calls = []
        out = io.StringIO()

        def refresh(_force=False):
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

        def refresh(_force=False):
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
            lambda _force=False: result,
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

    def test_automatic_refresh_waits_60_seconds_skips_in_flight_and_stops_on_close(
        self,
    ):
        now = 500
        starts = []

        def refresh(force=False):
            starts.append((now, force))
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
            now = 559.9
            app.tick()
            self.assertEqual(starts, [(500, False)])
            now = 560
            app.tick()
            self.assertEqual(starts, [(500, False), (560, False)])
            now = 620
            app.tick()
            self.assertEqual(starts, [(500, False), (560, False)])
            now = 630
            app.pending.set_result(data.Snapshot())
            app.tick()
            now = 689.9
            app.tick()
            self.assertEqual(starts, [(500, False), (560, False)])
            now = 690
            app.tick()
            self.assertEqual(starts, [(500, False), (560, False), (690, False)])
            app.pending.set_result(data.Snapshot())
            app.tick()
            app.feed("q")
            now = 900
            app.tick()
            self.assertEqual(starts, [(500, False), (560, False), (690, False)])

    def test_r_forces_refresh_and_skips_when_in_flight(self):
        calls = []
        pending = None

        def refresh(force=False):
            nonlocal pending
            calls.append(force)
            result = Future()
            if len(calls) != 2:
                result.set_result(data.Snapshot())
            else:
                pending = result
            return result

        app = view.App(
            io.StringIO(),
            refresh,
            lambda: os.terminal_size((80, 30)),
            {"NO_COLOR": "1"},
        )
        app.tick()
        self.assertEqual(calls, [False])
        app.feed("r")
        app.tick()
        self.assertEqual(calls, [False, True])
        app.feed("r")
        app.tick()
        self.assertEqual(calls, [False, True])
        pending.set_result(data.Snapshot())
        app.tick()
        app.tick()
        self.assertEqual(calls, [False, True])
        app.feed("r")
        app.tick()
        self.assertEqual(calls, [False, True, True])

    def test_auto_refresh_setting_off_only_refreshes_on_open_and_r(self):
        cfg = self.home / "orchestration.toml"
        cfg.write_text("[herdr]\nusage_auto_refresh = false\n")
        for label, environ in (
            ("config", {"NO_COLOR": "1", "ORCH_CONFIG": str(cfg)}),
            ("env", {"NO_COLOR": "1", "ORCH_HERDR_USAGE_AUTO_REFRESH": "0"}),
        ):
            with self.subTest(source=label):
                now = 500
                calls = []

                def refresh(force=False):
                    calls.append((now, force))
                    result = Future()
                    result.set_result(data.Snapshot())
                    return result

                app = view.App(
                    io.StringIO(),
                    refresh,
                    lambda: os.terminal_size((80, 30)),
                    environ,
                )
                with patch.object(view.time, "monotonic", side_effect=lambda: now):
                    app.tick()
                    self.assertEqual(calls, [(500, False)])
                    now = 1100
                    app.tick()
                    self.assertEqual(calls, [(500, False)])
                    app.feed("r")
                    app.tick()
                    self.assertEqual(calls, [(500, False), (1100, True)])

    def test_overview_separates_provider_sections(self):
        width = 55
        rule = "─" * width
        result = Future()
        result.set_result(data.Snapshot())
        for no_color in ("", "1"):
            with self.subTest(no_color=bool(no_color)):
                app = view.App(
                    io.StringIO(),
                    lambda _force=False: result,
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
            lambda _force=False: result,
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

        def refresh(_force=False):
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

        def refresh(_force=False):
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
        self.assertIsNone(
            data.gemini_windows({"status": "ERROR", "command": report["command"]}, 30),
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

        def refresh(_force=False):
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
            patch.object(data, "codex_rpc", side_effect=[live, None]),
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

    def test_gemini_session_usage_reads_model_and_context_tokens(self):
        from usage_workers import _gemini_session_usage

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
        result = _gemini_session_usage(store, session, time.monotonic() + 1)
        self.assertEqual(result, ("neon", 42))

    def test_live_workers_can_match_a_workspace_in_a_store_over_100_sessions(self):
        from usage_workers import Worker, live_workers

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

        def fake_query(argv):
            if argv[1:] == ("agent", "list"):
                return {
                    "result": {
                        "agents": [
                            {
                                "agent": "agy",
                                "agent_status": "working",
                                "name": "worker-a",
                                "workspace_id": "ws1",
                                "cwd": str(folder),
                            }
                        ]
                    }
                }
            if argv[1:] == ("workspace", "list"):
                return {
                    "result": {
                        "workspaces": [{"workspace_id": "ws1", "label": "ws-label"}]
                    }
                }
            return {}

        with patch("usage_workers.herdr_bin", return_value="herdr"):
            result = live_workers(home, home / ".codex", fake_query, lambda: False)
        self.assertEqual(
            result, [Worker("gemini", "worker-a", "ws-label", "neon", None)]
        )

    def test_live_workers_picks_parent_over_newer_child_and_does_not_duplicate_sessionless_rows(
        self,
    ):
        from usage_workers import Worker, live_workers

        home = self.home
        store = home / ".gemini/antigravity-cli/conversations"
        store.mkdir(parents=True)
        folder = Path("/example/shared-worktree")
        uri = folder.as_uri().encode()
        parent_id = "11111111-1111-4111-8111-111111111111"
        child_id = "22222222-2222-4222-8222-222222222222"
        parent_meta = b"\x0a" + bytes([len(uri)]) + uri
        child_meta = (
            parent_meta + b"\x2a" + bytes([len(parent_id)]) + parent_id.encode()
        )
        entries = [
            (
                parent_id,
                parent_meta,
                b"\x0a\x0d\x9a\x01\x04neon\x4a\x04\x52\x02\x08\x2a",
                100,
            ),
            (
                child_id,
                child_meta,
                b"\x0a\x0e\x9a\x01\x05flash\x4a\x04\x52\x02\x08\x0a",
                200,
            ),
        ]
        for session, meta, gen_blob, mtime in entries:
            db_path = store / f"{session}.db"
            with closing(sqlite3.connect(db_path)) as db:
                db.execute("CREATE TABLE trajectory_metadata_blob (data BLOB)")
                db.execute("INSERT INTO trajectory_metadata_blob VALUES (?)", (meta,))
                db.execute(
                    "CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)"
                )
                db.execute("INSERT INTO gen_metadata VALUES (1, ?)", (gen_blob,))
                db.commit()
            os.utime(db_path, (mtime, mtime))

        def fake_query(argv):
            if argv[1:] == ("agent", "list"):
                return {
                    "result": {
                        "agents": [
                            {
                                "agent": "agy",
                                "agent_status": "working",
                                "name": "worker-a",
                                "workspace_id": "ws1",
                                "cwd": str(folder),
                            },
                            {
                                "agent": "agy",
                                "agent_status": "working",
                                "name": "worker-b",
                                "workspace_id": "ws1",
                                "cwd": str(folder),
                            },
                        ]
                    }
                }
            if argv[1:] == ("workspace", "list"):
                return {
                    "result": {
                        "workspaces": [{"workspace_id": "ws1", "label": "ws-label"}]
                    }
                }
            return {}

        with patch("usage_workers.herdr_bin", return_value="herdr"):
            result = live_workers(home, home / ".codex", fake_query, lambda: False)

        self.assertEqual(
            result,
            [
                Worker("gemini", "worker-a", "ws-label", "neon", 42),
                Worker("gemini", "worker-b", "ws-label", None, None),
            ],
        )

    def test_collect_limits_caches_gemini_for_five_minutes_and_writes_cache(self):
        home = self.home
        codex_home = home / ".codex"
        gemini_calls = []
        now = 1_900_000_000

        def fake_gemini(_cancelled):
            gemini_calls.append(len(gemini_calls) + 1)
            return [
                data.Window(
                    "Weekly", 10 * len(gemini_calls), now + data.WEEK, data.WEEK, now
                )
            ]

        claude_win = [data.Window("Weekly", 42, now + data.WEEK, data.WEEK, now)]
        codex_win = [data.Window("Weekly", 89, now + 3600, data.WEEK, now)]
        with (
            patch.object(data, "claude_limits", return_value=claude_win),
            patch.object(data, "codex_limits", return_value=codex_win),
            patch.object(data, "gemini_limits", side_effect=fake_gemini),
        ):
            first = data.collect_limits(home, codex_home, lambda: False, now)
            self.assertEqual(len(gemini_calls), 1)
            self.assertEqual(first["gemini"][0].used, 10)
            self.assertTrue(data.cache_path(home).is_file())

            second = data.collect_limits(home, codex_home, lambda: False, now + 60)
            self.assertEqual(len(gemini_calls), 1)
            self.assertEqual(second["gemini"][0].used, 10)

            third = data.collect_limits(home, codex_home, lambda: False, now + 299)
            self.assertEqual(len(gemini_calls), 1)
            self.assertEqual(third["gemini"][0].used, 10)

            fourth = data.collect_limits(home, codex_home, lambda: False, now + 300)
            self.assertEqual(len(gemini_calls), 2)
            self.assertEqual(fourth["gemini"][0].used, 20)

            forced = data.collect_limits(
                home, codex_home, lambda: False, now + 360, force=True
            )
            self.assertEqual(len(gemini_calls), 3)
            self.assertEqual(forced["gemini"][0].used, 30)

    def test_collect_limits_caches_empty_gemini_and_skips_write_when_cancelled(self):
        home = self.home
        codex_home = home / ".codex"
        now = 1_900_000_000
        gemini_calls = []

        def empty_gemini(_cancelled):
            gemini_calls.append(True)
            return []

        with (
            patch.object(data, "claude_limits", return_value=[]),
            patch.object(data, "codex_limits", return_value=[]),
            patch.object(data, "gemini_limits", side_effect=empty_gemini),
        ):
            data.collect_limits(home, codex_home, lambda: False, now)
            data.collect_limits(home, codex_home, lambda: False, now + 60)
            self.assertEqual(len(gemini_calls), 1)

        cache = data.cache_path(home)
        before = cache.read_text()
        data.collect_limits(home, codex_home, lambda: True, now + 400)
        self.assertEqual(cache.read_text(), before)

    def test_gemini_error_keeps_last_success_and_throttles_the_next_attempt(self):
        now = time.time()
        cached = data.Window("Weekly", 22, now + data.WEEK / 2, data.WEEK, now - 600)
        cache = data.cache_path(self.home)
        data.write_cache(cache, {"gemini": [cached]}, now - 600)
        empty = {
            "status": "SUCCESS",
            "command": {"name": "usage", "data": {"groups": []}},
        }
        with (
            patch.object(data, "codex_limits", return_value=[]),
            patch.object(data, "json_command", side_effect=[None, empty]) as probe,
        ):
            for stamp in (now, now + 60):
                result = data.collect_limits(self.home, self.home, lambda: False, stamp)
                self.assertEqual(result["gemini"], [cached])
                self.assertEqual(
                    data.read_cache(cache),
                    (
                        {"claude": result["claude"], "codex": [], "gemini": [cached]},
                        now,
                    ),
                )
            probe.assert_called_once()
            result = data.collect_limits(self.home, self.home, lambda: False, now + 300)
            self.assertEqual(result["gemini"], [])
            self.assertEqual(probe.call_count, 2)

    def test_codex_failure_preserves_current_cache_until_a_provider_update(self):
        now = time.time()
        cached = data.Window("Weekly", 37, now + data.WEEK, data.WEEK, now - 60)
        reset = data.Window("5-hour", 80, now - 1, data.FIVE_HOURS, now - 60)
        cache = data.cache_path(self.home)
        data.write_cache(cache, {"codex": [cached, reset]}, now)
        shim = self.home / "codex"
        shim.write_text("#!/bin/sh\nexit 1\n")
        shim.chmod(0o700)
        recovered = {
            "rateLimits": {
                "primary": {
                    "usedPercent": 18,
                    "windowDurationMins": 10080,
                    "resetsAt": now + data.WEEK,
                }
            }
        }
        with (
            patch.dict(
                os.environ, {"PATH": str(self.home) + os.pathsep + os.environ["PATH"]}
            ),
            patch.object(data.time, "time", return_value=now),
        ):
            result = data.collect_limits(self.home, self.home, lambda: False, now)
            self.assertEqual(result["codex"], [cached])
            self.assertEqual(data.read_cache(cache)[0]["codex"][0], cached)

            for response, expected in (
                (
                    recovered,
                    [data.Window("Weekly", 18, now + data.WEEK, data.WEEK, now)],
                ),
                ({"rateLimits": {}}, []),
            ):
                with patch.object(data, "codex_rpc", return_value=response):
                    result = data.collect_limits(
                        self.home, self.home, lambda: False, now
                    )
                self.assertEqual(result["codex"], expected)
                self.assertEqual(data.read_cache(cache)[0]["codex"], expected)

    def test_failed_codex_rpc_keeps_newest_reading_per_window(self):
        now = time.time()
        reset = now + data.WEEK / 2
        cached = data.Window("Weekly", 87, reset, data.WEEK, now - 60)
        live = {
            "rateLimits": {
                "primary": {
                    "usedPercent": cached.used,
                    "windowDurationMins": 10080,
                    "resetsAt": reset,
                }
            }
        }
        older = data.Window("Weekly", 12, reset, data.WEEK, now - 3600)
        newer = data.Window("Weekly", 98, reset, data.WEEK, now - 15)
        short = data.Window("5-hour", 40, now + 900, data.FIVE_HOURS, now - 30)
        cache = data.cache_path(self.home)
        for rollout, expected in (
            ([short], [cached, short]),
            ([older], [cached]),
            ([newer], [newer]),
        ):
            data.write_cache(cache, {}, now - 60)
            with (
                patch.object(data.time, "time", return_value=now - 60),
                patch.object(data, "codex_rpc", return_value=live),
            ):
                data.collect_limits(self.home, self.home, lambda: False, now - 60)
            self.assertIn("X 87%↑", data.summary_line(data.read_cache(cache)[0], now))
            with (
                self.subTest(rollout=rollout),
                patch.object(data.time, "time", return_value=now),
                patch.object(data, "codex_rpc", return_value=None),
                patch.object(data, "rollout_limits", return_value=rollout),
            ):
                result = data.collect_limits(self.home, self.home, lambda: False, now)
                self.assertCountEqual(result["codex"], expected)
                self.assertCountEqual(data.read_cache(cache)[0]["codex"], expected)

    def test_cached_fallback_excludes_expired_readings(self):
        now = time.time()
        fresh = data.Window("Weekly", 42, now + data.WEEK, data.WEEK, now - 60)
        cached = {
            "claude": [
                fresh,
                data.Window("5-hour", 90, now - 1, data.FIVE_HOURS, now - 60),
            ],
            "codex": [
                data.Window("Weekly", 90, now + 60, data.WEEK, now - data.FRESH_S - 1)
            ],
            "gemini": [data.Window("Weekly", 90, now + 60, data.WEEK)],
        }
        data.write_cache(data.cache_path(self.home), cached, now)
        for error in (BlockingIOError, PermissionError):
            with (
                self.subTest(error=error),
                patch.object(data.fcntl, "flock", side_effect=error),
            ):
                result = data.collect_limits(self.home, self.home, lambda: False, now)
                self.assertEqual(result, {"claude": [fresh], "codex": [], "gemini": []})

    def test_invalid_settings_skip_automatic_collection_and_log_error(self):
        import usage_watch

        config = self.home / ".config/orchestration/orchestration.toml"
        config.parent.mkdir(parents=True)
        config.write_text(
            '[herdr]\nusage_auto_refresh = false\n[watchers]\nservice = "bad"\n'
        )
        env = {"HOME": str(self.home), "ORCH_CONFIG": str(config)}
        with (
            patch.object(data, "collect_limits") as collect,
            self.assertLogs("usage_data", "WARNING") as logged,
        ):
            self.assertIsNone(usage_watch.watch_pass(env))
        collect.assert_not_called()
        self.assertIn("watchers.service", logged.output[0])

    def test_probe_timeout_watcher_shutdown_and_pass_deadline_kill_descendants(self):
        watcher_dir = Path(data.__file__).parent
        for action in ("timeout", "shutdown", "deadline"):
            with (
                self.subTest(action=action),
                tempfile.TemporaryDirectory(dir=self.home) as directory,
            ):
                home = Path(directory)
                ready = home / "probe-ready"
                release = home / "probe-release"
                pipe = home / "probe-pipe"
                os.mkfifo(pipe)
                shim = home / "codex"
                shim.write_text(
                    f"#!{sys.executable}\n"
                    "import os, time\nfrom pathlib import Path\n"
                    f"writer = os.open({str(pipe)!r}, os.O_RDWR | os.O_NONBLOCK)\n"
                    f"if os.fork():\n    Path({str(ready)!r}).touch()\n"
                    f"release = Path({str(release)!r})\n"
                    "end = time.monotonic() + 10\n"
                    "while not release.exists() and time.monotonic() < end:\n"
                    "    time.sleep(0.02)\n"
                )
                shim.chmod(0o700)
                program = (
                    "import sys, usage_watch as watch\n"
                    f"watch.PASS_BUDGET = {0.75 if action == 'deadline' else 30}\n"
                    f"watch.usage_data.PROBE_TIMEOUT = {0.75 if action == 'timeout' else 6}\n"
                    "watch.usage_data.gemini_limits = lambda cancelled: []\n"
                    "sys.exit(watch.main([]))\n"
                )
                env = {
                    **os.environ,
                    "HOME": str(home),
                    "PATH": str(home) + os.pathsep + os.environ["PATH"],
                }
                with subprocess.Popen(
                    [sys.executable, "-c", program],
                    cwd=watcher_dir,
                    env=env,
                    stderr=subprocess.PIPE,
                ) as owner:
                    try:
                        deadline = time.monotonic() + 4
                        while not ready.exists() and time.monotonic() < deadline:
                            time.sleep(0.01)
                        self.assertTrue(ready.exists())
                        if action == "shutdown":
                            owner.terminate()
                        _, stderr = owner.communicate(timeout=4)
                        self.assertEqual(
                            owner.returncode,
                            {"timeout": 0, "shutdown": 143, "deadline": 70}[action],
                            stderr,
                        )
                        lock_path = data.cache_path(home).with_suffix(".lock")
                        with lock_path.open("a") as lock:
                            data.fcntl.flock(
                                lock, data.fcntl.LOCK_EX | data.fcntl.LOCK_NB
                            )
                            with open(
                                os.open(pipe, os.O_RDONLY | os.O_NONBLOCK), "rb"
                            ) as reader:
                                self.assertEqual(os.read(reader.fileno(), 1), b"")
                    except BaseException:
                        release.touch()
                        raise

    def test_summary_line_formats_percentages_pace_arrow_and_unknowns(self):
        now = 1_900_000_000
        limits = {
            "claude": [
                data.Window("5-hour", 90, now + 1000, data.FIVE_HOURS, now),
                data.Window("Weekly", 42.2, now + data.WEEK // 2, data.WEEK, now),
            ],
            "codex": [
                data.Window("Weekly", 89.4, now + data.WEEK // 2, data.WEEK, now),
                data.Window(
                    "Extra Weekly",
                    5,
                    now + data.WEEK // 2,
                    data.WEEK,
                    now,
                    bucket_id="codex_extra",
                ),
            ],
            "gemini": [
                data.Window("Weekly", 12, now + data.WEEK // 2, data.WEEK, now),
                data.Window(
                    "Claude and GPT models Weekly",
                    95,
                    now + data.WEEK // 2,
                    data.WEEK,
                    now,
                    quota_group="Claude and GPT models",
                ),
            ],
        }
        self.assertEqual(data.summary_line(limits, now), "C 42% · X 89%↑ · G 12%")

        stale_or_reset = {
            "claude": [
                data.Window("Weekly", 50, now - 1, data.WEEK, now - 60),
            ],
            "codex": [
                data.Window(
                    "Weekly",
                    50,
                    now + data.WEEK // 2,
                    data.WEEK,
                    now - data.FRESH_S - 1,
                ),
            ],
            "gemini": [
                data.Window(
                    "Claude and GPT models Weekly",
                    20,
                    now + data.WEEK // 2,
                    data.WEEK,
                    now,
                    quota_group="Claude and GPT models",
                ),
            ],
        }
        self.assertEqual(data.summary_line(stale_or_reset, now), "C ? · X ? · G ?")
        missing_observed = {
            "claude": [data.Window("Weekly", 42, now + data.WEEK // 2, data.WEEK, None)]
        }
        self.assertEqual(data.summary_line(missing_observed, now), "C ? · X ? · G ?")

    def test_overlapping_collect_limits_runs_do_not_both_probe(self):
        import threading

        home = self.home
        codex_home = home / ".codex"
        now = 1_900_000_000
        cached = {
            "claude": [data.Window("Weekly", 15, now + data.WEEK, data.WEEK, now - 60)],
            "codex": [],
            "gemini": [],
        }
        data.write_cache(data.cache_path(home), cached, now - 60)

        entered = threading.Event()
        release = threading.Event()
        probe_calls = []

        def slow_codex(_codex_home, _cancelled, *, cached):
            probe_calls.append("codex")
            entered.set()
            release.wait(timeout=5)
            return [data.Window("Weekly", 50, now + data.WEEK, data.WEEK, now)]

        with (
            patch.object(
                data,
                "claude_limits",
                side_effect=lambda *_a: (
                    probe_calls.append("claude")
                    or [data.Window("Weekly", 40, now + data.WEEK, data.WEEK, now)]
                ),
            ),
            patch.object(data, "codex_limits", side_effect=slow_codex),
            patch.object(
                data,
                "gemini_limits",
                side_effect=lambda *_a: probe_calls.append("gemini") or [],
            ),
        ):
            first_result = {}

            def run_first():
                first_result["limits"] = data.collect_limits(
                    home, codex_home, lambda: False, now
                )

            thread = threading.Thread(target=run_first)
            thread.start()
            self.assertTrue(entered.wait(timeout=5))

            second = data.collect_limits(
                home, codex_home, lambda: False, now, force=True
            )
            release.set()
            thread.join(timeout=5)

        self.assertEqual(probe_calls, ["claude", "codex"])
        self.assertEqual(second["claude"][0].used, 15)
        self.assertEqual(first_result["limits"]["codex"][0].used, 50)

    def test_usage_watch_pass_refreshes_cache_and_respects_auto_refresh_off(self):
        import usage_watch

        now = 1_900_000_000
        cfg = self.home / "orchestration.toml"
        cfg.write_text("")
        env = {
            "HOME": str(self.home),
            "CODEX_HOME": str(self.home / ".codex"),
            "ORCH_CONFIG": str(cfg),
        }
        gemini_calls = []
        with (
            patch.object(
                data,
                "claude_limits",
                return_value=[
                    data.Window("Weekly", 42, now + data.WEEK, data.WEEK, now)
                ],
            ),
            patch.object(
                data,
                "codex_limits",
                return_value=[
                    data.Window("Weekly", 89, now + data.WEEK, data.WEEK, now)
                ],
            ),
            patch.object(
                data,
                "gemini_limits",
                side_effect=lambda _c: (
                    gemini_calls.append(True)
                    or [data.Window("Weekly", 12, now + data.WEEK, data.WEEK, now)]
                ),
            ),
        ):
            result = usage_watch.watch_pass(env, now=now)
            self.assertIsNotNone(result)
            self.assertEqual(len(gemini_calls), 1)
            self.assertTrue(data.cache_path(self.home).is_file())

            usage_watch.watch_pass(env, now=now + 60)
            self.assertEqual(len(gemini_calls), 1)

        cfg.write_text("[herdr]\nusage_auto_refresh = false\n")
        for label, off_env in (
            ("config", env),
            ("env", {"HOME": str(self.home), "ORCH_HERDR_USAGE_AUTO_REFRESH": "0"}),
        ):
            with (
                self.subTest(source=label),
                patch.object(
                    data,
                    "collect_limits",
                    side_effect=AssertionError(
                        "must not collect when auto_refresh is off"
                    ),
                ),
            ):
                self.assertIsNone(usage_watch.watch_pass(off_env, now=now + 400))

    def test_coord_usage_watch_uses_python_311_and_does_not_pin_auto_refresh_env(self):
        script = Path(__file__).resolve().parent / "coord-usage-watch.sh"
        cfg = self.home / "orchestration.toml"
        cfg.write_text("[herdr]\nusage_auto_refresh = true\n")
        fake_bin = self.home / "bin"
        fake_bin.mkdir()
        old_py = fake_bin / "python3"
        old_py.write_text(
            "#!/bin/sh\n"
            'for a in "$@"; do\n'
            '  case "$a" in *version_info*) echo False; exit 0 ;; esac\n'
            "done\n"
            "echo OLD_PYTHON_USED >&2\n"
            "exit 9\n"
        )
        old_py.chmod(0o755)
        probe_py = fake_bin / "python3.11"
        probe_py.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            'if any("version_info" in a for a in sys.argv[1:]):\n'
            '    print("True")\n'
            "    sys.exit(0)\n"
            'if len(sys.argv) > 1 and sys.argv[1].endswith("orch_settings.py"):\n'
            "    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n"
            'print("ENV=" + repr(os.environ.get("ORCH_HERDR_USAGE_AUTO_REFRESH")))\n'
        )
        probe_py.chmod(0o755)
        env = {
            "HOME": str(self.home),
            "PATH": f"{fake_bin}:/usr/bin:/bin",
            "ORCH_CONFIG": str(cfg),
            "ORCH_PYTHON_FALLBACKS": str(probe_py),
        }
        result = subprocess.run(
            [str(script)], env=env, capture_output=True, text=True, timeout=5
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ENV=None")
