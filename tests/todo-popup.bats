#!/usr/bin/env bats
# shellcheck disable=SC2154 # bats provides status and output after run.

load test_helper

setup() {
  START='# >>> ai-agent-orchestration to-do key'
  case "$BATS_TEST_DESCRIPTION" in
    "popup registration enables on absent todo_popup key and explicit enable" | \
    "a CRLF config: opt-out removes the block and re-enable leaves exactly one binding")
      ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
      TMP=$(mktemp -d "${TMPDIR:-/tmp}/ao-todo-popup-light.XXXXXX")
      # shellcheck disable=SC2034 # teardown_fixture reads FIXTURE_TMP.
      FIXTURE_TMP=$TMP
      export HOME="$TMP/home" XDG_CONFIG_HOME="$TMP/home/.config"
      export ORCH_HERDR_SETTINGS_POPUP=0
      export HERDR_CALLS="$TMP/herdr.calls" HERDR_TODO_PLUGIN="$TMP/herdr.todo-plugin"
      HCONF="$HOME/.config/herdr/config.toml"
      mkdir -p "$(dirname "$HCONF")" "$HOME/.claude" "$TMP/bin"
      printf '[ui]\nsidebar_width = 40\n' >"$HCONF"
      cp "$ROOT/config/orchestration.toml.example" "$HOME/.claude/orchestration.toml"
      cat >"$TMP/bin/herdr" <<'EOF'
#!/usr/bin/env bash
printf 'herdr %s\n' "$*" >>"$HERDR_CALLS"
case "$1 ${2:-}" in
  'plugin list')
    [ ! -f "$HERDR_TODO_PLUGIN" ] || printf -- '- combinaut.todo (To-do popup) enabled [local:%s]\n' "$(cat "$HERDR_TODO_PLUGIN")"
    ;;
  'plugin link') printf '%s' "$3" >"$HERDR_TODO_PLUGIN" ;;
  'plugin unlink') [ "$3" != combinaut.todo ] || rm -f "$HERDR_TODO_PLUGIN" ;;
esac
EOF
      chmod +x "$TMP/bin/herdr"
      return 0
      ;;
  esac
  setup_fixture
  export ORCH_HERDR_SETTINGS_POPUP=0 ORCH_HERDR_USAGE_POPUP=0
  HCONF="$HOME/.config/herdr/config.toml"
  mkdir -p "$(dirname "$HCONF")"
  printf '[ui]\nsidebar_width = 40\n' >"$HCONF"
}

teardown() { teardown_fixture; }

popup_install() { run env "$@" /bin/bash "$CLONE/install.sh" --env herdr; [ "$status" -eq 0 ]; }

# popup_sync_direct [VAR=val...]: runs env/herdr/install.sh's install_popup directly against the light fixture.
popup_sync_direct() {
  local helper_defs
  helper_defs=$(extract_install_fns say die backup_name config_value config_file_value config_stamp resolve_link_path claude_md_mode)
  # shellcheck disable=SC2016 # The inner bash evaluates the extracted definitions and env vars.
  run env "$@" /bin/bash -eu -c '
    eval "$1"
    ROOT=$2
    SRC=$ROOT
    ORCH_REPO=$ROOT
    CLAUDE_DIR="$HOME/.claude"
    CONFIG="$CLAUDE_DIR/orchestration.toml"
    OLD_CONFIG="$CLAUDE_DIR/orchestration.env"
    BACKUP_DIR="$CLAUDE_DIR/backups/test"
    CONFIG_CACHE=""
    INSTALL_PYTHON=$(command -v python3)
    HERDR_EXE="$3"
    . "$ROOT/env/herdr/install.sh"
    popup_select todo
    install_popup
  ' _ "$helper_defs" "$ROOT" "$TMP/bin/herdr"
  [ "$status" -eq 0 ]
}

@test "popup on by default: links the plugin and writes the prefix+t block" {
  fresh_install
  install_ok --env herdr
  [ "$(cat "$HERDR_TODO_PLUGIN")" = "$(cd "$CLONE" && pwd -P)/env/herdr/todo-plugin" ]
  contains "$(cat "$HCONF")" "$START"
  contains "$(cat "$HCONF")" 'command = "combinaut.todo.open"'
  contains "$(cat "$HCONF")" 'key = "prefix+t"'
  contains "$(cat "$HERDR_CALLS")" 'server reload-config'
  head -n 2 "$HCONF" | grep -qx '\[ui\]'
}

