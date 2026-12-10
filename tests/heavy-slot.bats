#!/usr/bin/env bats

setup() {
  ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
  HELPER="$ROOT/heavy-slot"
  TMP=$(mktemp -d "${TMPDIR:-/tmp}/heavy-slot-bats.XXXXXX")
  export ORCH_HEAVY_SLOTS_DIR="$TMP/slots"
  export ORCH_HEAVY_SLOTS_MAX=4
  export TEST_ROOT="$TMP"
  export HOME="$TMP/home"
  TEST_HOME=
  mkdir -p "$ORCH_HEAVY_SLOTS_DIR" "$HOME"
}

teardown() {
  for pid in $(jobs -p); do kill "$pid" 2>/dev/null || true; done
  for pid in $(jobs -p); do wait "$pid" 2>/dev/null || true; done
  [ -z "$TEST_HOME" ] || rm -rf "$TEST_HOME"
  rm -rf "$TMP"
}

wait_for_file() {
  local file=$1 tries=0
  while { [ ! -e "$file" ] || [ ! -s "$file" ]; } && [ "$tries" -lt 100 ]; do sleep 0.05; tries=$((tries + 1)); done
  [ -s "$file" ]
}

run_with_timeout() {
  # shellcheck disable=SC2016 # Python receives this program literally.
  run python3 -c '
import subprocess
import sys

try:
    result = subprocess.run(sys.argv[1:], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=5)
except subprocess.TimeoutExpired as error:
    if error.stdout:
        sys.stdout.write(error.stdout)
    print("command timed out after 5 seconds", file=sys.stderr)
    raise SystemExit(124)

sys.stdout.write(result.stdout)
raise SystemExit(result.returncode)
' "$@"
}

refused_and_alive() {
  [ "$status" -eq 65 ]
  [[ "$output" == *"refused: $1"*"nothing signalled"* ]]
  kill -0 "$FAKE_PID"
}

@test "a chain of symlinks to heavy-slot loads the checkout's library" {
  ln -s "$HELPER" "$TMP/hop"
  ln -s "$TMP/hop" "$TMP/heavy-slot"
  mkdir -p "$TMP/coordinator/watchers"
  # shellcheck disable=SC2016 # The fake library expands $TEST_ROOT when it runs.
  echo 'touch "$TEST_ROOT/fake-lib-loaded"' >"$TMP/coordinator/watchers/coord-lib.sh"
  run "$TMP/heavy-slot" count
  [ "$status" -eq 0 ]
  [ "$output" = 0 ]
  [ ! -e "$TMP/fake-lib-loaded" ]
}

@test "a missing configuration file keeps the default slot limit" {
  run env -u ORCH_HEAVY_SLOTS_MAX -u ORCH_CONFIG HOME="$TMP" "$HELPER" count
  [ "$status" -eq 0 ]
  [ "$output" = 0 ]
}

@test "an explicitly selected missing or non-file config fails even with an override" {
  for config in "$TMP/missing.env" "$TMP"; do
    run env ORCH_HEAVY_SLOTS_MAX=8 ORCH_CONFIG="$config" "$HELPER" count
    [ "$status" -eq 78 ]
    [ "$output" = "heavy-slot: cannot load $config: not a regular file" ]
  done
}

@test "a dangling configuration symlink fails loudly" {
  config="$TMP/dangling.env"
  ln -s "$TMP/missing-config-target" "$config"
  run env -u ORCH_HEAVY_SLOTS_MAX ORCH_CONFIG="$config" "$HELPER" count
  [ "$status" -eq 78 ]
  [ "$output" = "heavy-slot: cannot load $config: not a regular file" ]
}

@test "a valid configuration sets the slot limit" {
  config="$TMP/valid.toml"
  printf '[heavy_slots]\nmax = 6\n' >"$config"
  run env -u ORCH_HEAVY_SLOTS_MAX ORCH_CONFIG="$config" "$HELPER" count
  [ "$status" -eq 0 ]
  [ "$output" = 0 ]
}

@test "an unknown key in the configuration fails loudly" {
  config="$TMP/unknown.toml"
  printf '[heavy_slots]\nmaxx = 6\n' >"$config"
  run env -u ORCH_HEAVY_SLOTS_MAX ORCH_CONFIG="$config" "$HELPER" count
  [ "$status" -eq 78 ]
  [ "$output" = "heavy-slot: cannot load $config: heavy_slots.maxx: unknown key" ]
}

@test "a missing default configuration beside an old orchestration.env asks for install.sh" {
  mkdir -p "$HOME/.claude"
  printf 'ORCH_HEAVY_SLOTS_MAX="6"\n' >"$HOME/.claude/orchestration.env"
  run env -u ORCH_HEAVY_SLOTS_MAX -u ORCH_CONFIG "$HELPER" count
  [ "$status" -eq 78 ]
  [ "$output" = "heavy-slot: cannot load $HOME/.claude/orchestration.toml: missing; run install.sh to convert $HOME/.claude/orchestration.env" ]
}

@test "a missing relative nested configuration path terminates" {
  workdir="$TMP/relative-config"
  mkdir "$workdir"
  # shellcheck disable=SC2016 # The child Bash expands these positional parameters.
  run_with_timeout bash -c 'cd "$1" && exec env -u ORCH_HEAVY_SLOTS_MAX ORCH_CONFIG="$2" "$3" count' bash "$workdir" 'missing/nested/config.env' "$HELPER"
  [ "$status" -eq 78 ]
  [[ "$output" == *"not a regular file"* ]]
}

@test "a missing bare relative configuration path terminates" {
  workdir="$TMP/bare-config"
  mkdir "$workdir"
  # shellcheck disable=SC2016 # The child Bash expands these positional parameters.
  run_with_timeout bash -c 'cd "$1" && exec env -u ORCH_HEAVY_SLOTS_MAX ORCH_CONFIG="$2" "$3" count' bash "$workdir" 'config.env' "$HELPER"
  [ "$status" -eq 78 ]
  [[ "$output" == *"not a regular file"* ]]
}

@test "an unreadable configuration file fails loudly" {
  config="$TMP/unreadable.env"
  printf 'ORCH_HEAVY_SLOTS_MAX=8\n' >"$config"
  chmod 000 "$config"
  run env -u ORCH_HEAVY_SLOTS_MAX ORCH_CONFIG="$config" "$HELPER" count
  chmod 600 "$config"
  [ "$status" -eq 78 ]
  [ "$output" = "heavy-slot: cannot load $config: not readable" ]
}

@test "an unsearchable configuration parent fails loudly" {
  [ "$(id -u)" -ne 0 ] || skip "root can search an unreadable directory"
  parent="$TMP/unsearchable-config"
  config="$parent/orchestration.env"
  mkdir "$parent"
  chmod 000 "$parent"
  run env -u ORCH_HEAVY_SLOTS_MAX ORCH_CONFIG="$config" "$HELPER" count
  chmod 700 "$parent"
  [ "$status" -eq 78 ]
  [ "$output" = "heavy-slot: cannot load $config: not a regular file" ]
}

@test "an unsearchable nested configuration ancestor is not treated as missing" {
  [ "$(id -u)" -ne 0 ] || skip "root can search an unreadable directory"
  parent="$TMP/unsearchable-ancestor"
  config="$parent/missing/nested/orchestration.env"
  mkdir "$parent"
  chmod 000 "$parent"
  run env -u ORCH_HEAVY_SLOTS_MAX ORCH_CONFIG="$config" "$HELPER" count
  [ "$status" -eq 78 ]
  [ "$output" = "heavy-slot: cannot load $config: not a regular file" ]
  run env ORCH_HEAVY_SLOTS_MAX=8 ORCH_CONFIG="$config" "$HELPER" count
  chmod 700 "$parent"
  [ "$status" -eq 78 ]
  [ "$output" = "heavy-slot: cannot load $config: not a regular file" ]
}

