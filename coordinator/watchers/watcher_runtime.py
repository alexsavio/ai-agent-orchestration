"""Bounded execution for Unix watcher services and foreground monitors."""

import contextlib
import faulthandler
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
import github_poll  # noqa: E402
from question_lock import wait_group_gone  # noqa: E402

COMMAND_TIMEOUT = 45
ITERATION_TIMEOUT = 600
LOCK_TIMEOUT = 5
TRACEBACK_GRACE = 30
_HARD_DEADLINES = []
_SOFT_DEADLINES = []
_ACTIVE_PROCESS = None
_ACTIVE_PROBE = None


def kill_command(process):
    # The PID identifies a private process group.
    try:
        github_poll.kill_capture(process)
    except (ProcessLookupError, PermissionError):
        pass


def stop_probe(process):
    kill_command(process)
    wait_group_gone(process, 1)


@contextlib.contextmanager
def probe_process(argv, **kwargs):
    global _ACTIVE_PROBE
    if threading.current_thread() is not threading.main_thread():
        with subprocess.Popen(argv, start_new_session=True, **kwargs) as process:
            try:
                yield process
            finally:
                stop_probe(process)
        return

    process = None
    pending = set()

    def defer(signum, _frame):
        pending.add(signum)

    def terminate(signum, _frame):
        raise SystemExit(128 + signum)

    stops = (signal.SIGTERM, signal.SIGINT)
    signals = (*stops, signal.SIGALRM)
    handlers = {signum: signal.signal(signum, defer) for signum in signals}
    try:
        try:
            process = subprocess.Popen(argv, start_new_session=True, **kwargs)
            _ACTIVE_PROBE = process
        finally:
            for signum, handler in handlers.items():
                signal.signal(
                    signum, terminate if signum == signal.SIGTERM else handler
                )
            for signum in signals:
                if signum in pending:
                    pending.remove(signum)
                    signal.raise_signal(signum)
        yield process
    finally:
        for signum in stops:
            signal.signal(signum, defer)
        try:
            if process is not None:
                with process:
                    stop_probe(process)
        finally:
            _ACTIVE_PROBE = None
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
            for signum in stops:
                if signum in pending:
                    signal.raise_signal(signum)


def run(argv, timeout=None):
    if os.path.basename(argv[0]) == "gh":
        return github_poll.run(
            argv,
            lambda env, pass_fds: _run(
                github_poll.supervised(argv, env), timeout, env, pass_fds
            ),
            timeout=COMMAND_TIMEOUT if timeout is None else timeout,
        )
    return _run(argv, timeout)


def _run(argv, timeout=None, env=None, pass_fds=()):
    """A command owns its descendants; cleanup never waits for inherited pipe EOF."""
    global _ACTIVE_PROCESS
    for pending in _SOFT_DEADLINES:
        if pending["expired"]:
            raise TimeoutError(f"pass deadline exceeded: {pending['label']}")
    timeout = COMMAND_TIMEOUT if timeout is None else timeout
    process = None
    pending_signals = set()

    def defer_signal(signum, _frame):
        pending_signals.add(signum)

    # Defer Python delivery rather than block SIGALRM's OS mask, which a
    # spawned command would inherit. The C-level backstop remains armed.
    previous_handler = signal.signal(signal.SIGALRM, defer_signal)

    def terminated(signum, _frame):
        raise SystemExit(128 + signum)

    previous_int = signal.signal(signal.SIGINT, defer_signal)
    previous_term = signal.signal(signal.SIGTERM, defer_signal)
    try:
        try:
            # Git diagnostics are matched in English.
            env = (
                dict(os.environ, LC_ALL="C")
                if os.path.basename(argv[0]) == "git"
                else env
            )
            process = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                env=env,
                **({"pass_fds": pass_fds} if pass_fds else {}),
            )
            _ACTIVE_PROCESS = process
        finally:
            signal.signal(signal.SIGALRM, previous_handler)
            signal.signal(signal.SIGINT, previous_int)
            signal.signal(signal.SIGTERM, terminated)
            # Both soft exceptions and hard exits now see the owned group.
            for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGALRM):
                if signum in pending_signals:
                    signal.raise_signal(signum)
        stdout, stderr = process.communicate(timeout=timeout)
        if process.returncode:
            kill_command(process)
        # Preserve byte-level line endings for legacy diffs, decode stdout
        # strictly, and keep malformed diagnostic bytes readable.
        return subprocess.CompletedProcess(
            argv, process.returncode, stdout.decode(), stderr.decode(errors="replace")
        )
    except BaseException:
        if process is not None:
            kill_command(process)
            # Reap only our child, never wait for a descendant to release pipe EOF.
            process.wait(timeout=1)
        raise
    finally:
        if process is not None:
            process.stdout.close()
            process.stderr.close()
        _ACTIVE_PROCESS = None
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)


def arm_traceback_backstop():
    if _HARD_DEADLINES:
        remaining = min(_HARD_DEADLINES) - time.monotonic()
        faulthandler.dump_traceback_later(
            max(0.001, remaining + TRACEBACK_GRACE), file=2, exit=True
        )
    else:
        faulthandler.cancel_dump_traceback_later()