@test "popup registration enables on absent todo_popup key and explicit enable" {
  popup_sync_direct
  contains "$(cat "$HCONF")" "$START"
  sed -i.bak '/^todo_popup/d' "$HOME/.claude/orchestration.toml"
  run grep -q todo_popup "$HOME/.claude/orchestration.toml"
  [ "$status" -eq 1 ]
  rm -f "$HERDR_TODO_PLUGIN"
  popup_sync_direct
  [ "$(cat "$HERDR_TODO_PLUGIN")" = "$ROOT/env/herdr/todo-plugin" ]
  contains "$(cat "$HCONF")" "$START"

  rm -f "$HERDR_TODO_PLUGIN" "$HERDR_CALLS"
  printf '[ui]\nsidebar_width = 40\n' >"$HCONF"
  popup_sync_direct ORCH_HERDR_TODO_POPUP=1
  [ "$(cat "$HERDR_TODO_PLUGIN")" = "$ROOT/env/herdr/todo-plugin" ]
  contains "$(cat "$HCONF")" "$START"
  contains "$(cat "$HCONF")" 'command = "combinaut.todo.open"'
  contains "$(cat "$HCONF")" 'key = "prefix+t"'
  contains "$(cat "$HERDR_CALLS")" 'server reload-config'
  head -n 2 "$HCONF" | grep -qx '\[ui\]'
}

@test "popup set to false in the config file removes the plugin and the block" {
  fresh_install
  install_ok --env herdr
  python3 -I "$CLONE/lib/orch_settings.py" set "$HOME/.claude/orchestration.toml" ORCH_HERDR_TODO_POPUP 0
  install_ok --env herdr
  [ ! -f "$HERDR_TODO_PLUGIN" ]
  contains "$(cat "$HERDR_CALLS")" 'plugin unlink combinaut.todo'
  not_contains "$(cat "$HCONF")" "$START"
}

@test "popup set to false before the first herdr install is never installed" {
  fresh_install
  popup_install ORCH_HERDR_TODO_POPUP=0
  not_contains "$(cat "$HERDR_CALLS")" 'plugin link '"$CLONE/env/herdr/todo-plugin"
  [ ! -f "$HERDR_TODO_PLUGIN" ]
  not_contains "$(cat "$HCONF")" "$START"
}

@test "popup on: second install changes nothing" {
  fresh_install
  popup_install ORCH_HERDR_TODO_POPUP=1
  cp "$HCONF" "$TMP/after-first"
  : >"$HERDR_CALLS"
  popup_install ORCH_HERDR_TODO_POPUP=1
  cmp "$HCONF" "$TMP/after-first"
  [ "$(grep -c "$START" "$HCONF")" -eq 1 ]
  not_contains "$(cat "$HERDR_CALLS")" 'plugin link '"$CLONE/env/herdr/todo-plugin"
  not_contains "$(cat "$HERDR_CALLS")" 'server reload-config'
  contains "$output" 'already linked'
}

@test "popup switched off again removes the plugin and the block" {
  fresh_install
  popup_install ORCH_HERDR_TODO_POPUP=1
  popup_install ORCH_HERDR_TODO_POPUP=0
  [ ! -f "$HERDR_TODO_PLUGIN" ]
  contains "$(cat "$HERDR_CALLS")" 'plugin unlink combinaut.todo'
  not_contains "$(cat "$HCONF")" "$START"
  [ "$(cat "$HCONF")" = "$(printf '[ui]\nsidebar_width = 40')" ]
}

@test "popup block is written through a symlinked config and survives other edits" {
  fresh_install
  mkdir -p "$TMP/dropbox"
  mv "$HCONF" "$TMP/dropbox/config.toml"
  ln -s "$TMP/dropbox/config.toml" "$HCONF"
  popup_install ORCH_HERDR_TODO_POPUP=1
  [ -L "$HCONF" ]
  contains "$(cat "$TMP/dropbox/config.toml")" "$START"
  printf '[theme]\nname = "x"\n' >>"$TMP/dropbox/config.toml"
  popup_install ORCH_HERDR_TODO_POPUP=1
  contains "$(cat "$TMP/dropbox/config.toml")" 'name = "x"'
  [ "$(grep -c "$START" "$TMP/dropbox/config.toml")" -eq 1 ]
}