@test "an explicit slot limit overrides an unreadable configuration file" {
  config="$TMP/unreadable-override.env"
  printf 'this is not shell syntax\n' >"$config"
  chmod 000 "$config"
  run env ORCH_HEAVY_SLOTS_MAX=8 ORCH_CONFIG="$config" "$HELPER" count
  chmod 600 "$config"
  [ "$status" -eq 0 ]
  [ "$output" = "heavy-slot: cannot load $config: not readable; using defaults
0" ]
}

@test "an explicit slot limit still reads the configuration and an exported slot directory wins" {
  config="$TMP/override.toml"
  configured_dir="$TMP/configured-slots"
  mkdir -p "$configured_dir"
  printf '[heavy_slots]\ndir = "%s"\n' "$configured_dir" >"$config"
  printf '%s\n' "$$" >"$configured_dir/agent-config"
  run env -u ORCH_HEAVY_SLOTS_DIR ORCH_HEAVY_SLOTS_MAX=8 ORCH_CONFIG="$config" "$HELPER" count
  [ "$status" -eq 0 ]
  [ "$output" = 1 ]
  run env ORCH_HEAVY_SLOTS_MAX=8 ORCH_CONFIG="$config" "$HELPER" count
  [ "$status" -eq 0 ]
  [ "$output" = 0 ]
}

@test "an explicit slot limit uses defaults for a syntax-broken configuration" {
  config="$TMP/syntax-broken.toml"
  configured_dir="$TMP/partially-configured-slots"
  TEST_HOME=$(mktemp -d "${TMPDIR:-/tmp}/heavy-slot-home.XXXXXX")
  mkdir -p "$configured_dir"
  printf '[heavy_slots]\ndir = "%s"\nif then\n' "$configured_dir" >"$config"
  printf '%s\n' "$$" >"$configured_dir/agent-config"
  run env -u ORCH_HEAVY_SLOTS_DIR HOME="$TEST_HOME" ORCH_HEAVY_SLOTS_MAX=8 ORCH_CONFIG="$config" "$HELPER" count
  [ "$status" -eq 0 ]
  [[ "$output" == "heavy-slot: cannot load $config: invalid TOML: "*"; using defaults
0" ]]
}

install_disappearing_mkdir() {
  mkdir "$TMP/bin"
  # shellcheck disable=SC2016 # The helper must receive these expressions literally.
  printf '%s\n' '#!/bin/sh' \
    'if [ "${1:-}" = "$TARGET_DIR" ] && [ "$(cat "$MARKER" 2>/dev/null || printf 0)" -lt "${RELEASES:-1}" ]; then' \
    '  [ -d "$TARGET_DIR" ] || /bin/mkdir "$TARGET_DIR"' \
    '  /bin/rmdir "$TARGET_DIR"' \
    '  count=$(cat "$MARKER" 2>/dev/null || printf 0)' \
    '  printf "%s" "$((count + 1))" >"$MARKER"' \
    '  exit 1' \
    'fi' \
    'exec /bin/mkdir "$@"' >"$TMP/bin/mkdir"
  chmod +x "$TMP/bin/mkdir"
}

install_failing_mkdir() {
  mkdir "$TMP/bin"
  # shellcheck disable=SC2016 # The helper must receive these expressions literally.
  printf '%s\n' '#!/bin/sh' \
    'case "${1:-}" in' \
    '  "$FAIL_ROOT"/.write-probe.*) [ ! -e "$MARKER" ] && { : >"$MARKER"; exec /bin/mkdir "$@"; }; exit 1 ;;' \
    '  "$FAIL_ROOT"/.lock|"$FAIL_ROOT"/.lock-reclaim) exit 1 ;;' \
    'esac' \
    'exec /bin/mkdir "$@"' >"$TMP/bin/mkdir"
  chmod +x "$TMP/bin/mkdir"
}

install_arriving_lock() {
  mkdir "$TMP/bin"
  # shellcheck disable=SC2016 # The helpers must receive these expressions literally.
  printf '%s\n' '#!/bin/sh' \
    'if [ "${1:-}" = "$TARGET_DIR" ] && [ ! -e "$MK_MARKER" ]; then : >"$MK_MARKER"; exit 1; fi' \
    'exec /bin/mkdir "$@"' >"$TMP/bin/mkdir"
  # shellcheck disable=SC2016 # The helper must receive these expressions literally.
  printf '%s\n' '#!/bin/sh' \
    'if [ "${1:-}" = "-d" ] && [ "${2:-}" = "$TARGET_DIR" ] && [ ! -e "$CHECK_MARKER" ]; then' \
    '  : >"$CHECK_MARKER"' \
    '  (/bin/mkdir "$TARGET_DIR"; : >"$ARRIVAL_MARKER"; sleep 0.1; /bin/rmdir "$TARGET_DIR"; : >"$RELEASE_MARKER") &' \
    '  exit 1' \
    'fi' \
    'if [ "${1:-}" = "-e" ] && [ "${2:-}" = "$TARGET_DIR" ] && [ ! -e "$E_MARKER" ]; then' \
    '  while [ ! -e "$RELEASE_MARKER" ]; do sleep 0.01; done' \
    '  : >"$E_MARKER"' \
    '  exit 0' \
    'fi' \
    'exec /bin/test "$@"' >"$TMP/bin/test"
  printf '%s\n' 'enable -n test' >"$TMP/disable-test"
  chmod +x "$TMP/bin/mkdir" "$TMP/bin/test"
}

install_blocking_mkdir() {
  mkdir "$TMP/bin"
  printf '#!/bin/sh\nexit 1\n' >"$TMP/bin/mkdir"
  chmod +x "$TMP/bin/mkdir"
}

install_failing_mv() {
  mkdir "$TMP/bin"
  printf '#!/bin/sh\nexit 1\n' >"$TMP/bin/mv"
  chmod +x "$TMP/bin/mv"
}

@test "take fails immediately when the slot directory is not writable" {
  chmod u-w "$ORCH_HEAVY_SLOTS_DIR"
  run "$HELPER" take agent-read-only --wait-max 0 -- bash -c 'exit 0'
  chmod u+w "$ORCH_HEAVY_SLOTS_DIR"
  [ "$status" -eq 73 ]
  [ "$output" = "heavy-slot: cannot write $ORCH_HEAVY_SLOTS_DIR (sandbox?); run this command escalated" ]
}

@test "take fails before locking when its write probe cannot create a directory" {
  install_blocking_mkdir
  run env PATH="$TMP/bin:$PATH" "$HELPER" take agent-probe --wait-max 0 -- bash -c 'exit 0'
  [ "$status" -eq 73 ]
  [ "$output" = "heavy-slot: cannot write $ORCH_HEAVY_SLOTS_DIR (sandbox?); run this command escalated" ]
}

@test "take fails with a persistent non-directory admission lock at the deadline" {
  : >"$ORCH_HEAVY_SLOTS_DIR/.lock"
  run "$HELPER" take agent-lock-path --wait-max 0 -- bash -c 'exit 0'
  [ "$status" -eq 73 ]
  [ "$output" = "heavy-slot: not a directory: $ORCH_HEAVY_SLOTS_DIR/.lock" ]
}

@test "take retries when an admission lock disappears after mkdir reports contention" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock"
  install_disappearing_mkdir
  run env PATH="$TMP/bin:$PATH" TARGET_DIR="$ORCH_HEAVY_SLOTS_DIR/.lock" MARKER="$TMP/admission-race" "$HELPER" take agent-lock-race --wait-max 3 -- bash -c 'exit 0'
  [ "$status" -eq 0 ]
  [ -e "$TMP/admission-race" ]
}

@test "take retries when an admission lock disappears in consecutive mkdir attempts" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock"
  install_disappearing_mkdir
  run env PATH="$TMP/bin:$PATH" TARGET_DIR="$ORCH_HEAVY_SLOTS_DIR/.lock" MARKER="$TMP/admission-races" RELEASES=2 "$HELPER" take agent-lock-double-race --wait-max 3 -- bash -c 'exit 0'
  [ "$status" -eq 0 ]
  [ "$(cat "$TMP/admission-races")" -eq 2 ]
}

@test "a vanished admission lock honors a zero wait max instead of retrying forever" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock"
  install_disappearing_mkdir
  run env PATH="$TMP/bin:$PATH" TARGET_DIR="$ORCH_HEAVY_SLOTS_DIR/.lock" MARKER="$TMP/admission-zero" "$HELPER" take agent-lock-zero --wait-max 0 -- bash -c 'exit 0'
  [ "$status" -eq 75 ]
  [[ "$output" == *'NEED SLOT'* ]]
}

@test "take waits when an admission lock arrives then releases between path checks" {
  install_arriving_lock
  run env PATH="$TMP/bin:$PATH" BASH_ENV="$TMP/disable-test" TARGET_DIR="$ORCH_HEAVY_SLOTS_DIR/.lock" MK_MARKER="$TMP/admission-arrival-mkdir" CHECK_MARKER="$TMP/admission-check" ARRIVAL_MARKER="$TMP/admission-arrival" RELEASE_MARKER="$TMP/admission-release" E_MARKER="$TMP/admission-exists" "$HELPER" take agent-lock-arrival --wait-max 3 -- bash -c 'exit 0'
  [ "$status" -eq 0 ]
  [ -e "$TMP/admission-release" ]
}

@test "take retries when a reclaim lock disappears after mkdir reports contention" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock" "$ORCH_HEAVY_SLOTS_DIR/.lock-reclaim"
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/pid"
  printf '1\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/started"
  install_disappearing_mkdir
  run env PATH="$TMP/bin:$PATH" TARGET_DIR="$ORCH_HEAVY_SLOTS_DIR/.lock-reclaim" MARKER="$TMP/reclaim-race" "$HELPER" take agent-reclaim-race --wait-max 3 -- bash -c 'exit 0'
  [ "$status" -eq 0 ]
  [ -e "$TMP/reclaim-race" ]
}

@test "take retries when a reclaim lock disappears in consecutive mkdir attempts" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock" "$ORCH_HEAVY_SLOTS_DIR/.lock-reclaim"
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/pid"
  printf '1\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/started"
  install_disappearing_mkdir
  run env PATH="$TMP/bin:$PATH" TARGET_DIR="$ORCH_HEAVY_SLOTS_DIR/.lock-reclaim" MARKER="$TMP/reclaim-races" RELEASES=2 "$HELPER" take agent-reclaim-double-race --wait-max 3 -- bash -c 'exit 0'
  [ "$status" -eq 0 ]
  [ "$(cat "$TMP/reclaim-races")" -eq 2 ]
}

@test "take waits when a reclaim lock arrives then releases between path checks" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock"
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/pid"
  printf '1\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/started"
  install_arriving_lock
  run env PATH="$TMP/bin:$PATH" BASH_ENV="$TMP/disable-test" TARGET_DIR="$ORCH_HEAVY_SLOTS_DIR/.lock-reclaim" MK_MARKER="$TMP/reclaim-arrival-mkdir" CHECK_MARKER="$TMP/reclaim-check" ARRIVAL_MARKER="$TMP/reclaim-arrival" RELEASE_MARKER="$TMP/reclaim-release" E_MARKER="$TMP/reclaim-exists" "$HELPER" take agent-reclaim-arrival --wait-max 3 -- bash -c 'exit 0'
  [ "$status" -eq 0 ]
  [ -e "$TMP/reclaim-release" ]
}

@test "take fails when admission lock creation persistently fails without a lock" {
  install_failing_mkdir
  run env PATH="$TMP/bin:$PATH" FAIL_ROOT="$ORCH_HEAVY_SLOTS_DIR" MARKER="$TMP/admission-failure" "$HELPER" take agent-lock-failure --wait-max 0 -- bash -c 'exit 0'
  [ "$status" -eq 73 ]
  [ "$output" = "heavy-slot: cannot write $ORCH_HEAVY_SLOTS_DIR (sandbox?); run this command escalated" ]
}

@test "take fails when reclaim lock creation persistently fails without a lock" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock"
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/pid"
  printf '1\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/started"
  install_failing_mkdir
  run env PATH="$TMP/bin:$PATH" FAIL_ROOT="$ORCH_HEAVY_SLOTS_DIR" MARKER="$TMP/reclaim-failure" "$HELPER" take agent-reclaim-failure --wait-max 0 -- bash -c 'exit 0'
  [ "$status" -eq 73 ]
  [ "$output" = "heavy-slot: cannot write $ORCH_HEAVY_SLOTS_DIR (sandbox?); run this command escalated" ]
}

@test "a failed reclaim honors zero wait max" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock"
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/pid"
  printf '1\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/started"
  install_failing_mv
  run_with_timeout env PATH="$TMP/bin:$PATH" "$HELPER" take agent-reclaim-deadline --wait-max 0 -- bash -c 'exit 0'
  [ "$status" -eq 75 ]
  [[ "$output" == *'NEED SLOT'* ]]
}

@test "eight parallel takers never run more than the cap" {
  mkdir "$TMP/running"
  for i in $(seq 1 8); do
    # shellcheck disable=SC2016 # The child expands these variables when it runs.
    "$HELPER" take agent-job"$i" -- bash -c '
      mkdir "$TEST_ROOT/running/$$"
      ls "$TEST_ROOT/running" | wc -l >>"$TEST_ROOT/observed"
      sleep 6
      rmdir "$TEST_ROOT/running/$$"
    ' &
  done
  wait
  [ "$(sort -nr "$TMP/observed" | head -n 1)" -le 4 ]
}

