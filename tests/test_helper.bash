#!/usr/bin/env bash
# Shared fixture: tests never reach host service managers. Compatible with macOS bash 3.2.

setup_file() {
  local fixture_home="$BATS_FILE_TMPDIR/home"
  HOME="$fixture_home" XDG_CONFIG_HOME="$fixture_home/.config" seed_installer_repos
}

seed_installer_repos() (
  set -e -o pipefail
  local ROOT TMP SRC ORIGIN RADAR_ORIGIN RADAR_PIN
  ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
  TMP="$BATS_FILE_TMPDIR/installer-repos"
  SRC="$TMP/source"
  ORIGIN="$TMP/origin.git"
  RADAR_ORIGIN="$TMP/radar.git"
  mkdir -p "$HOME" "$SRC"
  configure_fixture_git

  (cd "$ROOT" && tar --exclude=.git --exclude=node_modules --exclude=__pycache__ --exclude='*.pyc' -cf - .) | (cd "$SRC" && tar -xf -)
  git -C "$SRC" init -q
  git -C "$SRC" add -A
  git -C "$SRC" -c user.email=test@example.invalid -c user.name=test commit -qm fixture
  git -C "$SRC" branch -M main
  git init --bare -q "$ORIGIN"
  git -C "$ORIGIN" symbolic-ref HEAD refs/heads/main
  git -C "$SRC" remote add origin "$ORIGIN"
  git -C "$ORIGIN" fetch -q "$SRC" main:main
  git -C "$SRC" fetch -q origin
  git -C "$SRC" branch -u origin/main >/dev/null

  mkdir "$TMP/radar-source"
  git -C "$TMP/radar-source" init -q
  printf 'radar fixture\n' >"$TMP/radar-source/README.md"
  cp "$ROOT/tests/fixtures/radar-plugin.toml" "$TMP/radar-source/herdr-plugin.toml"
  git -C "$TMP/radar-source" add README.md herdr-plugin.toml
  git -C "$TMP/radar-source" -c user.email=test@example.invalid -c user.name=test commit -qm old-radar
  printf 'pinned radar fixture\n' >>"$TMP/radar-source/README.md"
  git -C "$TMP/radar-source" add README.md
  git -C "$TMP/radar-source" -c user.email=test@example.invalid -c user.name=test commit -qm radar
  RADAR_PIN=$(git -C "$TMP/radar-source" rev-parse HEAD)
  printf 'newer radar fixture\n' >>"$TMP/radar-source/README.md"
  git -C "$TMP/radar-source" add README.md
  git -C "$TMP/radar-source" -c user.email=test@example.invalid -c user.name=test commit -qm newer-radar
  git init --bare -q "$RADAR_ORIGIN"
  git -C "$RADAR_ORIGIN" symbolic-ref HEAD refs/heads/main
  git -C "$TMP/radar-source" remote add origin "$RADAR_ORIGIN"
  git -C "$RADAR_ORIGIN" fetch -q "$TMP/radar-source" HEAD:main
  printf '%s\n' "$RADAR_PIN" >"$SRC/env/herdr/radar.pin"
  git -C "$SRC" add env/herdr/radar.pin
  git -C "$SRC" -c user.email=test@example.invalid -c user.name=test commit -qm local-radar-pin
  git -C "$ORIGIN" fetch -q "$SRC" main:main
  git -C "$SRC" repack -adq
)

configure_fixture_git() {
  # Apply only inside this fixture, including repositories product code creates later.
  export GIT_CONFIG_COUNT=3
  export GIT_CONFIG_KEY_0=gc.auto GIT_CONFIG_VALUE_0=0
  export GIT_CONFIG_KEY_1=maintenance.auto GIT_CONFIG_VALUE_1=false
  export GIT_CONFIG_KEY_2=core.fsmonitor GIT_CONFIG_VALUE_2=false
}

