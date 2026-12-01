#!/usr/bin/env bash
# Starts a Cursor CLI worker in an existing herdr pane:
#   cursor-start.sh <agent-name> <pane-id> <worker|smart> [--no-trust]
# The model comes from models.cursor_worker or models.cursor_smart (Cursor CLI model ids, e.g. grok-4.7-medium).
# --no-trust leaves workspace trust prompts enabled for foreign PR reviews.
case ${ZSH_EVAL_CONTEXT:-} in *:file*) echo "run it, do not source it" >&2; return 1 ;; esac
[ -n "${BASH_VERSION:-}" ] || exec bash "$0" "$@"
set -euo pipefail

root="$(cd "$(dirname "$0")" && pwd)"
. "$root/watchers/coord-lib.sh"

[ $# -ge 3 ] || { echo "usage: cursor-start.sh <agent-name> <pane-id> <worker|smart> [--no-trust]" >&2; exit 2; }
name=$1 pane=$2 tier=$3
shift 3
case "$tier" in worker | smart) ;; *) echo "cursor-start.sh: tier must be worker or smart, not '$tier'" >&2; exit 2 ;; esac
orch_validate_worker_name cursor-start.sh "$name"
trust=(--trust)
if [ $# -gt 0 ]; then
  if [ $# -eq 1 ] && [ "$1" = --no-trust ]; then
    trust=()
  else
    echo "cursor-start.sh: takes no extra arguments except --no-trust" >&2
    exit 2
  fi
fi

orch_load_config
setting=ORCH_CURSOR_WORKER_MODEL
[ "$tier" = worker ] || setting=ORCH_CURSOR_SMART_MODEL
# One Cursor model serves both tiers (same rule as Codex).
model=${!setting:-}
case "$model" in "" | "<"*">")
  other=ORCH_CURSOR_SMART_MODEL
  [ "$tier" = worker ] || other=ORCH_CURSOR_WORKER_MODEL
  model=${!other:-}
  ;;
esac
not_configured="cursor-start.sh: cursor is not configured; set models.cursor_worker or models.cursor_smart (ORCH_CURSOR_WORKER_MODEL, ORCH_CURSOR_SMART_MODEL) in $(orch_config_path)"
if ! orch_provider_enabled cursor; then
  [ -z "${ORCH_PROVIDERS:-}" ] || { echo "cursor-start.sh: cursor is off; add \"cursor\" to providers.enabled (ORCH_PROVIDERS) in $(orch_config_path)" >&2; exit 1; }
  echo "$not_configured" >&2
  exit 1
fi
case "$model" in "" | "<"*">") echo "$not_configured" >&2; exit 1 ;; esac

herdr_bin=${ORCH_HERDR_BIN:-herdr}
orch_need_cmd "$herdr_bin"

# The real file its symlinks end at, in a physical folder.
# Do not run the binary: another vendor's CLI may open a sign-in or update itself.
followed() {
  local path=$1 link hops=0 dir phys
  while [ -L "$path" ]; do
    hops=$((hops + 1))
    [ "$hops" -le 40 ] || return 2
    link=$(readlink "$path") || break
    case "$link" in
      /*) path=$link ;;
      *) path=$(dirname "$path")/$link ;;
    esac
  done
  dir=$(dirname "$path")
  if phys=$(cd -P "$dir" 2>/dev/null && pwd -P); then
    dir=$phys
  fi
  printf '%s/%s' "$dir" "${path##*/}"
}

cursor_cli_refuse() {
  echo "cursor-start.sh: cursor-agent is not the Cursor CLI (resolves to $1); the user runs cursor-agent update --channel cursor, then start again" >&2
  exit 1
}

cursor_cli_broken() {
  echo "cursor-start.sh: cursor-agent is not on PATH, or its link is broken or loops; the user installs or repairs the Cursor CLI, then start again" >&2
  exit 1
}

# https://cursor.com/install (one script for Linux and macOS) installs to
# ~/.local/share/cursor-agent/versions/<version>/ and links ~/.local/bin/cursor-agent
# and ~/.local/bin/agent to versions/<version>/cursor-agent. Match that, not a vendor name.
agent=$(command -v cursor-agent 2>/dev/null || true)
if [ -z "$agent" ]; then
  cursor_cli_broken
fi
if ! real=$(followed "$agent"); then
  cursor_cli_broken
fi
if [ -L "$real" ]; then
  cursor_cli_broken
fi
if [ "${real##*/}" != cursor-agent ]; then
  cursor_cli_refuse "$real"
fi
version_dir=${real%/*}
versions_dir=${version_dir%/*}
if [ "${versions_dir##*/}" != versions ]; then
  cursor_cli_refuse "$real"
fi

exec "$herdr_bin" agent start "$name" --kind cursor --pane "$pane" -- --model "$model" ${trust[@]+"${trust[@]}"}
