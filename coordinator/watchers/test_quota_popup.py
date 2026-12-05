import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from test_support import IsolatedTestCase

import quota_popup
from usage_data import FIVE_HOURS, WEEK, Window

NOW = 1_800_000_000


class QuotaPopupTest(IsolatedTestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = home / "orchestration.toml"
        config.touch()
        self.env = {
            "HOME": str(home),
            "ORCH_CONFIG": str(config),
            "HERDR_ENV": "1",
            "HERDR_SOCKET_PATH": str(home / "herdr.sock"),
        }
        self.collect = self.enterContext(
            patch.object(quota_popup.usage_data, "collect_limits")
        )
        self.open = self.enterContext(
            patch.object(
                quota_popup.update_popup,
                "open_if_free",
                return_value=quota_popup.update_popup.OPENED,
            )
        )

    def check(self, windows, now=NOW):
        self.collect.return_value = windows
        launches = self.open.call_count
        quota_popup.watch_pass(self.env, now=now)
        if self.open.call_count > launches:
            alert = quota_popup.current_alert(self.env)
            self.assertTrue(quota_popup.claim_alert(self.env, alert, now=now))

    def test_pace_that_lasts_until_reset_stays_quiet(self):
        window = Window("Weekly", 80, NOW + WEEK / 5, WEEK, NOW)
        self.check({"claude": [window]})
        self.open.assert_not_called()

    def test_exactly_25_percent_left_stays_quiet(self):
        window = Window("5-hour", 75, NOW + FIVE_HOURS / 2, FIVE_HOURS, NOW)
        self.check({"codex": [window]})
        self.open.assert_not_called()

    def test_ignored_window_stays_quiet_and_new_window_opens(self):
        window = Window("5-hour", 85, NOW + 7200, FIVE_HOURS, NOW)
        windows = {"gemini": [window]}
        self.check(windows)
        quota_popup.respond(
            self.env, quota_popup.current_alert(self.env), "dismiss", now=NOW
        )
        equivalent = replace(
            window, duration=float(window.duration), reset=float(window.reset)
        )
        self.check({"gemini": [equivalent]}, NOW + quota_popup.POLL_INTERVAL)
        self.open.assert_called_once()
        later = NOW + FIVE_HOURS
        self.check(
            {"gemini": [Window("5-hour", 85, later + 7200, FIVE_HOURS, later)]},
            later,
        )
        self.assertEqual(self.open.call_count, 2)

    def test_remind_reopens_at_one_hour(self):
        window = Window("Weekly", 85, NOW + 86400 * 2, WEEK, NOW)
        windows = {"codex": [window]}
        self.check(windows)
        quota_popup.respond(
            self.env, quota_popup.current_alert(self.env), "remind", now=NOW
        )
        with patch.object(quota_popup, "POLL_INTERVAL", 1):
            self.check(windows, NOW + 3599)
            self.open.assert_called_once()
            self.check(windows, NOW + 3600)
            self.assertEqual(self.open.call_count, 2)

    def test_setting_off_skips_provider_probes(self):
        Path(self.env["ORCH_CONFIG"]).write_text("[herdr]\nquota_popup = false\n")
        self.check({"claude": [Window("Weekly", 90, NOW + WEEK / 2, WEEK, NOW)]})
        self.collect.assert_not_called()
        self.open.assert_not_called()

    def test_window_can_retry_if_no_pane_claimed_the_alert(self):
        window = Window("5-hour", 85, NOW + 7200, FIVE_HOURS, NOW)
        self.collect.return_value = {"claude": [window]}
        quota_popup.watch_pass(self.env, now=NOW)
        self.open.assert_called_once()
        self.check(self.collect.return_value, NOW + quota_popup.POLL_INTERVAL)
        self.assertEqual(self.open.call_count, 2)

    def test_suggests_the_enabled_family_with_most_headroom(self):
        self.env.update(
            ORCH_PROVIDERS="claude,codex,gemini", ORCH_GEMINI_WORKER_MODEL="gemini-test"
        )
        reset = NOW + 7200
        self.check(
            {
                "claude": [Window("5-hour", 85, reset, FIVE_HOURS, NOW)],
                "codex": [
                    Window("5-hour", 40, reset, FIVE_HOURS, NOW),
                    Window("Weekly", 10, reset, WEEK, NOW),
                ],
                "gemini": [Window("Weekly", 25, reset, WEEK, NOW)],
            }
        )
        self.assertEqual(quota_popup.current_alert(self.env)["suggestion"], "gemini")

    def test_suggestion_omits_disabled_and_exhausted_families(self):
        self.env["ORCH_PROVIDERS"] = "claude,codex"
        reset = NOW + 7200
        self.check(
            {
                "claude": [Window("5-hour", 85, reset, FIVE_HOURS, NOW)],
                "codex": [Window("Weekly", 100, reset, WEEK, NOW)],
                "gemini": [Window("Weekly", 10, reset, WEEK, NOW)],
            }
        )
        self.assertIsNone(quota_popup.current_alert(self.env)["suggestion"])

    def test_apply_persists_source_family_until_its_reset(self):
        reset = NOW + 7200
        self.check(
            {
                "claude": [Window("5-hour", 85, reset, FIVE_HOURS, NOW)],
                "codex": [Window("Weekly", 20, reset, WEEK, NOW)],
            }
        )
        alert = quota_popup.current_alert(self.env)
        quota_popup.respond(self.env, alert, "apply", now=NOW)
        preference = quota_popup.orch_settings.worker_avoidances
        self.assertEqual(preference(self.env, reset - 1), {"claude": reset})
        self.assertEqual(preference(self.env, reset), {})
        self.assertEqual(Path(self.env["ORCH_CONFIG"]).read_text(), "")

    def test_orch_settings_prints_empty_values_for_an_expired_preference(self):
        path = quota_popup.state_path(self.env)
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({"worker_preference": {"avoid": "codex", "until": 1}})
        )
        settings = self.printed_preference()
        self.assertEqual(settings["ORCH_WORKER_AVOID"], "")
        self.assertEqual(settings["ORCH_WORKER_AVOID_UNTIL"], "")

    def test_poll_clock_is_sampled_after_acquiring_state_lock(self):
        clock = NOW
        state_lock = quota_popup.state_lock
        self.collect.return_value = {}

        @contextmanager
        def lock_after_another_pass(env):
            nonlocal clock
            with state_lock(env) as path:
                if clock == NOW:
                    clock += 1
                    quota_popup.update_popup.write_state(path, {"checked_at": clock})
                yield path

        with (
            patch.object(quota_popup.time, "time", side_effect=lambda: clock),
            patch.object(quota_popup, "state_lock", lock_after_another_pass),
        ):
            quota_popup.watch_pass(self.env)
        self.collect.assert_not_called()

    def apply_alert(self, limits, now):
        self.check(limits, now)
        alert = quota_popup.current_alert(self.env)
        self.assertIsNotNone(alert["suggestion"])
        quota_popup.respond(self.env, alert, "apply", now=now)

    def printed_preference(self):
        cli = Path(quota_popup.orch_settings.__file__)
        result = subprocess.check_output(
            [sys.executable, "-I", str(cli), "print", self.env["ORCH_CONFIG"]],
            env=self.env,
            text=True,
        )
        return dict(line.split("=", 1) for line in result.splitlines())

    def test_apply_keeps_the_later_deadline_for_one_family(self):
        now = int(time.time())
        weekly_reset = now + 72 * 3600
        alternate = Window("Weekly", 20, weekly_reset, WEEK, now)
        self.apply_alert(
            {
                "claude": [Window("Weekly", 90, weekly_reset, WEEK, now)],
                "codex": [alternate],
            },
            now,
        )
        later = now + quota_popup.POLL_INTERVAL
        self.apply_alert(
            {
                "claude": [Window("5-hour", 85, later + 7200, FIVE_HOURS, later)],
                "codex": [alternate],
            },
            later,
        )
        self.assertEqual(
            self.printed_preference()["ORCH_WORKER_AVOID_UNTIL"],
            datetime.fromtimestamp(weekly_reset, timezone.utc).isoformat(),
        )

    def test_apply_keeps_avoidances_for_different_families(self):
        self.env.update(
            ORCH_PROVIDERS="claude,codex,gemini", ORCH_GEMINI_WORKER_MODEL="gemini-test"
        )
        now = int(time.time())
        reset = now + 7200
        alternate = Window("5-hour", 20, reset, FIVE_HOURS, now)
        low = Window("5-hour", 85, reset, FIVE_HOURS, now)
        self.apply_alert({"claude": [low], "codex": [alternate]}, now)
        codex_reset = reset + 3600
        self.apply_alert(
            {"codex": [replace(low, reset=codex_reset)], "gemini": [alternate]},
            now + quota_popup.POLL_INTERVAL,
        )
        settings = self.printed_preference()
        self.assertEqual(settings["ORCH_WORKER_AVOID"], "claude,codex")
        self.assertEqual(
            settings["ORCH_WORKER_AVOID_UNTIL"].split(","),
            [
                datetime.fromtimestamp(reset, timezone.utc).isoformat(),
                datetime.fromtimestamp(codex_reset, timezone.utc).isoformat(),
            ],
        )
        self.assertEqual(
            quota_popup.orch_settings.worker_avoidances(self.env, reset),
            {"codex": codex_reset},
        )

    def test_suggestion_excludes_an_avoided_destination(self):
        reset = NOW + 7200
        quota_popup.update_popup.write_state(
            quota_popup.state_path(self.env),
            {"worker_preference": {"avoid": "claude", "until": reset}},
        )
        self.check(
            {
                "codex": [Window("5-hour", 85, reset, FIVE_HOURS, NOW)],
                "claude": [Window("5-hour", 50, reset, FIVE_HOURS, NOW)],
            }
        )
        self.assertIsNone(quota_popup.current_alert(self.env)["suggestion"])

    def agy_limits(self):
        self.env.update(
            ORCH_PROVIDERS="claude,codex,gemini", ORCH_GEMINI_WORKER_MODEL="gemini-test"
        )
        groups = [
            {
                "name": name,
                "buckets": [
                    {
                        "window": "5h",
                        "remaining_fraction": remaining,
                        "reset_time": NOW + 7200,
                    }
                ],
            }
            for name, remaining in (
                ("Gemini Models", 0.9),
                ("Claude and GPT models", 0),
            )
        ]
        return quota_popup.usage_data.gemini_windows(
            {
                "status": "SUCCESS",
                "command": {"name": "usage", "data": {"groups": groups}},
            },
            NOW,
        )

    def test_unrelated_agy_alert_is_informational(self):
        limits = self.agy_limits()
        self.check(
            {
                "gemini": limits,
                "codex": [Window("5-hour", 20, NOW + 7200, FIVE_HOURS, NOW)],
            }
        )
        alert = quota_popup.current_alert(self.env)
        self.assertIn("Claude and GPT models", alert["label"])
        self.assertIsNone(alert["suggestion"])

    def test_unrelated_agy_quota_does_not_reduce_gemini_headroom(self):
        limits = self.agy_limits()
        self.check(
            {
                "claude": [Window("5-hour", 85, NOW + 7200, FIVE_HOURS, NOW)],
                "codex": [Window("5-hour", 20, NOW + 7200, FIVE_HOURS, NOW)],
                "gemini": limits,
            }
        )
        self.assertEqual(quota_popup.current_alert(self.env)["suggestion"], "gemini")

    def test_stale_apply_click_keeps_alert_open_for_remind(self):
        reset = NOW + 7200
        self.check(
            {
                "claude": [Window("5-hour", 85, reset, FIVE_HOURS, NOW)],
                "codex": [Window("5-hour", 20, reset, FIVE_HOURS, NOW)],
            }
        )
        alert = quota_popup.current_alert(self.env)
        spec = importlib.util.spec_from_file_location("quota_view", quota_popup.VIEW)
        view = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(view)
        app = view.App(
            io.StringIO(),
            lambda: os.terminal_size((80, 12)),
            alert,
            lambda action: quota_popup.respond(self.env, alert, action, now=NOW),
            self.env,
        )
        with patch.object(view.time, "time", return_value=NOW):
            app.tick()
        row, first, _, _ = next(hit for hit in app.hits if hit[3] == "apply")

        path = quota_popup.state_path(self.env)
        state = quota_popup.update_popup.read_state(path)
        state["worker_avoidances"] = {"codex": reset}
        quota_popup.update_popup.write_state(path, state)
        app.feed(f"\x1b[<0;{first};{row}M")

        self.assertFalse(app.closing)
        self.assertEqual(quota_popup.update_popup.read_state(path), state)
        app.feed("r")
        self.assertTrue(app.closing)
        self.assertIsNone(quota_popup.current_alert(self.env))
        updated = quota_popup.update_popup.read_state(path)
        self.assertEqual(updated["windows"][alert["key"]]["remind_at"], NOW + 3600)