copy_installer_repos() {
  local dest=$1 seed="$BATS_FILE_TMPDIR/installer-repos"
  mkdir -p "$dest" || return
  if [ "$AO_TEST_SANDBOX" = macos ]; then
    cp -ac "$seed"/* "$dest/" || return
  else
    cp -a --reflink=auto "$seed"/* "$dest/" || return
  fi
  git -C "$dest/source" remote set-url origin "$dest/origin.git" &&
    git -C "$dest/radar-source" remote set-url origin "$dest/radar.git"
}

setup_fixture() {
  FIXTURE_TMP=
  ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
  TMP=$(mktemp -d "${TMPDIR:-/tmp}/ao-install-bats.XXXXXX") || return
  FIXTURE_TMP=$TMP
  use_home "$TMP/home"
  unset CODEX_HOME AO_TEST_SUITES
  BIN="$TMP/bin"
  SRC="$TMP/source"
  ORIGIN="$TMP/origin.git"
  RADAR_ORIGIN="$TMP/radar.git"
  mkdir -p "$HOME" "$BIN"
  export LAUNCHCTL_CALLS="$TMP/launchctl.calls" SYSTEMCTL_CALLS="$TMP/systemctl.calls"
  export ORCH_ENV=none
  export ORCH_LAUNCHD_WAIT_TRIES=2 ORCH_LAUNCHD_WAIT_SLEEP=0
  # Each test runs on its own copy of the service stubs, which tests rename.
  cp -R "$BATS_SERVICE_STUB_SOURCE" "$TMP/service-stubs"
  PATH=":$PATH:"
  PATH=${PATH//":$BATS_SERVICE_STUB_SOURCE:"/:}
  PATH=${PATH#:}
  PATH=${PATH%:}
  BATS_SERVICE_STUB_BIN="$TMP/service-stubs" BATS_SERVICE_STUB_SOURCE="$TMP/service-stubs"
  export BATS_SERVICE_STUB_BIN BATS_SERVICE_STUB_SOURCE
  export PATH="$BATS_SERVICE_STUB_BIN:$BIN:$PATH"
  configure_fixture_git
  export RADAR_OLD
  copy_installer_repos "$TMP" || return
  IFS= read -r RADAR_PIN <"$SRC/env/herdr/radar.pin" || return
  RADAR_OLD=$(git -C "$TMP/radar-source" rev-parse HEAD~2) || return

  stub_gh "$BIN"
  cat >"$BIN/herdr" <<'EOF'
#!/usr/bin/env bash
printf 'herdr %s\n' "$*" >>"$HERDR_CALLS"
case "$1 ${2:-}" in
  'workspace list')
    printf 'socket=%s\n' "${HERDR_SOCKET_PATH:-}" >>"$HERDR_CALLS"
    printf '{"result":{"workspaces":%s}}\n' "${HERDR_WORKSPACES:-[]}"
    ;;
  'pane list') printf '{"result":{"panes":[]}}\n' ;;
  '--version ') case "$0" in */.local/bin/*) echo "herdr ${HERDR_INSTALLED_VERSION:-0.9.1}" ;; *) echo "herdr ${HERDR_VERSION:-0.9.1}" ;; esac ;;
  'plugin list')
    [ ! -f "$HERDR_TODO_PLUGIN" ] || printf -- '- combinaut.todo (To-do popup) enabled [local:%s]\n' "$(cat "$HERDR_TODO_PLUGIN")"
    [ ! -f "$HERDR_SETTINGS_PLUGIN" ] || printf -- '- combinaut.settings (Settings popup) enabled [local:%s]\n' "$(cat "$HERDR_SETTINGS_PLUGIN")"
    [ ! -f "$HERDR_USAGE_PLUGIN" ] || printf -- '- combinaut.usage (AI usage) enabled [local:%s]\n' "$(cat "$HERDR_USAGE_PLUGIN")"
    [ ! -f "$HERDR_UPDATE_PLUGIN" ] || printf -- '- combinaut.update (Update popup) enabled [local:%s]\n' "$(cat "$HERDR_UPDATE_PLUGIN")"
    [ ! -f "$HERDR_QUOTA_PLUGIN" ] || printf -- '- combinaut.quota (Quota alert) enabled [local:%s]\n' "$(cat "$HERDR_QUOTA_PLUGIN")"
    [ ! -f "$HERDR_AGENTS_PLUGIN" ] || printf -- '- combinaut.agents (Agent order) enabled [local:%s]\n' "$(cat "$HERDR_AGENTS_PLUGIN")"
    [ ! -f "$HERDR_PLUGIN" ] || printf -- '- hhdebb.herdr-radar (Radar) enabled [local:%s%s]\n' "$(cat "$HERDR_PLUGIN")" "${HERDR_PLUGIN_DIAGNOSTIC:-}"
    exit 0
    ;;
  'plugin uninstall') rm -f "$HERDR_PLUGIN" ;;
  'plugin unlink')
    [ "$3" != combinaut.todo ] || rm -f "$HERDR_TODO_PLUGIN"
    [ "$3" != combinaut.settings ] || rm -f "$HERDR_SETTINGS_PLUGIN"
    [ "$3" != combinaut.usage ] || rm -f "$HERDR_USAGE_PLUGIN"
    [ "$3" != combinaut.update ] || rm -f "$HERDR_UPDATE_PLUGIN"
    [ "$3" != combinaut.quota ] || rm -f "$HERDR_QUOTA_PLUGIN"
    [ "$3" != combinaut.agents ] || rm -f "$HERDR_AGENTS_PLUGIN"
    ;;
  'plugin link')
    case "$3" in *"/${HERDR_LINK_FAIL:-none}") echo "link failed: $3" >&2; exit 1 ;; esac
    case "$3" in */todo-plugin) printf '%s' "$3" >"$HERDR_TODO_PLUGIN" ;; */settings-plugin) printf '%s' "$3" >"$HERDR_SETTINGS_PLUGIN" ;; */usage-plugin) printf '%s' "$3" >"$HERDR_USAGE_PLUGIN" ;; */update-plugin) printf '%s' "$3" >"$HERDR_UPDATE_PLUGIN" ;; */agents-plugin) printf '%s' "$3" >"$HERDR_AGENTS_PLUGIN" ;; */quota-plugin) printf '%s' "$3" >"$HERDR_QUOTA_PLUGIN" ;; *) printf '%s' "$3" >"$HERDR_PLUGIN" ;; esac
    ;;
  'plugin action')
    case "$*" in
      *state-start*)
        config="$HOME/.config/herdr/config.toml"
        if [ -n "${HERDR_RADAR_BLOCK:-}" ] && [ -f "$config" ]; then
          printf '# >>> herdr-radar theme block\n[theme]\nname = "radar"\n# <<< herdr-radar theme block\n' >>"$config"
        fi
        if [ -n "${HERDR_EDIT_TAIL:-}" ] && [ -f "$config" ]; then
          sed 's/sidebar = "left"/sidebar = "right"/' "$config" >"$config.edit" && mv "$config.edit" "$config"
        fi
        if [ -n "${HERDR_CLOBBER_CONFIG:-}" ] && [ -f "$config" ]; then
          printf '[keys]\nprefix = "ctrl-b"\n' >"$config"
        fi
        [ -z "${HERDR_FAIL_START:-}" ] || exit 1
        # Like Radar: a live daemon is left alone, otherwise one starts.
        if [ -z "${HERDR_NO_DAEMON:-}" ] && ! { [ -f "$TMP/daemon.pid" ] && kill -0 "$(cat "$TMP/daemon.pid")" 2>/dev/null; }; then
          (sleep 300 </dev/null >/dev/null 2>&1 &
            echo $! >"$TMP/daemon.pid")
        fi
        ;;
      *state-stop*)
        # Herdr returns from invoke before the action finishes: the daemon leaves after a delay.
        if [ -f "$TMP/daemon.pid" ]; then
          (
            sleep "${HERDR_STOP_DELAY:-0.5}"
            kill "$(cat "$TMP/daemon.pid")" 2>/dev/null
            # A watchdog event can start the replacement before the installer starts one.
            if [ -n "${HERDR_STOP_REPLACES:-}" ]; then
              sleep 300 &
              echo $! >"$TMP/daemon.pid"
            fi
          ) </dev/null >/dev/null 2>&1 &
        fi
        ;;
    esac
    ;;
  'agent list') cat "$HERDR_AGENTS" ;;
