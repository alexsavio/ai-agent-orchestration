"""`<stem>.remind` deadlines paired with companion files, and reopening due items."""

import os
import subprocess
import tempfile
import time
from pathlib import Path

OPENED = 0
ALREADY_OPEN = 73
REOPEN_BUDGET = 20
OPEN_TIMEOUT = 10


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(text.strip() + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def remind_path(question):
    return Path(question).with_suffix(".remind")


def write_remind(question, until):
    atomic_write(remind_path(question), repr(float(until)))


def opened(opener, slug, question):
    try:
        return opener(slug, question) in (OPENED, ALREADY_OPEN)
    except (OSError, subprocess.SubprocessError):
        return False


def reminder_snapshot(path):
    try:
        info = path.stat()
        return info.st_dev, info.st_ino, path.read_text()
    except OSError:
        return None


def reopen_due(directory, now, opener, budget=None, clock=time.monotonic, suffix=".md"):
    """Reopen items whose `<stem>.remind` deadline has passed (`question` has `suffix`).
    `opener(slug, target)` returns `OPENED`, `ALREADY_OPEN`, or a non-zero failure status.
    Unlinks `.remind` on success only if its file identity and content match the due file read before opening."""
    budget = REOPEN_BUDGET if budget is None else budget
    reopened, started = [], clock()
    for path in sorted(Path(directory).glob("*.remind"), key=reminder_age):
        question = path.with_suffix(suffix)
        before = reminder_snapshot(path)
        if before is None:
            continue
        try:
            until = float(before[2])
        except ValueError:
            path.unlink(missing_ok=True)
            continue
        if not question.is_file():
            path.unlink(missing_ok=True)
        elif until <= now and clock() - started < budget:
            if opened(opener, path.stem, question):
                if reminder_snapshot(path) == before:
                    path.unlink(missing_ok=True)
                reopened.append(path.stem)
            elif reminder_snapshot(path) == before:
                try:
                    os.utime(path)
                except FileNotFoundError:
                    pass
    return reopened


def reminder_age(path):
    try:
        return path.stat().st_mtime_ns, path.name
    except OSError:
        return 0, path.name
