#!/usr/bin/env bats
# shellcheck disable=SC2154

setup() {
  ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
  export HOME="$BATS_TEST_TMPDIR/home" GITHUB_POLL_STATE_DIR="$BATS_TEST_TMPDIR/poll"
  export SNAPSHOT="$BATS_TEST_TMPDIR/pr.json" GH_READ_LOG="$BATS_TEST_TMPDIR/reads"
  export GH_CALL_LOG="$BATS_TEST_TMPDIR/calls"
  export HERDR_PANE_ID=fixture AUTHOR_SESSION=author-session
  mkdir -p "$HOME" "$BATS_TEST_TMPDIR/bin" "$BATS_TEST_TMPDIR/repo"
  export ORCH_CONFIG="$HOME/.claude/orchestration.toml"
  unset ORCH_PR_AUTHOR
  mkdir -p "$HOME/.claude"
  printf '[pr]\nauthor = "same-login"\n' >"$ORCH_CONFIG"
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
  'api repos/acme/app/git/trees/'*)
    [ "$2" = "repos/acme/app/git/trees/$BASE_SHA" ] || exit 1
    case "${SLOW_SETTINGS_READ:-}" in
      tree) exec sleep 6 ;;
      blob) sleep 1.5 ;;
    esac
    printf '{"tree":[{"path":".orchestration.toml","sha":"%s"}]}\n' "$SETTINGS_BLOB" ;;
  'api repos/acme/app/git/blobs/'*)
    [ "$2" = "repos/acme/app/git/blobs/$SETTINGS_BLOB" ] || exit 1
    if [ "${SLOW_SETTINGS_READ:-}" = blob ]; then exec sleep 6; fi
    printf '{"content":"%s"}\n' "$SETTINGS_CONTENT" ;;
  'api repos/acme/app/compare/'*)
    [ "$2" = "repos/acme/app/compare/$BASE_SHA...$HEAD_SHA?per_page=1" ] || exit 1
    printf '{"merge_base_commit":{"sha":"%s"}}\n' "$BASE_SHA" ;;
  'api user')
    if [ "${FAIL_VIEWER_LOOKUP:-}" ]; then
      printf 'user endpoint unavailable\n' >&2
      exit 1
    fi
    viewer_reply='{"login":"same-login"}'
    printf '%s\n' "${VIEWER_REPLY:-$viewer_reply}" ;;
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
  export SETTINGS_BLOB SETTINGS_CONTENT
  SETTINGS_BLOB=$(git rev-parse "$BASE_SHA:.orchestration.toml")
  SETTINGS_CONTENT=$(base64 <.orchestration.toml | tr -d '\n')
  git commit --allow-empty -qm head
  HEAD_SHA=$(git rev-parse HEAD)
  python3 -c 'import json, os, sys
print(json.dumps(dict(url=os.environ["PR"], headRefOid=os.environ["HEAD_SHA"],
    baseRefOid=os.environ["BASE_SHA"], baseRefName="main", author={"login": sys.argv[1]},
    reviews=[], comments=[])))' "${2-same-login}" >"$SNAPSHOT"
  RECORDS="$HOME/.claude/coordinator/gates/acme/app/7/$HEAD_SHA"
  mkdir -p "$RECORDS"
  printf '{"kind":"codex","session":"author-session","head":"%s"}\n' "$HEAD_SHA" >"$RECORDS/author.json"
  printf '{"kind":"codex","session":"architect-session","head":"%s"}\n' "$HEAD_SHA" >"$RECORDS/defend.json"
}

outside_fixture() {
  fixture '' outside-login
  rm "$RECORDS/author.json"
  sweep_comment same-login
}

