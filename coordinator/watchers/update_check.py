"""Finds and installs new commits of the orchestrator clone for the settings popup.

Each Updater runs one check or one update at a time; a started update outlives it,
and a lock in the clone allows one update per clone.
"""

import contextlib
import fcntl
import os
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

BRANCH = "main"
SHOWN = 8
FETCH_S = 60
PULL_S = 120
GIT_S = 15
LOG_TAIL = 64 * 1024
KILL_GRACE_S = 2
LOCK_NAME = "orch-update.lock"
RUNNING = "An update is already running."
TOO_LONG = "git took too long"
CHECKING = "Checking for updates..."
CURRENT = "Orchestrator is up to date."
PULLING = "Updating: getting the new changes..."
INSTALLING = "Updating: installing..."
UPDATED = "Updated. Close and reopen this popup to use the new version."
INSTALL_MARK = "== install"


class Blocked(Exception):
    """The clone must not be updated from the popup; the message says why."""


def end_group(process):
    """Ends a command and its children: SIGTERM lets git drop its locks, then SIGKILL."""
    with contextlib.suppress(OSError):
        os.killpg(process.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(KILL_GRACE_S)
    with contextlib.suppress(OSError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


class Runs:
    """The git commands of checks in progress; close() ends them and refuses new ones."""

    def __init__(self):
        self.lock, self.processes, self.closed = threading.Lock(), set(), False

    def start(self, *args, **kwargs):
        with self.lock:
            if self.closed:
                raise RuntimeError("the popup closed")
            process = subprocess.Popen(*args, **kwargs)
            self.processes.add(process)
            return process

    def done(self, process):
        with self.lock:
            self.processes.discard(process)

    def close(self):
        with self.lock:
            self.closed, processes = True, list(self.processes)
        for process in processes:
            end_group(process)


def git(repo, *args, timeout=GIT_S, runs=None):
    """The output of one git command; RuntimeError carries git's own reason."""
    runs = runs or Runs()
    process = runs.start(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    try:
        out, err = process.communicate(timeout=timeout)
    except BaseException:
        end_group(process)
        process.stdout.close()
        process.stderr.close()
        raise
    finally:
        runs.done(process)
    if process.returncode:
        raise RuntimeError(reason(err, repo))
    return out.strip()


def reason(output, repo):
    """The one line of a command's output that says what went wrong."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    marked = [
        x for x in lines if x.startswith(("fatal:", "error:", "ERROR:", "REFUSED:"))
    ]
    line = marked[0] if marked else lines[-1] if lines else "no reason given"
    for prefix in ("fatal: ", "error: ", "ERROR: "):
        line = line.removeprefix(prefix)
    return line.replace(str(repo), "the orchestrator folder")


@contextlib.contextmanager
def clone_lock(repo, runs=None):
    """Holds the clone's update lock; Blocked when an update has it."""
    if not Path(repo).is_dir():
        raise RuntimeError("the orchestrator folder is missing")
    folder = git(repo, "rev-parse", "--absolute-git-dir", runs=runs)
    with (Path(folder) / LOCK_NAME).open("a") as held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Blocked(RUNNING) from None
        yield


def require_clean_main(repo, runs=None):
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD", runs=runs)
    if branch != BRANCH:
        where = "no branch" if branch == "HEAD" else f"branch {branch}"
        raise Blocked(
            f"This copy is on {where}, not {BRANCH}, so it cannot be updated here."
        )
    if git(repo, "status", "--porcelain", runs=runs):
        raise Blocked("This copy has local changes, so it cannot be updated here.")


def check(repo, runs=None):
    """The lines to show and whether an update can be offered."""

    def ask(*args, timeout=GIT_S):
        return git(repo, *args, timeout=timeout, runs=runs)

    try:
        with clone_lock(repo, runs):
            pass
        require_clean_main(repo, runs)
        ask("fetch", "--quiet", timeout=FETCH_S)
        if int(ask("rev-list", "--count", "@{u}..HEAD")):
            raise Blocked(
                "This copy has its own commits, so it cannot be updated here."
            )
        count = int(ask("rev-list", "--count", "HEAD..@{u}"))
        if not count:
            return [CURRENT], False
        subjects = ask("log", f"-{SHOWN}", "--format=%s", "HEAD..@{u}")
    except Blocked as blocked:
        return [str(blocked)], False
    except subprocess.TimeoutExpired:
        return [f"Could not check for updates: {TOO_LONG}"], False
    except (OSError, RuntimeError) as error:
        return [f"Could not check for updates: {error}"], False
    noun = "change" if count == 1 else "changes"
    lines = [f"Update available: {count} new {noun}.", ""]
    lines += [f"- {subject}" for subject in subjects.splitlines()]
    if count > SHOWN:
        lines.append(f"and {count - SHOWN} more")
    return lines, True


class Updater:
    """What the update tab shows; lines and offer change only through check, update and poll."""

    def __init__(self):
        self.lines, self.offer = [CHECKING], False
        self.thread, self.found = None, None
        self.process, self.log, self.repo = None, None, None
        self.ran, self.runs = False, Runs()

    def close(self):
        """Ends a check in progress; a started update keeps running."""
        self.runs.close()

    def busy(self):
        return self.thread is not None or self.process is not None

    def check(self, repo):
        """Looks for new commits in the background; an update's result stays."""
        if self.busy() or self.ran:
            return
        self.lines, self.offer = [CHECKING], False

        def work():
            self.found = check(repo, self.runs)

        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()

    def update(self, repo):
        """Starts the offered update in its own session, writing to a log file."""
        if self.busy() or not self.offer:
            return
        self.repo, self.offer, self.ran = repo, False, True
        self.lines = [PULLING]
        try:
            with tempfile.NamedTemporaryFile(
                prefix="orch-update-", suffix=".log", delete=False
            ) as log:
                self.log = Path(log.name)
                self.process = subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve()), str(repo)],
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    start_new_session=True,
                )
        except OSError as error:
            self.lines = [f"Update failed: {error.strerror or error}"]

    def output(self):
        with self.log.open("rb") as log:
            log.seek(max(0, log.seek(0, os.SEEK_END) - LOG_TAIL))
            return log.read().decode(errors="replace")

    def poll(self):
        """Takes over whatever the background work has produced."""
        if self.thread and not self.thread.is_alive():
            self.thread = None
            if self.found:
                self.lines, self.offer = self.found
                self.found = None
            else:
                self.lines = ["Could not check for updates: the check stopped"]
        if self.process:
            code = self.process.poll()
            text = self.output()
            head, mark, installed = text.partition(INSTALL_MARK)
            if code is None:
                self.lines = [INSTALLING if mark else PULLING]
                return
            self.process = None
            self.log.unlink(missing_ok=True)
            if code:
                why = reason(installed if mark else head, self.repo)
                self.lines = [f"Update failed: {why}"]
            else:
                self.lines = [UPDATED]


def run_update(repo):
    """Pulls and installs; run as its own process so closing the popup leaves it whole."""
    try:
        with clone_lock(repo):
            require_clean_main(repo)
            git(repo, "pull", "--ff-only", "--quiet", timeout=PULL_S)
            print(INSTALL_MARK, flush=True)
            # No timeout: stopping install.sh partway leaves the links half made.
            return subprocess.run(["./install.sh"], cwd=repo).returncode
    except Blocked as blocked:
        why = "an update is already running" if str(blocked) == RUNNING else blocked
    except subprocess.TimeoutExpired:
        why = TOO_LONG
    except (OSError, RuntimeError) as error:
        why = error
    print(f"ERROR: {why}", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(run_update(sys.argv[1]))
