#!/usr/bin/env bash
# Starts a Gemini (agy) worker in an existing herdr pane:
#   gemini-start.sh <agent-name> <pane-id> <worker|smart> <report-dir> [--add-dir <linked-worktree>]...
# <report-dir> is a direct subfolder of ~/.claude/worker-reports, created when missing.
# It adds the pane's folder to trustedWorkspaces in agy's settings, so agy shows no trust prompt.
# The model comes from models.gemini_worker or models.gemini_smart (agy model ids, e.g. gemini-4-neon-medium).
case ${ZSH_EVAL_CONTEXT:-} in *:file*) echo "run it, do not source it" >&2; return 1 ;; esac
[ -n "${BASH_VERSION:-}" ] || exec bash "$0" "$@"
set -euo pipefail

root="$(cd "$(dirname "$0")" && pwd)"
. "$root/watchers/coord-lib.sh"

[ $# -ge 4 ] || { echo "usage: gemini-start.sh <agent-name> <pane-id> <worker|smart> <report-dir> [--add-dir <linked-worktree>]..." >&2; exit 2; }
name=$1 pane=$2 tier=$3 report_dir=$4 report_arg=$4
shift 4
case "$tier" in worker | smart) ;; *) echo "gemini-start.sh: tier must be worker or smart, not '$tier'" >&2; exit 2 ;; esac
orch_validate_worker_name gemini-start.sh "$name"

reports="$HOME/.claude/worker-reports"
report_dir=${report_dir%/}
sub=${report_dir#"$reports"/}
case "$sub" in "$report_dir" | "" | . | .. | */*) sub= ;; esac
if [ -z "$sub" ] || [ -L "$report_dir" ] || { [ -e "$report_dir" ] && [ ! -d "$report_dir" ]; }; then
  echo "gemini-start.sh: report-dir must be a direct subfolder of $reports and not a link or file: '$report_arg'" >&2
  exit 2
fi

orch_load_config
setting=ORCH_GEMINI_WORKER_MODEL
[ "$tier" = worker ] || setting=ORCH_GEMINI_SMART_MODEL
# One Gemini model serves both tiers (same rule as Codex).
model=${!setting:-}
case "$model" in "" | "<"*">")
  other=ORCH_GEMINI_SMART_MODEL
  [ "$tier" = worker ] || other=ORCH_GEMINI_WORKER_MODEL
  model=${!other:-}
  ;;
esac
not_configured="gemini-start.sh: gemini is not configured; set models.gemini_worker or models.gemini_smart (ORCH_GEMINI_WORKER_MODEL, ORCH_GEMINI_SMART_MODEL) in $(orch_config_path)"
if ! orch_provider_enabled gemini; then
  [ -z "${ORCH_PROVIDERS:-}" ] || { echo "gemini-start.sh: gemini is off; add \"gemini\" to providers.enabled (ORCH_PROVIDERS) in $(orch_config_path)" >&2; exit 1; }
  echo "$not_configured" >&2
  exit 1
fi
case "$model" in "" | "<"*">") echo "$not_configured" >&2; exit 1 ;; esac

linked_worktree() {
  local entry
  {
    # The first record names the main worktree.
    IFS= read -r -d '' entry || return 1
    while IFS= read -r -d '' entry; do
      [ "$entry" != "worktree $1" ] || return 0
    done
  } < <(git -C "$1" worktree list --porcelain -z 2>/dev/null)
  return 1
}

agent_args=(--model "$model" --mode accept-edits --sandbox)
while [ "$#" -gt 0 ]; do
  if [ "$1" != --add-dir ] || [ "$#" -lt 2 ]; then
    echo "gemini-start.sh: expected --add-dir <absolute-linked-worktree>" >&2
    exit 2
  fi
  case "$2" in /*) ;; *) echo "gemini-start.sh: --add-dir needs an absolute path" >&2; exit 2 ;; esac
  dir=$(cd -P -- "$2" && pwd -P) || exit 2
  if ! linked_worktree "$dir"; then
    echo "gemini-start.sh: --add-dir needs the root of a linked Git worktree: '$2'" >&2
    exit 2
  fi
  agent_args+=(--add-dir "$dir")
  shift 2
done

plugin="$HOME/.gemini/config/plugins/ai-agent-orchestration"
for f in plugin.json rules/AGENTS.md rules/orch-agy-sandbox.md; do
  [ -e "$plugin/$f" ] || { echo "gemini-start.sh: $plugin/$f is missing or dangling, so agy would start without the orch skills and your rules; run install.sh" >&2; exit 1; }
done
[ -e "$plugin/hooks.json" ] || { echo "gemini-start.sh: $plugin/hooks.json is missing, so agy would run commands without the Bash guard; run install.sh" >&2; exit 1; }

# followed <path>: the file its symlinks end at, in a physical folder. A relative target starts at its link's folder.
followed() {
  local path=$1 link
  while [ -L "$path" ]; do
    link=$(readlink "$path")
    case "$link" in /*) path=$link ;; *) path=$(dirname "$path")/$link ;; esac
  done
  printf '%s/%s' "$(cd -P "$(dirname "$path")" && pwd -P)" "${path##*/}"
}

wrapper="$HOME/.local/bin/orch-signal-agy"
self=$(followed "$0")
checkout=$(cd -P "$(dirname "$self")/.." && pwd -P)
# The wrapper runs the orch-signal beside the file its links end at; a hard link has another folder.
{ [ -e "$wrapper" ] && [ "$(followed "$wrapper")" = "$checkout/orch-signal-agy" ]; } || { echo "gemini-start.sh: $wrapper is missing or is not this checkout's wrapper; run install.sh" >&2; exit 1; }
[ -x "$wrapper" ] || { echo "gemini-start.sh: $wrapper is not executable; run install.sh" >&2; exit 1; }
# agy matches a command rule word by word.
case "$wrapper" in *[[:space:]]*) echo "gemini-start.sh: the path $wrapper holds a space, so no command rule can name it" >&2; exit 1 ;; esac

herdr_bin=${ORCH_HERDR_BIN:-herdr}
orch_need_cmd "$herdr_bin"
orch_need_cmd jq
cwd=$("$herdr_bin" pane get "$pane" | jq -er '.result.pane.cwd') || { echo "gemini-start.sh: cannot read the directory of pane $pane" >&2; exit 1; }
case "$cwd" in /*) ;; *) echo "gemini-start.sh: pane $pane has no absolute directory: '$cwd'" >&2; exit 1 ;; esac

"$ORCH_LOADER_PYTHON" -I "$checkout/lib/agy_settings.py" trust "$cwd"

slots=${ORCH_HEAVY_SLOTS_DIR:-"$HOME/.claude/heavy-slots"}
mkdir -p "$report_dir" "$slots"

exec "$herdr_bin" agent start "$name" --kind agy --pane "$pane" -- "${agent_args[@]}"
