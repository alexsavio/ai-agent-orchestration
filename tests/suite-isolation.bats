#!/usr/bin/env bats

# bats test_tags=macos
@test "suite setup protects a file without test helpers" {
  [ "$(command -v launchctl)" = "$BATS_SERVICE_STUB_BIN/launchctl" ]
  [ "$(command -v systemctl)" = "$BATS_SERVICE_STUB_BIN/systemctl" ]
  [ "$(command -v herdr)" = "$BATS_SERVICE_STUB_BIN/herdr" ]
}

# Runs one installer test in a nested suite under the caller's environment.
nested_first_run() {
  run env "$@" bats --filter '^first run on a terminal asks for empty keys' "$BATS_TEST_DIRNAME/first-run.bats" 3>&-
}

@test "suite setup keeps installer tests out of the caller's ORCH_CONFIG" {
  printf '# caller config\n' >"$BATS_TEST_TMPDIR/caller.toml"
  cp "$BATS_TEST_TMPDIR/caller.toml" "$BATS_TEST_TMPDIR/caller.toml.orig"
  nested_first_run ORCH_CONFIG="$BATS_TEST_TMPDIR/caller.toml"
  cmp "$BATS_TEST_TMPDIR/caller.toml.orig" "$BATS_TEST_TMPDIR/caller.toml"
  [ "$status" -eq 0 ]
}

@test "suite setup keeps installer tests off the caller's CODEX_HOME" {
  mkdir "$BATS_TEST_TMPDIR/codex"
  printf 'model = "caller-model"\n' >"$BATS_TEST_TMPDIR/codex/config.toml"
  nested_first_run CODEX_HOME="$BATS_TEST_TMPDIR/codex"
  [ "$status" -eq 0 ]
}

@test "suite setup keeps fixture git steps off the caller's Git index and ignore file" {
  local config="$BATS_TEST_TMPDIR/config"
  git init -q "$BATS_TEST_TMPDIR/caller"
  printf 'caller\n' >"$BATS_TEST_TMPDIR/caller/caller.txt"
  GIT_INDEX_FILE="$BATS_TEST_TMPDIR/caller.index" git -C "$BATS_TEST_TMPDIR/caller" add caller.txt
  cp "$BATS_TEST_TMPDIR/caller.index" "$BATS_TEST_TMPDIR/caller.index.orig"
  mkdir -p "$config/git"
  printf 'install.sh\n' >"$config/git/ignore"
  nested_first_run GIT_INDEX_FILE="$BATS_TEST_TMPDIR/caller.index" XDG_CONFIG_HOME="$config"
  cmp "$BATS_TEST_TMPDIR/caller.index.orig" "$BATS_TEST_TMPDIR/caller.index"
  [ "$status" -eq 0 ]
}

@test "the test entry point keeps caller Git, orchestration and installer settings away from every suite" {
  fake="$BATS_TEST_TMPDIR/checkout" caller="$BATS_TEST_TMPDIR/caller"
  mkdir -p "$fake/tests/platform" "$caller/home"
  cp "$BATS_TEST_DIRNAME/run.sh" "$BATS_TEST_DIRNAME/scrub-env.bash" "$fake/tests/"
  # The adapter stands in for the suites: fixture Git steps, then a Python child.
  cat >"$fake/tests/platform/macos.sh" <<'EOF'
run_isolated_tests() {
  git init -q "$PROBE/fixture" && : >"$PROBE/fixture/fixture.txt" &&
    git -C "$PROBE/fixture" add -A &&
    git -C "$PROBE/fixture" -c user.email=t@example.invalid -c user.name=t commit -qm fixture &&
    git -C "$PROBE/fixture" config probe.key fixture &&
    python3 -c pass && env >"$PROBE/env"
}
EOF
  cp "$fake/tests/platform/macos.sh" "$fake/tests/platform/linux.sh"
  git init -q "$caller/repo"
  printf 'caller\n' >"$caller/repo/caller.txt"
  git -C "$caller/repo" add caller.txt
  git -C "$caller/repo" -c user.email=t@example.invalid -c user.name=t commit -qm caller
  GIT_INDEX_FILE="$caller/index" git -C "$caller/repo" add caller.txt
  printf '[user]\n\tname = caller\n' >"$caller/gitconfig"
  site=$(PYTHONNOUSERSITE=1 PYTHONUSERBASE="$caller/pyuser" python3 -c 'import site; print(site.getusersitepackages())')
  mkdir -p "$site"
  printf 'open(%s, "w").close()\n' "'$caller/usercustomize.ran'" >"$site/usercustomize.py"
  # Git configs that fail any commit that reads them.
  mkdir -p "$caller/xdg/git"
  printf '[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = false\n' >"$caller/xdg/git/config"
  cp "$caller/xdg/git/config" "$caller/home/.gitconfig"
  cp -R "$caller" "$caller.orig"

  run env -u PYTHONNOUSERSITE PROBE="$BATS_TEST_TMPDIR" HOME="$caller/home" XDG_CONFIG_HOME="$caller/xdg" XDG_CACHE_HOME="$caller/cache" \
    PYTHONUSERBASE="$caller/pyuser" \
    GIT_DIR="$caller/repo/.git" GIT_INDEX_FILE="$caller/index" GIT_CONFIG_GLOBAL="$caller/gitconfig" \
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=caller.key GIT_CONFIG_VALUE_0=caller \
    ORCH_CONFIG="$caller/orch.toml" ORCH_REPO_PATH="$caller/clone" CONFIG_FILE="$caller/installer.toml" \
    CODEX_HOME="$caller/codex" HERDR_PANE_ID=caller ORCH_TEST_JOBS=7 \
    bash "$fake/tests/run.sh"

  diff -r "$caller.orig" "$caller"
  [ "$status" -eq 0 ]
  leaked=$(grep -E '^(GIT_|ORCH_|HERDR_|CONFIG_FILE=|CODEX_HOME=|XDG_CACHE_HOME=)' "$BATS_TEST_TMPDIR/env" | grep -vxE 'ORCH_TEST_JOBS=7|GIT_CONFIG_GLOBAL=/dev/null' || true)
  [ -z "$leaked" ]
  grep -qx 'ORCH_TEST_JOBS=7' "$BATS_TEST_TMPDIR/env"
  grep -qx 'PYTHONNOUSERSITE=1' "$BATS_TEST_TMPDIR/env"
  grep -qx 'GIT_CONFIG_GLOBAL=/dev/null' "$BATS_TEST_TMPDIR/env"
}

@test "the entry-point isolation test leaves the caller's Python user base alone" {
  base="$BATS_TEST_TMPDIR/userbase" marker="$BATS_TEST_TMPDIR/startup.ran"
  site=$(PYTHONUSERBASE="$base" python3 -c 'import site; print(site.getusersitepackages())')
  mkdir -p "$site"
  printf 'open(%s, "w").close()\n' "'$marker'" >"$site/usercustomize.py"
  cp "$site/usercustomize.py" "$BATS_TEST_TMPDIR/usercustomize.orig"
  run env PYTHONUSERBASE="$base" bats --filter '^the test entry point keeps caller' "$BATS_TEST_DIRNAME/suite-isolation.bats" 3>&-
  cmp "$BATS_TEST_TMPDIR/usercustomize.orig" "$site/usercustomize.py"
  [ ! -e "$marker" ]
  [ "$status" -eq 0 ]
}