@test "count prunes a stale pid and its metadata" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.notes" "$ORCH_HEAVY_SLOTS_DIR/.ids"
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/agent-stale"
  printf 'old note\n' >"$ORCH_HEAVY_SLOTS_DIR/.notes/agent-stale"
  printf '999999 1\n' >"$ORCH_HEAVY_SLOTS_DIR/.ids/agent-stale"
  run "$HELPER" list
  [[ "$output" == *"agent-stale pid=999999"*stale ]]
  run "$HELPER" count
  [ "$status" -eq 0 ]
  [ "$output" = 0 ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/agent-stale" ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/.notes/agent-stale" ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/.ids/agent-stale" ]
}

@test "prune preserves a live pid, a live group, and an invalid record" {
  in_own_session sleep 30 3>&- &
  pid=$!
  tries=0
  until kill -0 -- "-$pid" 2>/dev/null; do
    [ "$tries" -lt 100 ] || return 1
    sleep 0.05
    tries=$((tries + 1))
  done
  printf '%s 999999\n' "$$" >"$ORCH_HEAVY_SLOTS_DIR/agent-live-pid"
  printf '999999 %s\n' "$pid" >"$ORCH_HEAVY_SLOTS_DIR/agent-live-group"
  printf '999999 999998\n' >"$ORCH_HEAVY_SLOTS_DIR/agent-dead"
  printf '999999 unknown\n' >"$ORCH_HEAVY_SLOTS_DIR/agent-invalid"
  printf '999999\n' >"$TMP/external-record"
  ln -s "$TMP/external-record" "$ORCH_HEAVY_SLOTS_DIR/agent-link"
  run "$HELPER" prune
  [ "$status" -eq 0 ]
  [ -e "$ORCH_HEAVY_SLOTS_DIR/agent-live-pid" ]
  [ -e "$ORCH_HEAVY_SLOTS_DIR/agent-live-group" ]
  [ -e "$ORCH_HEAVY_SLOTS_DIR/agent-invalid" ]
  [ -L "$ORCH_HEAVY_SLOTS_DIR/agent-link" ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/agent-dead" ]
  run "$HELPER" count
  [ "$output" = 2 ]
}

@test "take counts a pid-only slot whose process group survives its leader" {
  # shellcheck disable=SC2016 # The job shell writes its child pid.
  in_own_session bash -c 'sleep 30 & echo $! >"$1"' _ "$TMP/member" 3>&- &
  leader=$!
  wait "$leader"
  wait_for_file "$TMP/member"
  member=$(cat "$TMP/member")
  printf '%s\n' "$leader" >"$ORCH_HEAVY_SLOTS_DIR/agent-group"
  ORCH_HEAVY_SLOTS_MAX=1 run "$HELPER" take agent-next --wait-max 0 -- true
  full_status=$status
  run "$HELPER" take agent-group --wait-max 0 -- true
  kill -TERM "$member"
  [ "$full_status" -eq 75 ]
  [ "$status" -eq 65 ]
  [ -e "$ORCH_HEAVY_SLOTS_DIR/agent-group" ]
}

@test "take prunes dead records under the capacity lock" {
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/agent-dead"
  ORCH_HEAVY_SLOTS_MAX=1 run "$HELPER" take agent-next --wait-max 0 -- true
  [ "$status" -eq 0 ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/agent-dead" ]
}

@test "live symlinked records count toward capacity and prune preserves dead links" {
  printf '%s\n' "$$" >"$TMP/live-record"
  printf '999999\n' >"$TMP/dead-record"
  ln -s "$TMP/live-record" "$ORCH_HEAVY_SLOTS_DIR/agent-live-link"
  ln -s "$TMP/dead-record" "$ORCH_HEAVY_SLOTS_DIR/agent-dead-link"

  run "$HELPER" count
  [ "$status" -eq 0 ]
  count=$output
  ORCH_HEAVY_SLOTS_MAX=1 run "$HELPER" take agent-next --wait-max 0 -- true
  [ "$count" = 1 ]
  [ "$status" -eq 75 ]
  run "$HELPER" prune
  [ "$status" -eq 0 ]
  [ -L "$ORCH_HEAVY_SLOTS_DIR/agent-live-link" ]
  [ -L "$ORCH_HEAVY_SLOTS_DIR/agent-dead-link" ]
  [ "$(cat "$TMP/dead-record")" = 999999 ]
}

@test "prune and count read the whole slot record" {
  in_own_session sleep 30 3>&- &
  pid=$!
  tries=0
  until kill -0 -- "-$pid" 2>/dev/null; do
    [ "$tries" -lt 100 ] || return 1
    sleep 0.05
    tries=$((tries + 1))
  done
  printf '999999\n%s\n' "$pid" >"$ORCH_HEAVY_SLOTS_DIR/agent-group"
  printf '999999\n999998\nunexpected\n' >"$ORCH_HEAVY_SLOTS_DIR/agent-invalid"
  printf '999999\0unexpected\n' >"$ORCH_HEAVY_SLOTS_DIR/agent-nul"

  run "$HELPER" prune
  [ "$status" -eq 0 ]
  [ -f "$ORCH_HEAVY_SLOTS_DIR/agent-group" ]
  [ -f "$ORCH_HEAVY_SLOTS_DIR/agent-invalid" ]
  [ -f "$ORCH_HEAVY_SLOTS_DIR/agent-nul" ]
  run "$HELPER" count
  [ "$status" -eq 0 ]
  [ "$output" = 1 ]
}

@test "a malformed record with a live PID counts toward capacity" {
  printf '%s unknown\n' "$$" >"$ORCH_HEAVY_SLOTS_DIR/agent-invalid"

  run "$HELPER" count
  [ "$status" -eq 0 ]
  [ "$output" = 1 ]
  ORCH_HEAVY_SLOTS_MAX=1 run "$HELPER" take agent-next --wait-max 0 -- true
  [ "$status" -eq 75 ]
  [ -f "$ORCH_HEAVY_SLOTS_DIR/agent-invalid" ]
}

@test "take replaces a dead slot link and preserves its target" {
  printf '999999\n999998\n' >"$TMP/dead-record"
  printf '999999\nunknown\n' >"$TMP/invalid-record"
  printf '%s\n' "$$" >"$TMP/live-record"
  ln -s "$TMP/dead-record" "$ORCH_HEAVY_SLOTS_DIR/agent-dead-link"
  ln -s "$TMP/invalid-record" "$ORCH_HEAVY_SLOTS_DIR/agent-invalid-link"
  ln -s "$TMP/live-record" "$ORCH_HEAVY_SLOTS_DIR/agent-live-link"

  run "$HELPER" take agent-dead-link --wait-max 0 -- true
  [ "$status" -eq 0 ]
  [ ! -L "$ORCH_HEAVY_SLOTS_DIR/agent-dead-link" ]
  [ "$(cat "$TMP/dead-record")" = $'999999\n999998' ]
  run "$HELPER" take agent-invalid-link --wait-max 0 -- true
  [ "$status" -eq 65 ]
  [ -L "$ORCH_HEAVY_SLOTS_DIR/agent-invalid-link" ]
  run "$HELPER" take agent-live-link --wait-max 0 -- true
  [ "$status" -eq 65 ]
  [ -L "$ORCH_HEAVY_SLOTS_DIR/agent-live-link" ]
}

@test "a live PID record without a trailing newline counts toward capacity" {
  printf '%s' "$$" >"$ORCH_HEAVY_SLOTS_DIR/agent-live"
  ORCH_HEAVY_SLOTS_MAX=1 run "$HELPER" take agent-next --wait-max 0 -- true
  [ "$status" -eq 75 ]
}

@test "list skips a slot removed before it opens the record" {
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/agent-vanished"
  # shellcheck disable=SC2317,SC2329 # The list process calls the exported function.
  function [ {
    if builtin [ "$1" = -f ] && builtin [ "${2:-}" = "$TEST_ROOT/slots/agent-vanished" ]; then
      mv "$2" "$TEST_ROOT/vanished"
      return 0
    fi
    builtin [ "$@"
  }
  export -f '['
  run "$HELPER" list
  unset -f '['
  [ -e "$TMP/vanished" ]
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "prune holds the capacity lock from the process check through deletion" {
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/agent-reuse"
  mkfifo "$TMP/prune-release"
  # shellcheck disable=SC2317,SC2329 # The prune process calls the exported function.
  kill() {
    if [ "${PRUNE_PAUSE:-0}" = 1 ] && [ "$*" = '-0 999999' ]; then
      printf 'ready\n' >"$TEST_ROOT/prune-ready"
      read -r -t 5 _ <&7 || true
    fi
    builtin kill "$@"
  }
  export -f kill
  {
    PRUNE_PAUSE=1 "$HELPER" prune 3>&- &
    pruner=$!
    if wait_for_file "$TMP/prune-ready"; then
      run "$HELPER" take agent-reuse --wait-max 0 -- true
    fi
    printf 'release\n' >&7
    wait "$pruner"
  } 7<>"$TMP/prune-release"
  [ "$status" -eq 75 ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/agent-reuse" ]
  run "$HELPER" take agent-reuse --wait-max 0 -- true
  [ "$status" -eq 0 ]
}

@test "a pid this process may not signal counts as live" {
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/agent-other"
  # shellcheck disable=SC2317,SC2329 # heavy-slot calls the exported function.
  kill() {
    if [ "$*" = '-0 999999' ]; then
      printf 'kill: (999999) - Operation not permitted\n' >&2
      return 1
    fi
    builtin kill "$@"
  }
  export -f kill
  run "$HELPER" count
  [ "$status" -eq 0 ]
  [ "$output" = 1 ]
  run "$HELPER" list
  [[ "$output" == *"agent-other pid=999999 "*live ]]
}

@test "slot is removed after a normal exit and a failure" {
  run "$HELPER" take agent-normal -- bash -c 'exit 0'
  [ "$status" -eq 0 ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/agent-normal" ]
  run "$HELPER" take agent-failure -- bash -c 'exit 23'
  [ "$status" -eq 23 ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/agent-failure" ]
}

@test "cleanup preserves a child status and lease when locking fails" {
  # shellcheck disable=SC2016 # The child shell expands the literal path.
  run_with_timeout "$HELPER" take agent-corrupt-cleanup -- bash -c '
    deadline=$(( $(date +%s) + 5 ))
    while :; do
      read -r pid _ <"$1" 2>/dev/null || pid=
      [ "$pid" = "$$" ] && [ ! -d "$2/.lock" ] && break
      [ "$(date +%s)" -ge "$deadline" ] && exit 70
      sleep 0.05
    done
    : >"$2/.lock"
    exit 42
  ' _ "$ORCH_HEAVY_SLOTS_DIR/agent-corrupt-cleanup" "$ORCH_HEAVY_SLOTS_DIR"
  [ "$status" -eq 42 ]
  [ -e "$ORCH_HEAVY_SLOTS_DIR/agent-corrupt-cleanup" ]
}

@test "cleanup preserves a successor lease" {
  # shellcheck disable=SC2016 # The child shell expands its literal script.
  run "$HELPER" take agent-successor -- bash -c '
    deadline=$(( $(date +%s) + 5 ))
    while :; do
      read -r pid _ <"$1" 2>/dev/null || pid=
      [ "$pid" = "$$" ] && [ ! -d "$2/.lock" ] && break
      [ "$(date +%s)" -ge "$deadline" ] && exit 70
      sleep 0.05
    done
    printf "999999\\n" >"$1"
    : >"$2/.lock"
  ' _ "$ORCH_HEAVY_SLOTS_DIR/agent-successor" "$ORCH_HEAVY_SLOTS_DIR"
  [ "$status" -eq 0 ]
  [ "$(cat "$ORCH_HEAVY_SLOTS_DIR/agent-successor")" = 999999 ]
}

@test "SIGTERM forwards to the child and removes the slot" {
  "$HELPER" take agent-signal -- bash -c 'trap "exit 0" TERM; while :; do sleep 1; done' &
  wrapper=$!
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/agent-signal"
  read -r child _ <"$ORCH_HEAVY_SLOTS_DIR/agent-signal"
  kill -TERM "$wrapper"
  wait "$wrapper" || status=$?
  [ "${status:-0}" -eq 143 ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/agent-signal" ]
  run kill -0 "$child"
  [ "$status" -ne 0 ]
}

@test "SIGINT during admission lock release removes the lease" {
  mkdir "$TMP/bin"
  cat >"$TMP/bin/rm" <<'STUB'
#!/usr/bin/env bash
wrapper=
if [ "${2:-}" = "$ORCH_HEAVY_SLOTS_DIR/.lock/pid" ] && [ ! -e "$TEST_ROOT/interrupted" ]; then
  wrapper=$(cat "$2")
fi
/bin/rm "$@"
status=$?
if [ "$status" -eq 0 ] && [ -n "$wrapper" ]; then
  : >"$TEST_ROOT/interrupted"
  case "$INTERRUPT_TARGET" in
    group) kill -INT -- "-$wrapper" ;;
    parent) kill -INT "$wrapper" ;;
  esac
fi
exit "$status"
STUB
  chmod +x "$TMP/bin/rm"
  for target in parent group; do
    rm -f "$TMP/interrupted"
    # Isolate the helper group so the injected signal cannot reach the runner.
    # shellcheck disable=SC2016 # Python receives this program literally.
    run env PATH="$TMP/bin:$PATH" INTERRUPT_TARGET="$target" python3 -c '
import signal, subprocess, sys
signal.signal(signal.SIGINT, signal.SIG_DFL)
result = subprocess.run([sys.argv[1], "take", "agent-release-interrupt", "--", "sleep", "30"], timeout=30, start_new_session=True)
raise SystemExit(0 if result.returncode == 130 else 1)
' "$HELPER"
    [ "$status" -eq 0 ]
    [ -f "$TMP/interrupted" ]
    [ ! -e "$ORCH_HEAVY_SLOTS_DIR/agent-release-interrupt" ]
    [ ! -d "$ORCH_HEAVY_SLOTS_DIR/.lock" ]
  done
}

@test "SIGINT terminates an asynchronous child and removes the slot" {
  # shellcheck disable=SC2016,SC2026 # The child shell, not this Bats shell, expands its literal script.
  run env ORCH_HEAVY_SLOTS_KILL_GRACE=10 python3 -c '
import os, signal, subprocess, sys, time
helper, slot_dir = sys.argv[1:]
kill_grace, allowance = int(os.environ["ORCH_HEAVY_SLOTS_KILL_GRACE"]), 10
signal.signal(signal.SIGINT, signal.SIG_DFL)
slot = os.path.join(slot_dir, "agent-interrupt")
ready = os.path.join(slot_dir, "agent-interrupt.ready")
terminated = os.path.join(slot_dir, "agent-interrupt.terminated")
wrapper = subprocess.Popen([helper, "take", "agent-interrupt", "--", "bash", "-c",
                            "trap \"sleep 3; printf terminated > \\\"$2\\\"; exit 0\" TERM; printf ready > \"$1\"; while :; do sleep 1; done", "_", ready, terminated])
deadline = time.monotonic() + 15
while time.monotonic() < deadline:
    if (os.path.getsize(slot) if os.path.exists(slot) else 0) and os.path.exists(ready):
        break
    time.sleep(0.05)
else:
    wrapper.terminate()
    wrapper.wait()
    raise SystemExit("child never became ready")
child = int(open(slot).read().split()[0])
os.kill(wrapper.pid, signal.SIGINT)
deadline = time.monotonic() + kill_grace + allowance
try:
    status = wrapper.wait(timeout=max(0, deadline - time.monotonic()))
except subprocess.TimeoutExpired:
    wrapper.terminate()
    wrapper.wait()
    raise SystemExit("SIGINT left the wrapper waiting on its child")
if status != 130:
    raise SystemExit(f"expected 130, got {status}; slots={os.listdir(slot_dir)}")
if os.path.lexists(slot):
    raise SystemExit("SIGINT left the lease behind")
if not os.path.exists(terminated):
    raise SystemExit("SIGINT did not terminate the child")
try:
    os.kill(child, 0)
except ProcessLookupError:
    pass
else:
    raise SystemExit("SIGINT left the child running")
' "$HELPER" "$ORCH_HEAVY_SLOTS_DIR"
  [ "$status" -eq 0 ] || { echo "$output"; false; }
}

@test "SIGTERM kills a child that ignores TERM and removes the slot" {
  export ORCH_HEAVY_SLOTS_KILL_GRACE=1
  "$HELPER" take agent-ignore-term -- bash -c 'trap "" TERM; while :; do sleep 1; done' &
  wrapper=$!
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/agent-ignore-term"
  read -r child _ <"$ORCH_HEAVY_SLOTS_DIR/agent-ignore-term"
  kill -TERM "$wrapper"
  wait "$wrapper" || status=$?
  [ "${status:-0}" -eq 143 ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/agent-ignore-term" ]
  run kill -0 "$child"
  [ "$status" -ne 0 ]
}

@test "child exit code passes through" {
  run "$HELPER" take agent-exit -- bash -c 'exit 42'
  [ "$status" -eq 42 ]
}

@test "child receives piped stdin" {
  run bash -c 'printf hello | "$1" take agent-stdin -- cat' _ "$HELPER"
  [ "$status" -eq 0 ]
  [ "$output" = hello ]
}

@test "helper lease parses with the shared watcher parser" {
  "$HELPER" take agent-parser -- bash -c 'sleep 10' &
  wrapper=$!
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/agent-parser"
  run env PYTHONPATH="$ROOT/coordinator/watchers" python3 -c '
from pathlib import Path
from watcher_platform import read_slots
import sys
rows, errors = read_slots(Path(sys.argv[1]))
assert not errors
assert rows["slot:agent-parser"]["alive"]
' "$ORCH_HEAVY_SLOTS_DIR"
  [ "$status" -eq 0 ]
  kill -TERM "$wrapper"
  wait "$wrapper" 2>/dev/null || true
}

# bats test_tags=macos
@test "SIGTERM removes a grandchild with its process group" {
  # shellcheck disable=SC2016 # The child shell expands its literal script.
  "$HELPER" take agent-grandchild -- bash -c 'sleep 30 & printf "%s" "$!" >"$1"; wait' _ "$TMP/grandchild" &
  wrapper=$!
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/agent-grandchild"
  wait_for_file "$TMP/grandchild"
  grandchild=$(cat "$TMP/grandchild")
  kill -TERM "$wrapper"
  wait "$wrapper" || status=$?
  [ "${status:-0}" -eq 143 ]
  run kill -0 "$grandchild"
  [ "$status" -ne 0 ]
}

@test "wait max expires with NEED SLOT and a distinct status" {
  sleep 10 &
  holder=$!
  printf '%s\n' "$holder" >"$ORCH_HEAVY_SLOTS_DIR/agent-holder"
  # shellcheck disable=SC2030,SC2031 # Each Bats test intentionally sets its own environment.
  export ORCH_HEAVY_SLOTS_MAX=1
  run "$HELPER" take agent-wait --wait-max 0 -- bash -c 'exit 0'
  [ "$status" -eq 75 ]
  [[ "$output" == *'NEED SLOT'* ]]
  kill "$holder"
  wait "$holder" 2>/dev/null || true
}

@test "wait max also bounds a held admission lock" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock"
  printf '%s\n' "$$" >"$ORCH_HEAVY_SLOTS_DIR/.lock/pid"
  date +%s >"$ORCH_HEAVY_SLOTS_DIR/.lock/started"
  run "$HELPER" take agent-lock-wait --wait-max 0 -- bash -c 'exit 0'
  [ "$status" -eq 75 ]
  [[ "$output" == *'NEED SLOT'* ]]
}

@test "an old lock is broken" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock"
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/pid"
  printf '1\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/started"
  run "$HELPER" take agent-lock -- bash -c 'exit 0'
  [ "$status" -eq 0 ]
  [ ! -d "$ORCH_HEAVY_SLOTS_DIR/.lock" ]
}

@test "an old metadata-less lock is recovered" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock"
  touch -t 200001010000 "$ORCH_HEAVY_SLOTS_DIR/.lock"
  run "$HELPER" take agent-empty-lock -- bash -c 'exit 0'
  [ "$status" -eq 0 ]
}

@test "cleanup tolerates a lease removed before exit" {
  # shellcheck disable=SC2016 # The child shell expands its literal script.
  run "$HELPER" take agent-missing-lease -- bash -c 'rm -f "$1"' _ "$ORCH_HEAVY_SLOTS_DIR/agent-missing-lease"
  [ "$status" -eq 0 ]
  [ ! -d "$ORCH_HEAVY_SLOTS_DIR/.lock" ]
}

@test "an old lock with a live holder is not evicted" {
  sleep 10 &
  holder=$!
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock"
  printf '%s\n' "$holder" >"$ORCH_HEAVY_SLOTS_DIR/.lock/pid"
  printf '1\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/started"
  run "$HELPER" take agent-live-lock --wait-max 0 -- bash -c 'exit 0'
  [ "$status" -eq 75 ]
  kill "$holder"
  wait "$holder" 2>/dev/null || true
}

# bats test_tags=macos
@test "cleanup terminates lingering group children" {
  # shellcheck disable=SC2016 # The child shell expands its literal script.
  run "$HELPER" take agent-lingering -- bash -c '
    deadline=$(( $(date +%s) + 5 ))
    while :; do
      read -r pid _ <"$3" 2>/dev/null || pid=
      [ "$pid" = "$$" ] && [ ! -d "$2/.lock" ] && break
      [ "$(date +%s)" -ge "$deadline" ] && exit 70
      sleep 0.05
    done
    sleep 20 & printf "%s" "$!" >"$1"
    : >"$2/.lock"
  ' _ "$TMP/lingering" "$ORCH_HEAVY_SLOTS_DIR" "$ORCH_HEAVY_SLOTS_DIR/agent-lingering"
  [ "$status" -eq 0 ]
  child=$(cat "$TMP/lingering")
  [ -e "$ORCH_HEAVY_SLOTS_DIR/agent-lingering" ]
  run kill -0 "$child"
  [ "$status" -ne 0 ]
}

@test "an abandoned reclaim mutex is recovered" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock" "$ORCH_HEAVY_SLOTS_DIR/.lock-reclaim"
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/pid"
  printf '1\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/started"
  touch -t 200001010000 "$ORCH_HEAVY_SLOTS_DIR/.lock-reclaim"
  run "$HELPER" take agent-reclaim -- bash -c 'exit 0'
  [ "$status" -eq 0 ]
  [ ! -d "$ORCH_HEAVY_SLOTS_DIR/.lock-reclaim" ]
}

@test "wait max bounds a fresh reclaim mutex" {
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock" "$ORCH_HEAVY_SLOTS_DIR/.lock-reclaim"
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/pid"
  printf '1\n' >"$ORCH_HEAVY_SLOTS_DIR/.lock/started"
  run "$HELPER" take agent-reclaim-wait --wait-max 0 -- bash -c 'exit 0'
  [ "$status" -eq 75 ]
  [[ "$output" == *'NEED SLOT'* ]]
}

@test "leading-zero wait max is parsed as decimal" {
  sleep 10 &
  holder=$!
  printf '%s\n' "$holder" >"$ORCH_HEAVY_SLOTS_DIR/agent-leading-zero"
  # shellcheck disable=SC2030,SC2031 # Each Bats test intentionally sets its own environment.
  export ORCH_HEAVY_SLOTS_MAX=1
  run "$HELPER" take agent-leading-zero-wait --wait-max 00 -- bash -c 'exit 0'
  [ "$status" -eq 75 ]
  [[ "$output" == *'NEED SLOT'* ]]
  kill "$holder"
  wait "$holder" 2>/dev/null || true
}

@test "a duplicate live name is refused" {
  sleep 10 &
  holder=$!
  printf '%s\n' "$holder" >"$ORCH_HEAVY_SLOTS_DIR/agent-duplicate"
  run "$HELPER" take agent-duplicate --wait-max 0 -- bash -c 'exit 0'
  [ "$status" -eq 65 ]
  [[ "$output" == *'already live'* ]]
  kill "$holder"
  wait "$holder" 2>/dev/null || true
}

@test "a dangling slot symlink is unlinked before leasing" {
  ln -s "$TMP/target" "$ORCH_HEAVY_SLOTS_DIR/agent-link"
  run "$HELPER" take agent-link -- bash -c 'exit 0'
  [ "$status" -eq 0 ]
  [ ! -e "$TMP/target" ]
  [ ! -L "$ORCH_HEAVY_SLOTS_DIR/agent-link" ]
}

EVENTS() { printf '%s' "$ORCH_HEAVY_SLOTS_DIR/.events"; }

@test "list shows the note of a live job and note=- without one" {
  "$HELPER" take agent-noted --note 'first-run.bats for PR 106' -- sleep 5 &
  "$HELPER" take agent-plain -- sleep 5 &
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/agent-noted"
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/agent-plain"
  run "$HELPER" list
  printf '%s\n' "$output" | grep -Eq '^agent-noted pid=[0-9]+ age=[0-9]+s note=first-run.bats for PR 106 live$'
  printf '%s\n' "$output" | grep -Eq '^agent-plain pid=[0-9]+ age=[0-9]+s note=- live$'
}

@test "the note file is removed when the job ends" {
  run "$HELPER" take agent-noted --note hello -- true
  [ "$status" -eq 0 ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/.notes/agent-noted" ]
}

@test "note keeps one printable line of at most 60 characters" {
  run "$HELPER" take agent-note --note "$(printf 'a\nb\tc %.0sx' 1)$(printf 'y%.0s' $(seq 1 100))" -- bash -c 'exit 2'
  [ "$status" -eq 2 ]
  [ "$(wc -l <"$(EVENTS)")" -eq 1 ]
  note=$(sed -e 's/.* note=//' "$(EVENTS)")
  [ "${#note}" -le 60 ]
  [[ "$note" == "a b c x"* ]]
}

@test "a failing job writes one FAIL line with name, pid, code, elapsed and note" {
  run "$HELPER" take agent-fail --note 'unit tests' -- bash -c 'exit 3'
  [ "$status" -eq 3 ]
  [ "$(wc -l <"$(EVENTS)")" -eq 1 ]
  grep -Eq '^[0-9]+ SLOT FAIL agent-fail pid=[0-9]+ code=3 elapsed=[0-9]+s note=unit tests$' "$(EVENTS)"
}

@test "a job without a note writes note=-" {
  run "$HELPER" take agent-fail -- bash -c 'exit 1'
  grep -Eq '^[0-9]+ SLOT FAIL agent-fail pid=[0-9]+ code=1 elapsed=[0-9]+s note=-$' "$(EVENTS)"
}

@test "a job killed from outside writes one FAIL line with its code, not KILLED" {
  run "$HELPER" take agent-killed --note 'big run' -- bash -c 'kill -KILL $$'
  [ "$status" -eq 137 ]
  [ "$(wc -l <"$(EVENTS)")" -eq 1 ]
  grep -Eq '^[0-9]+ SLOT FAIL agent-killed pid=[0-9]+ code=137 elapsed=[0-9]+s note=big run$' "$(EVENTS)"
}

@test "a job that exits 143 or 137 on its own writes FAIL, not KILLED" {
  for code in 143 137; do
    : >|"$(EVENTS)"
    run "$HELPER" take "agent-exit$code" -- bash -c "exit $code"
    [ "$status" -eq "$code" ]
    [ "$(wc -l <"$(EVENTS)")" -eq 1 ]
    grep -Eq "^[0-9]+ SLOT FAIL agent-exit$code pid=[0-9]+ code=$code " "$(EVENTS)"
  done
}

@test "stopping heavy-slot with TERM writes one KILLED line for the job" {
  "$HELPER" take agent-stopped --note stopped -- sleep 30 &
  pid=$!
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/agent-stopped"
  kill -TERM "$pid"
  wait "$pid" || true
  [ "$(wc -l <"$(EVENTS)")" -eq 1 ]
  grep -Eq '^[0-9]+ SLOT KILLED agent-stopped pid=[0-9]+ code=143 elapsed=[0-9]+s note=stopped$' "$(EVENTS)"
}

@test "a job past the long-run threshold writes exactly one RUNLONG line" {
  ORCH_HEAVY_SLOTS_LONG_RUN=1 run "$HELPER" take agent-long --note 'slow suite' -- sleep 4
  [ "$status" -eq 0 ]
  [ "$(grep -c '^[0-9]* SLOT RUNLONG' "$(EVENTS)")" -eq 1 ]
  grep -Eq '^[0-9]+ SLOT RUNLONG agent-long pid=[0-9]+ elapsed=[0-9]+s note=slow suite$' "$(EVENTS)"
  [ "$(wc -l <"$(EVENTS)")" -eq 1 ]
}

# Bats runs tests in parallel inside one process group. A take started through in_own_session leads
# its own group, so $! is that group's id and pgrep -g "$!" sees only that take and its watcher.
in_own_session() {
  # shellcheck disable=SC2016 # Python receives this program literally.
  exec python3 -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' "$@"
}

group_live() {
  local member
  for member in $(pgrep -g "$1"); do
    case $(ps -o stat= -p "$member" 2>/dev/null) in
      '' | Z*) ;;
      *) return 0 ;;
    esac
  done
  return 1
}

assert_group_empty() {
  local tries=0
  while group_live "$1" && [ "$tries" -lt 100 ]; do sleep 0.1; tries=$((tries + 1)); done
  ! group_live "$1"
}

wait_for_exit() {
  local tries=0
  while kill -0 "$1" 2>/dev/null && [ "$tries" -lt 150 ]; do sleep 0.1; tries=$((tries + 1)); done
  ! kill -0 "$1" 2>/dev/null
}

wait_for_group_process() {
  local group=$1 tries=0
  shift
  while ! pgrep -g "$group" "$@" >/dev/null && [ "$tries" -lt 50 ]; do sleep 0.1; tries=$((tries + 1)); done
  pgrep -g "$group" "$@" >/dev/null
}

@test "a short job leaves no long-run watcher or its sleep behind" {
  ORCH_HEAVY_SLOTS_LONG_RUN=29 in_own_session "$HELPER" take agent-wstop-ok -- sleep 1 &
  pid=$!
  wait_for_exit "$pid"
  wait "$pid"
  assert_group_empty "$pid"
}

@test "stopping heavy-slot with TERM leaves no long-run watcher or its sleep behind" {
  ORCH_HEAVY_SLOTS_LONG_RUN=28 in_own_session "$HELPER" take agent-wstop-term -- sleep 30 &
  pid=$!
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/agent-wstop-term"
  wait_for_group_process "$pid" -x -f 'sleep [0-9]+'
  kill -TERM "$pid"
  wait "$pid" || true
  assert_group_empty "$pid"
}

# twice_signal <TERM|HUP>: send the signal twice to a take whose job ignores both; the second must not skip cleanup (Bash 3.2 runs it after the first exit).
twice_signal() {
  local name=agent-twice-$1
  # shellcheck disable=SC2016 # The child Bash expands nothing here.
  ORCH_HEAVY_SLOTS_LONG_RUN=26 ORCH_HEAVY_SLOTS_KILL_GRACE=3 in_own_session "$HELPER" take "$name" -- bash -c 'trap "" TERM HUP; sleep 20' &
  pid=$!
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/$name"
  wait_for_group_process "$pid" -x -f 'sleep [0-9]+'
  kill -"$1" "$pid"
  wait_for_file "$(EVENTS)"
  sleep 1
  kill -"$1" "$pid"
  wait "$pid" || true
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/$name" ]
  assert_group_empty "$pid"
}

@test "a second identical TERM while the job is stopping still cleans up the slot and the watcher" {
  twice_signal TERM
}

# bats test_tags=macos
@test "a second identical HUP while the job is stopping still cleans up the slot and the watcher" {
  twice_signal HUP
}

# lock_signal <TERM|HUP|INT> <first|identity|cleanup> <mkdir|date>: send the signal while take is
# between making the slot lock and recording that it holds it. A PATH shim makes that command slow.
lock_signal() {
  local sig=$1 when=$2 tool=$3 name=agent-locksig tries=0 code
  case $sig in HUP) code=129 ;; INT) code=130 ;; TERM) code=143 ;; esac
  mkdir "$TMP/shim"
  cat >"$TMP/shim/$tool" <<'SHIM'
#!/bin/bash
real=/bin/${0##*/}
slot=$ORCH_HEAVY_SLOTS_DIR/agent-locksig
lock=$ORCH_HEAVY_SLOTS_DIR/.lock
armed() {
  [ ! -e "$TEST_ROOT/in-window" ] || return 1
  case $SHIM_WHEN in
    first) [ ! -e "$slot" ] ;;
    identity) [ -e "$slot" ] ;;
    cleanup) [ -e "$TEST_ROOT/job-ended" ] ;;
  esac
}
hold() { : >"$TEST_ROOT/in-window"; sleep 1; }
if [ "${0##*/}" = date ]; then
  # `date +%s >lock/started`: the redirect has made the empty file, the lock has its pid.
  [ -e "$lock/started" ] && [ ! -s "$lock/started" ] && armed && hold
  exec "$real" "$@"
