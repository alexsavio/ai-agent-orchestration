import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

from test_support import IsolatedTestCase

SCRIPT = Path(__file__).with_name("initiative-check.py")
TEMPLATE = (
    Path(__file__).resolve().parents[2] / "skills/architect/references/handoff.md"
)
NAME = "Architect::Demo"
BIG_PICTURE = "Big picture changes since last handoff: none\n"
PLAN = "## The plan\n\n1. ⏳ Build the demo <- WE ARE HERE\n"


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
        self.stage = self.stamp(self.started + 60)
        self.write_page(f"{self.stage} local: Working")

    def stamp(self, at):
        return datetime.fromtimestamp(at).isoformat(sep=" ", timespec="minutes")

    def write_page(self, stage, log="", *, plan=PLAN):
        self.page.write_text(
            f"# Demo\n\n{plan}\n## Current stage\n\n{stage}\n\n## Log\n{log}\n"
        )

    def session(self, path, pid, started):
        path.write_text(
            json.dumps({"pid": pid, "name": NAME, "startedAt": int(started * 1000)})
        )

    def touch(self, at):
        os.utime(self.page, (at, at))

    def check(self):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--handoff", self.handoff.name]
            + ["--architect", NAME],
            cwd=self.memory,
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

    def test_first_stage_line_without_timestamp_refuses(self):
        self.write_page(f"Working\n{self.stage} local: Working")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertIn(f"REFUSE: {self.page} Current stage must start", result.stdout)

    def test_all_refusals_include_full_page_path(self):
        def assert_refusal(reason):
            result = self.check()
            self.assertEqual(result.returncode, 1)
            self.assertEqual(len(result.stdout.splitlines()), 1)
            self.assertTrue(result.stdout.startswith("REFUSE: "), result.stdout)
            self.assertIn(str(self.page), result.stdout)
            self.assertIn(reason, result.stdout)

        self.touch(self.started - 60)
        assert_refusal("not touched")
        self.touch(self.started + 60)
        os.utime(self.handoff, (self.started - 60, self.started - 60))
        assert_refusal("not rewritten")
        self.handoff.write_text("")
        assert_refusal("lacks a filled")
        self.handoff.unlink()
        assert_refusal(f"cannot read {self.handoff}")
        self.handoff.write_text(BIG_PICTURE)
        self.page.write_bytes(b"\xff")
        assert_refusal(f"cannot read {self.page}")
        self.write_page("Working")
        assert_refusal("Current stage must start")
        self.page.unlink()
        assert_refusal("is missing")

    def test_bulleted_and_emphasized_stage_timestamp_passes(self):
        for prefix in ("- ", "* ", "+ "):
            with self.subTest(prefix=prefix):
                self.write_page(f"{prefix}**{self.stage}** local: Working")
                result = self.check()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stage_older_than_session_refuses(self):
        stale_stage = self.stamp(self.started - 60)
        self.write_page(f"{stale_stage} local: Working", f"- {self.stage}: Updated")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Current stage is older than the session start", result.stdout)

    def test_stage_in_session_opening_minute_passes(self):
        started = datetime.fromtimestamp(self.started).replace(second=45, microsecond=0)
        self.session(
            self.home / f".claude/sessions/{os.getpid()}.json",
            os.getpid(),
            started.timestamp(),
        )
        self.write_page(f"{self.stamp(started.timestamp() + 5)} local: Working")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stage_older_than_newest_log_entry_refuses(self):
        next_day = datetime.fromisoformat(self.stage).date() + timedelta(days=1)
        for newest in (next_day.isoformat(), self.stamp(self.started + 120)):
            with self.subTest(newest=newest):
                self.write_page(
                    f"{self.stage} local: Working",
                    f"- {newest}: Updated\n- {self.stage}: Working",
                )
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn(
                    "Current stage is older than the newest Log entry", result.stdout
                )

    def test_stage_as_recent_as_log_passes(self):
        self.write_page(
            f"{self.stage} local: Working",
            f"- {self.stage[:10]}: Started\n- {self.stage}: Working\n\n"
            "## Other\n- 9999-01-01: Future milestone",
        )
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "OK initiative_demo.md\n")

    def test_section_heading_prefixes_ignore_case(self):
        page = (
            "# Demo\n\n## THE PLAN (rollout)\n\n1. ⏳ Build the demo <- WE ARE HERE\n"
            f"\n## current Stage (local)\n\n{self.stage} local: Working\n"
            "\n## LOG (rollout)\n\n- {}: Updated\n"
        )
        self.page.write_text(page.format(self.stage))
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        self.page.write_text(page.format(self.stamp(self.started + 120)))
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Current stage is older than the newest Log entry", result.stdout)

    def test_recycle_stage_refresh_after_log_entry_passes(self):
        log = f"- {self.stamp(time.time())}: no change"
        self.write_page(f"{self.stage} local: Working", log)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Current stage is older than the newest Log entry", result.stdout)

        stamp = subprocess.check_output(
            ["date", "+%Y-%m-%d %H:%M %Z"], text=True
        ).strip()
        self.write_page(f"{stamp}: Working", log)
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_missing_plan_refuses(self):
        self.write_page(f"{self.stage} local: Working", plan="")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("is missing the '## The plan' section", result.stdout)

    def test_plan_without_active_step_refuses(self):
        self.write_page(
            f"{self.stage} local: Working",
            "1. ⏳ Build the demo <- WE ARE HERE",
            plan="## The plan\n\n1. ⏳ Build the demo\n",
        )
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("must mark a numbered step with <- WE ARE HERE", result.stdout)

    def test_numbered_table_row_can_mark_active_step(self):
        self.write_page(
            f"{self.stage} local: Working",
            plan="## The plan\n\n| Step | Task | Status |\n| --- | --- | --- |\n"
            "| 4 | Build the demo | ⏳ <- WE ARE HERE |\n",
        )
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_formatted_active_step_marker_passes(self):
        for marker in ("**<- WE ARE HERE**", "_<- WE ARE HERE_", "`<- WE ARE HERE`"):
            with self.subTest(marker=marker):
                self.write_page(
                    f"{self.stage} local: Working",
                    plan=f"## The plan\n\n1. ⏳ Build the demo {marker}\n",
                )
                result = self.check()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_lettered_list_or_table_step_can_mark_active_step(self):
        for step in (
            "5b. Build the demo <- WE ARE HERE",
            "| 7c | Build the demo | <- WE ARE HERE |",
        ):
            with self.subTest(step=step):
                self.write_page(
                    f"{self.stage} local: Working", plan=f"## The plan\n\n{step}\n"
                )
                result = self.check()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_prose_mention_of_active_step_marker_refuses(self):
        self.write_page(
            f"{self.stage} local: Working",
            plan="## The plan\n\n5b. ⏳ Build the demo\n\nMark step 5b with <- WE ARE HERE\n",
        )
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("must mark a numbered step with <- WE ARE HERE", result.stdout)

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
