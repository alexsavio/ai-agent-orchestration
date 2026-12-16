"""Finds and installs new commits of the orchestrator clone for the settings popup.

Each Updater runs one check or one update at a time; a started update outlives it,
and a lock in the clone allows one update per clone.
"""

import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

BRANCH = "main"
SHOWN = 8
POPUP_SHOWN = 5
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
UPDATING_TOOLS = "Updating: updating tools..."
UPDATED = "Updated. Close and reopen this popup to use the new version."
TOOLS_BUSY = "Updated orchestrator; another tool update batch is already running."
TOOLS_FAILED = "Updated orchestrator; a tool update failed (see Doctor update log)."
FAILED = "Update failed:"
CODE_CHANGED = "The code on disk changed. Close and reopen this popup."
INSTALL_MARK = "== install"
STEP_MARK = "@step "
# install.sh's step words and the state shown for each.
STEP_STATES = {
    "plan": "waiting",
    "running": "running",
    "done": "done",
    "failed": "failed",
}
TOOLS_MARK = "== tools"
INSTALL_PATHS = Path(__file__).resolve().parents[2] / "install-paths"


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


def installed_paths(environ=None):
    env = os.environ if environ is None else environ
    home = Path(env.get("HOME") or Path.home())
    launcher = home / ".claude/chrome-pr-tabs/pr-tabs-host"
    chrome = launcher.is_file() and os.access(launcher, os.X_OK)
    paths = []
    for line in INSTALL_PATHS.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        kind, pathspec = line.split(maxsplit=1)
        if kind != "chrome" or chrome:
            paths.append(pathspec)
    return paths


def installed_changes(repo, before, after, paths, runs=None):
    log = git(
        repo,
        "log",
        "--full-history",
        "--simplify-merges",
        "--date-order",
        "--diff-merges=first-parent",
        "--diff-filter=ACDMRTUXB",
        "--no-renames",
        "--no-patch",
        "--no-show-signature",
        "--format=%H%x00%s",
        f"{before}..{after}",
        "--",
        *paths,
        runs=runs,
    )
    return [line.split("\0", 1) for line in log.split("\n")] if log else []


def inspect_clone(
    repo, runs=None, fetch=True, shown=SHOWN, current_range=None, environ=None
):
    """State of repo against its upstream; fetch=False reads only local refs."""

    def ask(*args, timeout=GIT_S):
        return git(repo, *args, timeout=timeout, runs=runs)

    try:
        with clone_lock(repo, runs):
            pass
        require_clean_main(repo, runs)
        if fetch:
            ask("fetch", "--quiet", timeout=FETCH_S)
        head, tip = ask("rev-parse", "HEAD", "@{u}").splitlines()
        if head != tip and int(ask("rev-list", "--count", f"{tip}..{head}")):
            raise Blocked(
                "This copy has its own commits, so it cannot be updated here."
            )
        paths = installed_paths(environ)
        checked_range = [head, tip, paths]
        changes = []
        if head != tip and checked_range != current_range:
            changes = installed_changes(repo, head, tip, paths, runs=runs)
    except Blocked as blocked:
        return {
            "offer": False,
            "current": False,
            "update_sha": "",
            "count": 0,
            "subjects": [],
            "error": str(blocked),
        }
    except subprocess.TimeoutExpired:
        return {
            "offer": False,
            "current": False,
            "update_sha": "",
            "count": 0,
            "subjects": [],
            "error": f"Could not check for updates: {TOO_LONG}",
        }
    except (OSError, RuntimeError) as error:
        return {
            "offer": False,
            "current": False,
            "update_sha": "",
            "count": 0,
            "subjects": [],
            "error": f"Could not check for updates: {error}",
        }
    return {
        "offer": bool(changes),
        "current": not changes,
        "update_sha": changes[0][0] if changes else "",
        "current_range": checked_range if not changes else None,
        "count": len(changes),
        "subjects": [subject for _, subject in changes[:shown]],
        "error": None,
    }


def file_watch(path):
    """Returns a check that stays true once the file's bytes differ from the bytes now."""

    def read():
        try:
            return Path(path).read_bytes()
        except OSError:
            return None

    before, changed = read(), False

    def check():
        nonlocal changed
        changed = changed or read() != before
        return changed

    return check