fi
"$real" "$@" || exit
case ${1:-} in */.lock) armed && hold ;; esac
exit 0
SHIM
  chmod +x "$TMP/shim/$tool"
  # A background job starts with INT ignored, and bash cannot trap an ignored signal.
  # shellcheck disable=SC2016 # Python and the child Bash receive these programs literally.
  SHIM_WHEN=$when PATH="$TMP/shim:$PATH" ORCH_HEAVY_SLOTS_KILL_GRACE=1 python3 -c \
    'import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); os.execvp(sys.argv[1], sys.argv[1:])' \
    "$HELPER" take "$name" -- bash -c \
    'echo $$ >"$TEST_ROOT/job.pid"; [ "$SHIM_WHEN" = cleanup ] && { until [ -e "$ORCH_HEAVY_SLOTS_DIR/.ids/agent-locksig" ]; do sleep 0.05; done; : >"$TEST_ROOT/job-ended"; exit 0; }; trap "" TERM HUP INT; sleep 20' &
  pid=$!
  while [ ! -e "$TMP/in-window" ] && [ "$tries" -lt 100 ]; do sleep 0.05; tries=$((tries + 1)); done
  [ -e "$TMP/in-window" ]
  kill -"$sig" "$pid"
  status=0
  wait "$pid" || status=$?
  # A signal during cleanup comes after the job's end: take keeps the job's status.
  [ "$when" = cleanup ] && code=0
  [ "$status" -eq "$code" ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/.lock" ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/$name" ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/.ids/$name" ]
  [ "$when" = first ] || ! kill -0 "$(cat "$TMP/job.pid")" 2>/dev/null
}

