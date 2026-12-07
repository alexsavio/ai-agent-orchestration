#!/usr/bin/env python3
"""Serialized, retry-safe GitHub CLI writes and Actions dispatches.

Only an explicit secondary-limit/abuse response is retried.  Any transport
failure is intentionally terminal: the server may already have applied a
write, so replaying it could duplicate comments, reviews, or dispatches.
"""

import argparse
import fcntl
import io
import math
import os
import subprocess
import sys
import time

import github_poll

MAX_ATTEMPTS = 4
DEFAULT_TIMEOUT = 300
MAX_TIMEOUT = 600
WITHDRAWAL_FLAGS = {"ready": "--undo", "merge": "--disable-auto"}
VALUE_FLAGS = {
    "-R",
    "--repo",
    "-A",
    "--author-email",
    "-b",
    "--body",
    "-F",
    "--body-file",
    "-t",
    "--subject",
    "--match-head-commit",
}


def gate_target(args):
    """Resolve the selector separately from options that take a value."""
    if args[:1] != ["pr"]:
        return None
    command = None
    selector = None
    repo = None
    match_head = None
    flags = []
    withdrawals = {}
    positional = False
    remaining = iter(args[1:])
    for arg in remaining:
        if not positional and arg == "--":
            positional = True
            continue
        if not positional and arg.startswith("-"):
            name, equals, value = arg.partition("=")
            if (
                not equals
                and arg[:2] in {"-R", "-A", "-b", "-F", "-t"}
                and len(arg) > 2
            ):
                name, equals, value = arg[:2], "=", arg[2:]
            if name in VALUE_FLAGS:
                if not equals:
                    value = next(remaining, None)
                    if value is None:
                        raise ValueError(f"flag needs an argument: {name}")
                if name in {"-R", "--repo"}:
                    repo = value
                elif name == "--match-head-commit":
                    match_head = value
                else:
                    flags.extend((name, value))
            else:
                flags.append(arg)
                if name in WITHDRAWAL_FLAGS.values():
                    withdrawals[name] = not equals or value in {
                        "1",
                        "t",
                        "T",
                        "true",
                        "True",
                        "TRUE",
                    }
        elif command is None:
            if arg not in WITHDRAWAL_FLAGS:
                return None
            command = arg
        elif selector is not None:
            raise ValueError("expected a single pull request selector")
        else:
            selector = arg
    if command is None or withdrawals.get(WITHDRAWAL_FLAGS[command]):
        return None
    return command, selector, repo, match_head, flags


def gate_write(target, timeout):
    import orch_gate

    command, selector, repo, match_head, flags = target
    lines = io.StringIO()
    pr = orch_gate.check(
        selector, repo=repo, allow_opt_out=True, timeout=min(45, timeout), stream=lines
    )
    if pr is None:
        sys.stderr.write(lines.getvalue())
        return None
    if command == "merge":
        head = pr["headRefOid"]
        if match_head is not None and match_head != head:
            raise ValueError(
                f"the requested merge head differs from the verified head {head}"
            )
        flags.extend(("--match-head-commit", head))
    return ["pr", command, *flags, "--", pr["url"]]


def positive_float(value, name):
    try:
        parsed = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"{name} must be a number") from error
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError(f"{name} must be non-negative")
    return parsed


def timeout_value(value):
    timeout = positive_float(value, "timeout")
    if timeout > MAX_TIMEOUT:
        raise argparse.ArgumentTypeError(f"timeout must be at most {MAX_TIMEOUT}s")
    return timeout


def configuration():
    base = positive_float(
        os.environ.get("GITHUB_WRITE_BACKOFF_BASE", "60"), "backoff base"
    )
    jitter = positive_float(os.environ.get("GITHUB_WRITE_JITTER_MAX", "5"), "jitter")
    return base, jitter


def cooldown_remaining(path):
    try:
        import json

        until = float(json.loads(path.read_text()).get("until", 0))
        if not math.isfinite(until) or until > time.time() + github_poll.MAX_DELAY + 5:
            return 0
        return max(0, until - time.time())
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        return 0


def sleep_until_ready(path, deadline):
    delay = cooldown_remaining(path)
    if not delay:
        return
    if time.monotonic() + delay >= deadline:
        raise TimeoutError(
            f"GitHub write cooldown needs {delay:.1f}s; caller timeout would expire"
        )
    time.sleep(delay)


def replay_safe(argv):
    args = argv[1:] if argv[:1] == ["gh"] else argv
    if args[:1] == ["api"]:
        return not any(
            arg == "--paginate" or arg.startswith("--paginate=") for arg in args
        )
    return args[:2] == ["workflow", "run"]


