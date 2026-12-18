# shellcheck shell=bash
# Installs Herdr and its orchestration plugins.
# Sourced by install.sh; see env/README.md for the contract.

# version_at_least <version> <major> <minor>
version_at_least() {
  local major minor
  major=$(printf '%s' "$1" | cut -d. -f1)
  minor=$(printf '%s' "$1" | cut -d. -f2)
  [ "${major:-0}" -gt "$2" ] || { [ "${major:-0}" -eq "$2" ] && [ "${minor:-0}" -ge "$3" ]; }
}

install_official_script() (
  local script
  script=$(mktemp)
  trap 'rm -f "$script"' EXIT
  curl -fsSL "$1" -o "$script" || die "cannot download $1; check your network and run install.sh again"
  [ -s "$script" ] || die "empty installer from $1"
  /bin/sh "$script"
)

install_herdr() { HERDR_INSTALL_DIR="$HOME/.local/bin" install_official_script https://herdr.dev/install.sh; }

herdr_version() { "$HERDR_EXE" --version 2>/dev/null | sed -n 's/^herdr \([0-9][0-9.]*\).*/\1/p'; }

env_check() {
  command -v curl >/dev/null 2>&1 || die "curl not found. Fix: $(platform_dependency_fix curl)"
  command -v python3 >/dev/null 2>&1 || die "python3 not found. The sidebar needs Python 3.11 or newer. Fix: $(platform_dependency_fix python3)"
}

runtime_path_hint() {
  case "$1" in
    "$HOME/.local/bin":*) ;;
    *)
      # shellcheck disable=SC2016
      say "PATH setup" 'Add export PATH="$HOME/.local/bin:$PATH" to your shell startup file (e.g. '"$(platform_shell_profile)"'); then open a new shell for herdr commands.'
      ;;
  esac
}

install_runtime() {
  local version="" caller_path=$PATH status=installed existing managed
  existing=$(type -P herdr 2>/dev/null || true)
  [ -z "$existing" ] || existing="$(cd "$(dirname "$existing")" && pwd -P)/${existing##*/}"
  managed="$(cd "$HOME/.local/bin" 2>/dev/null && pwd -P || printf '%s' "$HOME/.local/bin")/herdr"
  export PATH="$HOME/.local/bin:$PATH"
  hash -r
  if [ -n "$existing" ] && [ "$existing" != "$managed" ]; then
    HERDR_EXE=$existing
    version=$(herdr_version)
    version_at_least "$version" 0 9 || die "Herdr at $existing reports ${version:-no readable version}; this setup needs 0.9 or newer. The sidebar needs Herdr 0.9.5 or newer. Run $(printf '%q update && bash %q --env herdr' "$existing" "$ORCH_REPO/install.sh")"
    say "herdr" "already installed ($version, $existing)"
  else
    HERDR_EXE="$HOME/.local/bin/herdr"
    if [ -x "$HERDR_EXE" ]; then
      version=$(herdr_version)
      status=upgraded
    fi
    if ! version_at_least "$version" 0 9; then
      install_herdr
      version=$(herdr_version)
      version_at_least "$version" 0 9 || die "Herdr install failed; run install.sh again"
      say "herdr" "$status ($version)"
    else
      say "herdr" "already installed ($version)"
    fi
  fi

  if [ "$HERDR_EXE" = "$HOME/.local/bin/herdr" ]; then
    runtime_path_hint "$caller_path"
  fi
}

herdr_online() {
  local reply
  if reply=$("$HERDR_EXE" workspace list 2>&1); then
    return 0
  fi
  case "$reply" in
    *server_not_running*) return 1 ;;
    *) die "cannot check Herdr server: $reply" ;;
  esac
}

run_plugin_action() {
  local plugin=$1 action=$2 log status attempt
  log=$("$HERDR_EXE" plugin action invoke "$plugin.$action" | jq -er '.result.log.log_id') || die "cannot start $plugin.$action"
  for ((attempt=0; attempt<60; attempt++)); do
    status=$("$HERDR_EXE" plugin log list --plugin "$plugin" | jq -r --arg id "$log" '
      .result.logs[] | select(.log_id == $id) |
      if .status == "failed" and ((.stderr // "") | test("No module named .tomllib|python3: (not found|command not found)"))
      then "missing-python" else .status end')
    case "$status" in
      succeeded) return ;;
      running|"") sleep 0.2 ;;
      missing-python) die "$(sidebar_python_fix)" ;;
      *) break ;;
    esac
  done
  die "check $HERDR_EXE plugin log list --plugin $plugin for $action"
}