def reopen_line(updates):
    """What to show once the code changed; only our own successful update is "Updated"."""
    succeeded = updates.ran and not updates.lines[-1:][0].startswith(FAILED)
    return UPDATED if succeeded else CODE_CHANGED


def format_status(info, heading="Update available:", tail=".", shown=SHOWN):
    if info["error"]:
        return [info["error"]], False
    if not info["offer"]:
        return [CURRENT], False
    count = info["count"]
    noun = "change" if count == 1 else "changes"
    lines = [f"{heading} {count} new {noun}{tail}", ""]
    lines += [f"- {subject}" for subject in info["subjects"]]
    if count > shown:
        lines.append(f"and {count - shown} more")
    return lines, True


def check(repo, runs=None):
    """The lines to show and whether an update can be offered."""
    return format_status(inspect_clone(repo, runs=runs))


class Updater:
    """What the update view shows; lines and offer change only through seed, check, update and poll."""

    def __init__(
        self,
        heading="Update available:",
        tail=".",
        shown=SHOWN,
        updated=UPDATED,
    ):
        self.heading, self.tail, self.shown, self.updated = (
            heading,
            tail,
            shown,
            updated,
        )
        self.lines, self.offer, self.update_sha = [CHECKING], False, ""
        self.thread, self.found = None, None
        self.process, self.log, self.repo = None, None, None
        self.saw_install, self.saw_tools = False, False
        self.ran, self.runs = False, Runs()
        self.steps, self.read_to = {}, 0

    def close(self):
        """Ends a check in progress; a started update keeps running."""
        self.runs.close()

    def busy(self):
        return self.thread is not None or self.process is not None

    def seed(self, repo, environ=None):
        """Loads an available update from local refs."""
        if self.busy() or self.ran:
            return False
        info = inspect_clone(
            repo, self.runs, fetch=False, shown=self.shown, environ=environ
        )
        if not info["offer"]:
            return False
        self.lines, self.offer = format_status(
            info, self.heading, self.tail, self.shown
        )
        self.update_sha = info["update_sha"]
        return True

    def check(self, repo):
        """Looks for new commits in the background; an update's result stays."""
        if self.busy() or self.ran:
            return
        self.lines, self.offer = [CHECKING], False

        def work():
            if (
                self.heading == "Update available:"
                and self.tail == "."
                and self.shown == SHOWN
            ):
                self.found = (*check(repo, self.runs), "")
            else:
                info = inspect_clone(repo, self.runs, fetch=True, shown=self.shown)
                lines, offer = format_status(info, self.heading, self.tail, self.shown)
                self.found = (lines, offer, info["update_sha"])

        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()

    def update(
        self, repo, commands=None, state_folder=None, notify=False, environ=None
    ):
        """Starts the offered update in its own session, writing to a log file."""
        if self.busy() or not self.offer:
            return
        self.repo, self.offer, self.ran = repo, False, True
        self.saw_install, self.saw_tools = False, False
        self.lines = [PULLING]
        argv = [sys.executable, str(Path(__file__).resolve()), str(repo)]
        spawn_env = {**os.environ, **(environ or {})}
        try:
            with tempfile.NamedTemporaryFile(
                prefix="orch-update-", suffix=".log", delete=False
            ) as log:
                self.log = Path(log.name)
                if commands or notify:
                    with tempfile.TemporaryFile(mode="w+") as plan:
                        json.dump(
                            {
                                "commands": commands or [],
                                "folder": str(state_folder or ""),
                                "notify": bool(notify),
                            },
                            plan,
                        )
                        plan.seek(0)
                        self.process = subprocess.Popen(
                            [*argv, "--with-tools"],
                            stdin=plan,
                            stdout=log,
                            stderr=log,
                            env=spawn_env,
                            start_new_session=True,
                        )
                else:
                    self.process = subprocess.Popen(
                        argv,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=log,
                        env=spawn_env,
                        start_new_session=True,
                    )
        except OSError as error:
            self.lines = [f"{FAILED} {error.strerror or error}"]

    def output(self):
        with self.log.open("rb") as log:
            log.seek(max(0, log.seek(0, os.SEEK_END) - LOG_TAIL))
            text = log.read().decode(errors="replace")
        lines = text.splitlines(keepends=True)
        return "".join(x for x in lines if not x.startswith(STEP_MARK))

    def read_steps(self):
        """Takes the step changes from the whole lines added to the log."""
        with self.log.open("rb") as log:
            log.seek(self.read_to)
            for line in log:
                if not line.endswith(b"\n"):
                    break
                self.read_to += len(line)
                text = line.decode(errors="replace").rstrip("\n")
                if text.startswith(STEP_MARK):
                    word, _, name = text.removeprefix(STEP_MARK).partition(" ")
                    if word in STEP_STATES:
                        self.steps[name] = STEP_STATES[word]

    def step_lines(self):
        return [f"{state:<8} {name}" for name, state in self.steps.items()]

    def poll(self):
        """Takes over whatever the background work has produced."""
        if self.thread and not self.thread.is_alive():
            self.thread = None
            if self.found:
                self.lines, self.offer, sha = self.found
                if sha:
                    self.update_sha = sha
                self.found = None
            else:
                self.lines = ["Could not check for updates: the check stopped"]
        if self.process:
            code = self.process.poll()
            self.read_steps()
            text = self.output()
            head, mark, installed = text.partition(INSTALL_MARK)
            if mark:
                self.saw_install = True
            if TOOLS_MARK in (installed if mark else text).splitlines():
                self.saw_tools = True
            if code is None:
                head_line = (
                    UPDATING_TOOLS
                    if self.saw_tools
                    else INSTALLING
                    if self.saw_install or self.steps
                    else PULLING
                )
                self.lines = [head_line]
                if self.steps:
                    self.lines += ["", *self.step_lines()]
                return
            self.process = None
            self.log.unlink(missing_ok=True)
            if self.saw_tools and code == 2:
                result = TOOLS_BUSY
            elif self.saw_tools and code:
                result = TOOLS_FAILED
            elif code:
                why = reason(installed if mark else head, self.repo)
                result = f"{FAILED} {why}"
                for name, state in self.steps.items():
                    if state == "running":
                        self.steps[name] = "failed"
            else:
                result = self.updated
            self.lines = [*self.step_lines(), ""] if self.steps else []
            self.lines.append(result)