esac
EOF
  cat >"$BIN/node" <<'EOF'
#!/usr/bin/env bash
if [ "${1:-}" = -e ]; then
  # Stands in for Radar's control endpoint: the pid of this session's daemon.
  # Like Radar's lib/paths.js, the endpoint lives in the state directory the plugin variables name.
  state=${HERDR_PLUGIN_STATE_DIR:-plugins/${HERDR_PLUGIN_ID:-hhdebb.herdr-radar}}
  case "$state" in */hhdebb.herdr-radar) ;; *) exit 0 ;; esac
  { [ -f "$TMP/daemon.pid" ] && kill -0 "$(cat "$TMP/daemon.pid")" 2>/dev/null && cat "$TMP/daemon.pid"; } || true
  exit 0
fi
echo "v${NODE_VERSION:-22.20.0}"
EOF
  mkdir -p "$TMP/managed-node"
  cp "$BIN/node" "$TMP/managed-node/node"
  chmod +x "$TMP/managed-node/node"
  cat >"$BIN/mise" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$MISE_CALLS"
printf '%s\n' "$PWD" >>"$MISE_CWDS"
if [ -f mise.toml ] || [ -f .mise.toml ] || [ -f .tool-versions ]; then
  if [ "${MISE_UNTRUSTED_COMMAND:-$1}" = "$1" ]; then echo 'untrusted mise config' >&2; exit 1; fi