offer_radar_removal() {
  local runtime="$CLAUDE_DIR/herdr-radar-runtime" source action exe ANSWER=no
  source=$("$HERDR_EXE" plugin list --json | jq -r '
    .result.plugins[] | select(.plugin_id == "hhdebb.herdr-radar") |
    if .source.kind == "local" then "local:" + .plugin_root else .source.kind end')
  case "$source" in
    local:*) action="unlink" ;;
    github) action=uninstall ;;
    *) return 0 ;;
  esac
  if [ ! -d "$runtime" ] || [ -L "$runtime" ] || [ "$source" != "local:$(cd "$runtime" && pwd -P)" ]; then
    if interactive && [ -z "${CI:-}" ] && [ "${ORCH_INSTALL_PROGRESS:-0}" != 1 ]; then
      ask "Our sidebar replaces Herdr Radar. Remove Radar now?" no
    fi
    case "$ANSWER" in
      [yY]|[yY][eE][sS]) ;;
      *)
        printf -v exe '%q' "$HERDR_EXE"
        say "kept" "Herdr Radar. To remove it later, run $exe plugin action invoke hhdebb.herdr-radar.unconfigure and after it succeeds run $exe plugin $action hhdebb.herdr-radar"
        return 0 ;;
    esac
  fi
  run_plugin_action hhdebb.herdr-radar unconfigure
  "$HERDR_EXE" plugin "$action" hhdebb.herdr-radar >/dev/null
  run_plugin_action combinaut.agents configure
}

env_install() {
  install_runtime
  popup_config_check
  install_popups
  install_sidebar
}

# popup_select <todo|settings|usage|update|quota|agents>: sets the popup the functions below work on.
popup_select() {
  case "$1" in
    todo)
      POPUP_NAME="to-do" POPUP_ID="combinaut.todo" POPUP_DIR=todo-plugin POPUP_KEY="prefix+t"
      POPUP_DESCRIPTION="to-do list" POPUP_SETTING=ORCH_HERDR_TODO_POPUP
      ;;
    settings)
      POPUP_NAME="settings" POPUP_ID="combinaut.settings" POPUP_DIR=settings-plugin POPUP_KEY="prefix+shift+s"
      POPUP_DESCRIPTION="orchestration settings" POPUP_SETTING=ORCH_HERDR_SETTINGS_POPUP
      ;;
    usage)
      POPUP_NAME="AI usage" POPUP_ID="combinaut.usage" POPUP_DIR=usage-plugin POPUP_KEY="prefix+shift+u"
      POPUP_DESCRIPTION="AI usage" POPUP_SETTING=ORCH_HERDR_USAGE_POPUP
      ;;
    update)
      POPUP_NAME="update" POPUP_ID="combinaut.update" POPUP_DIR=update-plugin POPUP_KEY=""
      POPUP_DESCRIPTION="orchestrator updates" POPUP_SETTING=ORCH_HERDR_UPDATE_POPUP
      ;;
    agents)
      POPUP_NAME="agent order" POPUP_ID="combinaut.agents" POPUP_DIR=agents-plugin POPUP_KEY=""
      POPUP_DESCRIPTION="agent order" POPUP_SETTING=""
      ;;
    quota)
      POPUP_NAME="quota alert" POPUP_ID="combinaut.quota" POPUP_DIR=quota-plugin POPUP_KEY=""
      POPUP_DESCRIPTION="AI quota alerts" POPUP_SETTING=ORCH_HERDR_QUOTA_POPUP
      ;;
  esac
  KEY_START="# >>> ai-agent-orchestration $POPUP_NAME key (managed by install.sh; edits inside are replaced)"
  KEY_END="# <<< ai-agent-orchestration $POPUP_NAME key"
}

popup_key_block() {
  printf '%s\n[[keys.command]]\nkey = "%s"\ntype = "plugin_action"\ncommand = "%s.open"\ndescription = "%s"\n%s\n' "$KEY_START" "$POPUP_KEY" "$POPUP_ID" "$POPUP_DESCRIPTION" "$KEY_END"
}

# popup_key_markers_ok <file>: succeeds when the file has no key block markers or exactly one start followed by one end.
# Marker lines match with trailing whitespace or a carriage return.
popup_key_markers_ok() {
  awk -v start="$KEY_START" -v end="$KEY_END" '
    { line = $0; sub(/[ \t\r]+$/, "", line) }
    line == start { starts++ }
    line == end { ends++; if (!starts) end_first = 1 }
    END { exit !((!starts && !ends) || (starts == 1 && ends == 1 && !end_first)) }
  ' "$1"
}

