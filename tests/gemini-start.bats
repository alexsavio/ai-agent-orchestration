#!/usr/bin/env bats
# shellcheck disable=SC2030,SC2031,SC2154 # Bats runs each test in a subshell and assigns status and output.

setup() {
  ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
  SCRIPT="$ROOT/coordinator/gemini-start.sh"
  TMP=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/gemini-start-bats.XXXXXX")" && pwd -P)
  export HOME="$TMP/home"
  host_path=$PATH
  export PATH="$TMP/bin:$PATH"
  export HERDR_CALLS="$TMP/herdr.calls"
  export ORCH_CONFIG="$TMP/orchestration.toml"
  unset ORCH_GEMINI_WORKER_MODEL ORCH_GEMINI_SMART_MODEL ORCH_PROVIDERS ORCH_HEAVY_SLOTS_DIR GIT_CONFIG_GLOBAL XDG_CONFIG_HOME
  mkdir -p "$HOME" "$TMP/bin" "$TMP/work tree"
  printf '[models]\ngemini_worker = "gemini-4-neon-medium"\ngemini_smart = "gemini-4-neon-high"\n' >"$ORCH_CONFIG"
  export PANE_CWD="$TMP/work tree"
  SETTINGS="$HOME/.gemini/antigravity-cli/settings.json"
  cat >"$TMP/bin/herdr" <<'SH'
#!/bin/sh
if [ "$1 $2" = "pane get" ]; then
  jq -n --arg cwd "${PANE_CWD_FOR_PANE:-$PANE_CWD}" '{result:{pane:{cwd:$cwd}}}'
  exit
fi
[ ! -f "$HOME/.gemini/antigravity-cli/settings.json" ] || cp "$HOME/.gemini/antigravity-cli/settings.json" "$HERDR_CALLS.settings-at-start"
printf '%s\n' "$*" >>"$HERDR_CALLS"
printf '%s\n' "$@" >"$HERDR_CALLS.argv"
SH
  chmod +x "$TMP/bin/herdr"
  # Version-manager shims fail under a temp HOME, so system copies come first.
  for tool in python3 jq; do
    ln -s "$(PATH="/usr/bin:/bin:$host_path" command -v "$tool")" "$TMP/bin/$tool"
  done
  REPORTS="$HOME/.claude/worker-reports/arch"
  PLUGIN="$HOME/.gemini/config/plugins/ai-agent-orchestration"
  mkdir -p "$PLUGIN/rules" "$HOME/.claude"
  printf '{}\n' >"$PLUGIN/plugin.json"
  printf '{}\n' >"$PLUGIN/hooks.json"
  printf 'rules\n' >"$HOME/.claude/CLAUDE.md"
  ln -s "$HOME/.claude/CLAUDE.md" "$PLUGIN/rules/AGENTS.md"
  printf 'sandbox\n' >"$PLUGIN/rules/orch-agy-sandbox.md"
  WRAPPER="$HOME/.local/bin/orch-signal-agy"
  mkdir -p "$HOME/.local/bin"
  ln -s "$ROOT/orch-signal-agy" "$WRAPPER"
}

install_rules() {
  run python3 -I "$ROOT/lib/agy_settings.py" allow "$ROOT" "$ORCH_CONFIG" "$HOME/.claude/heavy-slots"
  [ "$status" -eq 0 ]
}

has_rule() {
  jq -e --arg rule "$1" '.permissions.allow | index($rule) != null' "$SETTINGS" >/dev/null
}

teardown() {
  rm -rf "$TMP"
}

@test "worker tier accepts workspace edits with the terminal sandbox enabled" {
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ "$(cat "$HERDR_CALLS")" = "agent start w1 --kind agy --pane pane1 -- --model gemini-4-neon-medium --mode accept-edits --sandbox" ]
}

@test "smart tier starts agy with the smart model" {
  run "$SCRIPT" w1 pane1 smart "$REPORTS"
  [ "$status" -eq 0 ]
  [ "$(cat "$HERDR_CALLS")" = "agent start w1 --kind agy --pane pane1 -- --model gemini-4-neon-high --mode accept-edits --sandbox" ]
}

@test "one set Gemini model serves both tiers" {
  printf '[models]\ngemini_worker = ""\ngemini_smart = "gemini-4-neon-high"\n' >"$ORCH_CONFIG"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ "$(cat "$HERDR_CALLS")" = "agent start w1 --kind agy --pane pane1 -- --model gemini-4-neon-high --mode accept-edits --sandbox" ]
}

