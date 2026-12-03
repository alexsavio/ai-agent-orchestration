#!/usr/bin/env bats
# shellcheck disable=SC2154,SC2016 # bats provides status and output; stub bodies stay literal.

load test_helper

setup() {
  ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
  TMP=$(mktemp -d "${TMPDIR:-/tmp}/legacy-wrapper-bats.XXXXXX")
  TMP=$(cd "$TMP" && pwd -P)
  export HOME="$TMP/home"
  BIN="$TMP/bin"
  mkdir -p "$HOME" "$BIN"
  SCAN="$ROOT/coordinator/legacy-scan.sh"
  MAP="$ROOT/coordinator/legacy-map.sh"
  printf '#!/bin/sh\necho "HTTP 502" >&2\nexit 1\n' >"$BIN/gh"
  chmod +x "$BIN/gh"
  export PATH="$BIN:$PATH"
  : >"$TMP/no-config"
  export ORCH_CONFIG="$TMP/no-config"
  export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=gc.auto GIT_CONFIG_VALUE_0=0 GIT_CONFIG_KEY_1=core.fsmonitor GIT_CONFIG_VALUE_1=false
}

teardown() {
  rm -rf "$TMP"
}

make_tiny_map_repo() {
  local seed="$TMP/seed"
  MAP_REPO="$TMP/repo"
  MAP_OUT="$TMP/out/legacy-map.tsv"
  mkdir -p "$seed/app/views/a"
  printf 'x\n' >"$seed/app/views/a/show.js.erb"
  printf '[[legacy.rules]]\nkind = "JSERB"\npaths = ["**/*.js.erb"]\n' >"$seed/.orchestration.toml"
  git -C "$seed" init -q
  git -C "$seed" add -A
  git -C "$seed" -c user.email=t@example.invalid -c user.name=t commit -qm seed
  git -C "$seed" branch -M main
  git init --bare -q "$TMP/origin.git"
  git -C "$TMP/origin.git" symbolic-ref HEAD refs/heads/main
  git -C "$TMP/origin.git" fetch -q "$seed" main:main
  git clone -q "$TMP/origin.git" "$MAP_REPO"
}

@test "sourced from zsh both legacy wrappers refuse and the calling shell keeps running" {
  for script in "$SCAN" "$MAP"; do
    run zsh -c 'source "$1" "$2"; echo "rc=$? alive"' zsh "$script" 7
    contains "$output" 'run it, do not source it'
    contains "$output" 'rc=1 alive'
  done
}

@test "started with zsh or sh both legacy wrappers run under bash" {
  make_tiny_map_repo
  for shell in zsh sh; do
    run "$shell" "$SCAN" 7 owner/product
    [ "$status" -eq 1 ]
    contains "$output" 'legacy-scan failed: HTTP 502'
    rm -f "$MAP_OUT"
    run env ORCH_LEGACY_MAP_OUT="$MAP_OUT" "$shell" "$MAP" "$MAP_REPO"
    [ "$status" -eq 0 ]
    contains "$(cat "$MAP_OUT")" 'JSERB'
  done
}
