"""All Python test cases isolate HOME, service managers and Herdr from the host."""

import atexit
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = {"launchctl", "systemctl", "herdr"}
if not os.environ.get("AO_TEST_SANDBOX"):
    raise RuntimeError("Run tests through tests/run.sh")
TEST_TOOLS_DIR = Path(tempfile.mkdtemp(prefix="watcher-test-tools-"))
TEST_TOOL_LOG = TEST_TOOLS_DIR / "calls"
for tool in TOOLS:
    stub = TEST_TOOLS_DIR / tool
    stub.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >>"$TEST_TOOL_LOG"\n')
    stub.chmod(0o755)
SCRUB = Path(__file__).resolve().parents[2] / "tests/scrub-env.bash"
scrubbed = subprocess.check_output(
    ["/bin/bash", "-pc", '. "$1" && scrub_test_env && env -0', "scrub", str(SCRUB)],
    env={key: value for key, value in os.environ.items() if key != "BASH_ENV"},
)
kept = dict(
    os.fsdecode(entry).split("=", 1) for entry in scrubbed.split(b"\0") if entry
)
for key in ("GIT_CONFIG_GLOBAL", "PYTHONNOUSERSITE"):
    os.environ[key] = kept[key]
PATH_OVERRIDES = {
    "AGY_CONVERSATIONS_DIR",
    "CLAUDE_CONFIG_DIR",
    "GITHUB_POLL_STATE",
    "PR_TABS_LOG",
    "XDG_CONFIG_HOME",
    "XDG_STATE_HOME",
}
for key in tuple(os.environ):
    if key not in kept or key in PATH_OVERRIDES:
        os.environ.pop(key)
(TEST_TOOLS_DIR / "home").mkdir()
python3 = TEST_TOOLS_DIR / "python3"
python3.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
python3.chmod(0o755)
os.environ.update(
    {
        "HOME": str(TEST_TOOLS_DIR / "home"),
        "PATH": f"{TEST_TOOLS_DIR}:{os.environ.get('PATH', '')}",
        "HERDR_BIN_PATH": str(TEST_TOOLS_DIR / "herdr"),
        "ORCH_USER_QUESTIONS_DIR": str(TEST_TOOLS_DIR / "questions"),
        "TEST_TOOL_LOG": str(TEST_TOOL_LOG),
        "GITHUB_POLL_STATE_DIR": str(TEST_TOOLS_DIR / "github-poll"),
    }
)
atexit.register(shutil.rmtree, TEST_TOOLS_DIR, ignore_errors=True)

import discovery  # noqa: E402

discovery.state_path = lambda: TEST_TOOLS_DIR / "open-work.json"


def open_work(repos="", clones=""):
    """A patch that makes discovery.repos report the space-separated repos and clones."""
    from unittest.mock import patch

    found = dict(repos=repos.split(), clones=clones.split())
    return patch.object(discovery, "repos", lambda command, work=None: dict(found))


def guard_popen(spawn, base):
    def isolated_popen(args, *positional, **kwargs):
        env = kwargs.get("env")
        if env is None:
            env = os.environ
        if kwargs.get("shell"):
            raise AssertionError("Python tests must use explicit subprocess argv")
        argv = shlex.split(args) if isinstance(args, str) else args
        executable = os.fsdecode(kwargs.get("executable") or argv[0])
        if Path(executable).name in {"env", "sh", "bash", "zsh", "dash", "ksh", "fish"}:
            raise AssertionError(f"Command wrapper blocked: {executable}")
        if Path(executable).name in TOOLS:
            resolved = (
                executable
                if "/" in executable
                else shutil.which(executable, path=env.get("PATH", os.defpath))
            )
            if resolved != str(base / Path(executable).name):
                raise AssertionError(f"Host tool blocked: {executable}")
        return spawn(args, *positional, **kwargs)

    return isolated_popen


class IsolatedTestCase(unittest.TestCase):
    pass


subprocess.Popen = guard_popen(subprocess.Popen, TEST_TOOLS_DIR)