# bats test_tags=macos
@test "HUP just after the identity lock is made frees the slot and the lock" {
  lock_signal HUP identity mkdir
}

# bats test_tags=macos
@test "TERM just after the identity lock is made frees the slot and the lock" {
  lock_signal TERM identity mkdir
}

# bats test_tags=macos
@test "INT just after the identity lock is made frees the slot and the lock" {
  lock_signal INT identity mkdir
}

# bats test_tags=macos
@test "TERM while the identity lock gets its start time frees the slot and the lock" {
  lock_signal TERM identity date
}

# bats test_tags=macos
@test "HUP just after the first lock is made leaves no lock behind" {
  lock_signal HUP first mkdir
  [ ! -e "$TMP/job.pid" ]
}

# bats test_tags=macos
@test "TERM while the ended job's cleanup takes the lock still frees the slot" {
  lock_signal TERM cleanup mkdir
}

# bats test_tags=macos
@test "TERM while take waits for a slot ends it at once" {
  ORCH_HEAVY_SLOTS_MAX=1 "$HELPER" take agent-holder -- sleep 30 &
  holder=$!
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/agent-holder"
  ORCH_HEAVY_SLOTS_MAX=1 "$HELPER" take agent-waiter -- true &
  pid=$!
  wait_for_file "$(EVENTS)"
  sleep 1
  SECONDS=0
  kill -TERM "$pid"
  status=0
  wait "$pid" || status=$?
  [ "$status" -eq 143 ]
  # The pause between two tries is 5 to 10 s, so a trap held for the sleep takes 4 s or more.
  [ "$SECONDS" -le 2 ]
  kill -TERM "$holder"
}