# popup_config_check: rejects unpaired key markers before changing any popup.
popup_config_check() {
  local target name
  target=$(resolve_link_path "$(herdr_config_file)") || die "cannot resolve $(herdr_config_file)"
  [ -f "$target" ] || return 0
  for name in todo settings usage; do
    popup_select "$name"
    popup_key_markers_ok "$target" || die "$target has an unpaired '$KEY_START' or '$KEY_END' marker; fix or remove it, then run install.sh again (the file is unchanged)"
  done
}

# popup_config_without_key <file>: the file without our key block and the blank line before it; the markers must be paired.
# Every other line keeps its bytes.
popup_config_without_key() {
  awk -v start="$KEY_START" -v end="$KEY_END" '
    { line = $0; sub(/[ \t\r]+$/, "", line) }
    line == start { skip = 1; held = ""; next }
    skip { if (line == end) skip = 0; next }
    line == "" { printf "%s", held; held = $0 "\n"; next }
    { printf "%s", held; held = ""; print }
    END { printf "%s", held }
  ' "$1"
}

# popup_current_block <file>: the key block in the file, without carriage returns.
popup_current_block() {
  awk -v start="$KEY_START" -v end="$KEY_END" '
    { line = $0; sub(/[ \t\r]+$/, "", line) }
    line == start { inside = 1 }
    inside { sub(/\r$/, ""); print }
    line == end { inside = 0 }
  ' "$1"
}

# popup_config_want <enabled> <target> <snap> <want>: builds <want> from <snap>, a copy of <target>; CRLF files get a CRLF block.
# A current block stays where it is.
popup_config_want() {
  if [ "$1" = 1 ] && [ "$(popup_current_block "$3")" = "$(popup_key_block)" ]; then
    cp "$3" "$4"
    return
  fi
  popup_config_without_key "$3" >"$4" || return 1
  [ "$1" = 1 ] || return 0
  if head -n 1 "$3" | grep -q "$(printf '\r')\$"; then
    { printf '\n'; popup_key_block; } | sed "s/\$/$(printf '\r')/" >>"$4"
  else
    { printf '\n'; popup_key_block; } >>"$4"
  fi
}

# popup_config_sync <enabled>: the selected popup's key block is in Herdr's config.toml when enabled and absent otherwise.
# Returns 0 when the file changed, 1 when it did not; any failure ends the install and leaves the file as it was.
# Another writer changing the file before the rename restarts the edit from the fresh content, up to three times.
popup_config_sync() {
  local target snap want tmp backup mode attempt
  target=$(resolve_link_path "$(herdr_config_file)") || die "cannot resolve $(herdr_config_file)"
  if [ ! -f "$target" ]; then
    [ "$1" = 1 ] || return 1
    mkdir -p "$(dirname "$target")" || die "cannot create $(dirname "$target")"
    : >"$target" || die "cannot create $target"
  fi
  for attempt in 1 2 3; do
    snap=$(mktemp "${TMPDIR:-/tmp}/orch-popup-key.XXXXXX") || die "cannot create a temporary file for $target"
    want=$(mktemp "${TMPDIR:-/tmp}/orch-popup-key.XXXXXX") || { rm -f "$snap"; die "cannot create a temporary file for $target"; }
    cp "$target" "$snap" || { rm -f "$snap" "$want"; die "cannot read $target"; }
    popup_key_markers_ok "$snap" || { rm -f "$snap" "$want"; die "$target has an unpaired '$KEY_START' or '$KEY_END' marker; fix or remove it, then run install.sh again (the file is unchanged)"; }
    popup_config_want "$1" "$target" "$snap" "$want" || { rm -f "$snap" "$want"; die "cannot prepare the new $target"; }
    if cmp -s "$want" "$snap"; then
      rm -f "$snap" "$want"
      say "already set" "$target: $POPUP_NAME key block"
      return 1
    fi
    mode=$(claude_md_mode "$target") || { rm -f "$snap" "$want"; die "cannot read the mode of $target"; }
    tmp=$(mktemp "$target.XXXXXX") || { rm -f "$snap" "$want"; die "cannot create a temporary file beside $target"; }
    if ! { cat "$want" >"$tmp" && chmod "$mode" "$tmp"; }; then
      rm -f "$snap" "$want" "$tmp"
      die "cannot write $target"
    fi
    if cmp -s "$snap" "$target"; then
      backup=$(backup_name "$target") || { rm -f "$snap" "$want" "$tmp"; die "cannot name a backup of $target"; }
      cp -p "$target" "$backup" || { rm -f "$snap" "$want" "$tmp"; die "cannot back up $target"; }
      say "backed up" "$target -> $backup"
      mv "$tmp" "$target" || { rm -f "$snap" "$want" "$tmp"; die "cannot write $target (backup: $backup)"; }
      rm -f "$snap" "$want"
      if [ "$1" = 1 ]; then say "added" "$target: $POPUP_KEY opens the $POPUP_NAME popup"; else say "removed" "$target: $POPUP_NAME key block"; fi
      return 0
    fi
    rm -f "$snap" "$want" "$tmp"
    say "note" "$target changed while it was being edited; trying again ($attempt of 3)"
  done
  die "$target keeps changing; run install.sh again (the file is unchanged)"
}