@test "an unpaired start marker refuses to rewrite and leaves the file untouched" {
  fresh_install
  printf '[ui]\nsidebar_width = 40\n\n%s (managed by install.sh; edits inside are replaced)\n[[keys.command]]\nkey = "prefix+t"\n\n# >>> herdr-radar tab-bar block\nkeep = 1\n# <<< herdr-radar tab-bar block\n[theme]\nname = "x"\n' "$START" >"$HCONF"
  cp "$HCONF" "$TMP/before"
  for enabled in 1 0; do
    run env ORCH_HERDR_TODO_POPUP=$enabled /bin/bash "$CLONE/install.sh" --env herdr
    [ "$status" -ne 0 ]
    contains "$output" 'unpaired'
    cmp "$HCONF" "$TMP/before"
  done
  [ ! -f "$HERDR_TODO_PLUGIN" ]
}

@test "a failing temporary file leaves the config unchanged" {
  fresh_install
  cp "$HCONF" "$TMP/before"
  run env ORCH_HERDR_TODO_POPUP=1 MKTEMP_FAIL_TODO=1 /bin/bash "$CLONE/install.sh" --env herdr
  [ "$status" -ne 0 ]
  contains "$output" 'cannot create a temporary file'
  cmp "$HCONF" "$TMP/before"
}

@test "an end marker before the start marker refuses to rewrite" {
  fresh_install
  printf '[ui]\nsidebar_width = 40\n# <<< ai-agent-orchestration to-do key\n[theme]\nname = "x"\n%s (managed by install.sh; edits inside are replaced)\n' "$START" >"$HCONF"
  cp "$HCONF" "$TMP/before"
  run env ORCH_HERDR_TODO_POPUP=1 /bin/bash "$CLONE/install.sh" --env herdr
  [ "$status" -ne 0 ]
  cmp "$HCONF" "$TMP/before"
}

@test "a config write by another process before the rename is kept and the block still lands" {
  fresh_install
  printf 'printf "[theme]\\nname = \\"x\\"\\n" >>"%s"\n' "$HCONF" >"$TMP/hook.sh"
  popup_install ORCH_HERDR_TODO_POPUP=1 CHMOD_HOOK="$TMP/hook.sh" CHMOD_HOOK_ONCE=1
  contains "$(cat "$HCONF")" 'name = "x"'
  [ "$(grep -c "$START" "$HCONF")" -eq 1 ]
  contains "$output" 'changed while it was being edited'
}

@test "a config that keeps changing is left as the other writer wrote it" {
  fresh_install
  printf 'printf "# churn\\n" >>"%s"\n' "$HCONF" >"$TMP/hook.sh"
  run env ORCH_HERDR_TODO_POPUP=1 CHMOD_HOOK="$TMP/hook.sh" /bin/bash "$CLONE/install.sh" --env herdr
  [ "$status" -ne 0 ]
  contains "$output" 'keeps changing'
  not_contains "$(cat "$HCONF")" "$START"
  [ "$(grep -c '^# churn' "$HCONF")" -eq 3 ]
}

@test "a CRLF config: opt-out removes the block and re-enable leaves exactly one binding" {
  popup_sync_direct ORCH_HERDR_TODO_POPUP=1
  sed 's/$/\r/' "$HCONF" >"$TMP/crlf" && cp "$TMP/crlf" "$HCONF"
  popup_sync_direct ORCH_HERDR_TODO_POPUP=1
  cmp "$HCONF" "$TMP/crlf"
  popup_sync_direct ORCH_HERDR_TODO_POPUP=0
  not_contains "$(cat "$HCONF")" "$START"
  not_contains "$(cat "$HCONF")" 'prefix+t'
  [ "$(head -n 1 "$HCONF" | od -c | grep -c '\\r')" -eq 1 ]
  popup_sync_direct ORCH_HERDR_TODO_POPUP=1
  [ "$(grep -c 'prefix+t' "$HCONF")" -eq 1 ]
  [ "$(grep -c "$START" "$HCONF")" -eq 1 ]
}