@test "an empty tier setting with no fallback means gemini is not configured" {
  printf '[models]\ngemini_worker = ""\ngemini_smart = ""\n' >"$ORCH_CONFIG"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"gemini is not configured"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "placeholder models with gemini listed are refused" {
  printf '[providers]\nenabled = ["claude", "gemini"]\n[models]\ngemini_worker = "<gemini-worker-model>"\ngemini_smart = "<gemini-smart-model>"\n' >"$ORCH_CONFIG"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"gemini is not configured"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "extra args cannot change the model or mode" {
  for arg in --model --model=x --mode --mode=plan --dangerously-skip-permissions --remote-agent --remote-control --sandbox --continue --conversation --settings --unknown; do
    run "$SCRIPT" w1 pane1 worker "$REPORTS" "$arg"
    [ "$status" -eq 2 ]
    [[ "$output" == *"expected --add-dir"* ]] || false
  done
  [ ! -e "$HERDR_CALLS" ]
}

@test "additional linked worktree roots reach agy as separate arguments" {
  git init -q "$TMP/main"
  git -C "$TMP/main" -c user.name=Test -c user.email=test@example.invalid -c commit.gpgsign=false commit -q --allow-empty -m Fixture
  git -C "$TMP/main" worktree add -q --detach "$TMP/one tree"
  git -C "$TMP/main" worktree add -q --detach "$TMP/two"
  run "$SCRIPT" w1 pane1 worker "$REPORTS" --add-dir "$TMP/one tree" --add-dir "$TMP/two"
  [ "$status" -eq 0 ]
  tail -4 "$HERDR_CALLS.argv" >"$TMP/args"
  printf '%s\n' --add-dir "$TMP/one tree" --add-dir "$TMP/two" >"$TMP/expected"
  cmp "$TMP/expected" "$TMP/args"
}

@test "additional directories must be absolute linked worktree roots" {
  git init -q "$TMP/main"
  mkdir "$TMP/substitute"
  git -C "$TMP/main" -c user.name=Test -c user.email=test@example.invalid -c commit.gpgsign=false commit -q --allow-empty -m Fixture
  git -C "$TMP/main" worktree add -q --detach "$TMP/registered"
  cp "$TMP/registered/.git" "$TMP/substitute/.git"
  mkdir "$TMP/registered/subdir"
  for dir in . "$TMP" "$TMP/main" "$TMP/missing" "$TMP/substitute" "$TMP/registered/subdir"; do
    run "$SCRIPT" w1 pane1 worker "$REPORTS" --add-dir "$dir"
    [ "$status" -eq 2 ]
    [ ! -e "$HERDR_CALLS" ]
  done
  run "$SCRIPT" w1 pane1 worker "$REPORTS" --add-dir
  [ "$status" -eq 2 ]
  [ ! -e "$HERDR_CALLS" ]
}

@test "a bad tier is refused with the script's own message" {
  run "$SCRIPT" w1 pane1 fast "$REPORTS"
  [ "$status" -eq 2 ]
  [[ "$output" == *"tier must be worker or smart, not 'fast'"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "sourcing from zsh is refused" {
  if ! command -v zsh >/dev/null 2>&1; then
    skip "zsh not installed"
  fi
  run zsh -c 'source "$1"' -- "$SCRIPT"
  [ "$status" -eq 1 ]
  [[ "$output" == *"run it, do not source it"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "gemini left out of providers.enabled is refused" {
  printf '[providers]\nenabled = ["claude", "codex"]\n' >>"$ORCH_CONFIG"
  run "$SCRIPT" w1 p1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"gemini is off; add \"gemini\" to providers.enabled (ORCH_PROVIDERS)"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "empty providers.enabled turns gemini on when a model is set" {
  printf '[models]\ngemini_worker = "gemini-4-neon-medium"\n' >"$ORCH_CONFIG"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ "$(cat "$HERDR_CALLS")" = "agent start w1 --kind agy --pane pane1 -- --model gemini-4-neon-medium --mode accept-edits --sandbox" ]
}

@test "a missing agy plugin manifest is refused" {
  rm "$PLUGIN/plugin.json"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"$PLUGIN/plugin.json is missing or dangling"*"run install.sh"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
  [ ! -e "$HOME/.gemini/antigravity-cli/settings.json" ]
}

@test "a missing agy guard hook is refused" {
  rm "$PLUGIN/hooks.json"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"$PLUGIN/hooks.json is missing, so agy would run commands without the Bash guard"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "a dangling agy rules link is refused" {
  rm "$HOME/.claude/CLAUDE.md"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"$PLUGIN/rules/AGENTS.md is missing or dangling"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "a missing agy sandbox rule is refused" {
  rm "$PLUGIN/rules/orch-agy-sandbox.md"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"$PLUGIN/rules/orch-agy-sandbox.md is missing or dangling"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "the launcher creates the report and slot folders" {
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ -d "$REPORTS" ]
  [ -d "$HOME/.claude/heavy-slots" ]
}

@test "a start through the installed coordinator link finds the checkout's wrapper" {
  mkdir -p "$HOME/.claude/coordinator/watchers"
  for f in gemini-start.sh watchers/coord-lib.sh; do
    ln -s "$ROOT/coordinator/$f" "$HOME/.claude/coordinator/$f"
  done
  run "$HOME/.claude/coordinator/gemini-start.sh" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ -s "$HERDR_CALLS" ]
}

@test "relative launcher links, started from another folder, find the checkout's wrapper" {
  mkdir -p "$HOME/.claude/coordinator/watchers" "$TMP/elsewhere"
  ln -s "$ROOT" "$HOME/checkout"
  ln -s "$ROOT/coordinator/watchers/coord-lib.sh" "$HOME/.claude/coordinator/watchers/coord-lib.sh"
  ln -s ../../checkout/coordinator/gemini-start.sh "$HOME/.claude/coordinator/gemini-start.sh"
  cd "$TMP/elsewhere"
  run "$HOME/.claude/coordinator/gemini-start.sh" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ -s "$HERDR_CALLS" ]
}

# checkout_copy: a private checkout holding what gemini-start.sh runs, with the wrapper linked to it.
checkout_copy() {
  mkdir "$TMP/checkout"
  cp -R "$ROOT/coordinator" "$ROOT/lib" "$ROOT/orch-signal-agy" "$TMP/checkout/"
  ln -sfn "$TMP/checkout/orch-signal-agy" "$WRAPPER"
}

@test "a wrapper that is not executable is refused" {
  checkout_copy
  chmod -x "$TMP/checkout/orch-signal-agy"
  run "$TMP/checkout/coordinator/gemini-start.sh" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"$WRAPPER is not executable"*"run install.sh"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "a hard link to the checkout's wrapper is refused" {
  checkout_copy
  rm "$WRAPPER"
  ln "$TMP/checkout/orch-signal-agy" "$WRAPPER"
  run "$TMP/checkout/coordinator/gemini-start.sh" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"$WRAPPER is missing or is not this checkout's wrapper"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "a wrapper link that reaches a hard link of the wrapper is refused" {
  checkout_copy
  mkdir "$TMP/other"
  ln "$TMP/checkout/orch-signal-agy" "$TMP/other/orch-signal-agy"
  ln -sfn "$TMP/other/orch-signal-agy" "$WRAPPER"
  run "$TMP/checkout/coordinator/gemini-start.sh" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [ ! -e "$HERDR_CALLS" ]
}

@test "a home folder with a space is refused" {
  export HOME="$TMP/a home"
  mv "$TMP/home" "$HOME"
  ln -sfn "$HOME/.claude/CLAUDE.md" "$HOME/.gemini/config/plugins/ai-agent-orchestration/rules/AGENTS.md"
  run "$SCRIPT" w1 pane1 worker "$HOME/.claude/worker-reports/arch"
  [ "$status" -eq 1 ]
  [[ "$output" == *"holds a space"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "a missing orch-signal-agy link is refused" {
  rm "$WRAPPER"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"$WRAPPER is missing or is not this checkout's wrapper"*"run install.sh"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "another program at the orch-signal-agy path is refused" {
  rm "$WRAPPER"
  printf '#!/bin/sh\n' >"$WRAPPER"
  chmod +x "$WRAPPER"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [ ! -e "$HERDR_CALLS" ]
}

@test "a missing report folder argument is refused" {
  run "$SCRIPT" w1 pane1 worker
  [ "$status" -eq 2 ]
  [[ "$output" == *"usage: gemini-start.sh <agent-name> <pane-id> <worker|smart> <report-dir>"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
}

@test "a report folder that is not a direct subfolder of worker-reports is refused" {
  root="$HOME/.claude/worker-reports"
  for dir in "$root" "$root/" "$root/." "$root/.." "$root/../coordinator" "$root/a/b" "$TMP/outside" arch; do
    run "$SCRIPT" w1 pane1 worker "$dir"
    [ "$status" -eq 2 ]
    [[ "$output" == *"report-dir must be a direct subfolder of $root"* ]] || false
    [ ! -e "$HERDR_CALLS" ]
  done
  [ ! -e "$TMP/outside" ]
}

@test "a report folder that is a link or a file is refused" {
  root="$HOME/.claude/worker-reports"
  mkdir -p "$root"
  ln -s "$root" "$root/loop"
  : >"$root/file"
  for dir in "$root/loop" "$root/loop/" "$root/file"; do
    run "$SCRIPT" w1 pane1 worker "$dir"
    [ "$status" -eq 2 ]
    [ ! -e "$HERDR_CALLS" ]
  done
}

@test "the global git config, its includes, and the excludes file are readable without a git common-dir grant" {
  printf '[include]\n\tpath = ~/.gitconfig.local\n[core]\n\texcludesFile = ~/.gitignore_global\n' >"$HOME/.gitconfig"
  printf '[user]\n\tname = probe\n' >"$HOME/.gitconfig.local"
  : >"$HOME/.gitignore_global"
  git init -q "$TMP/main"
  git -C "$TMP/main" -c user.email=a@b -c user.name=a commit -q --allow-empty -m init
  git -C "$TMP/main" worktree add -q "$TMP/wt" 2>/dev/null
  cd "$TMP/wt"
  install_rules
  has_rule "read_file($HOME/.gitconfig)"
  has_rule "read_file($HOME/.gitconfig.local)"
  has_rule "read_file($HOME/.gitignore_global)"
  ! has_rule "read_file($TMP/main/.git)" || false
}

@test "default Git ignore and attributes files are readable" {
  mkdir -p "$HOME/.config/git"
  : >"$HOME/.config/git/ignore"
  : >"$HOME/.config/git/attributes"
  install_rules
  has_rule "read_file($HOME/.config/git/ignore)"
  has_rule "read_file($HOME/.config/git/attributes)"
}

@test "an excludes file set in an included git config is readable" {
  printf '[include]\n\tpath = ~/.gitconfig.inc\n' >"$HOME/.gitconfig"
  printf '[core]\n\texcludesFile = ~/.ignore.inc\n' >"$HOME/.gitconfig.inc"
  : >"$HOME/.ignore.inc"
  install_rules
  has_rule "read_file($HOME/.ignore.inc)"
}

@test "the XDG git config, its includes and its excludes file are readable beside ~/.gitconfig" {
  printf '[user]\n\tname = home\n' >"$HOME/.gitconfig"
  mkdir -p "$HOME/.config/git"
  printf '[include]\n\tpath = ~/.gitconfig.xdg\n' >"$HOME/.config/git/config"
  printf '[core]\n\texcludesFile = ~/.ignore.xdg\n' >"$HOME/.gitconfig.xdg"
  : >"$HOME/.ignore.xdg"
  install_rules
  has_rule "read_file($HOME/.gitconfig)"
  has_rule "read_file($HOME/.config/git/config)"
  has_rule "read_file($HOME/.gitconfig.xdg)"
  has_rule "read_file($HOME/.ignore.xdg)"
}

@test "an empty ~/.gitconfig and empty or comment-only include targets are readable" {
  mkdir -p "$HOME/.config/git"
  : >"$HOME/.gitconfig"
  printf '[include]\n\tpath = ../../main.inc\n' >"$HOME/.config/git/config"
  printf '[include]\n\tpath = empty.inc\n\tpath = ~/comment.inc\n' >"$HOME/main.inc"
  : >"$HOME/empty.inc"
  printf '# nothing set\n' >"$HOME/comment.inc"
  install_rules
  has_rule "read_file($HOME/.gitconfig)"
  has_rule "read_file($HOME/empty.inc)"
  has_rule "read_file($HOME/comment.inc)"
}

@test "only active conditional Git includes receive read grants" {
  git init -q "$HOME/main"
  cd "$HOME/main"
  printf '[includeIf "gitdir:%s/main/"]\n\tpath = ~/work.inc\n[includeIf "gitdir:./main/"]\n\tpath = ~/relative.inc\n[includeIf "gitdir:%s/other/"]\n\tpath = ~/other.inc\n' "$HOME" "$HOME" >"$HOME/.gitconfig"
  : >"$HOME/work.inc"
  : >"$HOME/relative.inc"
  : >"$HOME/other.inc"
  install_rules
  has_rule "read_file($HOME/work.inc)"
  has_rule "read_file($HOME/relative.inc)"
  ! has_rule "read_file($HOME/other.inc)" || false
}

@test "Git origins include a target matched by a global remote URL" {
  cat >"$HOME/.gitconfig" <<'GITCONFIG'
[includeIf "hasconfig:remote.*.url:https://example.invalid/active/**"]
  path = ~/active.inc
[includeIf "hasconfig:remote.*.url:https://example.invalid/inactive/**"]
  path = ~/inactive.inc
[remote "origin"]
  url = https://example.invalid/active/project
GITCONFIG
  printf '[core]\n  excludesFile = ~/remote-ignore\n' >"$HOME/active.inc"
  printf '[user]\n  name = inactive\n' >"$HOME/inactive.inc"
  : >"$HOME/remote-ignore"
  install_rules
  has_rule "read_file($HOME/active.inc)"
  has_rule "read_file($HOME/remote-ignore)"
  ! has_rule "read_file($HOME/inactive.inc)" || false
}

@test "an empty GIT_CONFIG_GLOBAL file is readable" {
  : >"$HOME/global.conf"
  export GIT_CONFIG_GLOBAL="$HOME/global.conf"
  install_rules
  has_rule "read_file($HOME/global.conf)"
}

@test "an empty XDG git config is readable beside ~/.gitconfig" {
  printf '[user]\n\tname = home\n' >"$HOME/.gitconfig"
  mkdir -p "$HOME/.config/git"
  : >"$HOME/.config/git/config"
  install_rules
  has_rule "read_file($HOME/.config/git/config)"
}

@test "paths that do not exist get no rule" {
  install_rules
  has_rule "read_file($ORCH_CONFIG)"
  ! jq -r '.permissions.allow[]' "$SETTINGS" | grep -qF '.config/git' || false
  ! jq -r '.permissions.allow[]' "$SETTINGS" | grep -qF '.git)' || false
  ! jq -r '.permissions.allow[]' "$SETTINGS" | grep -qF 'gitconfig' || false
}

@test "a symlinked path is granted at its link and its target" {
  mkdir -p "$TMP/elsewhere"
  mv "$ORCH_CONFIG" "$TMP/elsewhere/orchestration.toml"
  ln -s "$TMP/elsewhere/orchestration.toml" "$ORCH_CONFIG"
  install_rules
  has_rule "read_file($ORCH_CONFIG)"
  has_rule "read_file($TMP/elsewhere/orchestration.toml)"
}

trusted() {
  jq -c '.trustedWorkspaces' "$SETTINGS"
}

mode_of() {
  python3 -c 'import os, stat, sys; print(oct(stat.S_IMODE(os.stat(sys.argv[1]).st_mode)))' "$1"
}

settings_dir() {
  (cd "${SETTINGS%/*}" && shopt -s dotglob && printf '%s ' *)
}

seed_settings() {
  mkdir -p "${SETTINGS%/*}"
  printf '%s\n' "$1" >"$SETTINGS"
}

@test "install preserves escaped surrogates and literal Unicode when adding rules" {
  seed_settings '{"surrogate": "\ud800", "note": "é"}'
  install_rules
  run python3 - "$SETTINGS" <<'PYTHON'
import json
import sys
from pathlib import Path

raw = Path(sys.argv[1]).read_text(encoding="utf-8")
data = json.loads(raw)
assert "command(git commit)" in data["permissions"]["allow"]
assert data["surrogate"] == "\ud800"
assert data["note"] == "é"
assert "é" in raw
PYTHON
  [ "$status" -eq 0 ]
}

@test "a symlinked pane folder is trusted by its resolved path" {
  ln -s "$PANE_CWD" "$TMP/link"
  PANE_CWD_FOR_PANE="$TMP/link" run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ "$(trusted)" = "[\"$PANE_CWD\"]" ]
}

@test "other keys, existing entries and the file mode are kept" {
  seed_settings '{"model": "m", "permissions": {"deny": ["command(git clean)"]}, "note": "é", "trustedWorkspaces": ["/", "/a"]}'
  chmod 640 "$SETTINGS"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ "$(jq -cS 'del(.trustedWorkspaces)' "$SETTINGS")" = '{"model":"m","note":"é","permissions":{"deny":["command(git clean)"]}}' ]
  [ "$(trusted)" = "[\"/\",\"/a\",\"$PANE_CWD\"]" ]
  grep -q 'é' "$SETTINGS"
  [ "$(mode_of "$SETTINGS")" = 0o640 ]
}

@test "a trusted folder is not added twice and the file is not rewritten" {
  seed_settings "{\"trustedWorkspaces\":[\"$PANE_CWD\"]}"
  cp "$SETTINGS" "$TMP/before"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  cmp "$TMP/before" "$SETTINGS"
}

@test "a missing settings file is created private, with the folder, before agy starts" {
  umask 022
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ "$(jq -c '.trustedWorkspaces' "$HERDR_CALLS.settings-at-start")" = "[\"$PANE_CWD\"]" ]
  [ "$(mode_of "$SETTINGS")" = 0o600 ]
}

refused_unchanged() {
  seed_settings "$1"
  cp "$SETTINGS" "$TMP/before"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"gemini-start.sh: $SETTINGS $2; fix it"* ]] || false
  [[ "$output" != *Traceback* ]] || false
  cmp "$TMP/before" "$SETTINGS"
  [ ! -e "$HERDR_CALLS" ]
}

@test "broken JSON is refused and left unchanged" {
  refused_unchanged '{"trustedWorkspaces": [' 'is not valid JSON'
}

@test "duplicate agy settings keys are refused at every object level" {
  for input in '{"permissions":{"deny":["command(git clean)"]},"permissions":{"allow":[]}}' '{"permissions":{"deny":[],"deny":["command(git clean)"]}}'; do
    refused_unchanged "$input" 'is not valid JSON (duplicate object key)'
    install_rules
    [[ "$output" == *"is not valid JSON"* ]] || false
    cmp "$TMP/before" "$SETTINGS"
  done
}

@test "an agy settings save during the installer write is retained" {
  seed_settings '{"model":"old"}'
  run python3 -I - "$ROOT/lib/agy_settings.py" allow "$ROOT" "$ORCH_CONFIG" "$HOME/.claude/heavy-slots" <<'PYTHON'
import os
import runpy
import sys
from pathlib import Path

settings = Path.home() / ".gemini/antigravity-cli/settings.json"
fsync = os.fsync

def save_personal_settings(fd):
    fsync(fd)
    saved = settings.with_suffix(".saved")
    saved.write_text('{"model":"new"}\n', encoding="utf-8")
    saved.replace(settings)

os.fsync = save_personal_settings
runpy.run_path(sys.argv.pop(1), run_name="__main__")
PYTHON
  [ "$status" -eq 0 ]
  [ "$(cat "$SETTINGS")" = '{"model":"new"}' ]
  [[ "$output" == *"settings changed during update"* ]] || false
  [ "$(settings_dir)" = 'settings.json settings.json.orch-lock ' ]
}

@test "a top level that is not an object is refused and left unchanged" {
  refused_unchanged '[]' 'is not a JSON object'
}

@test "trustedWorkspaces that is not a list is refused and left unchanged" {
  refused_unchanged '{"trustedWorkspaces": "/a"}' 'has a trustedWorkspaces that is not a list'
}

@test "a symlinked settings file stays a link and its target is updated" {
  mkdir -p "${SETTINGS%/*}" "$TMP/dotfiles"
  printf '{}\n' >"$TMP/dotfiles/agy.json"
  ln -s "$TMP/dotfiles/agy.json" "$SETTINGS"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ -L "$SETTINGS" ]
  [ "$(jq -c '.trustedWorkspaces' "$TMP/dotfiles/agy.json")" = "[\"$PANE_CWD\"]" ]
}

@test "the file is replaced by rename and no temp file stays" {
  seed_settings '{}'
  ln "$SETTINGS" "$TMP/old-inode"
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ "$(cat "$TMP/old-inode")" = '{}' ]
  [ "$(settings_dir)" = 'settings.json settings.json.orch-lock ' ]
}

@test "a failed write leaves the file and no temp file, and agy does not start" {
  seed_settings '{}'
  loader=$(. "$ROOT/coordinator/watchers/coord-lib.sh" && orch_python)
  # -I ignores PYTHONPATH, so the wrapper loads the fault itself.
  cat >"$TMP/bin/failing-python" <<SH
#!/bin/sh
case "\$2" in */lib/agy_settings.py)
  shift
  exec "$loader" -I -c '
import os, runpy, sys

def fail(*args):
    raise OSError("disk full")

os.replace = fail
runpy.run_path(sys.argv.pop(1), run_name="__main__")
' "\$@"
  ;;
esac
exec "$loader" "\$@"
SH
  chmod +x "$TMP/bin/failing-python"
  ORCH_LOADER_PYTHON="$TMP/bin/failing-python" run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"cannot write $SETTINGS: disk full"* ]] || false
  [ "$(cat "$SETTINGS")" = '{}' ]
  [ "$(settings_dir)" = 'settings.json settings.json.orch-lock ' ]
  [ ! -e "$HERDR_CALLS" ]
}

@test "concurrent starts keep both folders" {
  mkdir -p "$TMP/a" "$TMP/b" "${SETTINGS%/*}"
  # A large file widens the gap between read and write, so unlocked writers lose an entry.
  python3 -c 'import json, sys; json.dump({"pad": ["x" * 100] * 100000, "trustedWorkspaces": []}, open(sys.argv[1], "w"))' "$SETTINGS"
  exec 9>"$SETTINGS.orch-lock"
  python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX)'
  PANE_CWD="$TMP/a" "$SCRIPT" w1 pane1 worker "$REPORTS" 9>&- &
  first=$!
  PANE_CWD="$TMP/b" "$SCRIPT" w2 pane2 worker "$REPORTS" 9>&- &
  second=$!
  sleep 2
  held=$(trusted)
  exec 9>&-
  wait "$first"
  wait "$second"
  [ "$held" = '[]' ]
  [ "$(jq -c '.trustedWorkspaces | sort' "$SETTINGS")" = "[\"$TMP/a\",\"$TMP/b\"]" ]
}

@test "an unreadable pane directory is refused" {
  cat >"$TMP/bin/herdr" <<'SH'
#!/bin/sh
[ "$1" = pane ] && exit 1
printf x >>"$HERDR_CALLS"
SH
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"cannot read the directory of pane pane1"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
  [ ! -e "$SETTINGS" ]
}

@test "a pane directory that is not absolute is refused" {
  PANE_CWD_FOR_PANE=relative run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 1 ]
  [[ "$output" == *"pane pane1 has no absolute directory"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
  [ ! -e "$SETTINGS" ]
}

@test "a missing settings directory is created private" {
  umask 022
  run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ "$(mode_of "${SETTINGS%/*}")" = 0o700 ]
}

@test "a host without jq is refused by name" {
  loader=$(. "$ROOT/coordinator/watchers/coord-lib.sh" && orch_python)
  # A PATH of only these tools, so no system jq is on it.
  mkdir "$TMP/nojq"
  for tool in env bash sh dirname readlink; do
    ln -s "$(PATH="/usr/bin:/bin" command -v "$tool")" "$TMP/nojq/$tool"
  done
  ln -s "$TMP/bin/herdr" "$TMP/nojq/herdr"
  PATH="$TMP/nojq" ORCH_LOADER_PYTHON="$loader" run "$SCRIPT" w1 pane1 worker "$REPORTS"
  [ "$status" -eq 2 ]
  [[ "$output" == *"required command not found on PATH: jq"* ]] || false
  [ ! -e "$HERDR_CALLS" ]
  [ ! -e "$SETTINGS" ]
}

@test "an architect name is refused in any case" {
  for bad in architect Architect-x my-architect; do
    run "$SCRIPT" "$bad" pane1 worker "$REPORTS"
    [ "$status" -eq 2 ]
    [[ "$output" == *"cannot contain 'architect'"* ]] || false
  done
  [ ! -e "$HERDR_CALLS" ]
}

@test "a bad agent name is refused" {
  for bad in -s W1; do
    run "$SCRIPT" "$bad" pane1 worker "$REPORTS"
    [ "$status" -eq 2 ]
    [[ "$output" == *"bad agent name"* ]] || false
  done
  [ ! -e "$HERDR_CALLS" ]
}

@test "a normal job name starts" {
  run "$SCRIPT" fix-login-bug pane1 worker "$REPORTS"
  [ "$status" -eq 0 ]
  [ "$(cat "$HERDR_CALLS")" = "agent start fix-login-bug --kind agy --pane pane1 -- --model gemini-4-neon-medium --mode accept-edits --sandbox" ]
}