# install_popup: the selected popup's plugin and key block are installed unless its setting is false, which removes both.
# Herdr reloads after each change to its config. Runs outside any condition, so errexit stays on.
install_popup() {
  local enabled plugin source
  enabled=1
  if [ -n "$POPUP_SETTING" ]; then enabled=$(config_value "$POPUP_SETTING"); fi
  [ "$enabled" = 0 ] || enabled=1
  plugin="$ORCH_REPO/env/herdr/$POPUP_DIR"
  source=$("$HERDR_EXE" plugin list | sed -n "s/^- $POPUP_ID .*\[\(.*\)\]\$/\1/p")
  source=$(printf '%s' "$source" | sed 's/; [0-9][0-9]* warning(s)$//')
  if [ "$enabled" = 1 ]; then
    if [ "$source" != "local:$plugin" ]; then
      [ -z "$source" ] || "$HERDR_EXE" plugin unlink "$POPUP_ID" >/dev/null
      "$HERDR_EXE" plugin link "$plugin" >/dev/null
      say "linked" "Herdr plugin $POPUP_ID -> $plugin"
    else
      say "already linked" "Herdr plugin $POPUP_ID -> $plugin"
    fi
  elif [ -n "$source" ]; then
    "$HERDR_EXE" plugin unlink "$POPUP_ID" >/dev/null
    say "unlinked" "Herdr plugin $POPUP_ID"
  fi
  if [ -n "$POPUP_KEY" ] && popup_config_sync "$enabled"; then
    "$HERDR_EXE" server reload-config >/dev/null 2>&1 || say "note" "Herdr did not reload its config; run: $HERDR_EXE server reload-config"
  fi
}

install_popups() {
  local name
  for name in todo settings usage update quota; do
    popup_select "$name"
    install_popup
  done
}

# shellcheck disable=SC2016 # The user’s shell expands HOME and PATH.
sidebar_python_fix() {
  local setup
  if [ "${INSTALL_PYTHON##*/}" = python3 ]; then
    printf -v setup 'export PATH=%q:"$PATH"' "$(dirname "$INSTALL_PYTHON")"
  else
    printf -v setup '%q -m venv --without-pip "$HOME/.local/share/herdr-python" && export PATH="$HOME/.local/share/herdr-python/bin:$PATH"' "$INSTALL_PYTHON"
  fi
  printf 'The sidebar needs Python 3.11 or newer as python3. Restart Herdr with %s && %q and run bash %q --env herdr in another terminal with the same PATH.' "$setup" "$HERDR_EXE" "$ORCH_REPO/install.sh"
}

install_sidebar() {
  local version ready=1 online=1 retry exe
  printf -v retry 'bash %q --env herdr' "$ORCH_REPO/install.sh"
  printf -v exe '%q' "$HERDR_EXE"
  version=$(herdr_version)
  case "$version" in
    0.9|0.9.[0-4])
      say "note" "The sidebar needs Herdr 0.9.5 or newer (found $version). Run $exe update && $retry"
      ready=0 ;;
  esac
  if ! python3 -c 'import sys, tomllib; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    say "note" "$(sidebar_python_fix)"
    ready=0
  fi
  if ! herdr_online; then
    say "note" "The Herdr server is not running. Start it with $exe and run $retry in another terminal. Radar cleanup runs on the next install with the sidebar running."
    online=0
  fi
  [ "$ready" = 1 ] || return 0
  popup_select agents
  install_popup
  python3 "$ENV_DIR/install-icons.py"
  say "note" "If you see vendor names instead of logos, restart your terminal and Herdr to load Herdr Sidebar Icons."
  [ "$online" = 1 ] || return 0
  run_plugin_action combinaut.agents start
  offer_radar_removal
}

herdr_config_file() { printf '%s/herdr/config.toml' "${XDG_CONFIG_HOME:-$HOME/.config}"; }
