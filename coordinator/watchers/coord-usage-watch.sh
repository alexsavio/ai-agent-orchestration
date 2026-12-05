#!/bin/bash
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
. "$root/coord-lib.sh"
orch_load_config
orch_watcher_python
exec "$ORCH_WATCHER_PYTHON" "$root/usage_watch.py" "$@"
