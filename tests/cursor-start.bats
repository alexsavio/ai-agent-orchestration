#!/usr/bin/env bats
# shellcheck disable=SC2030,SC2031,SC2154 # Bats runs each test in a subshell and assigns status and output.

setup() {
  ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
  SCRIPT="$ROOT/coordinator/cursor-start.sh"
  TMP=$(mktemp -d "${TMPDIR:-/tmp}/cursor-start-bats.XXXXXX")
  export HOME="$TMP/home"
  export PATH="$TMP/bin:$PATH"
  export HERDR_CALLS="$TMP/herdr.calls"
  export ORCH_CONFIG="$TMP/orchestration.toml"
  unset ORCH_CURSOR_WORKER_MODEL ORCH_CURSOR_SMART_MODEL ORCH_PROVIDERS
  mkdir -p "$HOME" "$TMP/bin"
  printf '[models]\ncursor_worker = "grok-4.7-medium"\ncursor_smart = "grok-4.7-high"\n' >"$ORCH_CONFIG"
  cat >"$TMP/bin/herdr" <<'SH'
#!/bin/sh
printf '%s\n' "$*" >>"$HERDR_CALLS"
SH
  chmod +x "$TMP/bin/herdr"
  ln -s "$(command -v python3)" "$TMP/bin/python3"
  install_cursor_cli
}

install_cursor_cli() {
  local root="$TMP/cursor-cli" ver="2026.12.01-test" real
  mkdir -p "$root/versions/$ver"
  real="$root/versions/$ver/cursor-agent"
  printf '#!/bin/sh\nexit 0\n' >"$real"
  chmod +x "$real"
  ln -sfn "$real" "$TMP/bin/cursor-agent"
}

refuse_line() {
  printf 'cursor-start.sh: cursor-agent is not the Cursor CLI (resolves to %s); the user runs cursor-agent update --channel cursor, then start again' "$1"
}

broken_line() {
  printf 'cursor-start.sh: cursor-agent is not on PATH, or its link is broken or loops; the user installs or repairs the Cursor CLI, then start again'
}

physical() {
  local dir
  dir=$(cd -P "$(dirname "$1")" && pwd -P)
  printf '%s/%s' "$dir" "${1##*/}"
}

teardown() {
  rm -rf "$TMP"
}

@test "worker tier starts cursor with --model and --trust" {
  run "$SCRIPT" w1 pane1 worker
  [ "$status" -eq 0 ]
  [ "$(cat "$HERDR_CALLS")" = "agent start w1 --kind cursor --pane pane1 -- --model grok-4.7-medium --trust" ]
}

@test "smart tier starts cursor with the smart model" {
  run "$SCRIPT" w1 pane1 smart
  [ "$status" -eq 0 ]
  [ "$(cat "$HERDR_CALLS")" = "agent start w1 --kind cursor --pane pane1 -- --model grok-4.7-high --trust" ]
}

@test "one set Cursor model serves both tiers" {
  printf '[models]\ncursor_worker = ""\ncursor_smart = "grok-4.7-high"\n' >"$ORCH_CONFIG"
  run "$SCRIPT" w1 pane1 worker
  [ "$status" -eq 0 ]
  [ "$(cat "$HERDR_CALLS")" = "agent start w1 --kind cursor --pane pane1 -- --model grok-4.7-high --trust" ]
}