sweep_comment() {
  PYTHONPATH="$ROOT/lib" python3 - "$@" <<'PY'
import json, os
import sys
from pathlib import Path
from sweep_record import CLEAN_TREE, MARKER

path = Path(os.environ["SNAPSHOT"])
pr = json.loads(path.read_text())
head = pr["headRefOid"]
record = dict(tool="orch-sweep", version=1, run_nonce="0" * 32,
    pr=pr["url"], runtime="codex", model="test", kind="full", mode="agents",
    head=head, base=pr["baseRefOid"], tree=dict(CLEAN_TREE, head=head), clean=True,
    slices=1, sweep_agents=3, validators=0, findings=0, validator_ids=[], verdicts={},
    plan=[dict(name="gate", lines=1, files=[dict(path="gate.py", lines=1)])],
    pr_text=1, sweep_agent_ids=["comments", "footprint", "pr-text"], items=[],
    dropped=[], open_fix=0, deviation=None)
if sys.argv[2:] == ["fix"]:
    record.update(findings=1, open_fix=1, verdicts={"CONFIRMED_NEW": 1},
        validators=1, validator_ids=["validator-1"],
        items=[{"id": "F1", "file": "gate.py", "line": 1, "category": "stale-claim",
            "class": "fix", "verdict": "CONFIRMED_NEW", "summary": "a kept fix finding"}])
pr["comments"].append(dict(url=f"{pr['url']}#issuecomment-{len(pr['comments']) + 1}",
    author={"login": sys.argv[1]}, body=f"{MARKER}\n```json\n{json.dumps(record)}\n```"))
path.write_text(json.dumps(pr))
PY
}

review() {
  local session=$1 head=$2 state=${3:-APPROVED} body=${4:-}
  mkdir -p "$RECORDS/reviews"
  printf '{"kind":"%s","session":"%s","event":"%s","head":"%s"}\n' "${5:-codex}" "$session" "$state" "$HEAD_SHA" >"$RECORDS/reviews/PRR_fixture.json"
  python3 - "$head" "$state" "$body" "${REVIEW_LOGIN:-same-login}" <<'PY'
import json, os, sys
with open(os.environ["SNAPSHOT"]) as source:
    snap = json.load(source)
head, state, body, login = sys.argv[1:]
snap["reviews"] = [dict(id="PRR_fixture", state=state, body=body,
    author={"login": login}, commit={"oid": head})]
with open(os.environ["SNAPSHOT"], "w") as target:
    json.dump(snap, target)
PY
}

@test "gate passes a same-family independent approval at the exact head and reads the PR snapshot once" {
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

@test "gate reads the pinned base settings outside the PR checkout" {
  fixture 'finalize_commands = []'
  review reviewer-session "$HEAD_SHA"
  cd "$BATS_TEST_TMPDIR" || return 1
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 0 ]
  [[ "$output" == *'PASS finalize sweep - disabled by the live base settings'* ]]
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

@test "gate refuses a GitHub approval without an author record for the configured login" {
  fixture 'finalize_commands = []' SAME-LOGIN
  review reviewer-session "$HEAD_SHA"
  rm "$RECORDS/author.json"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL independent review - no author session record'* ]]
}

@test "gate passes an outside PR with a recorded approval, a published sweep and a defense" {
  outside_fixture
  review reviewer-session "$HEAD_SHA"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 0 ]
  [[ "$output" == *"PASS independent review - recorded approval on $HEAD_SHA"* ]]
  [[ "$output" == *"PASS finalize sweep - verified on $HEAD_SHA"* ]]
  [[ "$output" == *"PASS pr-defend - recorded on $HEAD_SHA"* ]]
}

@test "gate accepts same-account sweep and approval evidence with no configured login" {
  fixture ''
  sweep_comment same-login
  review reviewer-session "$HEAD_SHA" COMMENTED 'Verdict: APPROVE'
  ORCH_PR_AUTHOR='' run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 0 ]
  [[ "$output" == *'PASS independent review'* ]]
  [[ "$output" == *'PASS finalize sweep'* ]]
  [[ "$output" == *'PASS pr-defend'* ]]
}

