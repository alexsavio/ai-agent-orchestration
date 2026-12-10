"""Deadlines and cleanup when monotonic time pauses across machine sleep."""

import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock, patch

from test_support import IsolatedTestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
import github_poll as g

# Tests patch g.time.monotonic, which is this process's time.monotonic.
REAL_MONOTONIC = time.monotonic
# The sleep tests expire through their fake clock. A real deadline this long lets
# a slow runner start the children, and cannot pass for the sleep path.
DEADLINE = 30


def read_pid(path):
    """The pid a child wrote to path, or None until the whole line is there."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    return int(text) if text.endswith("\n") else None


class SleepDeadlineTests(IsolatedTestCase):
    def wait_pid(self, path, timeout=5):
        until = REAL_MONOTONIC() + timeout
        while (pid := read_pid(path)) is None:
            if REAL_MONOTONIC() >= until:
                self.fail(f"no complete pid in {path.name} after {timeout} s")
            time.sleep(0.02)
        return pid

    def test_sleep_expires_call_and_next_pass_retries(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            pidfile = Path(directory) / "child.pid"
            command = [
                sys.executable,
                "-c",
                "import os,time; from pathlib import Path; "
                f"Path({str(pidfile)!r}).write_text(f'{{os.getpid()}}\\n'); time.sleep(60)",
            ]
            real_monotonic = time.monotonic
            started = real_monotonic()
            wall = time.time()

            slept = []

            def sleeping_clock():
                # Sleep only once the child has written; the supervisor's own
                # deadline ends a child that never does.
                now = real_monotonic()
                if not slept and now - started > 0.15:
                    if read_pid(pidfile) is not None:
                        slept.append(now)
                return wall + (3600 if slept else 0)

            with (
                patch.dict(os.environ, GITHUB_POLL_STATE_DIR=directory),
                patch.object(g.time, "monotonic", return_value=started),
                patch.object(g.time, "time", side_effect=sleeping_clock),
            ):

                def invoke(env, fds):
                    self.assertEqual(
                        float(env["GITHUB_POLL_MONOTONIC_DEADLINE"]),
                        started + DEADLINE,
                    )
                    # Outlasts the supervisor, which owns the real deadline.
                    return g.capture(
                        g.supervised(command, env),
                        env=env,
                        pass_fds=fds,
                        timeout=DEADLINE + 10,
                    )

                with self.assertRaises(g.Deadline):
                    g.run(command, invoke, timeout=DEADLINE)
                pid = self.wait_pid(pidfile)
                self.assertLess(real_monotonic() - slept[0], 1.35)
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
                with patch.object(g, "SPACING", 0):
                    result = g.run(
                        ["gh"],
                        lambda env, fds: subprocess.CompletedProcess(
                            ["gh"], 0, "retried", ""
                        ),
                    )
                self.assertEqual(result.stdout, "retried")

    def test_supervisor_sleep_deadline_kills_child_group(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            pidfile = Path(directory) / "child.pid"
            command = [
                sys.executable,
                "-c",
                "import os,signal,time; from pathlib import Path; "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "child=os.fork(); "
                f"Path({str(pidfile)!r}+('.descendant' if child == 0 else '')).write_text(f'{{os.getpid()}}\\n'); "
                "time.sleep(60)",
            ]
            real_monotonic = time.monotonic
            started = real_monotonic()
            wall = time.time()
            paths = (pidfile, Path(str(pidfile) + ".descendant"))
            slept = []

            def sleeping_clock():
                # Sleep only once both processes have written; 20 s ends ones that never do.
                now = real_monotonic()
                if not slept and now - started > 0.15:
                    written = all(read_pid(path) is not None for path in paths)
                    if written or now - started > 20:
                        slept.append(now)
                return wall + (3600 if slept else 0)

            real_spawn = subprocess.Popen
            read_fd, write_fd = os.pipe()

            def bounded_spawn(*args, **kwargs):
                process = real_spawn(*args, pass_fds=(write_fd,), **kwargs)
                os.close(write_fd)
                wait = process.wait
                process.wait = lambda timeout=None: wait(
                    timeout=DEADLINE if timeout is None else timeout
                )
                return process

            try:
                with (
                    patch.object(g.subprocess, "Popen", side_effect=bounded_spawn),
                    patch.object(g.time, "monotonic", return_value=started),
                    patch.object(g.time, "time", side_effect=sleeping_clock),
                ):
                    self.assertEqual(g.supervise(wall + DEADLINE, command), 124)
                for path in paths:
                    self.wait_pid(path)
                self.assertTrue(
                    slept, "the code under test never read the jumped clock"
                )
                self.assertLess(real_monotonic() - slept[0], 1.35)
                # Both processes inherit the writer; EOF proves neither remains alive.
                self.assertTrue(select.select([read_fd], [], [], 1)[0])
                self.assertEqual(os.read(read_fd, 1), b"")
            finally:
                os.close(read_fd)
                for path in paths:
                    if (pid := read_pid(path)) is not None:
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass

    def test_backward_clock_cannot_extend_parent_or_supervisor_deadline(self):
        real_time = time.time
        for supervisor in (False, True):
            with self.subTest(supervisor=supervisor):
                started = time.monotonic()
                wall = real_time()
                command = [sys.executable, "-c", "import time; time.sleep(1)"]
                with patch.object(
                    g.time,
                    "time",
                    side_effect=lambda: (
                        wall - (3600 if time.monotonic() - started > 0.03 else 0)
                    ),
                ):
                    if supervisor:
                        with patch.dict(
                            os.environ,
                            GITHUB_POLL_MONOTONIC_DEADLINE=str(started + 0.3),
                        ):
                            time.sleep(0.04)
                            self.assertEqual(g.supervise(wall + 0.3, command), 124)
                    else:
                        with self.assertRaises(g._Expired):
                            with g.call_deadline(0.15):
                                time.sleep(1)
                self.assertLess(time.monotonic() - started, 0.8)

    def test_expiry_disarms_ticks_while_capture_reaps(self):
        spawned, finished = [], []
        real_spawn = subprocess.Popen
        real_cleanup = g.kill_capture

        def spawn(*args, **kwargs):
            process = real_spawn(*args, **kwargs)
            spawned.append(process)
            return process

        def slow_cleanup(process):
            time.sleep(0.4)
            real_cleanup(process)
            finished.append(True)

        try:
            with (
                patch.object(g.subprocess, "Popen", side_effect=spawn),
                patch.object(g, "kill_capture", side_effect=slow_cleanup),
            ):
                with self.assertRaises(g._Expired):
                    with g.call_deadline(0.1):
                        g.capture(
                            [sys.executable, "-c", "import time; time.sleep(60)"],
                            env=None,
                            pass_fds=(),
                            timeout=10,
                        )
            self.assertEqual(finished, [True])
            self.assertIsNotNone(spawned[0].poll())
        finally:
            for process in spawned:
                real_cleanup(process)
                process.wait(timeout=1)

    def test_sigkill_supervisor_or_capture_group_still_cleans_cli_descendants(self):
        import tempfile

        for entire_group in (False, True):
            with (
                self.subTest(entire_group=entire_group),
                tempfile.TemporaryDirectory() as directory,
            ):
                paths = [
                    Path(directory) / name
                    for name in ("gh.pid", "descendant.pid", "supervisor.pid")
                ]
                command = [
                    sys.executable,
                    "-c",
                    (
                        "import os,signal,time; from pathlib import Path; "
                        "signal.signal(signal.SIGTERM, signal.SIG_IGN); child=os.fork(); "
                        f"Path({str(paths[0])!r} if child else {str(paths[1])!r}).write_text(f'{{os.getpid()}}\\n'); "
                        "time.sleep(60)"
                    ),
                ]
                env = dict(
                    os.environ,
                    GITHUB_POLL_DEADLINE=str(time.time() + 5),
                    GITHUB_POLL_MONOTONIC_DEADLINE=str(time.monotonic() + 5),
                )
                process = subprocess.Popen(
                    g.supervised(command, env),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )
                paths[2].write_text(f"{process.pid}\n")
                try:
                    for path in paths[:2]:
                        self.wait_pid(path)
                    kill = os.killpg if entire_group else os.kill
                    kill(int(paths[2].read_text()), signal.SIGKILL)
                    g.kill_capture(process)
                    process.wait(timeout=1)
                    self.assertTrue(
                        select.select([process.stdout], [], [], 1)[0],
                        "hung CLI descendants survived supervisor SIGKILL",
                    )
                    self.assertEqual(process.stdout.read(1), b"")
                finally:
                    for path in paths:
                        if (pid := read_pid(path)) is not None:
                            try:
                                os.kill(pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                    process.wait(timeout=1)
                    process.stdout.close()
                    process.stderr.close()

    def test_successful_supervisor_does_not_signal_reaped_cli_pid(self):
        process = Mock(returncode=0)
        process.wait.return_value = 0
        with (
            patch.object(g.subprocess, "Popen", return_value=process),
            patch.object(g.os, "killpg") as kill,
        ):
            self.assertEqual(g.supervise(time.time() + 5, ["gh"]), 0)
        kill.assert_not_called()

    def test_capture_permission_error_is_ignored_only_for_an_exited_child(self):
        for state in ("exited", "exiting", "live"):
            with self.subTest(state=state):
                process = Mock()
                process.poll.return_value = (
                    -signal.SIGKILL if state == "exited" else None
                )
                if state == "live":
                    process.wait.side_effect = subprocess.TimeoutExpired(["child"], 1)
                else:
                    process.wait.return_value = -signal.SIGKILL
                denied = PermissionError(1, "Operation not permitted")
                with patch.object(g.os, "killpg", side_effect=denied):
                    if state == "live":
                        with self.assertRaises(PermissionError) as caught:
                            g.kill_capture(process)
                        self.assertIs(caught.exception, denied)
                    else:
                        g.kill_capture(process)
