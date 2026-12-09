import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from test_support import IsolatedTestCase

SCRIPT = Path(__file__).with_name("initiative-check.py")
TEMPLATE = (
    Path(__file__).resolve().parents[2] / "skills/architect/references/handoff.md"
)
NAME = "Architect::Demo"
BIG_PICTURE = "Big picture changes since last handoff: none\n"


class InitiativeCheckTests(IsolatedTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve() / "home"
        sessions = self.home / ".claude/sessions"
        sessions.mkdir(parents=True)
        self.started = time.time() - 600
        self.session(sessions / f"{os.getpid()}.json", os.getpid(), self.started)
        self.memory = self.home / "memory"
        self.memory.mkdir()
        self.handoff = self.memory / "handoff_demo.md"
        self.handoff.write_text(BIG_PICTURE)
        self.page = self.memory / "initiative_demo.md"
        self.page.write_text("# Demo\n")

    def session(self, path, pid, started):
        path.write_text(
            json.dumps({"pid": pid, "name": NAME, "startedAt": int(started * 1000)})
        )

    def touch(self, at):
        os.utime(self.page, (at, at))

    def check(self):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--handoff", str(self.handoff)]
            + ["--architect", NAME],
            env=dict(os.environ, HOME=str(self.home)),
            capture_output=True,
            text=True,
        )

    def test_page_refused_until_touched_this_session(self):
        self.touch(self.started - 60)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("not touched", result.stdout)
        self.touch(self.started + 60)
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK initiative_demo.md", result.stdout)

    def test_missing_page_refuses(self):
        self.page.unlink()
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("initiative_demo.md", result.stdout)

    def test_handoff_without_big_picture_line_refuses(self):
        self.touch(self.started + 60)
        self.handoff.write_text(
            "Big picture changes since last handoff:\nOpen PRs: none\n"
        )
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Big picture changes since last handoff", result.stdout)

    def test_dead_session_with_same_name_is_ignored(self):
        self.touch(self.started + 60)
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        self.session(
            self.home / f".claude/sessions/{dead.pid}.json",
            dead.pid,
            self.started + 120,
        )
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_no_live_session_is_an_error(self):
        for path in (self.home / ".claude/sessions").iterdir():
            path.unlink()
        result = self.check()
        self.assertEqual(result.returncode, 2)
        self.assertIn(NAME, result.stderr)

    def test_stale_handoff_refuses_with_current_page(self):
        self.touch(self.started + 60)
        os.utime(self.handoff, (self.started - 60, self.started - 60))
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("handoff_demo.md not rewritten", result.stdout)

    def test_markdown_label_needs_a_value(self):
        self.touch(self.started + 60)
        label = "Big picture changes since last handoff:"
        cases = {
            f"- **{label}**\nOpen PRs: none\n": 1,
            f"- **{label}** none\n": 0,
            f"- **{label[:-1]}**: none\n": 0,
        }
        for text, code in cases.items():
            with self.subTest(text=text):
                self.handoff.write_text(text)
                self.assertEqual(self.check().returncode, code)

    def test_template_placeholder_refuses(self):
        self.touch(self.started + 60)
        template = next(
            line
            for line in TEMPLATE.read_text().splitlines()
            if line.startswith("- Big picture changes since last handoff:")
        )
        label = "Big picture changes since last handoff:"
        cases = {template: 1, f"- {label} none": 0, f"- {label} Added the page": 0}
        for text, code in cases.items():
            with self.subTest(text=text):
                self.handoff.write_text(text + "\n")
                self.assertEqual(self.check().returncode, code)