@test "gate refuses an outside PR sweep posted by its author or another login" {
  fixture '' outside-login
  rm "$RECORDS/author.json"
  REVIEW_LOGIN=reviewer-login review reviewer-session "$HEAD_SHA"
  for untrusted_login in outside-login reviewer-login; do
    sweep_comment "$untrusted_login"
    run "$ROOT/orch-gate" check "$PR"
    [ "$status" -ne 0 ]
    [[ "$output" == *'PASS independent review'* ]]
    [[ "$output" == *'FAIL finalize sweep'* ]]
    [[ "$output" == *'PASS pr-defend'* ]]
  done

  sweep_comment SAME-LOGIN
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 0 ]
}

@test "gate refuses an outside PR without a recorded approval on its head" {
  outside_fixture
  for reviewed_head in "$BASE_SHA" "$HEAD_SHA"; do
    review reviewer-session "$reviewed_head"
    if [ "$reviewed_head" = "$HEAD_SHA" ]; then
      rm "$RECORDS/reviews/PRR_fixture.json"
    fi
    run "$ROOT/orch-gate" check "$PR"
    [ "$status" -ne 0 ]
    [[ "$output" == *'FAIL independent review - no independent recorded approval'* ]]
    [[ "$output" == *'PASS finalize sweep'* ]]
    [[ "$output" == *'PASS pr-defend'* ]]
  done
}

@test "gate requires an author record when the author or configured login is missing" {
  fixture 'finalize_commands = []' ''
  review reviewer-session "$HEAD_SHA"
  rm "$RECORDS/author.json"
  ORCH_PR_AUTHOR=@me FAIL_VIEWER_LOOKUP=1 run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL independent review - no author session record'* ]]
  [[ "$output" == *'PASS finalize sweep'* ]]
  [[ "$output" == *'PASS pr-defend'* ]]
  [ "$(grep -cxF 'api user' "$GH_CALL_LOG")" -eq 0 ]

  outside_fixture
  review reviewer-session "$HEAD_SHA"
  ORCH_PR_AUTHOR='' run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL independent review - no author session record'* ]]
}

@test "gate skips the configured login lookup with an author record and sweep disabled" {
  fixture 'finalize_commands = []'
  review reviewer-session "$HEAD_SHA"
  ORCH_PR_AUTHOR=@me FAIL_VIEWER_LOOKUP=1 run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 0 ]
  [ "$(grep -cxF 'api user' "$GH_CALL_LOG")" -eq 0 ]
}

@test "gate requires the configured sweep publisher when the PR author is missing" {
  fixture '' ''
  REVIEW_LOGIN=reviewer-login review reviewer-session "$HEAD_SHA"
  sweep_comment reviewer-login
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'PASS independent review'* ]]
  [[ "$output" == *'FAIL finalize sweep - no full orch-sweep comment by a trusted login'* ]]
  [[ "$output" == *'PASS pr-defend'* ]]

  sweep_comment same-login
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 0 ]
}

@test "gate resolves the configured @me login before allowing an outside PR" {
  outside_fixture
  review reviewer-session "$HEAD_SHA"
  ORCH_PR_AUTHOR=@me run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 0 ]
  [ "$(grep -cxF 'api user' "$GH_CALL_LOG")" -eq 1 ]
}

@test "gate reports an @me lookup failure and leaves the sweep unchecked" {
  outside_fixture
  review reviewer-session "$HEAD_SHA"
  ORCH_PR_AUTHOR=@me FAIL_VIEWER_LOOKUP=1 run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL independent review - gh api user failed: user endpoint unavailable'* ]]
  [[ "$output" == *'FAIL finalize sweep - not checked because the configured GitHub login could not be resolved'* ]]
  [[ "$output" == *'PASS pr-defend'* ]]
}

@test "gate reports a malformed GitHub viewer reply under independent review" {
  fixture 'finalize_commands = []' outside-login
  rm "$RECORDS/author.json"
  for reply in '[]' '{}' '{"login":12}' '{"login":""}'; do
    ORCH_PR_AUTHOR=@me VIEWER_REPLY="$reply" run "$ROOT/orch-gate" check "$PR"
    [ "$status" -ne 0 ]
    [[ "$output" == *'FAIL independent review - cannot read the authenticated GitHub login'* ]]
    [[ "$output" == *'PASS finalize sweep'* ]]
    [[ "$output" == *'PASS pr-defend'* ]]
  done
}