def reads_stdin(argv):
    for index, arg in enumerate(argv):
        next_arg = argv[index + 1] if index + 1 < len(argv) else ""
        if arg in ("--input", "--body-file") and next_arg == "-":
            return True
        if arg in ("--input=-", "--body-file=-"):
            return True
        if arg in ("-F", "--field", "-f", "--raw-field") and (
            next_arg == "@-" or next_arg.endswith("=@-")
        ):
            return True
        if arg.startswith(("-F", "-f")) and (
            arg[2:] == "@-" or arg[2:].endswith("=@-")
        ):
            return True
        if arg.startswith(("--field=", "--raw-field=")) and arg.endswith("=@-"):
            return True
    return argv[:2] == ["workflow", "run"] and "--json" in argv


def limit_not_replayed(result, path):
    wait = cooldown_remaining(path)
    detail = result.stderr.strip()
    result.stderr = "\n".join(
        part
        for part in (
            detail,
            "GitHub secondary/rate limit confirmed; command not replayed because it may have side effects beyond one request."
            + (f" Shared cooldown: {wait:.1f}s." if wait else ""),
        )
        if part
    )
    return result


def run(argv, *, timeout=DEFAULT_TIMEOUT, stdin=None):
    """Run one idempotency-unsafe CLI command, retrying only proven limits."""
    if timeout <= 0:
        raise TimeoutError("GitHub write timeout must be positive")
    base, jitter = configuration()
    directory = github_poll.state_directory()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = directory / "github-write.lock"
    holder_path = directory / "github-write-holder.json"
    started = time.monotonic()
    deadline = started + timeout
    target = gate_target(argv[1:])
    with open(lock_path, "a+") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "GitHub write timeout waiting for another retry; "
                        + github_poll.holder_message(
                            directory, "github-write-holder.json"
                        )
                    )
                time.sleep(min(0.05, deadline - time.monotonic()))
        github_poll.write_state(holder_path, {"pid": os.getpid(), "since": time.time()})
        try:
            attempt = 0
            while attempt < MAX_ATTEMPTS:
                sleep_until_ready(directory / "github.json", deadline)
                remaining = deadline - time.monotonic()
                if remaining < 2:
                    raise TimeoutError(
                        "GitHub write timeout exhausted before an attempt"
                    )
                if target is not None:
                    gated_args = gate_write(target, remaining)
                    if gated_args is None:
                        return subprocess.CompletedProcess(argv, 1, "", "")
                    argv = [argv[0], *gated_args]
                    remaining = deadline - time.monotonic()
                    if remaining < 2:
                        raise TimeoutError(
                            "GitHub write timeout exhausted after the gate check"
                        )
                try:
                    result = github_poll.run(
                        argv,
                        lambda env, pass_fds: github_poll.capture(
                            github_poll.supervised(argv, env),
                            env=env,
                            pass_fds=pass_fds,
                            timeout=remaining,
                            input=stdin,
                        ),
                        timeout=remaining,
                        retry_base=base,
                        retry_jitter=(0, jitter),
                    )
                except (github_poll.Busy, github_poll.Cooldown):
                    # Admission failed before gh started, so no write outcome exists.
                    if target is not None:
                        raise TimeoutError(
                            "GitHub write admission changed after the gate check; write not attempted"
                        ) from None
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            "GitHub write deadline exceeded; write not attempted"
                        ) from None
                    continue
                attempt += 1
                if result.returncode == 0:
                    return result
                # Only this invocation can prove a limit response. A reader may
                # publish a shared cooldown after our write completes, but that
                # cannot make an uncertain write safe to replay.
                if getattr(result, "github_limited", False):
                    if not replay_safe(argv) or (
                        reads_stdin(argv[1:]) and stdin is None
                    ):
                        return limit_not_replayed(result, directory / "github.json")
                    if attempt == MAX_ATTEMPTS:
                        raise RuntimeError("GitHub write retry attempts exhausted")
                    continue
                return result
        finally:
            holder_path.unlink(missing_ok=True)
    raise AssertionError("unreachable")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--timeout",
        type=timeout_value,
        default=DEFAULT_TIMEOUT,
    )
    parser.add_argument("gh", nargs=argparse.REMAINDER, help="arguments passed to gh")
    args = parser.parse_args()
    if not args.gh:
        parser.error(
            "pass gh arguments, for example: api -X POST repos/owner/repo/issues"
        )
    stdin = (
        sys.stdin.read() if reads_stdin(args.gh) and not sys.stdin.isatty() else None
    )
    try:
        result = run(["gh", *args.gh], timeout=args.timeout, stdin=stdin)
    except (
        OSError,
        TimeoutError,
        RuntimeError,
        ValueError,
        subprocess.TimeoutExpired,
    ) as error:
        print(str(error), file=sys.stderr)
        return 1
    sys.stdout.write(result.stdout)
    if result.stderr:
        print(result.stderr, file=sys.stderr)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
