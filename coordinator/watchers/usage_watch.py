#!/usr/bin/env python3
"""Refresh ~/.claude/coordinator/usage-cache.json on a fixed interval."""

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent.parent / "lib"))

import usage_data  # noqa: E402
import watcher_runtime as runtime  # noqa: E402

PASS_BUDGET = 30


def watch_pass(environ=None, now=None):
    env = os.environ if environ is None else environ
    if not usage_data.auto_refresh_enabled(env):
        return None
    home = Path(env.get("HOME") or Path.home())
    codex_home = Path(env.get("CODEX_HOME") or home / ".codex")
    stamp = time.time() if now is None else now
    return usage_data.collect_limits(home, codex_home, lambda: False, stamp)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--interval", type=int, default=usage_data.REFRESH_INTERVAL)
    args = parser.parse_args(argv)
    if args.interval < 5:
        parser.error("interval must be >= 5")
    for _ in runtime.iterations(args.interval, args.loop, "usage", budget=PASS_BUDGET):
        watch_pass()
    return 0


if __name__ == "__main__":
    sys.exit(main())