@test "gate reports invalid global settings under independent review" {
  fixture 'finalize_commands = []' outside-login
  rm "$RECORDS/author.json"
  printf '[bad\n' >"$ORCH_CONFIG"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *"FAIL independent review - $ORCH_CONFIG"* ]]
  [[ "$output" == *'PASS finalize sweep'* ]]
  [[ "$output" == *'PASS pr-defend'* ]]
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

@test "slow settings reads release the write lock at the caller deadline" {
  fixture 'acceptance_gate = false'
  python3 - "$ROOT/github-write" <<'PY'
import fcntl
import os
import subprocess
import sys
import time
from pathlib import Path

for stage in ("tree", "blob"):
    state = Path(os.environ["GITHUB_POLL_STATE_DIR"]) / stage
    lock_path = state / "github-write.lock"
    started = time.monotonic()
    with subprocess.Popen(
        [sys.argv[1], "--timeout", "3", "pr", "ready", os.environ["PR"]],
        env=dict(os.environ, GITHUB_POLL_STATE_DIR=str(state), SLOW_SETTINGS_READ=stage),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as writer:
        try:
            time.sleep(max(0, started + 4 - time.monotonic()))
            with lock_path.open() as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as error:
                    raise AssertionError(f"{stage}: writer still holds the lock") from error
            stdout, stderr = writer.communicate(timeout=1)
            assert writer.returncode == 1 and not stdout, (stage, stdout, stderr)
            assert f"/git/{stage}s/" in stderr, stderr
        finally:
            if writer.poll() is None:
                writer.communicate(timeout=10)
PY
  run grep -q '^pr ready' "$GH_CALL_LOG"
  [ "$status" -eq 1 ]
}

@test "the gate refuses to start a GitHub read with no time remaining" {
  run python3 - "$ROOT/lib" <<'PY'
import sys
import time

sys.path.insert(0, sys.argv[1])
import sweep_record

try:
    sweep_record.gh_json("api", "user", deadline=time.monotonic() - 1)
except sweep_record.GateError as error:
    print(error)
PY
  [ "$status" -eq 0 ]
  [ "$output" = "GitHub gate deadline exceeded" ]
  [ ! -e "$GH_CALL_LOG" ]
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

@test "record-author pins the live head" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  run "$ROOT/orch-gate" record-author "$PR" --head "$BASE_SHA"
  [ "$status" -ne 0 ]
  [ ! -e "$RECORDS/author.json" ]
  run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 0 ]
  [[ "$(tail -1 "$GH_READ_LOG")" == 'pr view --json url,headRefOid -- '* ]]
}

@test "a Gemini conversation in two verified panes cannot approve its own head" {
  fixture 'finalize_commands = []'
  export GEMINI_SESSION=00000000-0000-4000-8000-000000000001
  cat >"$BATS_TEST_TMPDIR/bin/herdr" <<'SH'
#!/bin/sh
printf '{"result":{"agent":{"agent":"agy","pane_id":"%s","agent_session":{"value":"%s"}}}}\n' "$3" "$GEMINI_SESSION"
SH
  "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  export HERDR_PANE_ID=review-pane
  for uuid in "$GEMINI_SESSION" 00000000-0000-4000-8000-000000000002; do
    rm "$RECORDS/defend.json"
    GEMINI_SESSION="$uuid" "$ROOT/orch-gate" record-defend "$PR" --head "$HEAD_SHA"
    session=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["session"])' "$RECORDS/defend.json")
    review "$session" "$HEAD_SHA" APPROVED '' agy
    run "$ROOT/orch-gate" check "$PR"
    if [ "$uuid" = "$GEMINI_SESSION" ]; then
      [ "$status" -eq 1 ]
      [[ "$output" == *'FAIL independent review - no independent recorded approval'* ]]
    else
      [ "$status" -eq 0 ]
    fi
    [ "$session" = "$uuid" ]
  done
}

