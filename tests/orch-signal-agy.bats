#!/usr/bin/env bats
# shellcheck disable=SC2030,SC2031,SC2154 # Bats runs each test in a subshell and assigns status and output.

setup() {
  ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
  TMP=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/orch-signal-agy-bats.XXXXXX")" && pwd -P)
  export HOME="$TMP/home"
  CLONE="$TMP/clone"
  mkdir -p "$HOME/.local/bin" "$CLONE" "$TMP/evil"
  cp "$ROOT/orch-signal-agy" "$CLONE/"
  # The stub records its argv, environment and cwd beside itself.
  cat >"$CLONE/orch-signal" <<'SH'
#!/bin/sh
dir=${0%/*}
printf '%s\0' "$@" >"$dir/argv"
env >"$dir/env"
pwd >"$dir/pwd"
exit 7
SH
  chmod +x "$CLONE/orch-signal"
  ln -s "$CLONE/orch-signal-agy" "$HOME/.local/bin/orch-signal-agy"
  WRAPPER="$HOME/.local/bin/orch-signal-agy"
}

teardown() {
  rm -rf "$TMP"
}

# forwards <arg>...: the stub gets exactly this argv, and its exit status comes back.
forwards() {
  rm -f "$CLONE/argv"
  run "$WRAPPER" "$@"
  [ "$status" -eq 7 ]
  printf '%s\0' "$@" | cmp - "$CLONE/argv"
}

# refuses <arg>...: exit 2, one orch-signal-agy line without the text "planted", and the stub does not run.
refuses() {
  run "$WRAPPER" "$@"
  [ "$status" -eq 2 ]
  [ "${#lines[@]}" -eq 1 ]
  [[ "$output" == "orch-signal-agy: "* ]] || false
  [[ "$output" != *planted* ]] || false
  [ ! -e "$CLONE/argv" ]
}

@test "heartbeat is forwarded with and without --new-job" {
  forwards heartbeat
  forwards heartbeat --new-job
}

@test "ask is forwarded with and without --timeout" {
  forwards ask --question "Which API?" --options v1,v2
  forwards ask --question "Which API?" --options v1,v2 --timeout 600
}

@test "done is forwarded with both outcomes" {
  forwards "done" --outcome succeeded --report /r/report.md --summary "Checks passed"
  forwards "done" --outcome failed --report /r/report.md --summary ""
}

@test "shell metacharacters in values arrive as data" {
  cd "$TMP"
  # shellcheck disable=SC2016 # The values are literal text.
  forwards ask --question '$(touch pwned); `touch pwned` | * && > pwned' --options $'a b,"c",\'d\'\nline'
  [ ! -e "$TMP/pwned" ]
}

@test "every other subcommand is refused" {
  refuses
  refuses answer planted-id planted-text
  refuses list
  refuses --help
  refuses planted
}

@test "an extra or unknown heartbeat flag is refused" {
  refuses heartbeat --planted
  refuses heartbeat --new-job --planted
}

@test "ask takes only its flags in order" {
  refuses ask --question planted
  refuses ask --question planted --options a,b --timeout
  refuses ask --question planted --options a,b --timeout 5 planted
  refuses ask --question planted --options a,b --planted 5
  refuses ask --planted q --options a,b
  refuses ask --question q --planted a,b
}

@test "an ask timeout that is not a whole number is refused" {
  refuses ask --question q --options a,b --timeout planted
  refuses ask --question q --options a,b --timeout 5planted
  refuses ask --question q --options a,b --timeout ""
}

@test "done takes only its flags in order" {
  refuses "done" --outcome succeeded --report /planted
  refuses "done" --outcome succeeded --report /r --summary s --planted
  refuses "done" --planted succeeded --report /r --summary s
  refuses "done" --outcome succeeded --planted /r --summary s
  refuses "done" --outcome succeeded --report /r --planted s
}

@test "a done outcome other than succeeded or failed is refused" {
  refuses "done" --outcome planted --report /r --summary s
}

@test "programs planted on PATH are not run" {
  for tool in orch-signal env bash readlink dirname; do
    printf '#!/bin/sh\n: >"%s/ran-%s"\nexit 99\n' "$TMP" "$tool" >"$TMP/evil/$tool"
    chmod +x "$TMP/evil/$tool"
  done
  PATH="$TMP/evil:$PATH" run "$WRAPPER" heartbeat
  [ "$status" -eq 7 ]
  [ -z "$(cd "$TMP" && ls -d ran-* 2>/dev/null)" ]
}

@test "variables that pick programs or settings do not reach orch-signal" {
  export HERDR_SOCKET_PATH=/sock
  HOME="$TMP/evil" PATH="$TMP/evil:$PATH" ORCH_CONFIG="$TMP/evil/c" ORCH_PYTHON3="$TMP/evil/p" ORCH_LOADER_PYTHON="$TMP/evil/p" \
    ORCH_ENV=evil HERDR_BIN_PATH="$TMP/evil/herdr" PYTHONPATH="$TMP/evil" run "$WRAPPER" heartbeat
  [ "$status" -eq 7 ]
  ! grep -qE '^(ORCH_|PYTHON|HERDR_BIN_PATH=)' "$CLONE/env" || false
  ! grep -qF "$TMP/evil" "$CLONE/env" || false
  grep -qx "HOME=$HOME" "$CLONE/env"
  grep -qx 'HERDR_SOCKET_PATH=/sock' "$CLONE/env"
  [ "$(cat "$CLONE/pwd")" = / ]
}

@test "the caller's HERDR_PANE_ID, which orch-signal prints back, does not reach it" {
  HERDR_PANE_ID=planted run "$WRAPPER" heartbeat
  [ "$status" -eq 7 ]
  ! grep -q '^HERDR_PANE_ID=' "$CLONE/env" || false
}

@test "an ask question that starts with - is refused" {
  refuses ask --question --=planted --options a,b
}

@test "ask options that start with - are refused" {
  refuses ask --question q --options -planted
}

@test "a done report that starts with - is refused" {
  refuses "done" --outcome succeeded --report --=planted --summary s
}

@test "a done summary that starts with - is refused" {
  refuses "done" --outcome succeeded --report /r --summary --=planted
}

@test "BASH_ENV and exported functions are ignored" {
  printf ': >"%s/ran-bashenv"\n' "$TMP" >"$TMP/evil/rc"
  export TMP
  # shellcheck disable=SC2317,SC2329 # The wrapper must not call this.
  readlink() { : >"$TMP/ran-function"; }
  export -f readlink
  BASH_ENV="$TMP/evil/rc" run "$WRAPPER" heartbeat
  unset -f readlink
  [ "$status" -eq 7 ]
  [ ! -e "$TMP/ran-bashenv" ]
  [ ! -e "$TMP/ran-function" ]
}

@test "a start from any path but <home>/.local/bin is refused" {
  ln -s "$CLONE/orch-signal-agy" "$TMP/evil/orch-signal-agy"
  WRAPPER="$TMP/evil/orch-signal-agy" refuses heartbeat
  WRAPPER="$CLONE/orch-signal-agy" refuses heartbeat
}
