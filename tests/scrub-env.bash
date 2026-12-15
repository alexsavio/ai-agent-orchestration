#!/usr/bin/env bash
# Compatible with macOS bash 3.2.

scrub_test_env() {
  local name
  for name in $(compgen -e); do
    case $name in
      ORCH_TEST_JOBS) ;; # The runner's own job count.
      GIT_* | HERDR_* | ORCH_* | CONFIG_FILE | CODEX_HOME | XDG_CACHE_HOME) unset "$name" ;;
    esac
  done
  export PYTHONNOUSERSITE=1 GIT_CONFIG_GLOBAL=/dev/null
  # Keep mise's trust state dir when tests move HOME so host shims stay trusted.
  export MISE_STATE_DIR="${MISE_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/mise}"
}