@test "an empty tier setting with no fallback means cursor is not configured" {
  printf '[models]\ncursor_worker = ""\ncursor_smart = ""\n' >"$ORCH_CONFIG"
  run "$SCRIPT" w1 pane1 worker
  [ "$status" -eq 1 ]
  [[ "$output" == *"cursor is not configured"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "extra args cannot change the model or trust" {
  for arg in --model --model=x --trust -f --force --yolo --resume --continue -pf -fw --approve-mcps --print --workspace --plugin-dir --unknown; do
    run "$SCRIPT" w1 pane1 worker "$arg"
    [ "$status" -eq 2 ]
    [[ "$output" == *"takes no extra arguments except --no-trust"* ]] || false
  done
  [ ! -e "$HERDR_CALLS" ]
}

@test "sandbox disabling is refused" {
  run "$SCRIPT" w1 pane1 worker --sandbox disabled
  [ "$status" -eq 2 ]
  [[ "$output" == *"takes no extra arguments except --no-trust"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "no-trust leaves workspace trust under review for either tier" {
  for tier in worker smart; do
    run /bin/bash "$SCRIPT" w1 pane1 "$tier" --no-trust
    [ "$status" -eq 0 ]
    model=grok-4.7-medium
    [ "$tier" = worker ] || model=grok-4.7-high
    [ "$(cat "$HERDR_CALLS")" = "agent start w1 --kind cursor --pane pane1 -- --model $model" ]
    rm "$HERDR_CALLS"
  done
}

@test "no-trust does not allow additional arguments" {
  for arg in --no-trust --yolo -pf; do
    run "$SCRIPT" w1 pane1 worker --no-trust "$arg"
    [ "$status" -eq 2 ]
    [ ! -e "$HERDR_CALLS" ]
  done
}

@test "cursor left out of providers.enabled is refused" {
  printf '[providers]\nenabled = ["claude", "codex"]\n' >>"$ORCH_CONFIG"
  run "$SCRIPT" w1 p1 worker
  [ "$status" -eq 1 ]
  [[ "$output" == *"cursor is off; add \"cursor\" to providers.enabled (ORCH_PROVIDERS)"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "empty providers.enabled turns cursor on when a model is set" {
  : >"$ORCH_CONFIG"
  printf '[models]\ncursor_worker = "grok-4.7-medium"\n' >"$ORCH_CONFIG"
  run "$SCRIPT" w1 pane1 worker
  [ "$status" -eq 0 ]
  [ "$(cat "$HERDR_CALLS")" = "agent start w1 --kind cursor --pane pane1 -- --model grok-4.7-medium --trust" ]
}

@test "an architect name is refused in any case" {
  for bad in architect Architect-x my-architect; do
    run "$SCRIPT" "$bad" pane1 worker
    [ "$status" -eq 2 ]
    [[ "$output" == *"cannot contain 'architect'"* ]] || false
  done
  [ ! -e "$HERDR_CALLS" ]
}

@test "a bad agent name is refused" {
  for bad in -s W1; do
    run "$SCRIPT" "$bad" pane1 worker
    [ "$status" -eq 2 ]
    [[ "$output" == *"bad agent name"* ]] || false
  done
  [ ! -e "$HERDR_CALLS" ]
}

@test "a normal job name starts" {
  run "$SCRIPT" fix-login-bug pane1 worker
  [ "$status" -eq 0 ]
  [ "$(cat "$HERDR_CALLS")" = "agent start fix-login-bug --kind cursor --pane pane1 -- --model grok-4.7-medium --trust" ]
}

@test "a cursor-agent link to a grok agent-host is refused" {
  dest="$TMP/.grok/versions/2.0.6/agent-host-2.0.6"
  mkdir -p "$(dirname "$dest")"
  printf '#!/bin/sh\nexit 0\n' >"$dest"
  chmod +x "$dest"
  ln -sfn "$dest" "$TMP/bin/cursor-agent"
  run "$SCRIPT" w1 pane1 worker
  [ "$status" -eq 1 ]
  [ "$output" = "$(refuse_line "$(physical "$dest")")" ]
  [ ! -e "$HERDR_CALLS" ]
}

@test "a real cursor-agent file outside versions is refused" {
  rm -f "$TMP/bin/cursor-agent"
  printf '#!/bin/sh\nexit 0\n' >"$TMP/bin/cursor-agent"
  chmod +x "$TMP/bin/cursor-agent"
  run "$SCRIPT" w1 pane1 worker
  [ "$status" -eq 1 ]
  [ "$output" = "$(refuse_line "$(physical "$TMP/bin/cursor-agent")")" ]
  [ ! -e "$HERDR_CALLS" ]
}

@test "a missing cursor-agent is refused" {
  rm -f "$TMP/bin/cursor-agent"
  # Keep system tools; drop the rest of PATH so a real cursor-agent cannot satisfy the check.
  export PATH="$TMP/bin:/usr/bin:/bin"
  run "$SCRIPT" w1 pane1 worker
  [ "$status" -eq 1 ]
  [ "$output" = "$(broken_line)" ]
  [ ! -e "$HERDR_CALLS" ]
}

@test "a broken readlink on a versions cursor-agent link is refused" {
  mkdir -p "$TMP/cli/versions/v1" "$TMP/stub"
  printf '#!/bin/sh\nexit 0\n' >"$TMP/cli/versions/v1/real"
  chmod +x "$TMP/cli/versions/v1/real"
  ln -sfn real "$TMP/cli/versions/v1/cursor-agent"
  rm -f "$TMP/bin/cursor-agent"
  printf '#!/bin/sh\nexit 1\n' >"$TMP/stub/readlink"
  chmod +x "$TMP/stub/readlink"
  # The version folder is on PATH, so a failed readlink leaves the symlink there.
  # Without the symlink refusal the layout matches and herdr starts.
  export PATH="$TMP/stub:$TMP/cli/versions/v1:$TMP/bin:/usr/bin:/bin"
  run "$SCRIPT" w1 pane1 worker
  [ ! -e "$HERDR_CALLS" ]
  [ "$status" -eq 1 ]
  [ "$output" = "$(broken_line)" ]
}

@test "a readlink that always returns cursor-agent is refused" {
  mkdir -p "$TMP/stub"
  printf '#!/bin/sh\necho cursor-agent\n' >"$TMP/stub/readlink"
  chmod +x "$TMP/stub/readlink"
  # Keep install_cursor_cli's link. A self-link is invisible to command -v, so
  # the host cursor-agent was what used to reach the hop cap.
  export PATH="$TMP/stub:$TMP/bin:/usr/bin:/bin"
  # Bash clears an alarm inherited across exec. Perl stays alive, and on the
  # alarm kills the child's process group so a removed hop cap cannot hang.
  cat >"$TMP/bound.pl" <<'PL'
$SIG{ALRM} = sub { kill 9, -$pid if $pid; exit 142 };
alarm 10;
$pid = fork;
die "fork: $!" unless defined $pid;
if ($pid == 0) { setpgrp(0, 0); exec @ARGV or exit 127 }
waitpid $pid, 0;
my $st = $?;
if ($st & 127) { exit 128 + ($st & 127) }
exit($st >> 8);
PL
  run perl "$TMP/bound.pl" "$SCRIPT" w1 pane1 worker
  [ "$status" -eq 1 ]
  [ "$output" = "$(broken_line)" ]
  [ ! -e "$HERDR_CALLS" ]
}

@test "cursor-agent through two symlinks starts" {
  real="$TMP/cursor-cli/versions/2026.12.01-test/cursor-agent"
  mkdir -p "$TMP/mid"
  ln -sfn "$real" "$TMP/mid/cursor-agent"
  ln -sfn "$TMP/mid/cursor-agent" "$TMP/bin/cursor-agent"
  run "$SCRIPT" w1 pane1 worker
  [ "$status" -eq 0 ]
  [ "$(cat "$HERDR_CALLS")" = "agent start w1 --kind cursor --pane pane1 -- --model grok-4.7-medium --trust" ]
}