@test "a recovered Gemini author without a session ID records both panes" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  cat >"$BATS_TEST_TMPDIR/bin/herdr" <<'SH'
#!/bin/sh
printf '{"result":{"agent":{"agent":"agy","pane_id":"%s"}}}\n' "$3"
SH
  for pane in original recovered; do
    HERDR_PANE_ID="$pane" "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  done
  for pane in original recovered independent; do
    rm "$RECORDS/defend.json"
    HERDR_PANE_ID="$pane" "$ROOT/orch-gate" record-defend "$PR" --head "$HEAD_SHA"
    session=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["session"])' "$RECORDS/defend.json")
    review "$session" "$HEAD_SHA" APPROVED '' agy
    run "$ROOT/orch-gate" check "$PR"
    if [ "$pane" = independent ]; then
      [ "$status" -eq 0 ]
    else
      [ "$status" -eq 1 ]
      [[ "$output" == *'FAIL independent review - no independent recorded approval'* ]]
    fi
  done
}

@test "concurrent author writes retain the existing author and each new session once" {
  fixture 'finalize_commands = []'
  GITHUB_POLL_STATE_DIR="$BATS_TEST_TMPDIR/second-poll" AUTHOR_SESSION=second \
    "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA" &
  second_pid=$!
  AUTHOR_SESSION=third "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  wait "$second_pid"
  "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  python3 - "$RECORDS/author.json" <<'PY'
import json, sys

with open(sys.argv[1]) as source:
    authors = json.load(source)["authors"]
assert sorted(a["session"] for a in authors) == ["author-session", "second", "third"], authors
PY
}

@test "a damaged author list prevents approval and re-recording" {
  fixture 'finalize_commands = []'
  printf '{"head":"%s","authors":[{"kind":"codex","session":"valid"},{}]}\n' "$HEAD_SHA" >"$RECORDS/author.json"
  review reviewer-session "$HEAD_SHA"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 1 ]
  [[ "$output" == *'FAIL independent review - invalid author record'* ]]
  run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 1 ]
  [[ "$output" == *'invalid author record'* ]]
}

@test "Gemini author identity survives activity in another conversation" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  export AGY_CONVERSATIONS_DIR="$BATS_TEST_TMPDIR/conversations"
  export AGY_WORKTREE="$PWD"
  session=00000000-0000-4000-8000-000000000002
  mkdir "$AGY_CONVERSATIONS_DIR"
  cat >"$BATS_TEST_TMPDIR/bin/herdr" <<'SH'
#!/bin/sh
printf '{"result":{"agent":{"agent":"agy","pane_id":"%s","cwd":"%s"}}}\n' "${AGY_REPORTED_PANE:-$3}" "$AGY_WORKTREE"
SH
  python3 - "$session" <<'PY'
import os, sqlite3, sys
from pathlib import Path

store = Path(os.environ["AGY_CONVERSATIONS_DIR"])
uri = Path(os.environ["AGY_WORKTREE"]).as_uri().encode()
length = bytearray()
remaining = len(uri)
while remaining >= 128:
    length.append((remaining & 127) | 128)
    remaining >>= 7
length.append(remaining)
for mtime, session in enumerate(("00000000-0000-4000-8000-000000000001", sys.argv[1]), 1):
    path = store / (session + ".db")
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE trajectory_metadata_blob (data BLOB)")
        db.execute("INSERT INTO trajectory_metadata_blob VALUES (?)", (b"\x0a" + length + uri,))
    os.utime(path, (mtime, mtime))
PY
  AGY_REPORTED_PANE=unexpected-pane run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 1 ]
  [[ "$output" == *'Herdr returned a different Gemini pane'* ]]
  [ ! -e "$RECORDS/author.json" ]
  run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output"; return 1; }
  cp "$RECORDS/author.json" "$BATS_TEST_TMPDIR/first-author.json"
  python3 - <<'PY'