class _KeptAlarm:
    """An enclosing alarm handler, kept when its timer is due within the new deadline."""

    def __init__(self, owner, handler):
        self.owner = owner
        self.handler = handler

    def __call__(self, signum, frame):
        if (
            frame
            and frame.f_code is _EXIT_CODE
            and frame.f_locals["self"] is self.owner
        ):
            # The restore leaves the timer as the alarm found it.
            timer = signal.getitimer(signal.ITIMER_REAL)
            self.owner._restore()
            signal.setitimer(signal.ITIMER_REAL, *timer)
        self.handler(signum, frame)

    def __getattr__(self, name):
        # Nested deadlines read state off the installed handler.
        return getattr(self.handler, name)


class deadline:
    """Hard exit bypasses broad read-error handlers and releases locks on death.

    Only used by the main thread. Nested guards retain the earlier deadline.
    SIGALRM also interrupts an in-process read/lock, with no child to time out.
    """

    def __init__(self, seconds, label, *, soft=False):
        self.seconds = seconds
        self.label = label
        self.soft = soft

    def __enter__(self):
        seconds, label, soft = self.seconds, self.label, self.soft
        previous_handler = signal.getsignal(signal.SIGALRM)
        previous_timer = signal.getitimer(signal.ITIMER_REAL)
        started = time.monotonic()
        pending = {"expired": False, "label": label}
        self._pending = pending

        def expired(_signal, frame):
            if soft:
                expired._spent = True
                pending["expired"] = True
                if (
                    frame
                    and frame.f_code is _EXIT_CODE
                    and frame.f_locals["self"] is self
                ):
                    # The body is done, but __exit__ has not reached its restore.
                    restore()
                elif previous_timer[0]:
                    # Keep the enclosing hard alarm live if a collector catches this.
                    signal.signal(signal.SIGALRM, previous_handler)
                    signal.setitimer(
                        signal.ITIMER_REAL,
                        max(0.001, previous_timer[0] - (time.monotonic() - started)),
                    )
                raise TimeoutError(f"pass deadline exceeded: {label} ({seconds}s)")
            blocking = None
            try:
                # Restore the shared open-file-description flag before exiting.
                blocking = os.get_blocking(2)
                os.set_blocking(2, False)
                os.write(
                    2, f"watcher deadline exceeded: {label} ({seconds}s)\n".encode()
                )
                process = _ACTIVE_PROBE or _ACTIVE_PROCESS
                if process is not None:
                    os.write(2, f"active command: {process.args!r}\n".encode())
                faulthandler.dump_traceback(file=2, all_threads=True)
            except OSError:
                pass
            finally:
                try:
                    if _ACTIVE_PROBE is not None:
                        stop_probe(_ACTIVE_PROBE)
                    elif _ACTIVE_PROCESS is not None:
                        kill_command(_ACTIVE_PROCESS)
                    if blocking is not None:
                        os.set_blocking(2, blocking)
                finally:
                    os._exit(70)

        def restore():
            spent = getattr(previous_handler, "_spent", False) or getattr(
                previous_handler, "_fired", False
            )
            # A spent handler that installed its own enclosing alarm keeps it live.
            if not spent or signal.getsignal(signal.SIGALRM) in (
                handler,
                previous_handler,
            ):
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, previous_handler)
                if previous_timer[0] and not spent:
                    signal.setitimer(
                        signal.ITIMER_REAL,
                        max(0.001, previous_timer[0] - (time.monotonic() - started)),
                        previous_timer[1],
                    )
            if soft:
                _SOFT_DEADLINES[:] = [p for p in _SOFT_DEADLINES if p is not pending]
            else:
                if started + seconds in _HARD_DEADLINES:
                    _HARD_DEADLINES.remove(started + seconds)
                arm_traceback_backstop()

        self._restore = restore
        keep_previous = previous_timer[0] > 0 and previous_timer[0] <= seconds
        handler = expired
        if keep_previous:
            handler = previous_handler
            if callable(previous_handler):
                handler = _KeptAlarm(self, previous_handler)
        try:
            if soft:
                _SOFT_DEADLINES.append(pending)
            else:
                _HARD_DEADLINES.append(started + seconds)
                arm_traceback_backstop()
            signal.signal(signal.SIGALRM, handler)
            signal.setitimer(
                signal.ITIMER_REAL, previous_timer[0] if keep_previous else seconds
            )
        except BaseException:
            restore()
            raise

    def __exit__(self, *_exc):
        try:
            self._restore()
        except BaseException:
            self._restore()
            raise
        # Source-level OSError handlers can swallow the first signal. Keep an
        # exhausted pass from being committed as a success after they return.
        if self._pending["expired"]:
            raise TimeoutError(
                f"pass deadline exceeded: {self.label} ({self.seconds}s)"
            )


_EXIT_CODE = deadline.__exit__.__code__


def loop_clock():
    if sys.platform == "darwin":
        return time.clock_gettime(time.CLOCK_MONOTONIC)
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


def sleep(interval, clock=None, wait=None):
    """No wall-clock arithmetic; waits are capped at five seconds."""
    clock, wait = clock or loop_clock, wait or time.sleep
    end = clock() + interval
    while True:
        remaining = max(0, end - clock())
        if not remaining:
            return
        wait(min(5, remaining))


def iterations(interval, repeat=True, label="iteration", budget=ITERATION_TIMEOUT):
    while True:
        with (
            deadline(budget, label) if budget is not None else contextlib.nullcontext()
        ):
            yield
        if not repeat:
            return
        sleep(interval)