def run_update(repo, plan=None):
    """Pulls and installs; run as its own process so closing the popup leaves it whole."""
    try:
        with clone_lock(repo):
            require_clean_main(repo)
            before = None
            if plan and plan.get("notify"):
                with contextlib.suppress(
                    OSError, RuntimeError, subprocess.SubprocessError
                ):
                    before = git(repo, "rev-parse", "HEAD")
            git(repo, "pull", "--ff-only", "--quiet", timeout=PULL_S)
            print(INSTALL_MARK, flush=True)
            # No timeout: stopping install.sh partway leaves the links half made.
            env = {**os.environ, "ORCH_INSTALL_PROGRESS": "1"}
            code = subprocess.run(
                ["./install.sh"], cwd=repo, stdin=subprocess.DEVNULL, env=env
            ).returncode
            if code:
                return code
            if plan and plan.get("notify") and before:
                try:
                    after = git(repo, "rev-parse", "HEAD")
                    count = len(
                        installed_changes(repo, before, after, installed_paths())
                    )
                    if count:
                        import update_popup

                        update_popup.record_completed_update(repo, count)
                except (
                    OSError,
                    RuntimeError,
                    ValueError,
                    subprocess.SubprocessError,
                ) as error:
                    print(f"WARNING: post-update note failed: {error}", flush=True)
            if not plan or not plan.get("commands"):
                return 0
        print(TOOLS_MARK, flush=True)
        lib_dir = str(Path(__file__).resolve().parents[2] / "lib")
        if lib_dir not in sys.path:
            sys.path.insert(0, lib_dir)
        import doctor_tab

        folder = (
            Path(plan["folder"])
            if plan.get("folder")
            else doctor_tab.state_folder(os.environ)
        )
        try:
            batch = doctor_tab.start_batch(folder, plan["commands"])
        except BlockingIOError:
            return 2
        return 3 if batch.wait() else 0
    except Blocked as blocked:
        why = "an update is already running" if str(blocked) == RUNNING else blocked
    except subprocess.TimeoutExpired:
        why = TOO_LONG
    except (OSError, RuntimeError) as error:
        why = error
    print(f"ERROR: {why}", flush=True)
    return 1


if __name__ == "__main__":
    extra = json.load(sys.stdin) if "--with-tools" in sys.argv[2:] else None
    sys.exit(run_update(sys.argv[1], extra))
