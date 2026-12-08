#!/usr/bin/env bats
# shellcheck disable=SC2154

setup() {
  ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
  export HOME="$BATS_TEST_TMPDIR/home" GITHUB_POLL_STATE_DIR="$BATS_TEST_TMPDIR/poll"
  export SNAPSHOT="$BATS_TEST_TMPDIR/pr.json" GH_READ_LOG="$BATS_TEST_TMPDIR/reads"
  export GH_CALL_LOG="$BATS_TEST_TMPDIR/calls"
  export HERDR_PANE_ID=fixture AUTHOR_SESSION=author-session
  mkdir -p "$HOME" "$BATS_TEST_TMPDIR/bin" "$BATS_TEST_TMPDIR/repo"
  export PATH="$BATS_TEST_TMPDIR/bin:$PATH"
  cat >"$BATS_TEST_TMPDIR/bin/gh" <<'SH'
#!/bin/sh
printf '%s\n' "$*" >>"$GH_CALL_LOG"
case "$1 $2" in
  'pr view')
    printf '%s\n' "$*" >>"$GH_READ_LOG"
    if [ "${CHECK_GATE_WRITE_LOCK:-}" ]; then
      python3 - <<'PY' || exit 1
import fcntl, os
from pathlib import Path
with (Path(os.environ["GITHUB_POLL_STATE_DIR"]) / "github-write.lock").open("a") as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        pass
    else:
        raise SystemExit("gate read ran outside the write lock")
PY
    fi
    cat "$SNAPSHOT" ;;
  'pr ready'|'pr merge') printf '%s\n' "$*" ;;
  *) exit 1 ;;
esac
SH
  cat >"$BATS_TEST_TMPDIR/bin/herdr" <<'SH'
#!/bin/sh
printf '{"result":{"agent":{"agent":"codex","agent_session":{"value":"%s"}}}}\n' "$AUTHOR_SESSION"
SH
  chmod +x "$BATS_TEST_TMPDIR/bin/gh" "$BATS_TEST_TMPDIR/bin/herdr"
  cd "$BATS_TEST_TMPDIR/repo" || return 1
  git init -q
  git config user.name test
  git config user.email test@example.com
  PR=https://github.com/acme/app/pull/7
  export PR HEAD_SHA BASE_SHA
}

fixture() {
  printf '[review]\n%s\n' "$1" >.orchestration.toml
  git add .orchestration.toml
  git commit -qm base
  BASE_SHA=$(git rev-parse HEAD)
  git commit --allow-empty -qm head
  HEAD_SHA=$(git rev-parse HEAD)
  python3 -c 'import json, os
print(json.dumps(dict(url=os.environ["PR"], headRefOid=os.environ["HEAD_SHA"],
    baseRefOid=os.environ["BASE_SHA"], baseRefName="main", author={"login": "same-login"},
    reviews=[], comments=[])))' >"$SNAPSHOT"
  RECORDS="$HOME/.claude/coordinator/gates/acme/app/7/$HEAD_SHA"
  mkdir -p "$RECORDS"
  printf '{"kind":"codex","session":"author-session","head":"%s"}\n' "$HEAD_SHA" >"$RECORDS/author.json"
  printf '{"kind":"codex","session":"architect-session","head":"%s"}\n' "$HEAD_SHA" >"$RECORDS/defend.json"
}

review() {
  local session=$1 head=$2 state=${3:-APPROVED} body=${4:-}
  mkdir -p "$RECORDS/reviews"
  printf '{"kind":"codex","session":"%s","event":"%s","head":"%s"}\n' "$session" "$state" "$HEAD_SHA" >"$RECORDS/reviews/PRR_fixture.json"
  python3 - "$head" "$state" "$body" <<'PY'
import json, os, sys
with open(os.environ["SNAPSHOT"]) as source:
    snap = json.load(source)
head, state, body = sys.argv[1:]
snap["reviews"] = [dict(id="PRR_fixture", state=state, body=body,
    author={"login": "same-login"}, commit={"oid": head})]
with open(os.environ["SNAPSHOT"], "w") as target:
    json.dump(snap, target)
PY
}