@test "the long-run watcher outlives its RUNLONG line and is gone when the job ends" {
  # shellcheck disable=SC2016 # The child Bash expands $1.
  ORCH_HEAVY_SLOTS_LONG_RUN=1 in_own_session "$HELPER" take agent-wstop-fired -- bash -c 'until [ -e "$1" ]; do sleep 0.1; done' _ "$TMP/release" &
  pid=$!
  tries=0
  while ! grep -q ' SLOT RUNLONG ' "$(EVENTS)" 2>/dev/null && [ "$tries" -lt 50 ]; do sleep 0.1; tries=$((tries + 1)); done
  grep -q ' SLOT RUNLONG ' "$(EVENTS)"
  # heavy-slot itself and its watcher both carry the job name.
  [ "$(pgrep -g "$pid" -f 'heavy-slot take agent-wstop-fired ' | wc -l)" -ge 2 ]
  # After RUNLONG the watcher sleeps 30 s a time instead of spinning.
  wait_for_group_process "$pid" -x -f 'sleep 30'
  : >"$TMP/release"
  wait "$pid"
  [ "$(grep -c ' SLOT RUNLONG ' "$(EVENTS)")" -eq 1 ]
  assert_group_empty "$pid"
}

@test "stopping the long-run watcher prints nothing of its own" {
  for n in $(seq 1 40); do
    run "$HELPER" take agent-quiet -- true
    [ "$status" -eq 0 ]
    [ -z "$output" ]
  done
}

@test "a job under the long-run threshold writes no RUNLONG line" {
  ORCH_HEAVY_SLOTS_LONG_RUN=60 run "$HELPER" take agent-short -- sleep 1
  [ ! -s "$(EVENTS)" ]
}

@test "long-run 0 turns RUNLONG off" {
  ORCH_HEAVY_SLOTS_LONG_RUN=0 run "$HELPER" take agent-off -- sleep 2
  [ ! -s "$(EVENTS)" ]
}

@test "a non-numeric long-run is refused" {
  ORCH_HEAVY_SLOTS_LONG_RUN=soon run "$HELPER" take agent-bad -- true
  [ "$status" -eq 64 ]
  [[ "$output" == *ORCH_HEAVY_SLOTS_LONG_RUN* ]]
}

@test "a job that waits for a slot writes one WAIT line however long it waits" {
  ORCH_HEAVY_SLOTS_MAX=1 "$HELPER" take agent-holder -- sleep 12 &
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/agent-holder"
  ORCH_HEAVY_SLOTS_MAX=1 run "$HELPER" take agent-waiter --note 'queued run' --wait-max 40 -- true
  [ "$status" -eq 0 ]
  [ "$(grep -c '^[0-9]* SLOT WAIT' "$(EVENTS)")" -eq 1 ]
  grep -Eq '^[0-9]+ SLOT WAIT agent-waiter pid=[0-9]+ slots=1/1 note=queued run$' "$(EVENTS)"
}

@test "concurrent jobs append whole lines: none lost, none interleaved" {
  note=$(printf 'n%.0s' $(seq 1 60))
  for n in $(seq 1 40); do
    # shellcheck disable=SC2016 # The child Bash expands $1.
    ORCH_HEAVY_SLOTS_MAX=100 "$HELPER" take "agent-job$n" --note "$note" -- bash -c 'until [ -e "$1" ]; do sleep 0.02; done; exit 1' _ "$TMP/go" &
  done
  tries=0
  while [ "$("$HELPER" count)" -lt 40 ] && [ "$tries" -lt 120 ]; do sleep 0.5; tries=$((tries + 1)); done
  [ "$("$HELPER" count)" -eq 40 ]
  : >"$TMP/go"
  wait
  [ "$(wc -l <"$(EVENTS)")" -eq 40 ]
  [ "$(grep -Ec "^[0-9]+ SLOT FAIL agent-job[0-9]+ pid=[0-9]+ code=1 elapsed=[0-9]+s note=$note\$" "$(EVENTS)")" -eq 40 ]
  [ "$(sed -e 's/^[0-9]* SLOT FAIL \(agent-job[0-9]*\) .*/\1/' "$(EVENTS)" | sort -u | wc -l)" -eq 40 ]
}

@test "usage names --note" {
  run "$HELPER" take
  [ "$status" -eq 64 ]
  [[ "$output" == *"[--note text]"* ]]
}

@test "a passing job that leaves a process behind writes no event" {
  run "$HELPER" take agent-leftover -- bash -c 'sleep 30 & exit 0'
  [ "$status" -eq 0 ]
  [ ! -s "$(EVENTS)" ]
}

@test "a failing job that leaves a process behind writes exactly one FAIL line" {
  run "$HELPER" take agent-leftover -- bash -c 'sleep 30 & exit 1'
  [ "$status" -eq 1 ]
  [ "$(wc -l <"$(EVENTS)")" -eq 1 ]
  grep -Eq '^[0-9]+ SLOT FAIL agent-leftover pid=[0-9]+ code=1 ' "$(EVENTS)"
}

@test "each spool line starts with the epoch of the event" {
  before=$(date +%s)
  run "$HELPER" take agent-epoch -- bash -c 'exit 1'
  after=$(date +%s)
  stamp=$(sed -e 's/ .*//' "$(EVENTS)")
  [ "$stamp" -ge "$before" ]
  [ "$stamp" -le "$after" ]
}

