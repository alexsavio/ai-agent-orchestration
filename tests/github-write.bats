#!/usr/bin/env bats

setup() {
  CLONE="$BATS_TEST_TMPDIR/clone"
  mkdir -p "$CLONE/lib" "$CLONE/coordinator/watchers"
  cp "$BATS_TEST_DIRNAME/../github-write" "$CLONE/github-write"
  cp "$BATS_TEST_DIRNAME/../coordinator/watchers/coord-lib.sh" "$CLONE/coordinator/watchers/"
  printf '%s\n' 'import sys' 'print(*sys.argv[1:], sep="\n")' 'sys.exit(23)' >"$CLONE/lib/github_write.py"
}

@test "github-write forwards each argument and exits with the wrapper status" {
  run "$CLONE/github-write" --timeout 120 pr create --title "two words"
  [ "$status" -eq 23 ]
  [ "$output" = $'--timeout\n120\npr\ncreate\n--title\ntwo words' ]
}

@test "github-write finds its clone through relative and absolute symlinks" {
  mkdir -p "$BATS_TEST_TMPDIR/bin" "$BATS_TEST_TMPDIR/hop"
  ln -s "$CLONE/github-write" "$BATS_TEST_TMPDIR/hop/github-write"
  ln -s ../hop/github-write "$BATS_TEST_TMPDIR/bin/github-write"
  cd "$BATS_TEST_TMPDIR"
  run env PATH="$BATS_TEST_TMPDIR/bin:$PATH" github-write marker
  [ "$status" -eq 23 ]
  [ "$output" = marker ]
}

gate_fixture() {
  WRAPPER="$BATS_TEST_DIRNAME/../github-write"
  PR=https://github.com/acme/app/pull/7
  export GITHUB_POLL_STATE_DIR="$BATS_TEST_TMPDIR/state"
  export WRITE_LOG="$BATS_TEST_TMPDIR/writes"
  export GH_CALL_LOG="$BATS_TEST_TMPDIR/calls"
  mkdir -p "$BATS_TEST_TMPDIR/bin"
  cat >"$BATS_TEST_TMPDIR/bin/gh" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$GH_CALL_LOG"
case "$*" in
  'pr ready '*|'pr merge '*|'pr comment '*)
    printf '%s\n' "$*" >>"$WRITE_LOG"
    printf 'write attempted\n'
    ;;
  *) printf 'evidence unavailable\n' >&2; exit 1 ;;
esac
EOF
  chmod +x "$BATS_TEST_TMPDIR/bin/gh"
  export PATH="$BATS_TEST_TMPDIR/bin:$PATH"
}

@test "github-write refuses pr ready when gate evidence is unavailable" {
  gate_fixture
  run "$WRAPPER" --timeout 10 pr ready "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL '* ]]
  [ ! -e "$WRITE_LOG" ]
}

@test "github-write refuses pr merge when gate evidence is unavailable" {
  gate_fixture
  run "$WRAPPER" --timeout 10 pr merge --squash "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL '* ]]
  [ ! -e "$WRITE_LOG" ]
}

@test "github-write refuses ready when the repo option precedes pr" {
  gate_fixture
  run "$WRAPPER" --timeout 10 --repo acme/app pr ready "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'unrecognized arguments: --repo'* ]]
  [ ! -e "$WRITE_LOG" ]
}

@test "github-write passes pr comment through without gate evidence" {
  gate_fixture
  run "$WRAPPER" --timeout 10 pr comment "$PR" --body evidence
  [ "$status" -eq 0 ]
  [ "$output" = 'write attempted' ]
  [ "$(cat "$WRITE_LOG")" = "pr comment $PR --body evidence" ]
}

@test "github-write admits withdrawals without acceptance evidence" {
  gate_fixture
  for operation in 'ready --undo' 'merge --disable-auto'; do
    read -r command flag <<<"$operation"
    for suffix in '' '=true'; do
      run env GITHUB_POLL_STATE_DIR="$BATS_TEST_TMPDIR/$command$suffix" \
        "$WRAPPER" --timeout 10 pr "$command" "$PR" "$flag$suffix"
      [ "$status" -eq 0 ]
      [ "$output" = 'write attempted' ]
      [ "$(cat "$GH_CALL_LOG")" = "pr $command $PR $flag$suffix" ]
      rm "$GH_CALL_LOG"
    done
  done
}

@test "github-write gates ready and merge with withdrawal flags set to false" {
  gate_fixture
  for operation in 'ready --undo=false' 'merge --disable-auto=false'; do
    read -r command flag <<<"$operation"
    run env GITHUB_POLL_STATE_DIR="$BATS_TEST_TMPDIR/$command" \
      "$WRAPPER" --timeout 10 pr "$command" "$PR" "$flag"
    [ "$status" -eq 1 ]
    [[ "$output" == *'FAIL '* ]]
    [ ! -e "$WRITE_LOG" ]
  done
}