@test "gate passes a same-family independent approval at the exact head and reads GitHub once" {
  fixture 'finalize_commands = []'
  review reviewer-session "$HEAD_SHA"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 0 ]
  [[ "$output" == *'PASS independent review'* ]]
  [[ "$output" == *'PASS finalize sweep'* ]]
  [[ "$output" == *'PASS pr-defend'* ]]
  [ "$(wc -l <"$GH_READ_LOG" | tr -d ' ')" -eq 1 ]
}

@test "gate refuses an approval by the author session" {
  fixture 'finalize_commands = []'
  review author-session "$HEAD_SHA"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL independent review'* ]]
}

@test "gate refuses a recorded approval attached to a stale GitHub commit" {
  fixture 'finalize_commands = []'
  review reviewer-session "$BASE_SHA"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL independent review'* ]]
}

@test "gate refuses a GitHub approval without a reviewer record" {
  fixture 'finalize_commands = []'
  review reviewer-session "$HEAD_SHA"
  rm "$RECORDS/reviews/PRR_fixture.json"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL independent review'* ]]
}

@test "gate refuses a GitHub approval without an author record" {
  fixture 'finalize_commands = []'
  review reviewer-session "$HEAD_SHA"
  rm "$RECORDS/author.json"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL independent review'* ]]
}

@test "gate accepts a recorded COMMENT fallback with the exact approval verdict" {
  fixture 'finalize_commands = []'
  review reviewer-session "$HEAD_SHA" COMMENTED 'Verdict: APPROVE'
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 0 ]
  [[ "$output" == *'PASS independent review'* ]]
}

@test "gate refuses a COMMENT fallback with a different verdict" {
  fixture 'finalize_commands = []'
  review reviewer-session "$HEAD_SHA" COMMENTED 'Verdict: APPROVED'
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL independent review'* ]]
}

@test "gate refuses a missing sweep when the repo uses the default" {
  fixture ''
  review reviewer-session "$HEAD_SHA"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL finalize sweep'* ]]
}

@test "gate refuses a defense that was recorded only for another head" {
  fixture 'finalize_commands = []'
  review reviewer-session "$HEAD_SHA"
  mkdir -p "${RECORDS%/*}/$BASE_SHA"
  mv "$RECORDS/defend.json" "${RECORDS%/*}/$BASE_SHA/"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL pr-defend'* ]]
}

@test "github-write allows ready when the live base opts the repo out" {
  fixture 'acceptance_gate = false'
  run "$ROOT/github-write" --timeout 15 pr ready "$PR"
  [ "$status" -eq 0 ]
  [ "$output" = "pr ready -- $PR" ]
  [ "$(wc -l <"$GH_READ_LOG" | tr -d ' ')" -eq 1 ]
}

@test "github-write uses the configured Python with an older Python on PATH" {
  fixture 'acceptance_gate = false'
  export FIXTURE_PYTHON
  FIXTURE_PYTHON=$(command -v python3)
  export ORCH_PYTHON3="$BATS_TEST_TMPDIR/configured-python"
  export CONFIGURED_PYTHON_LOG="$BATS_TEST_TMPDIR/configured-python.log"
  cat >"$ORCH_PYTHON3" <<'SH'
#!/bin/sh
printf '%s\n' "$1" >>"$CONFIGURED_PYTHON_LOG"
exec "$FIXTURE_PYTHON" "$@"
SH
  if /usr/bin/python3 -I -c 'import sys; sys.exit(sys.version_info >= (3, 11))' 2>/dev/null; then
    ln -s /usr/bin/python3 "$BATS_TEST_TMPDIR/bin/python3"
  else
    cat >"$BATS_TEST_TMPDIR/bin/python3" <<'SH'
#!/bin/sh
if [ "$1" = "-I" ] && [ "$2" = "-c" ]; then
  echo False
  exit 0
fi
echo 'PATH Python has no tomllib' >&2
exit 91
SH
    chmod +x "$BATS_TEST_TMPDIR/bin/python3"
  fi
  chmod +x "$ORCH_PYTHON3"
  run "$ROOT/github-write" --timeout 15 pr ready "$PR"
  [ "$status" -eq 0 ]
  [ "$output" = "pr ready -- $PR" ]
  grep -qxF "$ROOT/lib/github_write.py" "$CONFIGURED_PYTHON_LOG"
}