@test "a spool over 64 KB takes no more lines" {
  head -c 70000 /dev/zero | tr '\0' x >"$(EVENTS)"
  run "$HELPER" take agent-full -- bash -c 'exit 1'
  [ "$status" -eq 1 ]
  [ "$(wc -c <"$(EVENTS)" | tr -d ' ')" -eq 70000 ]
}

@test "a spool under the cap still takes lines" {
  head -c 60000 /dev/zero | tr '\0' x >"$(EVENTS)"
  printf '\n' >>"$(EVENTS)"
  run "$HELPER" take agent-room -- bash -c 'exit 1'
  grep -Eq '^[0-9]+ SLOT FAIL agent-room ' "$(EVENTS)"
}

@test "cleanup keeps the note of a slot that names another pid" {
  "$HELPER" take agent-owner --note mine -- sleep 30 &
  pid=$!
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/agent-owner"
  child=$(cat "$ORCH_HEAVY_SLOTS_DIR/agent-owner")
  printf '424242\n' >"$ORCH_HEAVY_SLOTS_DIR/agent-owner"
  printf 'theirs\n' >"$ORCH_HEAVY_SLOTS_DIR/.notes/agent-owner"
  kill -TERM "$child"
  wait "$pid" || true
  [ "$(cat "$ORCH_HEAVY_SLOTS_DIR/.notes/agent-owner")" = theirs ]
}

@test "a long-run value with a leading zero is read as decimal" {
  mkdir -p "$TMP/fake-clock"
  printf '1000\n' >"$TMP/clock"
  cat >"$TMP/fake-clock/date" <<EOF
#!/bin/sh
cat "$TMP/clock"
EOF
  cat >"$TMP/fake-clock/sleep" <<EOF
#!/bin/sh
case "\$1" in
  ''|*[!0-9]*) exec /bin/sleep "\$1" ;;
esac
printf '%s\n' "\$1" >>"$TMP/sleeps"
if [ "\$1" -eq 30 ]; then
  exec /bin/sleep 5
fi
now=\$(cat "$TMP/clock")
printf '%s\n' "\$((now + \$1))" >"$TMP/clock"
EOF
  chmod +x "$TMP/fake-clock/date" "$TMP/fake-clock/sleep"
  # shellcheck disable=SC2016 # The child shell expands its positional argument.
  PATH="$TMP/fake-clock:$PATH" ORCH_HEAVY_SLOTS_LONG_RUN=08 run "$HELPER" take agent-octal -- /bin/bash -c 'tries=0; while ! grep -q " SLOT RUNLONG" "$1" 2>/dev/null && [ "$tries" -lt 100 ]; do /bin/sleep 0.05; tries=$((tries + 1)); done' _ "$(EVENTS)"
  [ "$status" -eq 0 ]
  [ "$(head -n 1 "$TMP/sleeps")" = 8 ]
  [ "$(grep -c ' SLOT RUNLONG' "$(EVENTS)")" -eq 1 ]
}

@test "the long-run watcher sleeps at most 30 seconds at a time" {
  # shellcheck disable=SC2016 # The child Bash expands $1.
  ORCH_HEAVY_SLOTS_LONG_RUN=1234 in_own_session "$HELPER" take agent-nap -- bash -c 'until [ -e "$1" ]; do sleep 0.1; done' _ "$TMP/release" &
  pid=$!
  wait_for_group_process "$pid" -x -f 'sleep 30'
  if pgrep -g "$pid" -x -f 'sleep 1234'; then false; fi
  : >"$TMP/release"
  wait "$pid"
}

@test "a second signal while the job is stopping writes no second KILLED line" {
  mkfifo "$TMP/handshake"
  mkdir "$TMP/bin"
  cat >"$TMP/bin/mv" <<'EOF'
#!/bin/sh
/bin/mv "$@" || exit "$?"
if [ "$#" -eq 3 ] && [ "$3" = "$ORCH_HEAVY_SLOTS_DIR/agent-twice" ]; then
  read -r child <"$3" && printf 'published %s\n' "$child" >"$STOP_HANDSHAKE"
fi
EOF
  chmod +x "$TMP/bin/mv"
  {
    PATH="$TMP/bin:$PATH" STOP_HANDSHAKE="$TMP/handshake" ORCH_HEAVY_SLOTS_KILL_GRACE=30 \
      "$HELPER" take agent-twice -- python3 -c '
import os
import signal
import sys

handshake = os.open(sys.argv[1], os.O_WRONLY)

def acknowledge_term(signum, frame):
    os.write(handshake, b"term\n")

signal.signal(signal.SIGTERM, acknowledge_term)
signal.signal(signal.SIGHUP, signal.SIG_IGN)
os.write(handshake, f"ready {os.getpid()}\n".encode())
while True:
    signal.pause()
' "$TMP/handshake" 7>&- &
    pid=$!
    ready_pid=''
    published_pid=''
    for _ in 1 2; do
      read -r -t 10 message child_pid <&7 || break
      case "$message" in
        ready) ready_pid=$child_pid ;;
        published) published_pid=$child_pid ;;
      esac
    done

    if [ -n "$ready_pid" ] && [ "$ready_pid" = "$published_pid" ]; then
      kill -TERM "$pid"
      read -r -t 10 first_term <&7 || first_term=
      if [ "$first_term" = term ]; then
        kill -HUP "$pid"
        read -r -t 10 second_term <&7 || second_term=
      fi
    fi
    child=${ready_pid:-$published_pid}
    if [ -n "$child" ]; then
      kill -KILL -- "-$child"
    else
      kill -TERM "$pid" 2>/dev/null || true
    fi
    wait "$pid" || true
  } 7<>"$TMP/handshake"
  [ -n "$ready_pid" ]
  [ "$published_pid" = "$ready_pid" ]
  [ "$first_term" = term ]
  [ "$second_term" = term ]
  [ "$(grep -c ' SLOT KILLED' "$(EVENTS)")" -eq 1 ]
}

# start_job <name> <script>: runs a slot job in the background and waits until it can be stopped.
start_job() {
  "$HELPER" take "$1" -- bash -c "$2" job "$TMP/ready" >"$TMP/take.log" 2>&1 3>&- &
  TAKE_PID=$!
  wait_for_file "$TMP/ready"
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/.ids/$1"
  JOB_PID=$(cat "$ORCH_HEAVY_SLOTS_DIR/$1")
}

# fake_slot <name>: a slot file for a process of this test that take did not start.
fake_slot() {
  sleep 30 3>&- &
  FAKE_PID=$!
  printf '%s\n' "$FAKE_PID" >"$ORCH_HEAVY_SLOTS_DIR/$1"
  mkdir -p "$ORCH_HEAVY_SLOTS_DIR/.ids"
}

# bats test_tags=macos
@test "stop ends a slot job with TERM and the take removes the slot" {
  # shellcheck disable=SC2016 # The job's bash expands these.
  start_job agent-stop 'echo ready >"$1"; exec sleep 30'
  run "$HELPER" stop agent-stop
  [ "$status" -eq 0 ]
  [[ "$output" == *"sent TERM to pid $JOB_PID (sleep)"* ]]
  [[ "$output" == *"pid $JOB_PID stopped; slot removed"* ]]
  [[ "$output" != *KILL* ]]
  if kill -0 "$JOB_PID" 2>/dev/null; then return 1; fi
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/agent-stop" ]
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/.ids/agent-stop" ]
  run wait "$TAKE_PID"
  [ "$status" -eq 143 ]
}

@test "stop sends KILL to a job that ignores TERM" {
  # shellcheck disable=SC2016 # The job's bash expands these.
  start_job agent-stubborn 'trap "" TERM; echo ready >"$1"; exec sleep 30'
  run env ORCH_HEAVY_SLOTS_KILL_GRACE=1 "$HELPER" stop agent-stubborn
  [ "$status" -eq 0 ]
  [[ "$output" == *"sent KILL to pid $JOB_PID after 1s"* ]]
  [[ "$output" == *"slot removed"* ]]
  run wait "$TAKE_PID"
  [ "$status" -eq 137 ]
}

@test "stop sends no KILL when the identity record changes during the grace" {
  export IDS_FILE="$ORCH_HEAVY_SLOTS_DIR/.ids/agent-changed"
  # shellcheck disable=SC2016 # The job's bash expands these.
  start_job agent-changed 'trap "echo \"\$\$ changed\" >\"\$IDS_FILE\"" TERM; echo ready >"$1"; while :; do sleep 0.1; done'
  run env ORCH_HEAVY_SLOTS_KILL_GRACE=3 "$HELPER" stop agent-changed
  [ "$status" -eq 65 ]
  [[ "$output" == *"no KILL: the slot no longer matches pid $JOB_PID"* ]]
  kill -0 "$JOB_PID"
  kill "$TAKE_PID"
}

# bats test_tags=macos
@test "stop refuses a reused pid with another start time" {
  fake_slot agent-reused
  read -r start _ < <(python3 -I "$ROOT/lib/process_identity.py" "$FAKE_PID")
  [ -n "$start" ]
  last=${start: -1}
  printf '%s %s%s\n' "$FAKE_PID" "${start%?}" "$(((last + 1) % 10))" >"$ORCH_HEAVY_SLOTS_DIR/.ids/agent-reused"
  run "$HELPER" stop agent-reused
  refused_and_alive "pid $FAKE_PID has another start time"
}

@test "stop refuses a slot with no recorded start time" {
  fake_slot agent-norecord
  run "$HELPER" stop agent-norecord
  refused_and_alive "no start time is recorded"
}

@test "stop refuses a record made for another pid" {
  fake_slot agent-otherpid
  read -r start _ < <(python3 -I "$ROOT/lib/process_identity.py" "$FAKE_PID")
  [ -n "$start" ]
  printf '999999 %s\n' "$start" >"$ORCH_HEAVY_SLOTS_DIR/.ids/agent-otherpid"
  run "$HELPER" stop agent-otherpid
  refused_and_alive "the start time record is for pid 999999"
}

@test "stop refuses a stale slot whose pid is not running" {
  printf '999999\n' >"$ORCH_HEAVY_SLOTS_DIR/agent-stale"
  run "$HELPER" stop agent-stale
  [ "$status" -eq 65 ]
  [[ "$output" == *"refused: pid 999999 is not running; nothing signalled"* ]]
}

@test "stop refuses an unknown name" {
  run "$HELPER" stop agent-unknown
  [ "$status" -eq 64 ]
  [ "$output" = "heavy-slot: no slot named agent-unknown" ]
}