fi
case "$1" in
  install) [ -z "${MISE_FAIL:-}" ] ;;
  which) echo "$TMP/managed-node/node" ;;
esac
EOF
  cat >"$BIN/curl" <<'EOF'
#!/usr/bin/env bash
raw=https://raw.githubusercontent.com/combinaut/ai-agent-orchestration/main
case "$*" in
  *"$raw/"*)
    [ -z "${CURL_RAW_FAIL:-}" ] || { echo 'curl: (22) The requested URL returned error: 404' >&2; exit 22; }
    [ -z "${CURL_RAW_EMPTY:-}" ] || exit 0
    path=${2#"$raw"/}
    cat "$INSTALL_SOURCE/$path"
    exit 0
    ;;
esac
printf '%s\n' "$*" >>"$CURL_CALLS"
[ -z "${CURL_FAIL:-}" ] || exit 1
[ -z "${CURL_EMPTY:-}" ] || { : >"$4"; exit 0; }
case "$2" in
  https://herdr.dev/install.sh) tool=herdr ;;
  https://mise.run) tool=mise ;;
  *) exit 1 ;;
esac
printf 'mkdir -p "$HOME/.local/bin"\ncp "$BIN/%s.off" "$HOME/.local/bin/%s"\n' "$tool" "$tool" >"$4"
EOF
  cat >"$BIN/mktemp" <<'EOF'
#!/usr/bin/env bash
case "$*" in *orch-popup-key*) [ -z "${MKTEMP_FAIL_TODO:-}" ] || exit 1 ;; esac
exec "$REAL_MKTEMP" "$@"
EOF
  REAL_MKTEMP=$(command -v mktemp)
  export REAL_MKTEMP
  chmod +x "$BIN/mktemp"
  chmod +x "$BIN/mise" "$BIN/curl"
  chmod +x "$BIN/gh" "$BIN/herdr" "$BIN/node"
  cat >"$BIN/chmod" <<'EOF'
#!/usr/bin/env bash
if [ -n "${CHMOD_HOOK:-}" ] && [ -f "$CHMOD_HOOK" ]; then
  [ -z "${CHMOD_HOOK_ONCE:-}" ] || mv "$CHMOD_HOOK" "$CHMOD_HOOK.ran"
  case "${CHMOD_HOOK_ONCE:-}" in "") bash "$CHMOD_HOOK" ;; *) bash "$CHMOD_HOOK.ran" ;; esac