@test "github-write checks ready after acquiring the write lock" {
  fixture 'finalize_commands = []'
  review reviewer-session "$HEAD_SHA"
  export CHECK_GATE_WRITE_LOCK=1
  run "$ROOT/github-write" --timeout 15 pr ready "$PR"
  [ "$status" -eq 0 ]
  [ "$output" = "pr ready -- $PR" ]
  [ "$(wc -l <"$GH_READ_LOG" | tr -d ' ')" -eq 1 ]
}

@test "github-write pins merge to the verified head and resolved PR" {
  fixture 'finalize_commands = []'
  review reviewer-session "$HEAD_SHA"
  run "$ROOT/github-write" --timeout 15 pr --repo acme/app merge --squash 7
  [ "$status" -eq 0 ]
  [ "$output" = "pr merge --squash --match-head-commit $HEAD_SHA -- $PR" ]
  [[ "$(cat "$GH_READ_LOG")" == *'--repo acme/app -- 7' ]]
}

@test "github-write rejects a trailing --repo without calling GitHub" {
  fixture 'finalize_commands = []'
  review reviewer-session "$HEAD_SHA"
  for command in ready merge; do
    run "$ROOT/github-write" --timeout 15 pr "$command" --repo
    [ "$status" -eq 1 ]
    [[ "$output" == *'flag needs an argument: --repo'* ]]
    [ ! -e "$GH_CALL_LOG" ]
  done
}

@test "record-author pins the live head and preserves the original writing session" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  run "$ROOT/orch-gate" record-author "$PR" --head "$BASE_SHA"
  [ "$status" -ne 0 ]
  [ ! -e "$RECORDS/author.json" ]
  run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 0 ]
  [[ "$(tail -1 "$GH_READ_LOG")" == 'pr view --json url,headRefOid -- '* ]]
  AUTHOR_SESSION=other-session run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -ne 0 ]
  [[ "$(cat "$RECORDS/author.json")" == *'author-session'* ]]
}

@test "record-defend writes its head and Herdr identity without a GitHub read" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/defend.json"
  run "$ROOT/orch-gate" record-defend "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 0 ]
  run python3 - "$RECORDS/defend.json" "$HEAD_SHA" <<'PY'
import json, sys
from pathlib import Path

record = json.loads(Path(sys.argv[1]).read_text())
assert record == {"kind": "codex", "session": "author-session", "head": sys.argv[2]}
PY
  [ "$status" -eq 0 ]
  [ ! -e "$GH_READ_LOG" ]
}

@test "github-write ignores a gate opt-out supplied only in the environment" {
  fixture ''
  export ORCH_REVIEW_ACCEPTANCE_GATE=0
  run "$ROOT/github-write" --timeout 15 pr ready "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL finalize sweep'* ]]
}

@test "github-write ignores an opt-out committed only at the PR head" {
  fixture ''
  printf '[review]\nacceptance_gate = false\n' >.orchestration.toml
  git add .orchestration.toml
  git commit --amend -qm 'head opt-out'
  head=$(git rev-parse HEAD)
  sed "s/$HEAD_SHA/$head/g" "$SNAPSHOT" >"$SNAPSHOT.new"
  mv "$SNAPSHOT.new" "$SNAPSHOT"
  run "$ROOT/github-write" --timeout 15 pr ready "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL independent review'* ]]
}
