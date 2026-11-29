#!/usr/bin/env bats
# shellcheck disable=SC2154 # bats provides status and output after run.

load test_helper

setup() {
  setup_fixture
  HCONF="$HOME/.config/herdr/config.toml"
  mkdir -p "$(dirname "$HCONF")"
  printf '[ui]\nsidebar_width = 40\n' >"$HCONF"
}

teardown() { teardown_fixture; }

popups_install() { run env "$@" /bin/bash "$CLONE/install.sh" --env herdr; [ "$status" -eq 0 ]; }

@test "update popup on by default: links combinaut.update without writing a key block" {
  fresh_install
  install_ok --env herdr
  [ "$(cat "$HERDR_UPDATE_PLUGIN")" = "$(cd "$CLONE" && pwd -P)/env/herdr/update-plugin" ]
  not_contains "$(cat "$HCONF")" 'update key'
  not_contains "$(cat "$HCONF")" 'combinaut.update'
}

@test "update popup switched off unlinks combinaut.update while keeping todo and settings popups" {
  fresh_install
  popups_install ORCH_HERDR_UPDATE_POPUP=1
  python3 -I "$CLONE/lib/orch_settings.py" set "$HOME/.claude/orchestration.toml" ORCH_HERDR_UPDATE_POPUP 0
  install_ok --env herdr
  [ ! -f "$HERDR_UPDATE_PLUGIN" ]
  contains "$(cat "$HERDR_CALLS")" 'plugin unlink combinaut.update'
  [ -f "$HERDR_TODO_PLUGIN" ]
  [ -f "$HERDR_SETTINGS_PLUGIN" ]
}