fi
exec /bin/chmod "$@"
EOF
  /bin/chmod +x "$BIN/chmod"
  export HERDR_TEST_STUB="$BIN/herdr"
  git_bin=$(command -v git) || return 1
  export REAL_GIT="$git_bin"
  cat >"$BIN/git" <<'EOF'
#!/usr/bin/env bash
args=()
for arg in "$@"; do
  if [ "$arg" = https://github.com/combinaut/herdr-radar.git ]; then arg="file://$RADAR_ORIGIN"; fi
  if [ "$arg" = https://github.com/combinaut/ai-agent-orchestration.git ]; then arg="file://$ORIGIN"; fi
  args+=("$arg")
done
case "$*" in
  *'remote get-url origin')
    url=$("$REAL_GIT" "${args[@]}") || exit
    if [ "$url" = "file://$RADAR_ORIGIN" ]; then url=https://github.com/combinaut/herdr-radar.git; fi
    echo "$url"
    ;;
  *) exec "$REAL_GIT" "${args[@]}" ;;
esac
EOF
  chmod +x "$BIN/git"
  date_bin=$(command -v date) || return 1
  ln -s "$date_bin" "$BIN/date"
  grep_bin=$(command -v grep) || return 1
  ln -s "$grep_bin" "$BIN/grep"
  jq_bin=$(command -v jq) || return 1
  ln -s "$jq_bin" "$BIN/jq"
  export REAL_UNAME
  REAL_UNAME=$(command -v uname)
  cat >"$BIN/uname" <<'EOF'
#!/bin/bash
exec "$REAL_UNAME" "$@"
EOF
  chmod +x "$BIN/uname"
  ln -s "$(command -v dirname)" "$BIN/dirname"
  python_bin=$(command -v python3) || return 1
  "$python_bin" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "tests need python3 3.11 or newer on PATH" >&2; return 1; }
  ln -s "$python_bin" "$BIN/python3"
  export PATH="$BATS_SERVICE_STUB_BIN:$BIN:/usr/bin:/bin:/usr/sbin:/sbin"
  export TMP BIN ORIGIN RADAR_ORIGIN
  export MISE_CWDS="$TMP/mise.cwds" MISE_CALLS="$TMP/mise.calls" CURL_CALLS="$TMP/curl.calls"
  export INSTALL_SOURCE="$SRC" ORCH_REPO_URL="file://$ORIGIN"
  export HERDR_CALLS="$TMP/herdr.calls" HERDR_PLUGIN="$TMP/herdr.plugin" HERDR_TODO_PLUGIN="$TMP/herdr.todo-plugin" HERDR_SETTINGS_PLUGIN="$TMP/herdr.settings-plugin" HERDR_UPDATE_PLUGIN="$TMP/herdr.update-plugin"
  export HERDR_QUOTA_PLUGIN="$TMP/herdr.quota-plugin"
  export HERDR_AGENTS_PLUGIN="$TMP/herdr.agents-plugin"
  export HERDR_USAGE_PLUGIN="$TMP/herdr.usage-plugin"
  # shellcheck disable=SC2016 # Expansions belong to the downloaded script.
  export ONE_LINER='s=$(curl -fsSL https://raw.githubusercontent.com/combinaut/ai-agent-orchestration/main/install.sh) && bash -c "${s:?empty download}" _ "$@"'
}

teardown_fixture() {
  if [ -n "${FIXTURE_TMP:-}" ] && [ -f "$FIXTURE_TMP/daemon.pid" ]; then
    kill "$(cat "$FIXTURE_TMP/daemon.pid")" 2>/dev/null || true
  fi
  if [ -e "${BATS_SERVICE_STUB_SOURCE:-}/herdr.off" ]; then
    mv "$BATS_SERVICE_STUB_SOURCE/herdr.off" "$BATS_SERVICE_STUB_SOURCE/herdr"
  fi
  [ -n "${FIXTURE_TMP:-}" ] && rm -rf "$FIXTURE_TMP"
}