@test "stop refuses a name that leaves the slot directory" {
  : >"$TMP/outside-slot"
  run "$HELPER" stop ../outside-slot
  [ "$status" -eq 64 ]
  [[ "$output" == *"name must be <architect>-<job>"* ]]
}

# identity_shim: a Python that runs $HOOK on identity read number $HOOK_AT (default 1), then the real one.
identity_shim() {
  REAL_PYTHON=$(command -v python3)
  export REAL_PYTHON
  cat >"$TMP/identity-python" <<'SH'
#!/bin/bash
case "$*" in
  *process_identity.py*)
    n=$(($(cat "$TEST_ROOT/identity-reads" 2>/dev/null || echo 0) + 1))
    echo "$n" >"$TEST_ROOT/identity-reads"
    [ "$n" -ne "${HOOK_AT:-1}" ] || eval "$HOOK" ;;
esac
exec "$REAL_PYTHON" "$@"
SH
  chmod +x "$TMP/identity-python"
}

# shellcheck disable=SC2016 # The shim's bash expands this.
HANG='echo $$ >"$TEST_ROOT/hung"; exec sleep 60'

@test "identity publication waits for a cleanup lock held within the kill grace" {
  identity_shim
  # shellcheck disable=SC2016 # The probe expands the release path.
  ORCH_HEAVY_SLOTS_KILL_GRACE=4 ORCH_PYTHON3="$TMP/identity-python" \
    HOOK='echo ready >"$TEST_ROOT/probe-ready"; until [ -e "$TEST_ROOT/probe-release" ]; do sleep 0.05; done' \
    "$HELPER" take agent-identity -- sleep 30 3>&- &
  wait_for_file "$TMP/probe-ready"
  read -r job_pid <"$ORCH_HEAVY_SLOTS_DIR/agent-identity"
  mkdir "$ORCH_HEAVY_SLOTS_DIR/.lock"
  printf '%s\n' "$$" >"$ORCH_HEAVY_SLOTS_DIR/.lock/pid"
  date +%s >"$ORCH_HEAVY_SLOTS_DIR/.lock/started"
  : >"$TMP/probe-release"
  sleep 2
  mv "$ORCH_HEAVY_SLOTS_DIR/.lock" "$TMP/released-lock"
  wait_for_file "$ORCH_HEAVY_SLOTS_DIR/.ids/agent-identity"
  read -r recorded_pid _ <"$ORCH_HEAVY_SLOTS_DIR/.ids/agent-identity"
  [ "$recorded_pid" = "$job_pid" ]
}

@test "a pruned take cannot overwrite its successor's identity" {
  identity_shim
  # shellcheck disable=SC2016 # The probe expands the release path.
  ORCH_PYTHON3="$TMP/identity-python" \
    HOOK='echo ready >"$TEST_ROOT/probe-ready"; until [ -e "$TEST_ROOT/probe-release" ]; do sleep 0.05; done; echo "123 old"; exit 0' \
    "$HELPER" take agent-reuse -- sleep 30 3>&- &
  old_take=$!
  wait_for_file "$TMP/probe-ready"
  read -r old_job <"$ORCH_HEAVY_SLOTS_DIR/agent-reuse"
  kill -TERM "$old_job"
  wait_for_exit "$old_job"

  # shellcheck disable=SC2016 # The job shell expands the ready path.
  start_job agent-reuse 'echo ready >"$1"; exec sleep 30'
  : >"$TMP/probe-release"
  wait "$old_take" || true
  read -r recorded_pid _ <"$ORCH_HEAVY_SLOTS_DIR/.ids/agent-reuse"
  [ "$recorded_pid" = "$JOB_PID" ]
}

@test "a hung identity step holds no slot lock and ends with its take" {
  identity_shim
  ORCH_PYTHON3="$TMP/identity-python" HOOK="$HANG" "$HELPER" take agent-hung -- sleep 30 >"$TMP/take.log" 2>&1 3>&- &
  local hung_take=$!
  wait_for_file "$TMP/hung"
  [ ! -e "$ORCH_HEAVY_SLOTS_DIR/.lock" ]
  run "$HELPER" take agent-other --wait-max 3 -- true
  [ "$status" -eq 0 ]
  kill "$hung_take"
  code=0
  wait "$hung_take" || code=$?
  [ "$code" -eq 143 ]
  if kill -0 "$(cat "$TMP/hung")" 2>/dev/null; then return 1; fi
}

@test "take gives up on a hung identity step and says the slot cannot be stopped" {
  identity_shim
  run env ORCH_PYTHON3="$TMP/identity-python" HOOK="$HANG" "$HELPER" take agent-slow -- bash -c 'sleep 13; exit 7'
  [ "$status" -eq 7 ]
  [[ "$output" == *"no start time recorded for pid "*"stop will refuse slot agent-slow"* ]]
  if kill -0 "$(cat "$TMP/hung")" 2>/dev/null; then return 1; fi
}

@test "take says nothing about a job that ends before its start time is read" {
  identity_shim
  run env ORCH_PYTHON3="$TMP/identity-python" HOOK='sleep 1; exit 1' "$HELPER" take agent-short -- true
  [ "$status" -eq 0 ]
  [[ "$output" != *"no start time recorded"* ]]
}

@test "take renames the slot file into place" {
  mkdir "$TMP/bin"
  # shellcheck disable=SC2016 # The helper must receive these expressions literally.
  printf '%s\n' '#!/bin/sh' 'echo "$3 <- $(cat "$2" 2>/dev/null)" >>"$TEST_ROOT/renames"' 'exec /bin/mv "$@"' >"$TMP/bin/mv"
  chmod +x "$TMP/bin/mv"
  # shellcheck disable=SC2016 # The job's bash expands these.
  run env PATH="$TMP/bin:$PATH" "$HELPER" take agent-atomic -- bash -c 'echo $$ >"$TEST_ROOT/job-pid"'
  [ "$status" -eq 0 ]
  grep -qxF "$ORCH_HEAVY_SLOTS_DIR/agent-atomic <- $(cat "$TMP/job-pid")" "$TMP/renames"
}

@test "stop refuses when the start time cannot be read" {
  # shellcheck disable=SC2016 # The job's bash expands these.
  start_job agent-unreadable 'echo ready >"$1"; exec sleep 30'
  identity_shim
  run env ORCH_PYTHON3="$TMP/identity-python" HOOK='exit 1' "$HELPER" stop agent-unreadable
  [ "$status" -eq 65 ]
  [[ "$output" == *"refused: cannot read the start time of pid $JOB_PID; nothing signalled"* ]]
  kill -0 "$JOB_PID"
  kill "$TAKE_PID"
}

@test "stop refuses a pid it cannot signal" {
  fake_slot agent-nosignal
  read -r start _ < <(python3 -I "$ROOT/lib/process_identity.py" "$FAKE_PID")
  printf '%s %s\n' "$FAKE_PID" "$start" >"$ORCH_HEAVY_SLOTS_DIR/.ids/agent-nosignal"
  # shellcheck disable=SC2317,SC2329 # heavy-slot calls the exported function.
  kill() { [ "$1" != -TERM ] || return 1; builtin kill "$@"; }
  export -f kill
  run "$HELPER" stop agent-nosignal
  unset -f kill
  refused_and_alive "cannot signal pid $FAKE_PID"
}

@test "stop reports a job that ends before TERM as stopped" {
  # shellcheck disable=SC2016 # The job's bash expands these.
  start_job agent-early 'echo ready >"$1"; exec sleep 30'
  # shellcheck disable=SC2317,SC2329 # heavy-slot calls the exported function.
  kill() {
    [ "$1" = -TERM ] || { builtin kill "$@"; return; }
    builtin kill -KILL "$2"
    while builtin kill -0 "$2" 2>/dev/null; do sleep 0.05; done
    return 1
  }
  export -f kill
  run "$HELPER" stop agent-early
  unset -f kill
  [ "$status" -eq 0 ]
  [[ "$output" == *"pid $JOB_PID ended before TERM"* ]]
  [[ "$output" == *"pid $JOB_PID stopped; slot removed"* ]]
}

@test "stop reports a job that ends before the KILL check as stopped" {
  # shellcheck disable=SC2016 # The job's bash expands these.
  start_job agent-late 'trap "" TERM; echo ready >"$1"; exec sleep 30'
  identity_shim
  export JOB_PID
  # shellcheck disable=SC2016 # The shim's bash expands this.
  run env ORCH_PYTHON3="$TMP/identity-python" ORCH_HEAVY_SLOTS_KILL_GRACE=1 HOOK_AT=2 \
    HOOK='kill -KILL "$JOB_PID"; while [ -e "$ORCH_HEAVY_SLOTS_DIR/agent-late" ]; do sleep 0.05; done' "$HELPER" stop agent-late
  [ "$status" -eq 0 ]
  [ "$(cat "$TMP/identity-reads")" -eq 2 ]
  [[ "$output" == *"pid $JOB_PID stopped; slot removed"* ]]
  [[ "$output" != *"sent KILL"* ]]
  [[ "$output" != *"no KILL"* ]]
}

@test "stop sends no KILL when the slot moves to another recorded pid" {
  fake_slot agent-moved
  rm "$ORCH_HEAVY_SLOTS_DIR/agent-moved"
  read -r OTHER_START _ < <(python3 -I "$ROOT/lib/process_identity.py" "$FAKE_PID")
  export FAKE_PID OTHER_START
  # shellcheck disable=SC2016 # The job's bash expands these.
  start_job agent-moved 'trap "echo \$FAKE_PID >\$ORCH_HEAVY_SLOTS_DIR/agent-moved; echo \$FAKE_PID \$OTHER_START >\$ORCH_HEAVY_SLOTS_DIR/.ids/agent-moved" TERM; echo ready >"$1"; while :; do sleep 0.1; done'
  run env ORCH_HEAVY_SLOTS_KILL_GRACE=3 "$HELPER" stop agent-moved
  [ "$status" -eq 65 ]
  [[ "$output" == *"no KILL: the slot no longer matches pid $JOB_PID"* ]]
  kill -0 "$JOB_PID"
  kill -0 "$FAKE_PID"
  kill "$TAKE_PID"
}

@test "stop exits 1 when the slot file still holds the ended pid" {
  # shellcheck disable=SC2016 # The job's bash expands these.
  start_job agent-orphan 'echo ready >"$1"; exec sleep 30'
  kill -KILL "$TAKE_PID"
  wait "$TAKE_PID" || true
  run env ORCH_HEAVY_SLOTS_KILL_GRACE=2 "$HELPER" stop agent-orphan
  [ "$status" -eq 1 ]
  [[ "$output" == *"slot file still holds pid $JOB_PID"* ]]
}
