"""Worker thresholds and architect decisions; no messaging or process control."""

import json
import os
import re
import sys
from decimal import Decimal
from pathlib import Path


def _models_cache_path(codex_home=None):
    base = Path(codex_home) if codex_home is not None else Path.home() / ".codex"
    return base / "models_cache.json"


def model_window(value, *, codex_home=None):
    window = value.get("window")
    if isinstance(window, str) and window.isascii() and window.isdecimal():
        window = int(window)
    if type(window) is int and window > 0:
        return window
    model = value.get("model", "")
    if model.startswith("gpt-"):
        try:
            cache = json.loads(_models_cache_path(codex_home).read_text())
        except (OSError, ValueError):
            return None
        rows = cache.get("models") if isinstance(cache, dict) else None
        if not isinstance(rows, list):
            return None
        window = None
        for row in rows:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("slug"), str)
                or type(row.get("context_window")) is not int
                or row["context_window"] <= 0
            ):
                return None
            if row["slug"] == model:
                pct = (
                    row.get("effective_context_window_percent")
                    if codex_home is not None
                    else None
                )
                if pct is not None and (type(pct) is not int or not 1 <= pct <= 100):
                    return None
                window = (
                    row["context_window"] * pct // 100
                    if pct is not None
                    else row["context_window"]
                )
        return window if window is None or window > 0 else None
    return None


def limits(value, *, codex_home=None):
    soft = int(os.environ.get("ORCH_WORKER_SOFT_TOKENS", 300000))
    hard = int(os.environ.get("ORCH_WORKER_HARD_TOKENS", 450000))
    window = model_window(value, codex_home=codex_home)
    hard = min(hard, int(window * 0.6)) if window is not None else max(soft, hard)
    return soft, hard


def used_tokens(value, *, codex_home=None):
    if value.get("tokens") is not None:
        return int(value["tokens"])
    window = model_window(value, codex_home=codex_home)
    if window is not None and value.get("remaining") is not None:
        remaining = Decimal(str(value["remaining"]))
        if remaining.is_finite():
            return (100 - remaining) * window / 100
    return None


def stage(value, *, codex_home=None):
    soft, hard = limits(value, codex_home=codex_home)
    tokens = used_tokens(value, codex_home=codex_home)
    if tokens is not None:
        return "HARD" if tokens >= hard else "SOFT" if tokens >= soft else None
    if value.get("remaining") is not None:
        if 100 - float(value["remaining"]) >= float(
            os.environ.get("ORCH_RECYCLE_PCT", 55)
        ):
            return "SOFT"
    return None


def decision(
    value,
    answer="",
    slot=False,
    elapsed=0,
    idle=False,
    pending=False,
    hard_pending=False,
):
    """Called by the architect with a fresh reading and verified live slot ownership."""
    if slot:
        return "WAIT_SLOT"
    if hard_pending or stage(value) == "HARD":
        return "HANDOFF_CALL_BOUNDARY"
    if answer.strip().removesuffix(".").upper() == "NOW":
        return "HANDOFF"
    finish = re.fullmatch(
        r"FINISH\s+([0-9]+)(k)?\s+(\S.*)", answer.strip(), re.IGNORECASE
    )
    if finish:
        soft, hard = limits(value)
        needed = int(finish[1]) * (1000 if finish[2] else 1)
        current = used_tokens(value)
        base = soft if current is None else max(soft, current)
        projected = base + needed
        return "WAIT_DONE" if projected < hard else "HANDOFF_CLEAN_POINT"
    if elapsed >= int(os.environ.get("ORCH_WORKER_ASK_TIMEOUT_S", 600)):
        return "ASK" if idle else "REASK_WHEN_IDLE"
    if not answer and (pending or elapsed > 0):
        return "WAIT_REPLY"
    return "ASK" if not answer else "ASK_VALID_REPLY"


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
    import orch_settings

    try:
        os.environ.update(
            orch_settings.resolved_global(
                orch_settings.config_path(os.environ), os.environ
            )
        )
    except orch_settings.ConfigError as error:
        sys.exit(f"ERROR: {error}")
    print(decision(**json.load(sys.stdin)))