fresh_install() {
  run /bin/bash -c 'cd "$1"; shift; exec /bin/bash -c "$ONE_LINER" _ "$@"' _ "$TMP"
  # shellcheck disable=SC2154 # bats assigns status and output after run.
  [ "$status" -eq 0 ]
  CLONE="$HOME/.claude/ai-agent-orchestration"
}

install_ok() {
  run /bin/bash "$CLONE/install.sh" "$@"
  # shellcheck disable=SC2154 # bats assigns status and output after run.
  [ "$status" -eq 0 ]
}

install_fails() {
  run /bin/bash "$CLONE/install.sh" "$@"
  # shellcheck disable=SC2154 # bats assigns status and output after run.
  [ "$status" -ne 0 ]
}

# preserve_mise_state_dir: keeps host mise shims trusted when HOME moves.
preserve_mise_state_dir() {
  export MISE_STATE_DIR="${MISE_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/mise}"
}

# use_home <dir>: a fresh HOME for the rest of the test.
use_home() {
  preserve_mise_state_dir
  mkdir -p "$1"
  HOME=$1
  export HOME XDG_CONFIG_HOME="$1/.config"
}

# hide_herdr / show_herdr: no herdr on PATH, then the fixture herdr back.
hide_herdr() {
  mv "$BIN/herdr" "$BIN/herdr.off"
  mv "$BATS_SERVICE_STUB_SOURCE/herdr" "$BATS_SERVICE_STUB_SOURCE/herdr.off"
}

show_herdr() {
  mv "$BIN/herdr.off" "$BIN/herdr"
  mv "$BATS_SERVICE_STUB_SOURCE/herdr.off" "$BATS_SERVICE_STUB_SOURCE/herdr"
}

# stub_gh <bin-dir>: installs a fake gh executable so tests never call the host GitHub CLI.
stub_gh() {
  cat >"$1/gh" <<'EOF'
#!/usr/bin/env bash
case "$1 ${2:-}" in
  'auth status') [ ! -e "${GH_LOGGED_OUT:-}" ] ;;
  'api user') echo "${GH_LOGIN:-octo-login}" ;;
  *) exit 0 ;;
esac
EOF
  chmod +x "$1/gh"
}

# extract_install_fns <fn...>: prints definitions of named top-level functions from $ROOT/install.sh.
extract_install_fns() {
  python3 - "$ROOT/install.sh" "$@" <<'PY'
import re, sys
text = open(sys.argv[1]).read()
for name in sys.argv[2:]:
    m = re.search(rf"(?m)^{re.escape(name)}\(\)\s*[\{{(].*?^[\}})]\s*$", text, re.S)
    assert m, f"missing function {name}"
    print(m.group(0))
PY
}

contains() { printf '%s' "$1" | grep -F -- "$2" >/dev/null; }

not_contains() {
  if printf '%s' "$1" | grep -F "$2" >/dev/null; then
    return 1
  fi
}

prepare_custom_service_config() {
  : >"$1"
  CONFIG_FILE="$1" config_set ORCH_WATCHERS_SERVICE 1 ORCH_PR_AUTHOR custom-author \
    ORCH_HERDR_BIN "$BIN/herdr" ORCH_HERDR_SOCKET /tmp/socket ORCH_PATH "$BIN:/usr/bin:/bin"
}

# saved_open_work <clone>...: the open-work set the watchers saved last, with these clones.
saved_open_work() {
  mkdir -p "$HOME/.claude/coordinator"
  python3 -c 'import json, sys; json.dump(dict(clones=sys.argv[2:], repos=[]), open(sys.argv[1], "w"))' \
    "$HOME/.claude/coordinator/open-work.json" "$@"
}

# config_set <ORCH_NAME> <value> ...: sets settings in $CONFIG_FILE (default the installed global config).
config_set() {
  local file=${CONFIG_FILE:-$HOME/.claude/orchestration.toml}
  [ -e "$file" ] || : >"$file"
  python3 "$ROOT/lib/orch_settings.py" set "$file" "$@"
}

