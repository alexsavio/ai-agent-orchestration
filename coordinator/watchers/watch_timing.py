"""Scheduling and heartbeat tolerances shared by producers and diagnostics."""

WATCH_TIMING = {
    "context": {"soft_budget": 120, "interval": 300, "heartbeat_grace": 900},
    "workers": {"soft_budget": 120, "interval": 60, "heartbeat_grace": 900},
    "hog": {"soft_budget": 120, "interval": 5, "heartbeat_grace": 900},
    "balance": {"soft_budget": 300, "interval": 60, "heartbeat_grace": 900},
    "host": {"soft_budget": 120, "interval": 60, "heartbeat_grace": 900},
    "prs": {"soft_budget": 600, "interval": 60, "heartbeat_grace": 900},
    "audit": {"soft_budget": 1800, "interval": 1800, "heartbeat_grace": 4500},
    "pulls": {"soft_budget": 600, "interval": 150, "heartbeat_grace": 900},
    "todo": {"soft_budget": 120, "interval": 60, "heartbeat_grace": 900},
    "answers": {"soft_budget": 120, "interval": 60, "heartbeat_grace": 900},
}
