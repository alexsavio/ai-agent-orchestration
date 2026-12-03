#!/usr/bin/env bats
# shellcheck disable=SC2154 # bats provides status and output after run.

@test "quota popup uses the configured Python when the PATH interpreter is too old" {
  local root py fixture
  root="$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)"
  py="$(python3 -I -c 'import sys; print(sys.executable)')"
  fixture="$BATS_TEST_TMPDIR/quota"
  mkdir -p "$fixture/bin" "$fixture/.claude/coordinator/watchers"
  ln -s "$root/coordinator/watchers/coord-lib.sh" "$fixture/.claude/coordinator/watchers/coord-lib.sh"
  cat >"$fixture/bin/python3" <<'SH'
#!/bin/sh
printf '%s\n' 'PATH Python is incompatible' >&2
exit 77
SH
  cat >"$fixture/bin/python3.11" <<'SH'
#!/bin/sh
case "$1" in
  */quota-view.py) printf '%s %s\n' "$1" "$2" ;;
  *) exec "$QUOTA_TEST_PYTHON" "$@" ;;
esac
SH
  chmod +x "$fixture/bin/python3" "$fixture/bin/python3.11"
  run env HOME="$fixture" PATH="$fixture/bin:$PATH" ORCH_PYTHON3="$fixture/bin/python3.11" \
    QUOTA_TEST_PYTHON="$py" "$py" -I -c '
import os
import sys
import tomllib

with open(sys.argv[1], "rb") as stream:
    command = tomllib.load(stream)["panes"][0]["command"]
os.execvp(command[0], command)
' "$root/env/herdr/quota-plugin/herdr-plugin.toml"
  [ "$status" -eq 0 ]
  [ "$output" = "$fixture/.claude/coordinator/quota-view.py --popup" ]
}