# config_get <ORCH_NAME>: the value the loader gives for a setting of the installed global config.
config_get() {
  # shellcheck disable=SC2016 # The child shell expands these.
  env -u "$1" ORCH_CONFIG="${CONFIG_FILE:-$HOME/.claude/orchestration.toml}" bash -c '. "$1/coordinator/watchers/coord-lib.sh" && orch_load_config && printf "%s" "${!2-}"' _ "$ROOT" "$1"
}

prepare_audit_commands() {
  python3 -c 'import json,sys; pr=json.load(open(sys.argv[1])); print(json.dumps({"data":{"search":{"nodes":[pr],"pageInfo":{"hasNextPage":False}}}}))' "$ROOT/coordinator/watchers/fixtures/audit-pr.json" >"$TMP/audit-gh.json"
  cat >"$BIN/gh" <<'EOF'
#!/bin/bash
case "$*" in *"/contents/"*) echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;; esac
printf '%s\n' "$*" >"$AUDIT_ARGS"
cat "$AUDIT_FIXTURE"
EOF
  git init -q "$TMP/custom"
  git -C "$TMP/custom" remote add origin git@github.com:owner/custom.git
  cat >"$BIN/herdr" <<EOF
#!/bin/bash
case "\$1" in
  workspace) printf '{"result":{"workspaces":[{"workspace_id":"w1","label":"x","worktree":{"checkout_path":"$TMP/custom","repo_root":"$TMP/custom"}}]}}' ;;
  *) printf '{"result":{"panes":[]}}' ;;
esac
EOF
}

# shellcheck disable=SC2154 # bats run sets status and output in the calling test.
check_service_config() {
  local adapter
  adapter=${AO_TEST_SANDBOX:?Run tests through tests/run.sh}
  run env ORCH_ENV=herdr AUDIT_ARGS="$TMP/audit-args" AUDIT_FIXTURE="$TMP/audit-gh.json" python3 "$ROOT/tests/service_config.py" "$HOME/.claude/coordinator/watchers/service/$adapter" "$1"
  [ "$status" -eq 0 ]
  contains "$output" 'audit wrapper reads its custom keys'
}

# Exercise a managed-bin-first caller while retaining logging stubs first.
use_managed_bin_fixture() {
  BIN="$HOME/.local/bin"
  cp "$BATS_SERVICE_STUB_SOURCE/launchctl" "$BATS_SERVICE_STUB_SOURCE/systemctl" "$BIN/"
  BATS_SERVICE_STUB_BIN=$BIN
  export BIN BATS_SERVICE_STUB_BIN PATH="$BIN:$PATH"
  assert_service_manager_stubs
}

# Resolve only; this assertion is safe even when a stub is missing.
assert_service_manager_stubs() {
  [ "$(command -v launchctl)" = "$BATS_SERVICE_STUB_BIN/launchctl" ] &&
    [ "$(command -v systemctl)" = "$BATS_SERVICE_STUB_BIN/systemctl" ] &&
    [ "$(command -v herdr)" = "$BATS_SERVICE_STUB_BIN/herdr" ]
}

setup() { setup_fixture; }
teardown() { teardown_fixture; }

# Makes the service-manager stubs remember what they loaded or enabled.
use_service_state() {
  export LAUNCHCTL_STATE="$TMP/launchctl.state" SYSTEMCTL_STATE="$TMP/systemctl.state"
}

# unloaded_status: install exit status when LAUNCHCTL_NOT_LOADED=1 leaves services unregistered (macOS only).
unloaded_status() { [ "$(uname -s)" = Darwin ] && echo 1 || echo 0; }

# use_stuck_service <launchd label> <systemd unit>: the service-manager stubs refuse to stop these.
use_stuck_service() {
  export LAUNCHCTL_STUCK="$1" SYSTEMCTL_STUCK="$2"
}