import os, sqlite3
from pathlib import Path

other = Path(os.environ["AGY_CONVERSATIONS_DIR"]) / "00000000-0000-4000-8000-000000000001.db"
with sqlite3.connect(other) as db:
    db.execute("CREATE TABLE activity (data BLOB)")
PY
  run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output"; return 1; }
  cmp "$BATS_TEST_TMPDIR/first-author.json" "$RECORDS/author.json"
  rm "$RECORDS/defend.json"
  run "$ROOT/orch-gate" record-defend "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 0 ]
  same_pane=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["session"])' "$RECORDS/defend.json")
  review "$same_pane" "$HEAD_SHA" APPROVED '' agy
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 1 ]
  [[ "$output" == *'FAIL independent review - no independent recorded approval'* ]]
  review "$session" "$HEAD_SHA" APPROVED '' agy
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 1 ]
  [[ "$output" == *'FAIL independent review - no independent recorded approval'* ]]
  rm "$RECORDS/defend.json"
  HERDR_PANE_ID=other-pane run "$ROOT/orch-gate" record-defend "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 0 ]
  other_pane=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["session"])' "$RECORDS/defend.json")
  review "$other_pane" "$HEAD_SHA" APPROVED '' agy
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -eq 0 ]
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

# pane_herdr <kind> [id|path]: Herdr reports AUTHOR_SESSION for the asked pane, or for REPORTED_PANE.
pane_herdr() {
  export PANE_KIND=$1 SESSION_KIND=${2:-id}
  cat >"$BATS_TEST_TMPDIR/bin/herdr" <<'SH'
#!/bin/sh
printf '{"result":{"agent":{"agent":"%s","pane_id":"%s","agent_session":{"kind":"%s","value":"%s"}}}}\n' \
  "$PANE_KIND" "${REPORTED_PANE:-$3}" "$SESSION_KIND" "$AUTHOR_SESSION"
SH
}

# reviewed_by <session> <kind>: the session records itself from another pane, then reviews the head.
reviewed_by() {
  rm -f "$RECORDS/defend.json"
  AUTHOR_SESSION=$1 HERDR_PANE_ID=review-pane "$ROOT/orch-gate" record-defend "$PR" --head "$HEAD_SHA"
  session=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["session"])' "$RECORDS/defend.json")
  review "$session" "$HEAD_SHA" APPROVED '' "$2"
  run "$ROOT/orch-gate" check "$PR"
}

# all_pass <status> <output>: the gate passed all three checks.
all_pass() {
  [ "$1" -eq 0 ] &&
    [[ "$2" == *'PASS independent review'* ]] &&
    [[ "$2" == *'PASS finalize sweep'* ]] &&
    [[ "$2" == *'PASS pr-defend'* ]]
}

@test "a Cursor author passes the gate with a review from another Cursor session" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  pane_herdr cursor
  AUTHOR_SESSION=6a97a4ec-741a-4132-891e-3ef18d9442de \
    "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  reviewed_by 00000000-0000-4000-8000-000000000002 cursor
  all_pass "$status" "$output" || { printf '%s\n' "$output"; return 1; }
}

@test "a Cursor author passes the gate with a review that disputes a kept sweep finding" {
  fixture ''
  rm "$RECORDS/author.json"
  sweep_comment same-login fix
  pane_herdr cursor
  AUTHOR_SESSION=6a97a4ec-741a-4132-891e-3ef18d9442de \
    "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  rm -f "$RECORDS/defend.json"
  AUTHOR_SESSION=00000000-0000-4000-8000-000000000002 HERDR_PANE_ID=review-pane \
    "$ROOT/orch-gate" record-defend "$PR" --head "$HEAD_SHA"
  review 00000000-0000-4000-8000-000000000002 "$HEAD_SHA" APPROVED \
    'Sweep dispute 1/F1: the cited line is unchanged from the merge base' cursor
  run "$ROOT/orch-gate" check "$PR"
  all_pass "$status" "$output" || { printf '%s\n' "$output"; return 1; }
}

