import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch

from test_support import IsolatedTestCase

import usage_data
from reminder_picker import RESET, SGR

SCRIPT = Path(__file__).resolve().parents[2] / "orch-usage"
_loader = SourceFileLoader("orch_usage", str(SCRIPT))
orch_usage = module_from_spec(spec_from_loader("orch_usage", _loader))
_loader.exec_module(orch_usage)

NOW = 1_900_000_000
HEADER = (
    "closed_at\towner\tworkspace_label\tagent_name\tpane\tsession_id\tmodel\tcost_usd\n"
)


class WeeklyTests(IsolatedTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def usage(self, name, data, age_s):
        path = self.dir / f"{name}.usage"
        path.write_text(json.dumps(data))
        os.utime(path, (NOW - age_s, NOW - age_s))

    def test_reading_older_than_six_hours_is_unknown(self):
        self.usage(
            "a", {"seven_day_pct": 55, "seven_day_resets_at": NOW + 3600}, 6 * 3600 + 1
        )
        self.assertEqual(orch_usage.weekly(self.dir, NOW), "weekly: unknown")

    def test_no_files_is_unknown(self):
        self.assertEqual(orch_usage.weekly(self.dir, NOW), "weekly: unknown")

    def test_passed_reset_is_unknown_and_names_the_time(self):
        self.usage("a", {"seven_day_pct": 90, "seven_day_resets_at": NOW - 5}, 60)
        line = orch_usage.weekly(self.dir, NOW)
        self.assertTrue(line.startswith("weekly: unknown (window reset at "), line)
        self.assertNotIn("90", line)

    def test_latest_window_wins_and_max_pct_among_its_files(self):
        win = NOW + 3600
        self.usage("active", {"seven_day_pct": 48, "seven_day_resets_at": win}, 600)
        self.usage("idle", {"seven_day_pct": 40, "seven_day_resets_at": win}, 30)
        self.usage(
            "nextwin", {"seven_day_pct": 3, "seven_day_resets_at": win + 7200}, 900
        )
        self.usage(
            "stale", {"seven_day_pct": 99, "seven_day_resets_at": win + 7200}, 7 * 3600
        )
        line = orch_usage.weekly(self.dir, NOW)
        self.assertEqual(line.split(" resets ")[0], "weekly: 3%")
        self.assertTrue(line.endswith("(reading 15m old)"), line)

    def test_max_pct_reports_the_age_of_the_file_that_gave_it(self):
        win = NOW + 3600
        self.usage("active", {"seven_day_pct": 48, "seven_day_resets_at": win}, 600)
        self.usage("idle", {"seven_day_pct": 40, "seven_day_resets_at": win}, 30)
        line = orch_usage.weekly(self.dir, NOW)
        self.assertTrue(line.startswith("weekly: 48% resets "), line)
        self.assertTrue(line.endswith("(reading 10m old)"), line)

    def test_missing_pct_is_unknown_never_zero(self):
        self.usage("a", {"model": "m", "cost_usd": 1}, 60)
        line = orch_usage.weekly(self.dir, NOW)
        self.assertEqual(line, "weekly: unknown")
        self.assertNotIn("0%", line)


class LedgerTests(IsolatedTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "usage-ledger.tsv"

    def write(self, *rows):
        self.path.write_text(HEADER + "".join("\t".join(r) + "\n" for r in rows))

    def test_parse_error_is_distinct_from_missing_ledger(self):
        self.write(self.row("x" * 150_000, "s1", "1.00"))
        self.assertEqual(orch_usage.ledger_lines(self.path), ["ledger: unreadable"])

    def row(self, label, session, cost):
        return (
            "2026-10-24T10:00:00+02:00",
            "wA",
            label,
            "n",
            "wW:p1",
            session,
            "m",
            cost,
        )

    def test_resumed_session_counts_once_with_its_last_line(self):
        self.write(self.row("alpha", "s1", "1.00"), self.row("alpha", "s1", "2.50"))
        self.assertEqual(orch_usage.ledger_lines(self.path), ["alpha: 1 session $2.50"])

    def test_labels_sum_and_sort_highest_first(self):
        self.write(
            self.row("small", "s1", "0.50"),
            self.row("big", "s2", "3.00"),
            self.row("big", "s3", "4.00"),
            self.row("mid", "s4", "5.00"),
        )
        self.assertEqual(
            orch_usage.ledger_lines(self.path),
            ["big: 2 sessions $7.00", "mid: 1 session $5.00", "small: 1 session $0.50"],
        )

    def test_unknown_cost_is_counted_not_added(self):
        self.write(self.row("alpha", "s1", ""), self.row("alpha", "s2", "1.00"))
        self.assertEqual(
            orch_usage.ledger_lines(self.path),
            ["alpha: 2 sessions $1.00 (1 without cost)"],
        )

    def test_cell_starting_with_a_quote_does_not_swallow_later_rows(self):
        self.write(
            self.row('"quoted', "s1", "1.00"),
            self.row("beta", "s2", "2.00"),
            self.row("gamma", "s3", "3.00"),
        )
        self.assertEqual(
            orch_usage.ledger_lines(self.path),
            [
                "gamma: 1 session $3.00",
                "beta: 1 session $2.00",
                '"quoted: 1 session $1.00',
            ],
        )

    def test_a_second_header_row_is_not_data(self):
        self.path.write_text(
            HEADER + HEADER + "\t".join(self.row("alpha", "s1", "1.00")) + "\n"
        )
        self.assertEqual(orch_usage.ledger_lines(self.path), ["alpha: 1 session $1.00"])

    def test_invalid_utf8_does_not_raise(self):
        self.path.write_bytes(
            HEADER.encode()
            + "\t".join(self.row("alpha", "s1", "1.00")).encode()
            + b"\xff\xfe\n"
        )
        self.assertEqual(orch_usage.ledger_lines(self.path)[0][:6], "alpha:")

    def test_non_finite_cost_counts_as_unknown(self):
        self.write(
            self.row("alpha", "s1", "nan"),
            self.row("alpha", "s2", "inf"),
            self.row("alpha", "s3", "2.00"),
        )
        self.assertEqual(
            orch_usage.ledger_lines(self.path),
            ["alpha: 3 sessions $2.00 (2 without cost)"],
        )

    def test_missing_ledger(self):
        self.assertEqual(orch_usage.ledger_lines(self.path), ["ledger: none yet"])


class LineTests(IsolatedTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)

    def run_line(self, extra_args=(), env=None):
        out = io.StringIO()
        env_patch = patch.dict(os.environ, env or {}, clear=False)
        with (
            env_patch,
            patch.object(orch_usage.Path, "home", return_value=self.home),
            patch.object(orch_usage.time, "time", return_value=NOW),
            patch.object(
                subprocess,
                "Popen",
                side_effect=AssertionError(
                    "orch-usage --line must not spawn processes"
                ),
            ),
            patch.object(
                usage_data,
                "collect_limits",
                side_effect=AssertionError("orch-usage --line must not probe"),
            ),
            redirect_stdout(out),
        ):
            rc = orch_usage.main(["--line", *extra_args])
        return rc, out.getvalue()

    def test_line_reads_cache_only_and_formats_summary(self):
        limits = {
            "claude": [
                usage_data.Window(
                    "Weekly", 42, NOW + usage_data.WEEK // 2, usage_data.WEEK, NOW
                )
            ],
            "codex": [
                usage_data.Window(
                    "Weekly", 89, NOW + usage_data.WEEK // 2, usage_data.WEEK, NOW
                )
            ],
            "gemini": [
                usage_data.Window(
                    "Weekly", 12, NOW + usage_data.WEEK // 2, usage_data.WEEK, NOW
                )
            ],
        }
        usage_data.write_cache(usage_data.cache_path(self.home), limits, NOW)
        rc, output = self.run_line()
        self.assertEqual(rc, 0)
        self.assertEqual(output, "C 42% · X 89%↑ · G 12%\n")

    def test_line_prints_nothing_when_cache_is_missing(self):
        rc, output = self.run_line()
        self.assertEqual(rc, 0)
        self.assertEqual(output, "")
        self.assertFalse(usage_data.cache_path(self.home).exists())

    def test_line_prints_unknown_when_cache_is_unreadable(self):
        with (
            patch.object(Path, "stat", side_effect=PermissionError),
            patch.object(Path, "read_text", side_effect=PermissionError),
        ):
            self.assertEqual(self.run_line(), (0, "C ? · X ? · G ?\n"))

    def test_line_keeps_stale_or_corrupt_cache_read_only(self):
        stale = {
            "claude": [
                usage_data.Window(
                    "Weekly",
                    42,
                    NOW + usage_data.WEEK // 2,
                    usage_data.WEEK,
                    NOW - usage_data.FRESH_S - 1,
                )
            ],
            "codex": [
                usage_data.Window("Weekly", 89, NOW - 1, usage_data.WEEK, NOW - 60)
            ],
            "gemini": [
                usage_data.Window(
                    "Weekly", 12, NOW + usage_data.WEEK // 2, usage_data.WEEK, NOW - 120
                )
            ],
        }
        cache = usage_data.cache_path(self.home)
        usage_data.write_cache(cache, stale, NOW - 120)
        rc, output = self.run_line()
        self.assertEqual(rc, 0)
        self.assertEqual(output, "C ? · X ? · G 12%\n")

        cache.write_text("{not json")
        rc, output = self.run_line()
        self.assertEqual(rc, 0)
        self.assertEqual(output, "C ? · X ? · G ?\n")

    def test_line_color_uses_popup_palette_and_honours_no_color(self):
        limits = {
            "claude": [
                usage_data.Window(
                    "Weekly", 20, NOW + usage_data.WEEK // 2, usage_data.WEEK, NOW
                )
            ],
            "codex": [
                usage_data.Window(
                    "Weekly", 89, NOW + usage_data.WEEK // 2, usage_data.WEEK, NOW
                )
            ],
            "gemini": [
                usage_data.Window(
                    "Weekly", 50, NOW + usage_data.WEEK // 2, usage_data.WEEK, NOW
                )
            ],
        }
        usage_data.write_cache(usage_data.cache_path(self.home), limits, NOW)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NO_COLOR", None)
            rc_plain, plain = self.run_line()
            self.assertEqual(rc_plain, 0)
            self.assertEqual(plain, "C 20% · X 89%↑ · G 50%\n")
            self.assertFalse(SGR.search(plain))

            rc_color, colored = self.run_line(("--color",))
            self.assertEqual(rc_color, 0)
            self.assertEqual(SGR.sub("", colored), plain)
            p = usage_data.PALETTE
            self.assertEqual(
                colored,
                f"{p['claude']}C{RESET} {p['good']}20%{RESET}"
                f" · {p['codex']}X{RESET} {p['short']}89%{RESET}{p['short']}↑{RESET}"
                f" · {p['gemini']}G{RESET} {p['tight']}50%{RESET}\n",
            )

            out_rev = io.StringIO()
            with (
                patch.object(orch_usage.Path, "home", return_value=self.home),
                patch.object(orch_usage.time, "time", return_value=NOW),
                redirect_stdout(out_rev),
            ):
                self.assertEqual(orch_usage.main(["--color", "--line"]), 0)
            self.assertEqual(out_rev.getvalue(), colored)

        rc_nocolor, nocolor = self.run_line(("--color",), env={"NO_COLOR": "1"})
        self.assertEqual(rc_nocolor, 0)
        self.assertEqual(nocolor, plain)

        rc_empty_nc, empty_nc = self.run_line(("--color",), env={"NO_COLOR": ""})
        self.assertEqual(rc_empty_nc, 0)
        self.assertEqual(empty_nc, colored)

        unknown_limits = {
            "claude": [usage_data.Window("Weekly", 40, None, usage_data.WEEK, NOW)],
            "codex": [],
            "gemini": [],
        }
        usage_data.write_cache(usage_data.cache_path(self.home), unknown_limits, NOW)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NO_COLOR", None)
            rc_unk, unk = self.run_line(("--color",))
        self.assertEqual(rc_unk, 0)
        p = usage_data.PALETTE
        self.assertEqual(
            unk,
            f"{p['claude']}C{RESET} {p['secondary']}40%{RESET}"
            f" · {p['codex']}X{RESET} {p['secondary']}?{RESET}"
            f" · {p['gemini']}G{RESET} {p['secondary']}?{RESET}\n",
        )

    def test_unknown_flag_exits_with_error(self):
        err = io.StringIO()
        with redirect_stderr(err):
            rc = orch_usage.main(["--bogus"])
        self.assertEqual(rc, 2)
        err2 = io.StringIO()
        with redirect_stderr(err2):
            rc2 = orch_usage.main(["--color"])
        self.assertEqual(rc2, 2)


if __name__ == "__main__":
    unittest.main()
