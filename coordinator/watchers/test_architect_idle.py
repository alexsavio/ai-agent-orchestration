import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from test_support import IsolatedTestCase

import watchers as w
from feed_actions import action_patterns, is_action

PANE = "wA:p1"
LINE = f"ARCHITECT IDLE {PANE} Architect::example 30m"


def architect_snapshot(
    now, status="idle", role="architect", session="s1", state_change_seq=None
):
    row = dict(
        pane_id=PANE,
        workspace_id="wA",
        agent="codex",
        name="Architect::example",
        agent_status=status,
        agent_session={"value": session} if session else None,
        state_change_seq=state_change_seq,
        tokens={"role": role},
    )
    return dict(result={"agents": [row]}, workspaces={}, observed_at=now)


class ArchitectIdleTests(IsolatedTestCase):
    def setUp(self):
        self.before = None

    def step(self, now, **kwargs):
        self.before, events = w.reduce_workers(
            self.before, architect_snapshot(now, **kwargs)
        )
        return [line for line in events if line.startswith("ARCHITECT IDLE ")]

    def test_the_threshold_is_inclusive(self):
        self.assertEqual(self.step(0), [])
        self.assertEqual(self.step(1799), [])
        self.assertEqual(self.step(1800), [LINE])

    def test_the_threshold_is_configurable(self):
        with patch.dict(os.environ, {"ORCH_ARCHITECT_IDLE_S": "60"}):
            self.assertEqual(self.step(0), [])
            self.assertEqual(self.step(59), [])
            self.assertEqual(self.step(60), [LINE.replace("30m", "1m")])

    def test_one_alert_per_idle_stretch(self):
        self.step(0)
        self.assertEqual(self.step(1800), [LINE])
        self.assertEqual(self.step(3600, status="done"), [])

    def test_working_restarts_the_clock(self):
        self.step(0)
        self.assertEqual(self.step(1800), [LINE])
        self.assertEqual(self.step(1860, status="working"), [])
        self.assertEqual(self.step(1920, status="done"), [])
        self.assertEqual(self.step(3719), [])
        self.assertEqual(self.step(3720), [LINE])

    def test_a_replacement_session_starts_its_own_clock(self):
        self.step(0, state_change_seq=10)
        self.assertEqual(self.step(60, session=None), [])
        self.assertEqual(self.step(1800, session="s2"), [])
        self.assertEqual(self.step(1860, session="s2", state_change_seq=30), [])
        self.assertEqual(self.step(3600, session="s2", state_change_seq=30), [LINE])

    def test_missing_session_metadata_keeps_the_clock_and_fired_state(self):
        self.step(0)
        self.assertEqual(self.step(60, session=None), [])
        self.assertEqual(self.step(120), [])
        self.assertEqual(self.step(1800), [LINE])
        self.assertEqual(self.step(1860, session=None), [])
        self.assertEqual(self.step(1920), [])
        self.assertEqual(self.step(3720), [])

    def test_work_between_polls_restarts_the_clock(self):
        self.step(0, state_change_seq=10)
        self.assertEqual(self.step(60, state_change_seq=12), [])
        self.assertEqual(self.step(120), [])
        self.assertEqual(self.step(1800, status="done", state_change_seq=12), [])
        self.assertEqual(self.step(1860, status="done", state_change_seq=12), [LINE])
        self.assertEqual(self.step(1920), [])
        self.assertEqual(self.step(1980, state_change_seq=14), [])
        self.assertEqual(self.step(3780, state_change_seq=14), [LINE])

    def test_a_name_without_the_architect_tag_is_ineligible(self):
        self.step(0, role="coordinator")
        self.assertEqual(self.step(1800, role="coordinator"), [])

    def test_a_blocked_pane_is_ineligible_and_breaks_the_stretch(self):
        self.step(0)
        self.assertEqual(self.step(1800, status="blocked"), [])
        self.assertEqual(self.step(3600, status="blocked"), [])
        self.assertEqual(self.step(3660), [])
        self.assertEqual(self.step(5460), [LINE])

    def test_two_idle_stretches_write_two_action_lines_to_the_feed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            notifier = [
                sys.executable,
                str(w.ROOT / "notify-inbox.py"),
                "--state-dir",
                tmp,
                "--cursor",
                str(base / "cursor"),
                "--deliver",
                "file",
                "--modes",
                "workers",
            ]
            for now, status in (
                (0, "idle"),
                (1800, "idle"),
                (1860, "idle"),
                (1920, "working"),
                (1980, "done"),
                (3780, "done"),
            ):
                w.cycle(base, "workers", lambda before: architect_snapshot(now, status))
                if now:
                    subprocess.run(
                        notifier, check=True, capture_output=True, timeout=10
                    )
            feed = (base / "coordinator-feed.log").read_text().splitlines()
            self.assertEqual(
                [line.split(" ", 1)[1] for line in feed],
                [f"workers: {LINE} (start)"] * 2,
            )
            patterns = action_patterns()
            self.assertTrue(all(is_action(line, patterns) for line in feed))