@test "a pi author passes the gate with a review from another pi session" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  pane_herdr pi path
  AUTHOR_SESSION=/sessions/author.jsonl "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  reviewed_by /sessions/reviewer.jsonl pi
  all_pass "$status" "$output" || { printf '%s\n' "$output"; return 1; }
}

@test "a pi session resumed in another pane cannot approve its own head" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  pane_herdr pi path
  local author=/sessions/author.jsonl
  AUTHOR_SESSION=$author "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  reviewed_by "$author" pi
  [ "$status" -eq 1 ]
  [[ "$output" == *'FAIL independent review - no independent recorded approval'* ]] || return 1
}

@test "the recorded pi identity is a prefixed hash of the session path" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  pane_herdr pi path
  local author=/sessions/author.jsonl
  AUTHOR_SESSION=$author run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 0 ]
  python3 - "$RECORDS/author.json" "$author" <<'PY'
import hashlib, json, sys

with open(sys.argv[1]) as source:
    authors = json.load(source)["authors"]
key = "pi-session-" + hashlib.sha256(sys.argv[2].encode()).hexdigest()
assert authors == [{"kind": "pi", "session": key}], authors
PY
}

@test "a pi reply that names another pane is refused" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  pane_herdr pi path
  REPORTED_PANE=other-pane AUTHOR_SESSION=/sessions/author.jsonl run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 1 ]
  [[ "$output" == *'Herdr returned a different pi pane'* ]] || return 1
  [ ! -e "$RECORDS/author.json" ]
}

@test "a pi session id in place of a session path is refused" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  pane_herdr pi id
  AUTHOR_SESSION=/sessions/author.jsonl run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 1 ]
  [[ "$output" == *'cannot identify the Herdr session'* ]] || return 1
  [ ! -e "$RECORDS/author.json" ]
}

@test "a pi pane with an empty session path is refused" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  pane_herdr pi path
  AUTHOR_SESSION='' run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 1 ]
  [[ "$output" == *'cannot identify the Herdr session'* ]] || return 1
  [ ! -e "$RECORDS/author.json" ]
}

@test "a pi pane with a relative session path is refused" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  pane_herdr pi path
  AUTHOR_SESSION=sessions/a.jsonl run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 1 ]
  [[ "$output" == *'cannot identify the Herdr session'* ]] || return 1
  [ ! -e "$RECORDS/author.json" ]
}

@test "a pi reply without a pane id is refused" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  cat >"$BATS_TEST_TMPDIR/bin/herdr" <<'SH'
#!/bin/sh
printf '{"result":{"agent":{"agent":"pi","agent_session":{"kind":"path","value":"/sessions/author.jsonl"}}}}\n'
SH
  run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 1 ]
  [[ "$output" == *'Herdr returned a different pi pane'* ]] || return 1
  [ ! -e "$RECORDS/author.json" ]
}

@test "a Cursor pane without a session cannot record" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  cat >"$BATS_TEST_TMPDIR/bin/herdr" <<'SH'
#!/bin/sh
printf '{"result":{"agent":{"agent":"cursor","pane_id":"%s"}}}\n' "$3"
SH
  run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 1 ]
  [[ "$output" == 'ERROR cannot identify the Herdr session: '* ]] || return 1
  [ ! -e "$RECORDS/author.json" ]
}

@test "an unknown agent kind cannot record as author" {
  fixture 'finalize_commands = []'
  rm "$RECORDS/author.json"
  pane_herdr devin
  run "$ROOT/orch-gate" record-author "$PR" --head "$HEAD_SHA"
  [ "$status" -eq 1 ]
  [[ "$output" == *'the writing session must be Claude, Codex, Gemini, Cursor or pi'* ]] || return 1
  [ ! -e "$RECORDS/author.json" ]
}
