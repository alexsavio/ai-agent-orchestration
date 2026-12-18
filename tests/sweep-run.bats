#!/usr/bin/env bats
# shellcheck disable=SC2154,SC2030,SC2031,SC2016 # run --separate-stderr sets stderr; tests reset HEAD_SHA; Python snippets sit in single quotes.

bats_require_minimum_version 1.5.0

setup() {
  ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
  TMP=$(mktemp -d "${TMPDIR:-/tmp}/sweep-run-bats.XXXXXX")
  export TMP HOME="$TMP/home" XDG_CACHE_HOME="$TMP/cache" PYTHONDONTWRITEBYTECODE=1
  export CODEX_HOME="$TMP/codex" CLAUDE_CONFIG_DIR="$TMP/claude" AGY_HOME="$TMP/agy-home"
  mkdir -p "$HOME" "$TMP/bin"
  for agent in codex claude; do
    ln -s "$ROOT/tests/fixtures/sweep-agent.py" "$TMP/bin/$agent"
  done
  stub_gh
  export HERDR_PANE_ID=test-pane ORCH_HERDR_SESSION_TIMEOUT_S=120
  cat >"$TMP/bin/herdr" <<'EOF'
#!/usr/bin/env bash
[ "$*" = 'agent get test-pane' ] || exit 1
[ -z "${FAKE_NO_SESSION:-}" ] || { echo '{}'; exit 0; }
[ ! -f "$TMP/herdr-agent.json" ] || { cat "$TMP/herdr-agent.json"; exit 0; }
echo '{"result":{"agent":{"agent":"codex","agent_session":{"value":"worker-session"}}}}'
EOF
  chmod +x "$TMP/bin/herdr"
  export PATH="$TMP/bin:$PATH" ORCH_CODEX_WORKER_MODEL=gpt-test ORCH_CLAUDE_TIERS=haiku,sonnet,opus
  export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=t GIT_CONFIG_KEY_1=user.email GIT_CONFIG_VALUE_1=t@example.com
  REPO="$TMP/repo"
  git init -q -b main "$REPO"
  write lib/alpha.py 10
  write docs/guide.md 3
  commit base
  BASE_SHA=$(git -C "$REPO" rev-parse HEAD)
  git -C "$REPO" switch -q -c feature
  write lib/alpha.py 20
  write tests/alpha.bats 5
  write docs/guide.md 6
  commit feature
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  export ORCH_CONFIG="$TMP/config.toml"
  printf '[pr]\nauthor = "author"\n' >"$ORCH_CONFIG"
  unset ORCH_REVIEW_FINALIZE_COMMANDS ORCH_PR_AUTHOR
  PR=https://github.com/acme/app/pull/7
  printf %s "$HEAD_SHA" >"$TMP/pr_head"
  printf %s "$BASE_SHA" >"$TMP/pr_base_sha"
}

teardown() {
  rm -rf "$TMP"
}

# write <path> <lines>: a file in the repo with that many distinct lines.
write() {
  mkdir -p "$REPO/$(dirname "$1")"
  seq -f "$1 line %g" "$2" >"$REPO/$1"
}

commit() {
  git -C "$REPO" add -A
  git -C "$REPO" commit -qm "$1"
}

base_opts_out() {
  git -C "$REPO" switch -q main
  printf '[review]\nfinalize_commands = []\n' >"$REPO/.orchestration.toml"
  commit base-opt-out
  BASE_SHA=$(git -C "$REPO" rev-parse HEAD)
  printf %s "$BASE_SHA" >"$TMP/pr_base_sha"
  git -C "$REPO" switch -q feature
}

# stub_gh: a gh for acme/app#7 that serves $TMP/comments.json when present and saves a posted comment.
stub_gh() {
  cat >"$TMP/bin/gh" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$TMP/gh.calls"
[ -z "${GH_DOWN:-}" ] || { echo "gh down" >&2; exit 1; }
case "$*" in
  'api repos/acme/app/pulls/7') printf '{"title":"Add alpha","body":"%s","user":{"login":"author"},"base":{"ref":"%s","sha":"%s"},"head":{"sha":"%s"}}\n' "$(cat "$TMP/pr_body" 2>/dev/null || echo 'Adds alpha and its test.')" "$(cat "$TMP/pr_base" 2>/dev/null || echo main)" "$(cat "$TMP/pr_base_sha")" "$(cat "$TMP/pr_head" 2>/dev/null)" ;;
  "api repos/acme/app/git/trees/$(cat "$TMP/pr_base_sha")") echo '{"tree":[]}' ;;
  "api repos/acme/app/compare/$(cat "$TMP/pr_base_sha")...$(cat "$TMP/pr_head")?per_page=1")
    if [ "${SLOW_COMPARE:-}" ]; then exec sleep 6; fi
    printf '{"merge_base_commit":{"sha":"%s"}}\n' "$(cat "$TMP/pr_base_sha")" ;;
  'api user') printf '{"login":"%s"}\n' "${GH_VIEWER_LOGIN:-me}" ;;
  'api --paginate --slurp repos/acme/app/issues/7/comments') cat "$TMP/comments.json" 2>/dev/null || echo '[[]]' ;;
  'api --paginate --slurp repos/acme/app/pulls/7/comments') echo '[[]]' ;;
  'api --paginate --slurp repos/acme/app/pulls/7/reviews') cat "$TMP/reviews.json" 2>/dev/null || echo '[[]]' ;;
  'pr view --json '*)
    python3 - <<'PY'
import json, os
from pathlib import Path
root = Path(os.environ["TMP"])
comment = json.loads((root / "posted.json").read_text())["body"]
print(json.dumps({
    "url": "https://github.com/acme/app/pull/7",
    "headRefOid": (root / "pr_head").read_text(),
    "baseRefOid": (root / "pr_base_sha").read_text(),
    "baseRefName": "main",
    "author": {"login": "author"},
    "reviews": [],
    "comments": [{"author": {"login": "author"}, "body": comment,
                  "url": "https://github.com/acme/app/pull/7#issuecomment-1"}],
}))
PY
    ;;
  'api -X POST repos/acme/app/issues/7/comments --input -')
    cat >"$TMP/posted.json"
    [ -z "${COMMENT_POST_FAIL:-}" ] || { echo "comment transport failed" >&2; exit 1; }
    echo '{"html_url":"https://github.com/acme/app/pull/7#issuecomment-1"}' ;;
  'api -X POST repos/acme/app/pulls/7/reviews --input -')
    cat >"$TMP/review.json"
    [ -z "${REVIEW_POST_FAIL:-}" ] || { echo "transport outcome unknown" >&2; exit 1; }
    if [ -n "${REVIEW_SELF_APPROVE:-}" ] && grep -q '"event": "APPROVE"' "$TMP/review.json"; then
      echo '{"message":"Unprocessable Entity","errors":["Review Can not approve your own pull request"],"status":"422"}'
      echo 'gh: Unprocessable Entity (HTTP 422)' >&2
      exit 1
    fi
    if [ -n "${REVIEW_OTHER_422:-}" ]; then
      echo '{"message":"Unprocessable Entity","errors":[{"message":"Review body is required"}],"status":"422"}'
      echo 'gh: Unprocessable Entity (HTTP 422)' >&2
      exit 1
    fi
    echo '{"html_url":"https://github.com/acme/app/pull/7#pullrequestreview-1","node_id":"PRR_fixture"}' ;;
  *) echo "gh stub: unexpected $*" >&2; exit 1 ;;
esac
EOF
  chmod +x "$TMP/bin/gh"
}

sweep() {
  cd "$REPO" || return 1
  run --separate-stderr "$ROOT/orch-sweep" "$@"
}

run_sweep() {
  sweep run --pr "$PR" --head "$HEAD_SHA" --base-ref main --record "$TMP/record.json" "$@"
}

# as_comment [login]: adds the posted sweep comment to $TMP/comments.json, by login (default me).
as_comment() {
  python3 -c 'import json,os,sys
path = os.path.join(sys.argv[1], "comments.json")
pages = json.load(open(path)) if os.path.exists(path) else [[]]
pages[0].append({"id": len(pages[0]) + 1, "user": {"login": sys.argv[2]}, "body": json.load(open(os.path.join(sys.argv[1], "posted.json")))["body"]})
json.dump(pages, open(path, "w"))' "$TMP" "${1:-me}"
}

# edit_comments <code>: runs Python code over the record r of each sweep comment in $TMP/comments.json.
edit_comments() {
  python3 -c 'import json,sys
sys.path.insert(0, sys.argv[2])
import sweep_record, sweep_run
path = sys.argv[1]
pages = json.load(open(path))
for c in pages[0]:
    r = sweep_record.comment_record(c["body"])
    exec(sys.argv[3])
    c["body"] = sweep_run.comment_body(r)
json.dump(pages, open(path, "w"))' "$TMP/comments.json" "$ROOT/lib" "$1"
}

gate() {
  cd "$REPO" || return 1
  run --separate-stderr "$ROOT/orch-sweep-record" gate --pr "$PR" --head "${1:-$HEAD_SHA}"
}

# review <event> [payload]: posts a review through orch-sweep post-review.
review() {
  local input=${2:-'{"body": "ok", "comments": []}'}
  cd "$REPO" || return 1
  run --separate-stderr "$ROOT/orch-sweep" post-review --pr "$PR" --head "$HEAD_SHA" --event "$1" --input - <<<"$input"
}

cache_file() { echo "$XDG_CACHE_HOME/review-prs/sweeps/acme/app/7/$HEAD_SHA.json"; }

# field <expr>: a Python expression over the record r.
field() {
  python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(eval(sys.argv[2]))' "$TMP/record.json" "$1"
}

calls() {
  python3 -c 'import json,sys; print(sum(1 for l in open(sys.argv[1]) if json.loads(l)["role"] == sys.argv[2]))' "$TMP/agent.calls" "$1"
}

plan() {
  sweep plan --base "$BASE_SHA" --head "$HEAD_SHA"
  [ "$status" -eq 0 ]
  PLAN=$output
}

# slice_of <path>: the name of the slice holding that path.
slice_of() {
  python3 -c 'import json,sys; print(next(s["name"] for s in json.loads(sys.argv[1])["slices"] for f in s["files"] if f["path"] == sys.argv[2]))' "$PLAN" "$1"
}

@test "a test file joins the slice of the source file with the same stem" {
  plan
  [ "$(slice_of tests/alpha.bats)" = "$(slice_of lib/alpha.py)" ]
}

@test "files of different features never share a slice" {
  plan
  [ "$(slice_of docs/guide.md)" != "$(slice_of lib/alpha.py)" ]
}

@test "a feature over 400 lines splits, and a file over 400 lines gets its own slice" {
  write lib/beta.py 300
  write lib/gamma.py 300
  write lib/huge.py 450
  write lib/big.py 350
  write tests/big.bats 100
  commit more
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  plan
  [ "$(slice_of lib/beta.py)" != "$(slice_of lib/gamma.py)" ]
  [ "$(slice_of lib/big.py)" != "$(slice_of tests/big.bats)" ]
  python3 -c 'import json,sys
for s in json.loads(sys.argv[1])["slices"]:
    assert s["lines"] <= 400 or len(s["files"]) == 1, s
    assert s["lines"] == sum(f["lines"] or 0 for f in s["files"]), s
huge = [s for s in json.loads(sys.argv[1])["slices"] if any(f["path"] == "lib/huge.py" for f in s["files"])]
assert len(huge[0]["files"]) == 1' "$PLAN"
}

@test "binary files share one slice of their own" {
  printf '\000\001' >"$REPO/lib/blob.bin"
  printf '\000\002' >"$REPO/docs/pic.bin"
  commit binaries
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  plan
  [ "$(slice_of lib/blob.bin)" = binary ]
  [ "$(slice_of docs/pic.bin)" = binary ]
  [ "$(slice_of lib/alpha.py)" != binary ]
}

@test "a deleted file joins the slice of its replacement, and a rename keeps its old path" {
  git -C "$REPO" rm -q lib/alpha.py
  write app/alpha.rb 40
  git -C "$REPO" mv docs/guide.md docs/manual.md
  commit move
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  plan
  [ "$(slice_of lib/alpha.py)" = "$(slice_of app/alpha.rb)" ]
  python3 -c 'import json,sys
f = [f for s in json.loads(sys.argv[1])["slices"] for f in s["files"] if f["path"] == "docs/manual.md"][0]
assert f["old"] == "docs/guide.md", f' "$PLAN"
}

@test "tree state hashes each untracked file by path, mode and content" {
  echo one >"$REPO/loose.txt"
  sweep tree
  first=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["untracked"]["loose.txt"])' "$output")
  chmod +x "$REPO/loose.txt"
  sweep tree
  moded=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["untracked"]["loose.txt"])' "$output")
  echo two >"$REPO/loose.txt"
  chmod -x "$REPO/loose.txt"
  sweep tree
  changed=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["untracked"]["loose.txt"])' "$output")
  [ "$first" != "$moded" ]
  [ "$first" != "$changed" ]
  [ "$moded" != "$changed" ]
  mv "$REPO/loose.txt" "$REPO/renamed.txt"
  echo one >"$REPO/renamed.txt"
  sweep tree
  python3 -c 'import json,sys; t=json.loads(sys.argv[1]); assert list(t["untracked"]) == ["renamed.txt"], t' "$output"
}

@test "a run starts two sweep agents per slice, one PR-text agent and the validators, and writes a record that passes CI attestation" {
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  [ "$(calls sweep-comments)" -eq 2 ]
  [ "$(calls sweep-footprint)" -eq 2 ]
  [ "$(calls pr-text)" -eq 1 ]
  [ "$(calls validator)" -eq 1 ]
  [ "$(field 'r["sweep_agents"]')" -eq 5 ]
  [ "$(field 'len(set(r["sweep_agent_ids"]))')" -eq 5 ]
  [ "$(field 'r["findings"]')" -eq 4 ]
  [ "$(field 'r["model"]')" = gpt-test ]
  [ "$(field 'r["runtime"]')" = codex ]
  [ "$(field 'r["kind"]')" = full ]
  [ "$(field 'r["base"]')" = "$BASE_SHA" ]
  [ "$(field 'r["open_fix"]')" -eq 4 ]
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --exact --no-transcripts
  [ "$status" -eq 0 ]
}

@test "a real orch-sweep record with findings passes transcript verification" {
  export CODEX_HOME="$TMP/codex"
  FAKE_FINDINGS=1 FAKE_PERSIST=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --exact --session worker-session
  [ "$status" -eq 0 ]
}

@test "a forged orch-sweep validator id cannot attest itself without a transcript" {
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
p=sys.argv[1]
r=json.load(open(p)); r["validator_ids"]=["forged"]
open(p,"w").write(json.dumps(r))' "$TMP/record.json"
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --exact --session worker-session
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'validator forged is no supported Codex subagent transcript of session'* ]]
}

@test "codex agents run in a read-only sandbox with the schema" {
  run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
for line in open(sys.argv[1]):
    call = json.loads(line)
    argv = call["argv"]
    assert argv[:3] == ["exec", "-m", "gpt-test"], argv
    assert argv[argv.index("-s") + 1] == "read-only", argv
    assert "--output-schema" in argv, argv
    assert "--ephemeral" not in argv, argv' "$TMP/agent.calls"
}

@test "claude agents run headless with no write tool and the worker tier" {
  run_sweep --no-comment --runtime claude
  [ "$status" -eq 0 ]
  [ "$(field 'r["model"]')" = sonnet ]
  python3 -c 'import json,sys
for line in open(sys.argv[1]):
    call = json.loads(line)
    argv = call["argv"]
    assert argv[:3] == ["-p", "--model", "sonnet"], argv
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk", argv
    assert argv[argv.index("--setting-sources") + 1] == "user", argv
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob", argv
    assert not any("Bash" in a for a in argv), argv
    assert not argv[argv.index("--add-dir") + 1].startswith(sys.argv[2]), argv
    assert argv[-4:] == ["--disallowedTools", "Edit", "Write", "NotebookEdit"], argv
    assert "--no-session-persistence" not in argv, argv
    assert not any(a.startswith(("Edit", "Write")) for a in argv[argv.index("--allowedTools"):-4]), argv' "$TMP/agent.calls" "$REPO"
}

@test "a text file that is not UTF-8 reaches the agents byte for byte" {
  printf 'caf\351 latin-1\n' >"$REPO/lib/latin.txt"
  commit latin
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  run_sweep --no-comment
  [ "$status" -eq 0 ]
  LC_ALL=C grep -q "^+caf$(printf '\351') latin-1$" "$TMP"/prompts/pr-text.*.diff
}

@test "a file named like a pathspec puts only itself in its slice diff" {
  write '*.py' 2
  commit glob
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  run_sweep --no-comment
  [ "$status" -eq 0 ]
  diff=$(grep -l '^+\*\.py line 1$' "$TMP"/prompts/sweep-comments.*.diff)
  [ -n "$diff" ]
  run ! grep -q 'lib/alpha.py' "$diff"
}

@test "every agent reads its diff from a file outside the checkout, removed after the run" {
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  for role in sweep-comments sweep-footprint pr-text validator; do
    ls "$TMP"/prompts/"$role".*.diff >/dev/null
  done
  grep -l '^+lib/alpha.py line 20$' "$TMP"/prompts/sweep-comments.*.diff >/dev/null
  grep -l '^+tests/alpha.bats line 5$' "$TMP"/prompts/pr-text.*.diff >/dev/null
  folder=$(sed -n 's/.* is in \(.*\)\/pr\.diff[;.].*/\1/p' "$TMP"/prompts/pr-text.* | head -1)
  [ -n "$folder" ]
  [[ "$folder" != "$REPO"* ]]
  [ ! -e "$folder" ]
  run ! grep -q 'with git diff' "$TMP"/prompts/sweep-comments.[0-9]*[0-9]
}

@test "the codex model falls back to the smart model" {
  ORCH_CODEX_WORKER_MODEL="" ORCH_CODEX_SMART_MODEL=gpt-smart run_sweep --no-comment
  [ "$status" -eq 0 ]
  [ "$(field 'r["model"]')" = gpt-smart ]
}

@test "no more agents run at once than the concurrency cap" {
  for n in 1 2 3 4 5 6; do write "f$n/x.py" 5; done
  commit many
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  FAKE_SLEEP=0.4 run_sweep --no-comment --concurrency 3
  [ "$status" -eq 0 ]
  [ "$(sort -n "$TMP/live.max" | tail -1)" -le 3 ]
  [ "$(sort -n "$TMP/live.max" | tail -1)" -ge 2 ]
}

@test "concurrency above eight stops before any agent starts" {
  run_sweep --no-comment --concurrency 9
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: --concurrency must be at most 8" ]
  [ ! -e "$TMP/agent.calls" ]
}

@test "more than 25 slices stops before any agent starts by default" {
  for n in $(seq 1 26); do write "d$n/x.py" 5; done
  commit wide
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  run_sweep --no-comment
  [ "$status" -eq 3 ]
  [[ "$stderr" == "ERROR: 28 slices; the limit is 25; split the PR or set --max-slices (at most 50)" ]]
  [ ! -e "$TMP/agent.calls" ]
}

@test "--max-slices 26 runs a 26-slice plan, and its record passes the gate" {
  for n in $(seq 1 24); do write "d$n/x.py" 5; done
  commit wide
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  printf %s "$HEAD_SHA" >"$TMP/pr_head"
  run_sweep --max-slices 26
  [ "$status" -eq 0 ]
  [ "$(field 'r["slices"]')" = 26 ]
  as_comment
  gate
  [ "$status" -eq 0 ]
}

@test "--max-slices 50 runs a 50-slice plan" {
  for n in $(seq 1 48); do write "d$n/x.py" 1; done
  commit wide
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  run_sweep --no-comment --max-slices 50 --concurrency 8
  [ "$status" -eq 0 ]
  [ "$(field 'r["slices"]')" = 50 ]
}

@test "a 51-slice plan with --max-slices 50 stops before any agent starts" {
  for n in $(seq 1 49); do write "d$n/x.py" 1; done
  commit wide
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  run_sweep --no-comment --max-slices 50
  [ "$status" -eq 3 ]
  [[ "$stderr" == "ERROR: 51 slices; the limit is 50; "* ]]
  [ ! -e "$TMP/agent.calls" ]
}

@test "--max-slices outside 1 to 50 is a usage error" {
  for n in 0 51; do
    run_sweep --no-comment --max-slices "$n"
    [ "$status" -eq 1 ]
    [ "$stderr" = "ERROR: --max-slices must be from 1 to 50" ]
  done
  run_sweep --no-comment --max-slices 2.5
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"--max-slices"*"invalid int value"* ]]
  [ ! -e "$TMP/agent.calls" ]
}

@test "a dirty tree stops before any agent starts" {
  echo dirty >>"$REPO/lib/alpha.py"
  run_sweep --no-comment
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: the tree is not clean"* ]]
  [ ! -e "$TMP/agent.calls" ]
}

@test "a head that is not the checkout's HEAD stops" {
  sweep run --pr "$PR" --head "$BASE_SHA" --base-ref main --no-comment
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: HEAD is $HEAD_SHA, not $BASE_SHA" ]]
}

@test "an agent that writes to the tree fails the run with no record" {
  FAKE_WRITE=sweep-footprint FAKE_WRITE_PATH=lib/alpha.py run_sweep
  [ "$status" -eq 2 ]
  [[ "$stderr" == "ERROR: the tree changed while the agents ran (sweep agents): status, diff"* ]]
  [ ! -e "$TMP/record.json" ]
  [ ! -e "$TMP/posted.json" ]
}

@test "an agent that adds an untracked file fails the run" {
  FAKE_WRITE=pr-text FAKE_WRITE_PATH=new.txt run_sweep --no-comment
  [ "$status" -eq 2 ]
}

@test "a validator that writes to the tree fails the run" {
  FAKE_FINDINGS=1 FAKE_WRITE=validator FAKE_WRITE_PATH=lib/alpha.py run_sweep --no-comment
  [ "$status" -eq 2 ]
}

@test "an agent that times out is retried once, then the run fails with no record" {
  FAKE_HANG=pr-text run_sweep --no-comment --agent-timeout 1
  [ "$status" -eq 4 ]
  [ "$(calls pr-text)" -eq 2 ]
  [[ "$stderr" == *"pr-text"*"timed out"* ]]
  [ ! -e "$TMP/record.json" ]
}

@test "a first sweep-agent failure starts no later jobs at concurrency one" {
  FAKE_FAIL=sweep-comments run_sweep --no-comment --concurrency 1
  [ "$status" -eq 4 ]
  [ "$(calls sweep-comments)" -eq 2 ]
  [ "$(calls sweep-footprint)" -eq 0 ]
  [ "$(calls pr-text)" -eq 0 ]
}

@test "a validator that leaves a finding without a verdict fails the run" {
  FAKE_FINDINGS=1 FAKE_DROP_ID=F2 run_sweep --no-comment
  [ "$status" -eq 4 ]
  [[ "$stderr" == *"no verdict for F2"* ]]
}

@test "an invalid finding from an agent fails the run" {
  FAKE_FINDINGS=1 FAKE_BAD_FINDING=sweep-comments run_sweep --no-comment --concurrency 1
  [ "$status" -eq 4 ]
  [[ "$stderr" == *'finding has an empty field or negative line'* ]]
}

@test "one validator per 40 findings" {
  FAKE_FINDINGS=21 run_sweep --no-comment
  [ "$status" -eq 0 ]
  [ "$(field 'r["findings"]')" -eq 84 ]
  [ "$(calls validator)" -eq 3 ]
  [ "$(field 'len(r["validator_ids"])')" -eq 3 ]
}

@test "nits and dropped findings are not open fixes" {
  FAKE_FINDINGS=1 FAKE_CLASS=nit run_sweep --no-comment
  [ "$status" -eq 0 ]
  [ "$(field 'r["open_fix"]')" -eq 0 ]
  [ "$(field 'len(r["items"])')" -eq 4 ]
  FAKE_FINDINGS=1 FAKE_VERDICT=FALSE run_sweep --no-comment
  [ "$(field 'len(r["items"])')" -eq 0 ]
  [ "$(field 'len(r["dropped"])')" -eq 4 ]
  [ "$(field 'r["dropped"][0]["verdict"]')" = FALSE ]
  [ "$(field 'r["verdicts"]["FALSE"]')" -eq 4 ]
}

@test "the comment names the full head and carries the record" {
  FAKE_FINDINGS=1 run_sweep
  [ "$status" -eq 0 ]
  python3 -c 'import json,re,sys
body = json.load(open(sys.argv[1]))["body"]
record = json.load(open(sys.argv[2]))
assert body.startswith("<!-- orch-sweep v1 -->"), body
assert sys.argv[3] in body
block = re.search(r"<!-- orch-sweep-record\n(.*?)\n-->", body, re.S).group(1)
assert json.loads(block) == record
assert "```json" not in body
assert body.rstrip().endswith("*(Generated using Codex)*"), body
assert "**Kept**" in body and "| fix |" in body
assert "<details>" not in body' "$TMP/posted.json" "$TMP/record.json" "$HEAD_SHA"
  [ -f "$XDG_CACHE_HOME/review-prs/sweeps/acme/app/7/$HEAD_SHA.json" ]
}

@test "the hidden comment record round-trips comment-ending finding text" {
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,re,sys
sys.path.insert(0, sys.argv[1])
import sweep_run
record = json.load(open(sys.argv[2]))
record["items"][0]["summary"] = "finding --> --!> stays intact"
body = sweep_run.comment_body(record)
block = re.search(r"<!-- orch-sweep-record\n(.*?)\n-->", body, re.S).group(1)
assert "-->" not in block and "--!>" not in block
assert json.loads(block) == record
assert json.loads(block)["items"][0]["summary"] == "finding --> --!> stays intact"' "$ROOT/lib" "$TMP/record.json"
}

@test "a record too big for a plain comment is posted compressed and the gate reads it back" {
  FAKE_FINDINGS=1 run_sweep
  [ "$status" -eq 0 ]
  python3 -c 'import json,os,sys
sys.path.insert(0, sys.argv[1])
import sweep_record, sweep_run
posted = os.path.join(sys.argv[2], "posted.json")
record = sweep_record.comment_record(json.load(open(posted))["body"])
for item in record["items"]:
    item.update({"class": "nit", "reason": "long -- reason " * 5000})
record["open_fix"] = 0
body = sweep_run.fitting_body(record)
assert len(body) <= sweep_run.COMMENT_LIMIT and "<!-- orch-sweep-record-z\n" in body, len(body)
assert "<!-- orch-sweep-record\n" not in body and "Tables left out" in body, body
assert sweep_record.comment_record(body) == record
assert sweep_run.sweep_outcomes(body) is not None
json.dump({"body": body}, open(posted, "w"))' "$ROOT/lib" "$TMP"
  as_comment
  gate
  [ "$status" -eq 0 ]
  [[ "$output" == *"RECORD_COMMENT 1"* ]]
}

@test "a corrupt, truncated or oversized compressed record yields no record" {
  PATH="/opt/homebrew/bin:$PATH" python3 -c 'import base64,json,sys,zlib
sys.path.insert(0, sys.argv[1])
import sweep_record
def read(packed):
    return sweep_record.comment_record(f"<!-- orch-sweep v1 -->\n<!-- orch-sweep-record-z\n{packed}\n-->")
def pack(data):
    return base64.b64encode(data).decode()
record = {"tool": "orch-sweep"}
payload = json.dumps(record).encode()
stream = zlib.compress(payload, 9)
assert read(pack(stream)) == record
fill = sweep_record.RECORD_LIMIT - len(payload)
assert read(pack(zlib.compress(payload + b" " * fill))) == record
for bad in ("not base64!", pack(payload), pack(stream[:-4]), pack(stream + b"x"), pack(zlib.compress(b"\xff")), pack(zlib.compress(b"[" * 100000)), pack(zlib.compress(payload + b" " * (fill + 1)))):
    assert read(bad) is None, bad[:80]' "$ROOT/lib"
}

@test "no compressed record is posted that readers would reject as too large" {
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
sys.path.insert(0, sys.argv[1])
import sweep_record, sweep_run
record = json.load(open(sys.argv[2]))
record["items"][0]["reason"] = "long " * 20000
size = len(json.dumps(record, separators=(",", ":")))
sweep_record.RECORD_LIMIT = size
assert sweep_record.comment_record(sweep_run.fitting_body(record)) == record
sweep_record.RECORD_LIMIT = size - 1
try:
    sweep_run.fitting_body(record)
except sweep_run.Failure as failure:
    assert f"needs {size} bytes" in str(failure), failure
else:
    raise AssertionError("posted an unreadable record")' "$ROOT/lib" "$TMP/record.json"
}

@test "the sweep history reads only the latest sweep comments, oldest first" {
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
sys.path.insert(0, sys.argv[1])
import sweep_run
record = json.load(open(sys.argv[2]))
def sweep(n):
    item = dict(record["items"][0], summary=f"outcome-{n}")
    body = sweep_run.comment_body(dict(record, items=[item], dropped=[]))
    return {"body": body, "author_association": "OWNER", "user": {"login": "me"}}
others = [{"body": f"plain-{n}", "user": {"login": "x"}} for n in (1, 2)]
sweep_run.HISTORY_SWEEPS = 2
text = sweep_run.context({"title": "t", "body": ""}, [others[0], sweep(1), sweep(2), others[1], sweep(3)], [], [])
assert "outcome-1" not in text and "orch-sweep" not in text, text
assert text.index("outcome-2") < text.index("outcome-3"), text
assert text.index("plain-1") < text.index("plain-2"), text' "$ROOT/lib" "$TMP/record.json"
}

@test "malformed sweep comments stay ordinary comments and leave the sweep history window alone" {
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
sys.path.insert(0, sys.argv[1])
import sweep_run
record = json.load(open(sys.argv[2]))
def sweep(n):
    item = dict(record["items"][0], summary=f"outcome-{n}")
    body = sweep_run.comment_body(dict(record, items=[item], dropped=[]))
    return {"body": body, "author_association": "OWNER", "user": {"login": "me"}}
def broken(n):
    return dict(sweep(0), body=f"{sweep_run.MARKER}\nbroken-{n}")
sweep_run.HISTORY_SWEEPS = 2
text = sweep_run.context({"title": "t", "body": ""}, [broken(1), sweep(1), sweep(2), broken(2), broken(3)], [], [])
assert "outcome-1" in text and "outcome-2" in text, text
assert all(f"broken-{n}" in text for n in (1, 2, 3)), text' "$ROOT/lib" "$TMP/record.json"
}

@test "compressed sweep records share one byte budget in the sweep history" {
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
sys.path.insert(0, sys.argv[1])
import sweep_record, sweep_run
record = json.load(open(sys.argv[2]))
def sweep(n, pad):
    item = dict(record["items"][0], summary=f"outcome-{n}", reason="x" * pad)
    body = sweep_run.comment_body(dict(record, items=[item], dropped=[]), (), None, True)
    return {"body": body, "author_association": "OWNER", "user": {"login": "me"}}
big = sweep_record.RECORD_LIMIT - 10000
comments = [sweep(1, 10), sweep(2, big), sweep(3, big), sweep(4, big)]
assert all(len(c["body"]) < sweep_run.COMMENT_LIMIT for c in comments)
assert all(sweep_record.comment_record(c["body"]) for c in comments)
text = sweep_run.context({"title": "t", "body": ""}, comments, [], [])
assert "outcome-4" in text and "outcome-3" in text, text[:2000]
assert "outcome-2" not in text and "outcome-1" not in text, text[:2000]
assert "orch-sweep" not in text, text[:2000]' "$ROOT/lib" "$TMP/record.json"
}

@test "both record readers accept visible legacy and hidden comment records" {
  PATH="/opt/homebrew/bin:$PATH" python3 -c 'import json,sys
sys.path.insert(0, sys.argv[1])
import sweep_record, sweep_run
record = {"tool": "orch-sweep", "items": [], "dropped": []}
payload = json.dumps(record)
for body in (f"<!-- orch-sweep v1 -->\n```json\n{payload}\n```", f"<!-- orch-sweep v1 -->\n<!-- orch-sweep-record\n{payload}\n-->"):
    assert sweep_record.comment_record(body) == record
    assert sweep_run.sweep_outcomes(body) == []' "$ROOT/lib"
}

@test "the isolated posting helper imports only the trusted library" {
  printf 'raise RuntimeError("checkout import")\n' >"$REPO/subprocess.py"
  PATH="/opt/homebrew/bin:$PATH" run --separate-stderr python3 -I "$ROOT/lib/github_write_isolated.py" --help
  [ "$status" -eq 0 ]
  [[ "$output" == usage:* ]]
  [[ "$stderr" != *"ModuleNotFoundError: No module named 'github_poll'"* ]]
  [[ "$stderr" != *"checkout import"* ]]
}

@test "runner Git commands ignore checkout hooks, filters, config includes, fsmonitor and textconv" {
  marker="$TMP/git-side-effect"
  mkdir -p "$REPO/hooks"
  printf '#!/bin/sh\nprintf hook >>"%s"\n' "$marker" >"$REPO/hooks/post-index-change"
  chmod +x "$REPO/hooks/post-index-change"
  printf '#!/bin/sh\nprintf filter >>"%s"\ncat\n' "$marker" >"$TMP/filter"
  chmod +x "$TMP/filter"
  printf '#!/bin/sh\nprintf textconv >>"%s"\ncat "$1"\n' "$marker" >"$TMP/textconv"
  chmod +x "$TMP/textconv"
  printf '*.txt filter=evil diff=evil\n' >"$REPO/.gitattributes"
  write lib/probe.txt 1
  commit hostile-git-config
  git -C "$REPO" config core.hooksPath hooks
  git -C "$REPO" config core.fsmonitor "$TMP/filter"
  git -C "$REPO" config filter.evil.clean "$TMP/filter"
  git -C "$REPO" config diff.evil.textconv "$TMP/textconv"
  printf '[core]\nfsmonitor = %s\n' "$TMP/filter" >"$TMP/included.gitconfig"
  git -C "$REPO" config include.path "$TMP/included.gitconfig"
  rm -f "$marker"
  touch "$REPO/lib/probe.txt"
  cd "$REPO"
  run --separate-stderr python3 -I "$ROOT/lib/sweep_run.py" tree
  [ "$status" -eq 0 ]
  [ ! -e "$marker" ]
  run python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import sweep_record
assert "core.fsmonitor=false" in sweep_record.GIT_CONFIG
assert any(v.startswith("core.hooksPath=") for v in sweep_record.GIT_CONFIG)
assert "core.attributesFile=/dev/null" in sweep_record.GIT_CONFIG' "$ROOT/lib"
  [ "$status" -eq 0 ]
}

@test "agents use an absolute executable and receive no interpreter injection variables" {
  PYTHONPATH=checkout PYTHONHOME=checkout NODE_OPTIONS=--require=checkout run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,os,sys
for line in open(sys.argv[1]):
    call=json.loads(line)
    assert os.path.isabs(call["executable"]), call
    assert all(value is None for value in call["injected"].values()), call' "$TMP/agent.calls"
}

@test "a checkout write immediately before record publication is rejected" {
  cd "$REPO"
  run --separate-stderr python3 -c 'import sys
sys.path.insert(0, sys.argv[1])
import sweep_run
real = sweep_run.compare
calls = 0
def late(before, when):
    global calls
    calls += 1
    if when == "record publication":
        open("lib/alpha.py", "a").write("late write\\n")
    return real(before, when)
sweep_run.compare = late
sys.exit(sweep_run.main(["orch-sweep", *sys.argv[2:]]))' "$ROOT/lib" run --pr "$PR" --head "$HEAD_SHA" --base-ref main --record "$TMP/late.json" --no-comment
  [ "$status" -eq 2 ]
  [[ "$stderr" == *"record publication"* ]]
  [ ! -e "$TMP/late.json" ]
}

@test "a run after a fix push sweeps the whole PR diff again" {
  run_sweep --no-comment
  write lib/delta.py 4
  commit fix
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  run_sweep --no-comment
  [ "$status" -eq 0 ]
  [ "$(field 'r["kind"]')" = full ]
  [ "$(field 'r["base"]')" = "$BASE_SHA" ]
  [ "$(field 'sorted(f["path"] for s in r["plan"] for f in s["files"])')" = "['docs/guide.md', 'lib/alpha.py', 'lib/delta.py', 'tests/alpha.bats']" ]
}

@test "a stopped run stops its running agents" {
  cd "$REPO"
  FAKE_SLEEP=30 "$ROOT/orch-sweep" run --pr "$PR" --head "$HEAD_SHA" --base-ref main --no-comment >/dev/null 2>&1 &
  pid=$!
  for _ in $(seq 100); do
    [ "$(find "$TMP/live" -type f 2>/dev/null | wc -l)" -ge 2 ] && break
    sleep 0.1
  done
  agents=$(ls "$TMP/live")
  [ -n "$agents" ]
  kill -TERM "$pid"
  code=0
  wait "$pid" || code=$?
  [ "$code" -eq 143 ]
  for agent in $agents; do
    ! kill -0 "$agent" 2>/dev/null
  done
}

# bats test_tags=macos
@test "a stopped run stops agents that ignore SIGTERM within the heavy-slot grace" {
  cd "$REPO"
  FAKE_IGNORE_TERM=1 FAKE_SLEEP=60 "$ROOT/orch-sweep" run --pr "$PR" --head "$HEAD_SHA" --base-ref main --no-comment >/dev/null 2>&1 &
  pid=$!
  for _ in $(seq 100); do
    [ "$(find "$TMP/live" -type f 2>/dev/null | wc -l)" -ge 2 ] && break
    sleep 0.1
  done
  agents=$(ls "$TMP/live")
  [ "$(echo "$agents" | wc -l)" -ge 2 ]
  start=$SECONDS
  kill -TERM "$pid"
  code=0
  wait "$pid" || code=$?
  elapsed=$((SECONDS - start))
  survived=$(for agent in $agents; do if kill -0 "$agent" 2>/dev/null; then echo "$agent"; fi; done)
  for agent in $survived; do
    kill -9 "$agent"
  done
  [ "$code" -eq 143 ]
  [ "$elapsed" -lt 10 ]
  [ -z "$survived" ]
}

@test "codex agents load no user or project config from the checkout" {
  run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
calls = [json.loads(line) for line in open(sys.argv[1])]
codex = [c["argv"] for c in calls if c["kind"] == "codex"]
assert codex, calls
for argv in codex:
    assert "--ignore-user-config" in argv, argv
    assert argv[argv.index("-c") + 1] == "project_doc_max_bytes=0", argv' "$TMP/agent.calls"
}

@test "the comment lists dropped findings in their own table" {
  FAKE_FINDINGS=1 FAKE_VERDICT=FALSE run_sweep
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
body = json.load(open(sys.argv[1]))["body"]
assert "<summary>Dropped (4)</summary>" in body and "**Kept**" not in body, body
assert body.count("| FALSE |") == 4, body' "$TMP/posted.json"
}

@test "the comment folds the dropped table and leaves the kept table open" {
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,re,sys
sys.path.insert(0, sys.argv[1])
import sweep_run
record = json.load(open(sys.argv[2]))
record["dropped"] = [dict(record["items"].pop(), verdict="FALSE")]
body = sweep_run.comment_body(record)
folded = re.findall(r"<details><summary>Dropped \(1\)</summary>\n\n(\|.*?\|)\n\n</details>\n", body, re.S)
assert len(folded) == 1 and "| FALSE |" in folded[0], body
assert body.index("**Kept**") < body.index("<details>"), body
assert body.count("<details>") == body.count("</details>") == 1, body
sweep_run.COMMENT_LIMIT = len(body) - 1
compact = sweep_run.fitting_body(record)
assert "</details>" in compact and len(compact) <= sweep_run.COMMENT_LIMIT, compact
assert "<!-- orch-sweep-record\n" in compact, compact
sweep_run.COMMENT_LIMIT = len(sweep_run.comment_body(record, indent=None, compressed=True)) - 1
cut = sweep_run.fitting_body(record)
assert "<!-- orch-sweep-record-z\n" in cut, cut
assert "**Kept**" in cut and "details>" not in cut and "<summary>" not in cut, cut
assert "Tables left out" in cut, cut' "$ROOT/lib" "$TMP/record.json"
}

@test "finding text with HTML stays text in its cell and keeps the fold intact" {
  FAKE_FINDINGS=1 FAKE_VERDICT=FALSE run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
sys.path.insert(0, sys.argv[1])
import sweep_run
record = json.load(open(sys.argv[2]))
record["dropped"] = record["dropped"][:1]
hostile = ["stray </details>", "&lt; `<b> & </details>`", "\\\\`x`</details>`", "[a](`)</details>`", "\\<i> \\| a|b <!--"]
record["dropped"][0].update(file="a`<|.py", line=3, summary=" ".join(hostile), reason="first\rsecond\n`__init__` `` a`b ``")
visible = sweep_run.comment_body(record).split("<!-- orch-sweep-record")[0]
table, end, after = visible.partition("|\n\n</details>\n")
assert end and "details>" not in after, visible
row = table.splitlines()[-1]
assert "<" not in row.replace("<code>", "").replace("</code>", ""), row
assert row.startswith("| " + record["dropped"][0]["id"] + " ") and row.count(" | ") == 6, row
assert "| <code>a&#96;&#60;&#124;&#46;py&#58;3</code> |" in row, row
assert "| stray &lt;/details> &amp;lt; <code>&#60;b&#62; &#38; &#60;&#47;details&#62;</code> " in row, row
assert "&#92;&lt;i> &#92;\\| a\\|b &lt;!--" in row and row.endswith("| first second <code>&#95;&#95;init&#95;&#95;</code> <code>a&#96;b</code> "), row
assert visible.count("\n</details>\n") == 1, visible' "$ROOT/lib" "$TMP/record.json"
}

@test "a record path inside the checkout stops before any agent starts" {
  sweep run --pr "$PR" --head "$HEAD_SHA" --base-ref main --no-comment --record "$REPO/lib/alpha.py"
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: --record "*"/repo/lib/alpha.py is inside the checkout"* ]]
  [ ! -e "$TMP/agent.calls" ]
  XDG_CACHE_HOME="$REPO/.cache" run_sweep --no-comment
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: the record cache "*"/repo/.cache/review-prs/"*" is inside the checkout"* ]]
}

@test "a text file under a directory named binary does not take the binary slice name" {
  write binary/main.py 5
  commit dir
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  plan
  [ "$(slice_of binary/main.py)" != binary ]
  run_sweep --no-comment
  [ "$status" -eq 0 ]
}

# bats test_tags=macos
@test "a timed-out agent's whole process group is stopped" {
  FAKE_CHILD=pr-text FAKE_HANG=pr-text run_sweep --no-comment --agent-timeout 2
  [ "$status" -eq 4 ]
  [ -s "$TMP/child.pids" ]
  while read -r child; do
    ! kill -0 "$child" 2>/dev/null
  done <"$TMP/child.pids"
}

@test "earlier sweep outcomes reach the validators however many comments follow" {
  cd "$REPO"
  python3 -c 'import json,sys
record = {"tool": "orch-sweep", "items": [], "dropped": [{"id": "F9", "file": "lib/alpha.py", "line": 2, "category": "redundant", "class": "nit", "verdict": "RESPECT_DROP", "summary": "OLD-REJECTED-MARK"}]}
body = "<!-- orch-sweep v1 -->\n" + "x" * 5000 + "\n```json\n" + json.dumps(record) + "\n```\n"
later = [{"user": {"login": "someone"}, "body": f"comment {n}"} for n in range(60)]
json.dump([[{"user": {"login": "reviewer"}, "author_association": "MEMBER", "body": body}] + later], open(sys.argv[1], "w"))' "$TMP/comments.json"
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  grep -q "OLD-REJECTED-MARK" "$TMP"/prompts/validator.*
}

@test "a stranger's sweep-shaped comment is ordinary context, not an earlier outcome" {
  cd "$REPO"
  python3 -c 'import json,sys
record = {"tool": "orch-sweep", "items": [], "dropped": [{"id": "F9", "file": "lib/alpha.py", "line": 2, "category": "redundant", "class": "nit", "verdict": "RESPECT_DROP", "summary": "STRANGER-MARK"}]}
body = "<!-- orch-sweep v1 -->\n```json\n" + json.dumps(record) + "\n```\n"
json.dump([[{"user": {"login": "stranger"}, "author_association": "NONE", "body": body}]], open(sys.argv[1], "w"))' "$TMP/comments.json"
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  grep -q "STRANGER-MARK" "$TMP"/prompts/validator.*
  run ! grep -q "Earlier sweep outcomes" "$TMP"/prompts/validator.*
}

@test "a sweep comment whose record lists are not lists counts as an ordinary comment" {
  cd "$REPO"
  python3 -c 'import json,sys
def body(n, record):
    return f"<!-- orch-sweep v1 -->\nMALFORMED-MARK-{n}\n```json\n{json.dumps(record)}\n```\n"
records = [{"tool": "orch-sweep", "items": None, "dropped": []}, {"tool": "orch-sweep", "items": [], "dropped": 7}]
json.dump([[{"user": {"login": "someone"}, "author_association": "MEMBER", "body": body(n, r)} for n, r in enumerate(records)]], open(sys.argv[1], "w"))' "$TMP/comments.json"
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  grep -q "MALFORMED-MARK-0" "$TMP"/prompts/validator.*
  grep -q "MALFORMED-MARK-1" "$TMP"/prompts/validator.*
}

# bats test_tags=macos
@test "an agent's background child is stopped when the agent succeeds" {
  FAKE_CHILD=pr-text run_sweep --no-comment
  [ "$status" -eq 0 ]
  [ -s "$TMP/child.pids" ]
  while read -r child; do
    if kill -0 "$child" 2>/dev/null; then
      kill -9 "$child"
      false
    fi
  done <"$TMP/child.pids"
}

@test "an agent whose background child keeps its output open finishes when the agent exits" {
  FAKE_PIPE_CHILD=pr-text run_sweep --no-comment --agent-timeout 20
  [ "$status" -eq 0 ]
  [ -s "$TMP/child.pids" ]
  while read -r child; do
    if kill -0 "$child" 2>/dev/null; then
      kill -9 "$child"
      false
    fi
  done <"$TMP/child.pids"
}

@test "an agent that answers after a few seconds succeeds" {
  FAKE_SLEEP=2.5 run_sweep --no-comment
  [ "$status" -eq 0 ]
}

@test "a gh that closes its output and keeps running times out" {
  printf '#!/usr/bin/env bash\nexec >&-\nsleep 1000\n' >"$TMP/bin/gh"
  run --separate-stderr python3 -c 'import signal, sys
sys.path.insert(0, sys.argv[1])
import sweep_run
signal.alarm(20)
sweep_run.GH_TIMEOUT = 2
try:
    sweep_run.gh("api", "x")
except sweep_run.Failure as error:
    print(error)' "$ROOT/lib"
  [ "$status" -eq 0 ]
  [ "$output" = "gh api x timed out after 2s" ]
}

# bats test_tags=macos
@test "a gh whose child keeps its output open times out and the child is stopped" {
  printf '#!/usr/bin/env bash\nsleep 1000 &\necho $! >"%s/gh-child.pid"\nsleep 1000\n' "$TMP" >"$TMP/bin/gh"
  run --separate-stderr python3 -c 'import signal, sys
sys.path.insert(0, sys.argv[1])
import sweep_run
signal.alarm(20)
sweep_run.GH_TIMEOUT = 2
try:
    sweep_run.gh("api", "x")
except sweep_run.Failure as error:
    print(error)' "$ROOT/lib"
  [ "$status" -eq 0 ]
  [ "$output" = "gh api x timed out after 2s" ]
  child=$(cat "$TMP/gh-child.pid")
  if kill -0 "$child" 2>/dev/null; then
    kill -9 "$child"
    false
  fi
}

gh_setsid_child() {
  cat >"$TMP/bin/gh" <<EOF
#!/usr/bin/env bash
python3 -c 'import os, sys, time
os.setsid()
open(sys.argv[1], "w").write(str(os.getpid()))
time.sleep(1000)' "$TMP/gh-child.pid" 2>/dev/null 3>&- 4>&- 5>&- &
$1
EOF
  chmod +x "$TMP/bin/gh"
  run --separate-stderr python3 -c 'import signal, sys, time
sys.path.insert(0, sys.argv[1])
import sweep_run
signal.alarm(10)
sweep_run.GH_TIMEOUT = 2
start = time.monotonic()
try:
    sweep_run.gh("api", "x")
except sweep_run.Failure as error:
    print(error, round(time.monotonic() - start) <= 3)' "$ROOT/lib"
  child=$(cat "$TMP/gh-child.pid")
  kill -9 "$child" 2>/dev/null || true
  [ "$status" -eq 0 ]
  [ "$output" = "gh api x timed out after 2s True" ]
}

@test "a gh whose child leaves its process group and keeps its output open times out" {
  gh_setsid_child "sleep 1000"
}

@test "a gh that exits at once while a child outside its group keeps its output open times out" {
  gh_setsid_child "exit 0"
}

@test "a gh that exits leaves no child behind" {
  printf '#!/usr/bin/env bash\nsleep 1000 >/dev/null 2>&1 &\necho $! >"%s/gh-child.pid"\necho ok\n' "$TMP" >"$TMP/bin/gh"
  run --separate-stderr python3 -c 'import sys
sys.path.insert(0, sys.argv[1])
import sweep_run
print(sweep_run.gh("api", "x").strip())' "$ROOT/lib"
  [ "$status" -eq 0 ]
  [ "$output" = ok ]
  child=$(cat "$TMP/gh-child.pid")
  if kill -0 "$child" 2>/dev/null; then
    kill -9 "$child"
    false
  fi
}

@test "a record that fails its own check writes no file and keeps the older record" {
  run_sweep --no-comment
  [ "$status" -eq 0 ]
  cache="$XDG_CACHE_HOME/review-prs/sweeps/acme/app/7"
  cp "$cache/$HEAD_SHA.json" "$TMP/older.json"
  cd "$REPO"
  run --separate-stderr python3 -c 'import sys
sys.path.insert(0, sys.argv[1])
import sweep_record, sweep_run
sweep_record.FIELDS += ("required_by_this_test",)
sys.exit(sweep_run.main(["orch-sweep", *sys.argv[2:]]))' "$ROOT/lib" run --pr "$PR" --head "$HEAD_SHA" --base-ref main --record "$TMP/new.json" --no-comment
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"the record fails its own check"*"missing field required_by_this_test"* ]]
  cmp "$cache/$HEAD_SHA.json" "$TMP/older.json"
  [ ! -e "$TMP/new.json" ]
  [ "$(find "$cache" -mindepth 1 -maxdepth 1 -exec basename {} \;)" = "$HEAD_SHA.json" ]
  [ -z "$(find "$TMP" -mindepth 1 -maxdepth 1 -name '.*')" ]
}

@test "a relative record path is relative to the directory the sweep starts in" {
  name=$(basename "$TMP")
  cd "$REPO/lib"
  run --separate-stderr "$ROOT/orch-sweep" run --pr "$PR" --head "$HEAD_SHA" --base-ref main --no-comment --record "../../$name/record.json"
  [ "$status" -eq 0 ]
  [ -s "$TMP/$name/record.json" ]
  [ ! -e "$TMP/record.json" ]
}

@test "no agent starts once the sweep deadline has passed" {
  cd "$REPO"
  run python3 -c 'import sys, time
sys.path.insert(0, sys.argv[1])
import sweep_run
plain = sweep_run.command
def slow(*args, **kwargs):
    time.sleep(0.3)
    return plain(*args, **kwargs)
sweep_run.command = slow
runner = sweep_run.Runner("codex", "gpt-test", 1, 900, time.monotonic() + 0.1, 0, sys.argv[2])
try:
    runner.once({"name": "j", "schema": {}, "prompt": "ROLE: pr-text\n", "check": lambda a: a})
    print("STARTED")
except sweep_run.AgentError as error:
    print(error)' "$ROOT/lib" "$TMP"
  [ "$output" = "j: the sweep passed its time limit" ]
  [ ! -e "$TMP/agent.calls" ]
}

@test "a sweep comment with a malformed finding counts as an ordinary comment" {
  cd "$REPO"
  python3 -c 'import json,sys
def body(n, record):
    return f"<!-- orch-sweep v1 -->\nMALFORMED-MARK-{n}\n```json\n{json.dumps(record)}\n```\n"
good = {"id": "F1", "file": "lib/a.py", "line": 3, "category": "comment", "class": "fix", "verdict": "FALSE", "summary": "s"}
records = [{"tool": "orch-sweep", "items": [7], "dropped": []}, {"tool": "orch-sweep", "items": [None], "dropped": []},
           {"tool": "orch-sweep", "items": ["bad"], "dropped": []}, {"tool": "orch-sweep", "items": [], "dropped": [{"id": "F2", "summary": "FABRICATED"}]},
           {"tool": "orch-sweep", "items": [], "dropped": [dict(good, verdict="MADE_UP")]}, {"tool": "orch-sweep", "items": [], "dropped": [dict(good, line="3")]}]
json.dump([[{"user": {"login": "someone"}, "author_association": "MEMBER", "body": body(n, r)} for n, r in enumerate(records)]], open(sys.argv[1], "w"))' "$TMP/comments.json"
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  for n in 0 1 2 3 4 5; do
    grep -q "MALFORMED-MARK-$n" "$TMP"/prompts/validator.*
  done
  run ! grep -q "Earlier sweep outcomes" "$TMP"/prompts/validator.*
}

@test "earlier sweep outcomes stay within one budget, each finding once, rejections first" {
  cd "$REPO"
  python3 -c 'import json,sys
def finding(n, verdict, cls="fix"):
    return {"id": f"F{n}", "file": "lib/a.py", "line": n, "category": "c", "class": cls, "verdict": verdict, "summary": f"S{n:04d}-" + "y" * 400}
comments = []
for round in range(10):
    kept = [finding(round * 100 + n, "CONFIRMED_NEW") for n in range(50)]
    rejected = [finding(5000 + round * 100 + n, "FALSE") for n in range(50)]
    record = {"tool": "orch-sweep", "items": kept, "dropped": rejected + [finding(9999, "RESPECT_DROP", "nit")]}
    comments.append({"author_association": "MEMBER", "user": {"login": "reviewer"}, "body": "<!-- orch-sweep v1 -->\n```json\n" + json.dumps(record) + "\n```\n"})
json.dump([comments], open(sys.argv[1], "w"))' "$TMP/comments.json"
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  prompt=$(printf '%s\n' "$TMP"/prompts/validator.[0-9]*[0-9] | head -1)
  [ "$(wc -c <"$prompt")" -lt 120000 ]
  [ "$(grep -c 'S9999-' "$prompt")" -eq 1 ]
  grep -q 'S5000-' "$prompt"
  grep -q 'earlier sweep outcomes left out' "$prompt"
}

@test "the earlier outcomes stay within the history limit, the left-out notice included" {
  cd "$REPO"
  run python3 -c 'import sys
sys.path.insert(0, sys.argv[1])
import sweep_run
f = {"id": "F1", "file": "a.py", "line": 1, "category": "c", "class": "fix", "verdict": "FALSE", "summary": "s"}
one = len(sweep_run.history([("r", [f])])) + 1
full = sweep_run.history([("r", [dict(f, line=n) for n in range(sweep_run.HISTORY_LIMIT // one + 10)])])
assert len(full) <= sweep_run.HISTORY_LIMIT, len(full)
assert "left out" in full.splitlines()[-1], full.splitlines()[-1]
print("ok")' "$ROOT/lib"
  [ "$output" = ok ]
}

@test "one oversized earlier finding neither pushes out the findings after it nor passes its field limits" {
  cd "$REPO"
  run python3 -c 'import sys
sys.path.insert(0, sys.argv[1])
import sweep_run
f = {"id": "F1", "file": "a.py", "line": 1, "category": "c", "class": "fix", "verdict": "FALSE", "summary": "s"}
h = sweep_run.history([("attacker", [dict(f, file="a" * 61000, category="c" * 61000)]), ("reviewer", [dict(f, id="F2", summary="IMPORTANT-REJECTION")])])
assert "IMPORTANT-REJECTION" in h, h[:300]
assert any(line.startswith("- attacker: aaa") for line in h.splitlines()), h[:300]
assert max(map(len, h.splitlines())) < 1000, max(map(len, h.splitlines()))
print("ok")' "$ROOT/lib"
  [ "$output" = ok ]
}

@test "an earlier finding that does not fit is skipped and a later one that fits is kept" {
  cd "$REPO"
  run python3 -c 'import sys
sys.path.insert(0, sys.argv[1])
import sweep_run
f = {"id": "F1", "file": "a.py", "line": 1, "category": "c", "class": "fix", "verdict": "FALSE", "summary": "s"}
one = len(sweep_run.history([("r", [dict(f, line=10000)])])) + 1
fill = [dict(f, line=10000 + n) for n in range((sweep_run.HISTORY_LIMIT - 300) // one)]
h = sweep_run.history([("r", fill + [dict(f, line=99999, summary="L" * 299), dict(f, line=99998, summary="SHORT-ONE")])])
lines = h.splitlines()
assert len(h) <= sweep_run.HISTORY_LIMIT, len(h)
assert "SHORT-ONE" in h, lines[-2:]
assert "LLLL" not in h
assert lines[-1].startswith("- 1 earlier sweep outcomes left out"), lines[-1]
print("ok")' "$ROOT/lib"
  [ "$output" = ok ]
}

@test "a GitHub read larger than the download limit stops with one error" {
  cd "$REPO"
  python3 -c 'import json,sys
big = [{"user": {"login": "someone"}, "body": "x" * 60000} for _ in range(600)]
json.dump([big], open(sys.argv[1], "w"))' "$TMP/comments.json"
  run_sweep --no-comment
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: gh api --paginate --slurp repos/acme/app/issues/7/comments printed more than 33554432 bytes"* ]]
  [ ! -e "$TMP/agent.calls" ]
}

@test "review summaries reach the validators" {
  cd "$REPO"
  echo '[[{"user": {"login": "copilot"}, "state": "COMMENTED", "body": "REVIEW-SUMMARY-REJECT: we rejected this"}, {"user": {"login": "x"}, "state": "APPROVED", "body": ""}]]' >"$TMP/reviews.json"
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  grep -q "Review by copilot (COMMENTED):" "$TMP"/prompts/validator.*
  grep -q "REVIEW-SUMMARY-REJECT" "$TMP"/prompts/validator.*
}

@test "a changed path that is not UTF-8 stops with one error" {
  blob=$(echo x | git -C "$REPO" hash-object -w --stdin)
  tree=$( (git -C "$REPO" ls-tree -z HEAD; printf '100644 blob %s\t\377.txt\0' "$blob") | git -C "$REPO" mktree -z)
  HEAD_SHA=$(git -C "$REPO" commit-tree "$tree" -p HEAD -m bad)
  plan_run() { sweep plan --base "$BASE_SHA" --head "$HEAD_SHA"; }
  plan_run
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: git diff printed a path that is not UTF-8"* ]]
  [[ "$stderr" != *Traceback* ]]
}

@test "a large sweep still posts one comment under the size limit that carries the whole record" {
  FAKE_FINDINGS=25 FAKE_PAD=300 run_sweep
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
sys.path.insert(0, sys.argv[3])
import sweep_record
body = json.load(open(sys.argv[1]))["body"]
assert len(body) <= 65536, len(body)
assert sweep_record.comment_record(body) == json.load(open(sys.argv[2]))' "$TMP/posted.json" "$TMP/record.json" "$ROOT/lib"
}

@test "a record too large for one comment fails before posting and keeps the record" {
  FAKE_FINDINGS=40 FAKE_NOISE=750 run_sweep
  [ "$status" -eq 5 ]
  [[ "$stderr" == "ERROR: the sweep comment needs"*"characters; GitHub allows 65536"* ]]
  [ ! -e "$TMP/posted.json" ]
  [ -s "$TMP/record.json" ]
}

@test "standalone validator evidence binds initial prompt, worker, nonce, age and recorded answers for both runtimes" {
  for runtime in codex claude; do
    export CODEX_HOME="$TMP/codex" CLAUDE_CONFIG_DIR="$TMP/claude"
    FAKE_FINDINGS=1 FAKE_PERSIST=1 run_sweep --no-comment --runtime "$runtime"
    [ "$status" -eq 0 ]
    cp "$TMP/record.json" "$TMP/original.json"
    run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
    [ "$status" -eq 0 ]
    for mutation in worker nonce head later old verdict class reason omitted file line category summary envelope added; do
      cp "$TMP/original.json" "$TMP/record.json"
      python3 -c 'import json,os,pathlib,sys
r=json.load(open(sys.argv[1])); mode=sys.argv[2]; runtime=sys.argv[3]
id=r["validator_ids"][0]
root=pathlib.Path(os.environ["CODEX_HOME"] if runtime=="codex" else os.environ["CLAUDE_CONFIG_DIR"])
p=next(root.rglob(("rollout-"+id if runtime=="codex" else id)+".jsonl"))
backup=p.with_suffix(".backup")
if not backup.exists(): backup.write_bytes(p.read_bytes())
p.write_bytes(backup.read_bytes())
rows=[json.loads(l) for l in p.read_text().splitlines()]
if mode=="worker":
 p.write_text(p.read_text().replace("worker-session", "other-worker-session"))
elif mode=="nonce":
 r["run_nonce"]="0"*32
elif mode=="head":
 p.write_text(p.read_text().replace(r["head"],"a"*40))
elif mode=="later":
 user=next(x for x in rows if "ROLE: validator" in json.dumps(x) and (x.get("type")=="user" or (x.get("type")=="response_item" and x["payload"].get("role")=="user")))
 rows.remove(user)
 if runtime=="codex": rows.insert(1,{"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"ordinary question"}]}})
 else: rows.insert(0,{"type":"user","sessionId":id,"message":{"role":"user","content":"ordinary question"}})
 rows.append(user); p.write_text("\n".join(map(json.dumps,rows))+"\n")
elif mode=="old": os.utime(p,(1,1))
elif mode=="envelope":
 fake={"role":"user","content":[{"type":"input_text" if runtime=="codex" else "text","text":"# AGENTS.md instructions\n<environment_context>ordinary question</environment_context>"}]}
 row={"type":"response_item","payload":dict(fake,type="message")} if runtime=="codex" else {"type":"user","sessionId":id,"message":fake}
 rows.insert(1 if runtime=="codex" else 0,row);p.write_text("\n".join(map(json.dumps,rows))+"\n")
else:
 # Verdict mutations keep the record internally consistent.
 f=r["items"][0]
 if mode=="verdict":
  r["items"].remove(f); r["dropped"].append(f)
  r["verdicts"][f["verdict"]]-=1; f["verdict"]="FALSE"; r["verdicts"]["FALSE"]+=1; r["open_fix"]-=1
 elif mode=="class": f["class"]="nit"; r["open_fix"]-=1
 elif mode=="reason": f["reason"]="invented justification"
 elif mode in ("file","category","summary"): f[mode]="unreviewed replacement"
 elif mode=="line": f["line"]+=1
 elif mode=="added":
  r["items"].append(dict(f,id="F9",summary="No validator reviewed this added finding"))
  r["findings"]+=1; r["verdicts"][f["verdict"]]+=1; r["open_fix"]+=1
 elif mode=="omitted":
  r["items"].remove(f); r["findings"]-=1; r["verdicts"][f["verdict"]]-=1; r["open_fix"]-=1
json.dump(r,open(sys.argv[1],"w"))' "$TMP/record.json" "$mutation" "$runtime"
      run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
      if [ "$status" -ne 1 ]; then echo "accepted $runtime $mutation"; return 1; fi
      if [ "$mutation" = added ]; then
        [[ "$stderr" == *'transcript verdict ids do not cover every record finding' ]]
      fi
    done
  done
}

@test "a run requires the live worker session unless explicitly using CI attestation" {
  FAKE_NO_SESSION=1 run_sweep --no-comment
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'worker session'* ]]
  [ ! -e "$TMP/agent.calls" ]
  FAKE_NO_SESSION=1 run_sweep --no-comment --no-transcripts
  [ "$status" -eq 0 ]
}

@test "a Gemini pane without a Herdr session can attest a Claude sweep" {
  local session
  session=$(python3 -c 'import hashlib,sys; print("agy-pane-" + hashlib.sha256(sys.argv[1].encode()).hexdigest())' "$HERDR_PANE_ID")
  printf '{"result":{"agent":{"agent":"agy","pane_id":"%s"}}}\n' "$HERDR_PANE_ID" >"$TMP/herdr-agent.json"

  FAKE_FINDINGS=1 FAKE_PERSIST=1 run_sweep --runtime claude --no-comment
  [ "$status" -eq 0 ] || { printf '%s\n' "$stderr"; return 1; }
  [ "$(field 'r["runtime"]')" = claude ]
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --exact --session "$session"
  [ "$status" -eq 0 ] || { printf '%s\n' "$stderr"; return 1; }
}

@test "a pi pane can attest a Claude sweep with its path key" {
  local path=/sessions/worker.jsonl session
  session=$(python3 -c 'import hashlib,sys; print("pi-session-" + hashlib.sha256(sys.argv[1].encode()).hexdigest())' "$path")
  printf '{"result":{"agent":{"agent":"pi","pane_id":"%s","agent_session":{"kind":"path","value":"%s"}}}}\n' "$HERDR_PANE_ID" "$path" >"$TMP/herdr-agent.json"

  FAKE_FINDINGS=1 FAKE_PERSIST=1 run_sweep --runtime claude --no-comment
  [ "$status" -eq 0 ] || { printf '%s\n' "$stderr"; return 1; }
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --exact --session "$session"
  [ "$status" -eq 0 ] || { printf '%s\n' "$stderr"; return 1; }
}

@test "ORCH_HERDR_SESSION_TIMEOUT_S is how long the herdr session lookup may take" {
  cat >"$TMP/bin/herdr" <<'EOF'
#!/usr/bin/env bash
[ "$*" = 'agent get test-pane' ] || exit 1
sleep 2
echo '{"result":{"agent":{"agent_session":{"value":"worker-session"}}}}'
EOF
  chmod +x "$TMP/bin/herdr"
  ORCH_HERDR_SESSION_TIMEOUT_S=1 run_sweep --no-comment
  [ "$status" -eq 1 ] || { printf 'status=%s\n%s\n' "$status" "$stderr"; return 1; }
  [[ "$stderr" == *'timed out after 1 second'* ]] || { printf '%s\n' "$stderr"; return 1; }
  [ ! -e "$TMP/agent.calls" ]
  ORCH_HERDR_SESSION_TIMEOUT_S=120 run_sweep --no-comment
  [ "$status" -eq 0 ] || { printf 'status=%s\n%s\n' "$status" "$stderr"; return 1; }
}

@test "a bad ORCH_HERDR_SESSION_TIMEOUT_S stops the run even without transcripts" {
  ORCH_HERDR_SESSION_TIMEOUT_S=0 run_sweep --no-comment --no-transcripts
  [ "$status" -eq 1 ] || { printf 'status=%s\n%s\n' "$status" "$stderr"; return 1; }
  [[ "$stderr" == *'ORCH_HERDR_SESSION_TIMEOUT_S must be a positive integer'* ]] || { printf '%s\n' "$stderr"; return 1; }
  [ ! -e "$TMP/agent.calls" ]
  ORCH_HERDR_SESSION_TIMEOUT_S=abc run_sweep --no-comment --no-transcripts
  [ "$status" -eq 1 ] || { printf 'status=%s\n%s\n' "$status" "$stderr"; return 1; }
  [[ "$stderr" == *'ORCH_HERDR_SESSION_TIMEOUT_S must be a positive integer'* ]] || { printf '%s\n' "$stderr"; return 1; }
  [ ! -e "$TMP/agent.calls" ]
  ORCH_HERDR_SESSION_TIMEOUT_S=2147484 run_sweep --no-comment --no-transcripts
  [ "$status" -eq 1 ] || { printf 'status=%s\n%s\n' "$status" "$stderr"; return 1; }
  [[ "$stderr" == *'ORCH_HERDR_SESSION_TIMEOUT_S must be a positive integer of at most 86400'* ]] || { printf '%s\n' "$stderr"; return 1; }
  [ ! -e "$TMP/agent.calls" ]
}

@test "validator reasons survive the record comment and bounded outcome history" {
  FAKE_FINDINGS=1 FAKE_VERDICT=FALSE run_sweep
  [ "$status" -eq 0 ]
  [ "$(field 'r["dropped"][0]["reason"]')" = checked ]
  python3 -c 'import json,sys; sys.path.insert(0,sys.argv[1]); import sweep_run
r=json.load(open(sys.argv[2])); body=json.load(open(sys.argv[3]))["body"]
assert "| checked |" in body
h=sweep_run.history([("reviewer",r["dropped"])])
assert "reason: checked" in h
f=r["dropped"][0]
h=sweep_run.history([("reviewer",[dict(f,reason="a"*90000),dict(f,reason="different rationale")])])
assert "different rationale" in h and len(h)<=sweep_run.HISTORY_LIMIT' "$ROOT/lib" "$TMP/record.json" "$TMP/posted.json"
}

@test "even an empty script record requires a valid run nonce" {
  run_sweep --no-comment
  [ "$status" -eq 0 ]
  cp "$TMP/record.json" "$TMP/original.json"
  for nonce in missing invalid; do
    python3 -c 'import json,sys
r=json.load(open(sys.argv[1])); r.pop("run_nonce")
if sys.argv[3]=="invalid":r["run_nonce"]="bad"
json.dump(r,open(sys.argv[2],"w"))' "$TMP/original.json" "$TMP/record.json" "$nonce"
    run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --no-transcripts
    [ "$status" -eq 1 ]
    [[ "$stderr" == *'run_nonce'* ]]
  done
}

@test "a manual record cannot borrow a valid script validator" {
  export CODEX_HOME="$TMP/codex"
  FAKE_FINDINGS=1 FAKE_PERSIST=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
p=sys.argv[1];r=json.load(open(p));json.dump({k:r[k] for k in ("head","base","findings","validator_ids")},open(p,"w"))' "$TMP/record.json"
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'no supported Claude or Codex subagent'* ]]
}

@test "Claude StructuredOutput transcripts match the real persisted schema output" {
  FAKE_FINDINGS=1 FAKE_PERSIST=1 run_sweep --no-comment --runtime claude
  [ "$status" -eq 0 ]
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
  [ "$status" -eq 0 ]
  python3 -c 'import json,pathlib,sys
r=json.load(open(sys.argv[1]));id=r["validator_ids"][0]
p=next(pathlib.Path(sys.argv[2]).rglob(id+".jsonl"));rows=[json.loads(l) for l in p.read_text().splitlines()]
block=rows[-1]["message"]["content"][0]
assert block["name"]=="StructuredOutput" and block["type"]=="tool_use"
block["input"]["verdicts"][0]["reason"]="different reason"
p.write_text("\n".join(map(json.dumps,rows))+"\n")' "$TMP/record.json" "$CLAUDE_CONFIG_DIR"
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'differs from transcript'* ]]
}

@test "zero-finding script records verify every sweep agent initial binding and freshness" {
  for runtime in codex claude; do
    FAKE_PERSIST=1 run_sweep --no-comment --runtime "$runtime"
    [ "$status" -eq 0 ]
    run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
    [ "$status" -eq 0 ]
    for mutation in worker nonce head later old missing; do
      python3 -c 'import json,os,pathlib,sys
r=json.load(open(sys.argv[1]));mode=sys.argv[2];runtime=sys.argv[3]
id=r["sweep_agent_ids"][-1]
root=pathlib.Path(os.environ["CODEX_HOME"] if runtime=="codex" else os.environ["CLAUDE_CONFIG_DIR"])
p=next(root.rglob(("rollout-"+id if runtime=="codex" else id)+".jsonl"))
b=p.with_suffix(".backup")
if not b.exists():b.write_bytes(p.read_bytes())
p.write_bytes(b.read_bytes())
if mode=="worker":p.write_text(p.read_text().replace("worker-session","other-worker"))
elif mode=="nonce":p.write_text(p.read_text().replace(r["run_nonce"],"0"*32))
elif mode=="head":p.write_text(p.read_text().replace(r["head"],"a"*40))
elif mode=="old":os.utime(p,(1,1))
elif mode=="missing":p.unlink()
elif mode=="later":
 rows=[json.loads(l) for l in p.read_text().splitlines()]
 user=next(x for x in rows if "ROLE: pr-text" in json.dumps(x))
 rows.remove(user)
 m={"role":"user","content":"ordinary question"}
 first={"type":"response_item","payload":dict(m,type="message")} if runtime=="codex" else {"type":"user","sessionId":id,"message":m}
 rows.insert(1 if runtime=="codex" else 0,first);rows.append(user)
 p.write_text("\n".join(map(json.dumps,rows))+"\n")' "$TMP/record.json" "$mutation" "$runtime"
      run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
      if [ "$status" -ne 1 ]; then echo "accepted sweep $runtime $mutation"; return 1; fi
      [[ "$stderr" == *'sweep agent'* ]]
    done
  done
}

@test "a hand-written zero-finding record with invented sweep ids fails" {
  run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
p=sys.argv[1];r=json.load(open(p));r["sweep_agent_ids"]=["invented-"+str(n) for n in range(r["sweep_agents"])];json.dump(r,open(p,"w"))' "$TMP/record.json"
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'sweep agent invented-0'* ]]
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --no-transcripts
  [ "$status" -eq 0 ]
  [[ "$output" == *'attestation only'* ]]
}

@test "installed sweep documentation links the script and preserves the architect gate" {
  run python3 -c 'import pathlib,sys
root=pathlib.Path(sys.argv[1]);installer=(root/"docs/installer.md").read_text()
assert "| `orch-sweep` |" in installer and "sweep-script.md" in installer
row=next(l for l in installer.splitlines() if l.startswith("| `orch-sweep-record` |"));assert "--exact" in row
workers=(root/"docs/workers.md").read_text();assert "`orch-sweep`" in workers and "sweep-script.md" in workers
gate=next(l for l in (root/"skills/architect/references/acceptance-gate.md").read_text().splitlines() if l.startswith("Item 9. **Finalize commands"))
assert "script records are checked in full" in gate.lower()
assert "`/pr-defend` ran on the current head" in (root/"skills/architect/SKILL.md").read_text()' "$ROOT"
  [ "$status" -eq 0 ]
}

@test "listed validators cannot be skipped by deleting every recorded finding" {
  FAKE_FINDINGS=1 FAKE_PERSIST=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  cp "$TMP/record.json" "$TMP/original.json"
  for ids in kept removed; do
    python3 -c 'import json,sys
r=json.load(open(sys.argv[1]));r.update(findings=0,items=[],dropped=[],open_fix=0,verdicts={v:0 for v in r["verdicts"]})
if sys.argv[3]=="removed":r.update(validators=0,validator_ids=[])
json.dump(r,open(sys.argv[2],"w"))' "$TMP/original.json" "$TMP/record.json" "$ids"
    run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
    [ "$status" -eq 1 ]
    if [ "$ids" = kept ]; then
      [[ "$stderr" == *'transcript verdict ids do not match record findings'* ]]
    else
      [[ "$stderr" == *'sweep transcript has findings but record claims none'* ]]
    fi
  done
}

@test "ordinary PR comments quoting binding lines cannot invalidate genuine records" {
  python3 -c 'import json,sys
json.dump([[{"user":{"login":"stranger"},"body":"Quoted diagnostic:\nSweep binding: not even JSON\nSweep binding: {\"worker_session\":\"someone else\"}"}]],open(sys.argv[1],"w"))' "$TMP/comments.json"
  for runtime in codex claude; do
    FAKE_FINDINGS=1 FAKE_PERSIST=1 run_sweep --no-comment --runtime "$runtime"
    [ "$status" -eq 0 ]
    grep -q 'Sweep binding: not even JSON' "$TMP"/prompts/validator.[0-9]*
    run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
    [ "$status" -eq 0 ]
  done
}

@test "review prompts share the class rule and reserve no-context rules for sweep agents" {
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import pathlib,sys
root=pathlib.Path(sys.argv[1]);prompts=pathlib.Path(sys.argv[2])
pr=next(p for p in prompts.glob("pr-text.*") if p.suffix!=".diff").read_text()
sweep=next(p for p in prompts.glob("sweep-comments.*") if p.suffix!=".diff").read_text()
validator=next(p for p in prompts.glob("validator.*") if p.suffix!=".diff").read_text()
assert "Do not read any PR" not in pr
assert "No plan or ticket excuses" in sweep and "This skips the footprint" in sweep
assert "**Report only.**" in pr and "**Evidence.**" in pr
for prompt in (sweep, pr, validator):
    assert "Does this case really happen?" in prompt and "Block on unreadable code" in prompt
classes=(root/"skills/review-prs/references/finding-classes.txt").read_text().strip()
assert classes in validator and "redundant but not misleading" in classes' "$ROOT" "$TMP/prompts"
}

@test "big_repo adds the directory-scoped rg search rule to every agent prompt and omits it otherwise" {
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 - "$TMP/prompts" <<'PYTEST'
import pathlib, sys
prompts = pathlib.Path(sys.argv[1])
for role in ("sweep-comments", "sweep-footprint", "pr-text", "validator"):
    files = [p for p in prompts.glob(f"{role}.*") if p.suffix != ".diff"]
    assert files, role
    for path in files:
        text = path.read_text()
        assert "Big repo search" not in text, path.name
        assert "git cat-file" not in text, path.name
PYTEST

  rm -rf "$TMP/prompts"
  printf '[guard]\nbig_repo = true\n' >"$REPO/.orchestration.toml"
  commit big-repo
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  printf %s "$HEAD_SHA" >"$TMP/pr_head"
  FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 - "$TMP/prompts" <<'PYTEST'
import pathlib, sys
prompts = pathlib.Path(sys.argv[1])
for role in ("sweep-comments", "sweep-footprint", "pr-text", "validator"):
    files = [p for p in prompts.glob(f"{role}.*") if p.suffix != ".diff"]
    assert files, role
    for path in files:
        text = path.read_text()
        assert "Big repo search" in text, path.name
        assert "`rg` scoped to the directories the diff touches" in text, path.name
        assert "`git grep`" in text, path.name
        assert "`git cat-file`" in text, path.name
        assert "--batch-all-objects" in text, path.name
        assert "`git show <ref>:<path>`" in text, path.name
PYTEST

  rm -rf "$TMP/prompts"
  ORCH_BIG_REPO=0 FAKE_FINDINGS=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 - "$TMP/prompts" <<'PYTEST'
import pathlib, sys
prompts = pathlib.Path(sys.argv[1])
for role in ("sweep-comments", "sweep-footprint", "pr-text", "validator"):
    files = [p for p in prompts.glob(f"{role}.*") if p.suffix != ".diff"]
    assert files, role
    for path in files:
        assert "Big repo search" not in path.read_text(), path.name
PYTEST
}

@test "big_repo from the main checkout personal settings applies inside a detached worktree" {
  printf '[guard]\nbig_repo = true\n' >"$REPO/.orchestration.local.toml"
  printf '.orchestration.local.toml\n' >>"$REPO/.git/info/exclude"
  git -C "$REPO" worktree add -q --detach "$TMP/wt" "$HEAD_SHA"
  cd "$TMP/wt"
  FAKE_FINDINGS=1 run --separate-stderr "$ROOT/orch-sweep" run --pr "$PR" --head "$HEAD_SHA" --base-ref main --record "$TMP/record.json" --no-comment
  [ "$status" -eq 0 ]
  python3 - "$TMP/prompts" <<'PYTEST'
import pathlib, sys
prompts = pathlib.Path(sys.argv[1])
for role in ("sweep-comments", "sweep-footprint", "pr-text", "validator"):
    files = [p for p in prompts.glob(f"{role}.*") if p.suffix != ".diff"]
    assert files, role
    for path in files:
        text = path.read_text()
        assert "Big repo search" in text, path.name
        assert "`rg` scoped to the directories the diff touches" in text, path.name
PYTEST
}

@test "invalid repo settings stop the sweep before starting any agent" {
  printf '[guard]\nbig_repo = "yes"\n' >"$REPO/.orchestration.toml"
  commit bad-repo-config
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  printf %s "$HEAD_SHA" >"$TMP/pr_head"
  run_sweep --no-comment
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"ERROR: settings:"*"guard.big_repo"* ]]
  [ ! -e "$TMP/agent.calls" ]
}

@test "a signal during GitHub spawn registration stops the newly created child" {
  printf '#!/usr/bin/env bash\nsleep 30\n' >"$TMP/bin/gh"
  run --separate-stderr python3 -c 'import os,signal,subprocess,sys,time
from unittest.mock import patch
sys.path.insert(0,sys.argv[1]);import sweep_run
spawn=subprocess.Popen;created=[]
def interrupted(*args,**kwargs):
    child=spawn(*args,**kwargs);created.append(child)
    os.kill(os.getpid(),signal.SIGTERM)
    return child
runner=sweep_run.Runner("codex","unused",1,60,time.monotonic()+60,0,sys.argv[2])
previous=signal.signal(signal.SIGTERM,runner.stop_all)
try:
    with patch.object(subprocess,"Popen",side_effect=interrupted):
        try:sweep_run.gh("api","fixture")
        except SystemExit as error:assert error.code==143
    assert created and all(p.poll() is not None for p in created),"unregistered GitHub child survived"
finally:
    signal.signal(signal.SIGTERM,previous)
    sweep_run.stop(*created)' "$ROOT/lib" "$TMP"
  [ "$status" -eq 0 ]
}

@test "cancelling a sweep during posting stops the posting GitHub process" {
  python3 -c 'import pathlib,sys
p=pathlib.Path(sys.argv[1]);s=p.read_text().replace("    cat >\"$TMP/posted.json\"", "    echo $$ >\"$TMP/posting.pid\"\n    cat >\"$TMP/posted.json\"\n    sleep 2\n    touch \"$TMP/post-landed\"");p.write_text(s)' "$TMP/bin/gh"
  cd "$REPO"
  run --separate-stderr python3 -c 'import os,pathlib,signal,subprocess,sys,time
root,tmp,head,pr=sys.argv[1:];tmp=pathlib.Path(tmp)
proc=subprocess.Popen([root+"/orch-sweep","run","--pr",pr,"--head",head,"--base-ref","main","--record",str(tmp/"record.json")],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
try:
    end=time.monotonic()+20
    while not (tmp/"posting.pid").exists() and time.monotonic()<end and proc.poll() is None:time.sleep(.02)
    assert (tmp/"posting.pid").exists(),proc.communicate(timeout=2)
    proc.send_signal(signal.SIGTERM)
    proc.communicate(timeout=10)
    assert proc.returncode==143,proc.returncode
    time.sleep(2.2)
    assert not (tmp/"post-landed").exists(),"comment landed after cancellation"
finally:
    if proc.poll() is None:proc.kill();proc.wait()
    pidfile=tmp/"posting.pid"
    if pidfile.exists():
        try:os.kill(int(pidfile.read_text()),signal.SIGKILL)
        except ProcessLookupError:pass' "$ROOT" "$TMP" "$HEAD_SHA" "$PR"
  [ "$status" -eq 0 ]
}

@test "a record cannot omit an entire validator chunk without editing any transcript" {
  FAKE_FINDINGS=21 FAKE_PERSIST=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  cp "$TMP/record.json" "$TMP/original.json"
  for mutation in findings evidence; do
    python3 -c 'import json,pathlib,sys
r=json.load(open(sys.argv[1]));id=r["validator_ids"].pop(0)
t=next(pathlib.Path(sys.argv[3]).rglob("rollout-"+id+".jsonl"))
rows=[json.loads(l) for l in t.read_text().splitlines()]
brief=next(x["payload"]["content"][0]["text"] for x in rows if x.get("type")=="response_item" and x["payload"].get("role")=="user" and "ROLE: validator" in json.dumps(x))
ids={f["id"] for f in json.loads(brief.rsplit("\n--- Findings ---\n",1)[1])}
if sys.argv[4]=="findings":
    for bucket in ("items","dropped"):
        for f in list(r[bucket]):
            if f["id"] in ids:
                r[bucket].remove(f);r["findings"]-=1;r["verdicts"][f["verdict"]]-=1
r["validators"]-=1;r["open_fix"]=sum(f["class"]=="fix" for f in r["items"])
pathlib.Path(sys.argv[2]).write_text(json.dumps(r))' "$TMP/original.json" "$TMP/record.json" "$CODEX_HOME" "$mutation"
    run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
    [ "$status" -eq 1 ]
    if [ "$mutation" = findings ]; then
      [[ "$stderr" == *'sweep transcript findings do not match record findings'* ]]
    else
      [[ "$stderr" == *'transcript verdict ids do not cover every record finding'* ]]
    fi
  done
}

@test "persisted sweep answers must agree with the recorded findings" {
  for runtime in codex claude; do
    FAKE_FINDINGS=1 FAKE_PERSIST=1 run_sweep --no-comment --runtime "$runtime"
    [ "$status" -eq 0 ]
    for mutation in empty changed; do
      python3 -c 'import json,os,pathlib,sys
r=json.load(open(sys.argv[1]));runtime=sys.argv[2];mode=sys.argv[3];id=r["sweep_agent_ids"][0]
root=pathlib.Path(os.environ["CODEX_HOME"] if runtime=="codex" else os.environ["CLAUDE_CONFIG_DIR"])
p=next(root.rglob(("rollout-"+id if runtime=="codex" else id)+".jsonl"));b=p.with_suffix(".backup")
if not b.exists():b.write_bytes(p.read_bytes())
rows=[json.loads(l) for l in b.read_text().splitlines()]
if runtime=="codex":answer=json.loads(rows[-1]["payload"]["content"][0]["text"])
else:answer=rows[-1]["message"]["content"][0]["input"]
if mode=="empty":answer["findings"]=[]
else:answer["findings"][0]["summary"]="different sweep answer"
if runtime=="codex":rows[-1]["payload"]["content"][0]["text"]=json.dumps(answer)
p.write_text("\n".join(map(json.dumps,rows))+"\n")' "$TMP/record.json" "$runtime" "$mutation"
      run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
      [ "$status" -eq 1 ]
      [[ "$stderr" == *'sweep transcript findings do not match record findings'* ]]
    done
  done
}

@test "a record cannot shrink its sweep manifest to erase the PR-text finding" {
  FAKE_PR_FINDINGS=1 FAKE_PERSIST=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
p=sys.argv[1];r=json.load(open(p));assert r["findings"]>0
r["plan"]=r["plan"][:1];r["slices"]=1;r["sweep_agents"]=3;r["sweep_agent_ids"]=r["sweep_agent_ids"][:3]
r["items"]=[];r["dropped"]=[];r["findings"]=0;r["validators"]=0;r["validator_ids"]=[];r["open_fix"]=0
r["verdicts"]={k:0 for k in r["verdicts"]};json.dump(r,open(p,"w"))' "$TMP/record.json"
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'sweep job manifest'* ]]
}

@test "persisted sweep evidence binds the base and PR as well as the head" {
  prior_head=$HEAD_SHA
  write lib/alpha.py 21
  commit narrower
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  FAKE_PERSIST=1 run_sweep --no-comment --base-ref "$prior_head"
  [ "$status" -eq 0 ]
  cp "$TMP/record.json" "$TMP/original.json"
  for field in base pr; do
    python3 -c 'import json,sys
r=json.load(open(sys.argv[1]));r[sys.argv[3]]=sys.argv[4] if sys.argv[3]=="base" else "https://github.com/acme/app/pull/8"
json.dump(r,open(sys.argv[2],"w"))' "$TMP/original.json" "$TMP/record.json" "$field" "$BASE_SHA"
    run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
    [ "$status" -eq 1 ]
    [[ "$stderr" == *'initial user message must bind'* ]]
  done
}

@test "sweep job evidence may be reordered but cannot repeat a job index" {
  FAKE_PERSIST=1 run_sweep --no-comment
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys
p=sys.argv[1];r=json.load(open(p));r["sweep_agent_ids"].reverse();json.dump(r,open(p,"w"))' "$TMP/record.json"
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
  [ "$status" -eq 0 ]
  python3 -c 'import json,pathlib,sys
r=json.load(open(sys.argv[1]));id=r["sweep_agent_ids"][0]
p=next(pathlib.Path(sys.argv[2]).rglob("rollout-"+id+".jsonl"));rows=[json.loads(l) for l in p.read_text().splitlines()]
for row in rows:
    m=row.get("payload",{})
    if m.get("role")=="user" and m["content"][0]["text"].startswith("ROLE:"):
        text=m["content"][0]["text"];parts=text.split("\n",3);b=json.loads(parts[2].removeprefix("Sweep binding: "));b["sweep_index"]=0;parts[2]="Sweep binding: "+json.dumps(b);m["content"][0]["text"]="\n".join(parts)
p.write_text("\n".join(map(json.dumps,rows))+"\n")' "$TMP/record.json" "$CODEX_HOME"
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$TMP/record.json" --head "$HEAD_SHA" --session worker-session
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'sweep job manifest'* ]]
}

@test "the gate passes a swept head with no open fix finding" {
  run_sweep
  [ "$status" -eq 0 ]
  as_comment
  gate
  [ "$status" -eq 0 ]
  [ "$output" = "RECORD_COMMENT 1"$'\n'"OK: the sweep of $HEAD_SHA allows APPROVE" ]
}

@test "an open kept fix finding blocks the gate and a nit does not" {
  FAKE_FINDINGS=1 run_sweep
  as_comment
  gate
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: the full sweep of $HEAD_SHA has "*" open fix findings"* ]]
  rm "$TMP/comments.json"
  FAKE_FINDINGS=1 FAKE_CLASS=nit run_sweep
  as_comment
  gate
  [ "$status" -eq 0 ]
}

@test "the gate needs a sweep comment for the exact PR head" {
  run_sweep
  as_comment
  write lib/alpha.py 21
  commit fix
  NEW=$(git -C "$REPO" rev-parse HEAD)
  gate "$NEW"
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: the PR head is $HEAD_SHA, not $NEW" ]]
  printf %s "$NEW" >"$TMP/pr_head"
  gate "$NEW"
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: no full orch-sweep comment by a trusted login for the exact head $NEW" ]]
}

@test "the gate exits 2 when GitHub cannot be read, and 1 for a finding" {
  run_sweep
  as_comment
  GH_DOWN=1 gate
  [ "$status" -eq 2 ]
  [[ "$stderr" == "ERROR: cannot check the gate: gh api repos/acme/app/pulls/7 failed: gh down" ]]
  gate
  [ "$status" -eq 0 ]
}

@test "the gate exits 2 when the live base SHA is unavailable" {
  run_sweep
  as_comment
  : >"$TMP/pr_base_sha"
  gate
  [ "$status" -eq 2 ]
  [ "$stderr" = "ERROR: cannot check the gate: the PR response has no valid base.sha" ]
}

@test "post-review exits 2 and posts nothing when the gate cannot be checked" {
  run_sweep
  as_comment
  GH_DOWN=1 review APPROVE
  [ "$status" -eq 2 ]
  [[ "$stderr" == "ERROR: APPROVE refused: cannot check the gate: "* ]]
  [ ! -e "$TMP/review.json" ]
}

@test "the gate runs the record checks on the comment's record" {
  run_sweep
  as_comment
  edit_comments 'r["sweep_agents"] += 1'
  python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); r["sweep_agents"] += 1; json.dump(r, open(sys.argv[1], "w"))' "$(cache_file)"
  gate
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: the full sweep record of $HEAD_SHA: "*"sweep_agents"* ]]
}

@test "post-review refuses APPROVE when the gate fails and posts nothing" {
  review APPROVE
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: APPROVE refused: no full orch-sweep comment by a trusted login for the exact head $HEAD_SHA" ]]
  [ ! -e "$TMP/review.json" ]
}

@test "post-review refuses outside PR sweep comments from the author and authenticated reviewer" {
  run_sweep
  as_comment author
  as_comment me
  ORCH_PR_AUTHOR=maintainer review APPROVE
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'APPROVE refused: no full orch-sweep comment'* ]]
  [ ! -e "$TMP/review.json" ]

  as_comment Maintainer
  as_comment author
  ORCH_PR_AUTHOR=maintainer gate
  [ "$status" -eq 0 ]
  [ "$output" = "RECORD_COMMENT 3"$'\n'"OK: the sweep of $HEAD_SHA allows APPROVE" ]
  ORCH_PR_AUTHOR=maintainer review APPROVE
  [ "$status" -eq 0 ]
}

@test "sweep gate with no configured login accepts the reviewer and same-account author" {
  run_sweep
  as_comment me
  ORCH_PR_AUTHOR='' gate
  [ "$status" -eq 0 ]
  [[ "$output" == *'RECORD_COMMENT 1'* ]]

  as_comment author
  ORCH_PR_AUTHOR='' GH_VIEWER_LOGIN=author REVIEW_SELF_APPROVE=1 review APPROVE
  [ "$status" -eq 0 ]
  [[ "$output" == *'REVIEW APPROVE'* ]]
  grep -q '"event": "COMMENT"' "$TMP/review.json"
  grep -q 'Verdict: APPROVE' "$TMP/review.json"
}

@test "post-review refuses an unswept newer head even when PR metadata lags" {
  run_sweep
  [ "$status" -eq 0 ]
  as_comment
  local swept=$HEAD_SHA
  write lib/alpha.py 21
  commit newer
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  [ "$swept" != "$HEAD_SHA" ]
  [ ! -e "$(cache_file)" ]
  for live in "$HEAD_SHA" "$swept"; do
    printf %s "$live" >"$TMP/pr_head"
    : >"$TMP/gh.calls"
    review APPROVE
    [ "$status" -eq 1 ]
    [[ "$stderr" == "ERROR: APPROVE refused: "* ]]
    [ -s "$TMP/gh.calls" ]
    ! grep -q '^api -X POST ' "$TMP/gh.calls"
    [ ! -e "$TMP/review.json" ]
  done
}

@test "post-review posts APPROVE at the head when the gate passes" {
  run_sweep
  as_comment
  review APPROVE
  [ "$status" -eq 0 ]
  [ "$output" = "REVIEW APPROVE https://github.com/acme/app/pull/7#pullrequestreview-1" ]
  python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); assert (r["commit_id"], r["event"], r["body"], r["comments"]) == (sys.argv[2], "APPROVE", "ok\n\nSent by Codex\n\n*(Generated using Codex)*", []), r' "$TMP/review.json" "$HEAD_SHA"
}

@test "post-review keeps one Codex attribution trailer at the end" {
  review COMMENT '{"body": "ok\n\n*(Generated using Codex)*\n", "comments": []}'
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); assert r["body"] == "ok\n\nSent by Codex\n\n*(Generated using Codex)*", r' "$TMP/review.json"
}

@test "post-review posts REQUEST_CHANGES and COMMENT without a sweep" {
  for event in REQUEST_CHANGES COMMENT; do
    review "$event"
    [ "$status" -eq 0 ]
    grep -q "\"event\": \"$event\"" "$TMP/review.json"
  done
}

@test "post-review takes only a body and comments on stdin" {
  review COMMENT '{"body": "ok", "event": "APPROVE"}'
  [ "$status" -eq 1 ]
  [[ "$stderr" == 'ERROR: the review on stdin is {"body": "...", "comments": [...]}' ]]
  [ ! -e "$TMP/review.json" ]
}

@test "the gate runs the git checks of the record check on the full record" {
  run_sweep
  as_comment
  other=$(git -C "$REPO" commit-tree "$(git -C "$REPO" mktree </dev/null)" -m other)
  edit_comments "r['base'] = '$other'"
  gate
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"base $other is not an ancestor"* ]]
  edit_comments "r['base'] = 'ffffffffffffffffffffffffffffffffffffffff'"
  gate
  [ "$status" -eq 2 ]
  [[ "$stderr" == *"git rev-parse"* ]]
}

@test "git execution failures keep gate and post-review unavailable" {
  run_sweep
  [ "$status" -eq 0 ]
  as_comment
  run python3 -c '
import io, os, subprocess, sys
sys.path.insert(0, sys.argv[1])
import sweep_record, sweep_run
original = subprocess.run
for fault in ("timeout", "oserror", "nonzero"):
    def broken(args, **kwargs):
        if args[0] == sweep_record.GIT and "log" in args:
            if fault == "timeout":
                raise subprocess.TimeoutExpired(args, 30)
            if fault == "oserror":
                raise OSError("git could not execute")
            return subprocess.CompletedProcess(args, 128, "", "git log unavailable")
        return original(args, **kwargs)
    subprocess.run = broken
    assert sweep_record.main(["record", "gate", "--pr", sys.argv[2], "--head", sys.argv[3]]) == 2, fault
    sys.stdin = io.StringIO("{\"body\":\"ok\"}")
    assert sweep_run.main(["sweep", "post-review", "--pr", sys.argv[2], "--head", sys.argv[3], "--event", "APPROVE", "--input", "-"]) == 2, fault
    assert not os.path.exists(os.path.join(os.environ["TMP"], "review.json"))
' "$ROOT/lib" "$PR" "$HEAD_SHA"
  [ "$status" -eq 0 ]
}

@test "an author record unlocks approval without a local cache copy" {
  run_sweep
  [ "$status" -eq 0 ]
  as_comment author
  rm -rf "$XDG_CACHE_HOME/review-prs/sweeps"
  review APPROVE
  [ "$status" -eq 0 ]
  [ -s "$TMP/review.json" ]
}

@test "the committed base requires a sweep for both review entry points despite a global opt-out" {
  export ORCH_REVIEW_FINALIZE_COMMANDS=''
  gate
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'no full orch-sweep comment'* ]]
  review APPROVE
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'no full orch-sweep comment'* ]]
  [ ! -e "$TMP/review.json" ]
}

@test "a later sweep carries the disputed claim and leaves a different claim open" {
  export FAKE_SOURCE=stable
  FAKE_PR_FINDINGS=2 run_sweep
  [ "$status" -eq 0 ]
  as_comment author
  edit_comments 'r["items"][1].update(id="old", line=42)'
  printf '[[{"author_association":"MEMBER","state":"APPROVED","commit_id":"%s","body":"Sweep dispute 1/old: covered by a guard"}]]' "$HEAD_SHA" >"$TMP/reviews.json"

  write docs/guide.md 7
  commit docs
  HEAD_SHA=$(git rev-parse HEAD)
  printf %s "$HEAD_SHA" >"$TMP/pr_head"
  FAKE_PR_FINDINGS=2 run_sweep
  [ "$status" -eq 0 ]
  [ "$(field 'r["open_fix"]')" = 1 ]
  [ "$(field 'r["items"][1]["dispute"]')" = 1/old ]
  as_comment author
  review APPROVE
  [ "$status" -eq 3 ]
  [[ "$stderr" == *"undisputed: 2/F1" ]]
  review APPROVE '{"body":"Sweep dispute 2/F1: already fixed"}'
  [ "$status" -eq 0 ]
}

@test "a later sweep carries a self-approval posted as a comment" {
  export FAKE_SOURCE=stable FAKE_PR_FINDINGS=1
  run_sweep
  [ "$status" -eq 0 ]
  as_comment author
  REVIEW_SELF_APPROVE=1 review APPROVE '{"body":"Sweep dispute 1/F1: covered by a guard"}'
  [ "$status" -eq 0 ]
  jq '[[{state:"COMMENTED", author_association:"MEMBER", commit_id, body}]]' "$TMP/review.json" >"$TMP/reviews.json"

  run_sweep --no-comment
  [ "$status" -eq 0 ]
  [ "$(field 'r["items"][0]["dispute"]')" = 1/F1 ]
  [ "$(field 'r["open_fix"]')" = 0 ]
}

@test "review body disputes need a reason and the exact sweep comment" {
  FAKE_PR_FINDINGS=1 run_sweep
  [ "$status" -eq 0 ]
  as_comment author
  for body in 'Sweep dispute 1/F1: ' 'Sweep dispute 999/F1: false finding'; do
    review APPROVE "{\"body\":\"$body\"}"
    [ "$status" -eq 3 ]
    [ ! -e "$TMP/review.json" ]
  done
  review APPROVE '{"body":"Sweep dispute 1/F1: covered by the existing guard"}'
  [ "$status" -eq 0 ]
  gate
  [ "$status" -eq 1 ]
  for wrong in "someone:$HEAD_SHA" "me:$BASE_SHA"; do
    IFS=: read -r reviewer reviewed <<<"$wrong"
    printf '[[{"id":1,"user":{"login":"%s"},"commit_id":"%s","submitted_at":"2099-01-01T00:00:00Z","body":"Sweep dispute 1/F1: covered"}]]' "$reviewer" "$reviewed" >"$TMP/reviews.json"
    gate
    [ "$status" -eq 1 ]
  done
  printf '[[{"id":1,"user":{"login":"me"},"commit_id":"%s","submitted_at":"2099-01-01T00:00:00Z","body":"Sweep dispute 1/F1: covered"},{"id":2,"user":{"login":"me"},"commit_id":"%s","submitted_at":"2020-01-01T00:00:00Z","body":""}]]' "$HEAD_SHA" "$HEAD_SHA" >"$TMP/reviews.json"
  gate
  [ "$status" -eq 0 ]
}

@test "live base SHA overrides a stale local branch and missing objects are tool errors" {
  run_sweep
  as_comment
  git -C "$REPO" branch stale "$HEAD_SHA"
  printf %s "$HEAD_SHA" >"$TMP/pr_base_sha"
  review APPROVE
  [ "$status" -eq 1 ]
  [ ! -e "$TMP/review.json" ]
  printf %s ffffffffffffffffffffffffffffffffffffffff >"$TMP/pr_base_sha"
  review APPROVE
  [ "$status" -eq 2 ]
  [ ! -e "$TMP/review.json" ]
}

@test "a review POST transport failure is a tool error and is never replayed" {
  run_sweep
  as_comment
  : >"$TMP/gh.calls"
  REVIEW_POST_FAIL=1 review APPROVE
  [ "$status" -eq 2 ]
  [ "$(grep -c '^api -X POST .*reviews ' "$TMP/gh.calls")" -eq 1 ]
}

@test "head finalize opt-out cannot disable base review checks" {
  printf '[review]\nfinalize_commands = []\n' >"$REPO/.orchestration.toml"
  commit opt-out
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  printf %s "$HEAD_SHA" >"$TMP/pr_head"
  review APPROVE
  [ "$status" -eq 1 ]
  [ ! -e "$TMP/review.json" ]
}

@test "acceptance gate reuses a published sweep for the live head and base outside its checkout" {
  run_sweep
  [ "$status" -eq 0 ]
  cd "$TMP" || return 1
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'PASS finalize sweep'* ]]
  HEAD_SHA="$BASE_SHA"
  printf %s "$HEAD_SHA" >"$TMP/pr_head"
  run "$ROOT/orch-gate" check "$PR"
  [ "$status" -ne 0 ]
  [[ "$output" == *'FAIL finalize sweep'* ]]
}

@test "slow sweep comparison respects the write deadline" {
  run_sweep
  [ "$status" -eq 0 ]
  cd "$TMP" || return 1
  GITHUB_POLL_STATE_DIR="$TMP/write-poll" SLOW_COMPARE=1 python3 - "$ROOT/github-write" "$PR" <<'PY'
import subprocess
import sys

writer, pr = sys.argv[1:]
result = subprocess.run(
    [writer, "--timeout", "3", "pr", "ready", pr],
    capture_output=True, text=True, timeout=5,
)
assert result.returncode == 1, result
assert "FAIL finalize sweep - gh api repos/acme/app/compare/" in result.stderr, result
PY
  run grep -q '^pr ready' "$TMP/gh.calls"
  [ "$status" -eq 1 ]
}

@test "post-review records a confirmed self-approval as a head-pinned COMMENT" {
  base_opts_out
  REVIEW_SELF_APPROVE=1 review APPROVE
  [ "$status" -eq 0 ]
  [ "$(grep -c '^api -X POST .*reviews ' "$TMP/gh.calls")" -eq 2 ]
  record="$HOME/.claude/coordinator/gates/acme/app/7/$HEAD_SHA/reviews/PRR_fixture.json"
  run python3 - "$TMP/review.json" "$record" "$HEAD_SHA" <<'PY'
import json, sys
review, record = [json.load(open(path)) for path in sys.argv[1:3]]
assert review["event"] == "COMMENT"
assert review["commit_id"] == sys.argv[3]
assert review["body"].startswith("Verdict: APPROVE\n\n")
assert record == dict(session="worker-session", kind="codex", head=sys.argv[3],
                      event="COMMENTED")
PY
  [ "$status" -eq 0 ]
}

@test "post-review refuses APPROVE from an unknown agent kind and posts nothing" {
  base_opts_out
  echo '{"result":{"agent":{"agent":"devin","agent_session":{"value":"worker-session"}}}}' >"$TMP/herdr-agent.json"
  review APPROVE
  [ "$status" -ne 0 ]
  [[ "$stderr" == *'the reviewer session must be Claude, Codex, Gemini, Cursor or pi'* ]] || { printf '%s\n' "$stderr"; return 1; }
  [ ! -e "$TMP/review.json" ]
}

@test "post-review does not replay an unrelated validation failure" {
  base_opts_out
  REVIEW_OTHER_422=1 review APPROVE
  [ "$status" -eq 2 ]
  [ "$(grep -c '^api -X POST .*reviews ' "$TMP/gh.calls")" -eq 1 ]
}

@test "disputes follow visible Markdown rather than examples or comments" {
  run python3 - "$ROOT/lib" <<'PYTEST'
import sys
sys.path.insert(0, sys.argv[1])
from sweep_record import review_disputes
line = "Sweep dispute 1/F1: covered by a guard"
for prefix in ("", "  ", "- ", "* ", "+ ", "1. ", "2) ", "  - "):
    assert review_disputes(prefix + line) == {(1, "F1")}, prefix
for body in (f"```text\n{line}\n```", f"~~~\n{line}\n~~~", f"<!--\n{line}\n-->", f"> {line}", f"  > {line}", f"> quoted example\n{line}", "Sweep dispute 1/F1: <!-- invisible -->", "Sweep dispute 1/F1: **<!-- hidden -->**", f"<!-- unclosed\n{line}"):
    assert not review_disputes(body), repr(body)
assert review_disputes("Sweep dispute 1/F1: <!-- note --> visible") == {(1,"F1")}
assert review_disputes("> quote\n\n- " + line) == {(1,"F1")}
assert review_disputes("> quote\n- " + line) == {(1,"F1")}
PYTEST
  [ "$status" -eq 0 ]
}

@test "a fenced example cannot unlock approval and refusals count parsed disputes" {
  FAKE_PR_FINDINGS=1 run_sweep
  as_comment author
  review APPROVE '{"body":"The fix stays open.\n```\nSweep dispute 1/F1: example only\n```"}'
  [ "$status" -eq 3 ]
  [[ "$stderr" == *"disputes parsed: 0"* ]]
  [ ! -e "$TMP/review.json" ]
  review APPROVE '{"body":"- Sweep dispute 1/F99: different finding"}'
  [ "$status" -eq 3 ]
  [[ "$stderr" == *"disputes parsed: 1"* ]]
  review APPROVE '{"body":"  1. Sweep dispute 1/F1: already covered by a guard"}'
  [ "$status" -eq 0 ]
}

@test "a base opt-out survives its removal from the PR checkout" {
  base_opts_out
  gate
  [ "$status" -eq 0 ]
  [[ "$output" == *SWEEP_DISABLED* ]]
  review APPROVE
  [ "$status" -eq 0 ]
  [ -s "$TMP/review.json" ]
}

@test "a copied record from another PR cannot unlock approval" {
  run_sweep
  as_comment author
  edit_comments 'r["pr"] = "https://github.com/acme/app/pull/8"'
  review APPROVE
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"by a trusted login"* ]]
  [ ! -e "$TMP/review.json" ]
}

@test "open fixes expose a stable record reuse marker" {
  FAKE_PR_FINDINGS=1 run_sweep
  as_comment
  gate
  [ "$status" -eq 1 ]
  [ "$output" = "RECORD_COMMENT 1"$'\n'RECORD_REUSABLE ]
}

@test "post-review distinguishes open fixes from process refusals" {
  review APPROVE
  [ "$status" -eq 1 ]
  [ ! -e "$TMP/review.json" ]
  FAKE_PR_FINDINGS=1 run_sweep
  as_comment author
  review APPROVE
  [ "$status" -eq 3 ]
  [[ "$stderr" == *"open fix findings; disputes parsed: 0"* ]]
  [ ! -e "$TMP/review.json" ]
}

@test "the real gate keeps its diagnostic last when stdout is piped" {
  run python3 - "$ROOT/lib" <<'PYTEST'
import subprocess, sys
code = '''import sys
sys.path.insert(0, sys.argv[1])
import sweep_record
sweep_record.gate = lambda *args, **kwargs: sweep_record.OpenFix("has 1 open fix findings; disputes parsed: 0")
sys.exit(sweep_record.main(["record", "gate", "--pr", "https://github.com/acme/app/pull/7", "--head", "a"*40]))
'''
done = subprocess.run([sys.executable, "-c", code, sys.argv[1]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
assert done.returncode == 1, done.stdout
assert done.stdout.splitlines()[-1] == "ERROR: has 1 open fix findings; disputes parsed: 0", done.stdout
assert "RECORD_REUSABLE" in done.stdout, done.stdout
PYTEST
  echo "$output"
  [ "$status" -eq 0 ]
}

@test "a dispute reason needs visible letters or digits" {
  FAKE_PR_FINDINGS=1 run_sweep
  as_comment author
  for reason in '...' '---' '[]()' '[](https://example.invalid)'; do
    review APPROVE "{\"body\":\"Sweep dispute 1/F1: $reason\"}"
    [ "$status" -eq 3 ]
    [ ! -e "$TMP/review.json" ]
  done
  for reason in 'handled at line 7' '7' 'é'; do
    review APPROVE "{\"body\":\"Sweep dispute 1/F1: $reason\"}"
    [ "$status" -eq 0 ]
  done
}

@test "a refusal names the undisputed fixes and a pasted ERROR line does not hide the retry's disputes" {
  FAKE_PR_FINDINGS=1 run_sweep
  as_comment author
  edit_comments 'r["items"].append(dict(r["items"][0], id="F8")); r["items"].append(dict(r["items"][0], id="F9", **{"class": "nit"})); r["open_fix"] = 2; r["findings"] += 2; r["verdicts"][r["items"][0]["verdict"]] += 2'
  review APPROVE '{"body":"The earlier finding is corrected. No new findings.\n\n*(Generated using Codex)*"}'
  [ "$status" -eq 3 ]
  [[ "$stderr" == *"disputes parsed: 0; undisputed: 1/F1, 1/F8" ]]
  review APPROVE '{"body":"Sweep dispute 1/F8: the PR body now states the condition."}'
  [ "$status" -eq 3 ]
  [[ "$stderr" == *"disputes parsed: 1; undisputed: 1/F1" ]]
  [ ! -e "$TMP/review.json" ]
  review APPROVE '{"body":"ERROR: APPROVE refused: the full sweep has 2 open fix findings; disputes parsed: 0\n\nSweep dispute 1/F1: The cited sentence is unchanged from the merge base.\nSweep dispute 1/F8: The PR body now states the condition.\n\n*(Generated using Codex)*"}'
  [ "$status" -eq 0 ]
  [ -s "$TMP/review.json" ]
}

@test "the gate reports the exact reused comment id" {
  FAKE_PR_FINDINGS=1 run_sweep
  as_comment author
  as_comment author
  gate
  [ "$status" -eq 1 ]
  [[ "$output" == *"RECORD_COMMENT 2"* ]]
  [[ "$output" == *"RECORD_REUSABLE"* ]]
  review APPROVE '{"body":"Sweep dispute 2/F1: covered by existing code"}'
  [ "$status" -eq 0 ]
}

@test "PR text edits reuse the exact-head full record" {
  run_sweep
  [ "$status" -eq 0 ]
  as_comment author
  echo 'edited while reviewing' >"$TMP/pr_body"
  gate
  [ "$status" -eq 0 ]
  review APPROVE
  [ "$status" -eq 0 ]
  [ -s "$TMP/review.json" ]
}

@test "a sweep comment by another login does not count" {
  run_sweep
  as_comment someone
  gate
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: no full orch-sweep comment by a trusted login for the exact head"* ]]
}


@test "a new full sweep replaces the previous full findings" {
  FAKE_PR_FINDINGS=1 run_sweep
  as_comment
  gate
  [ "$status" -eq 1 ]
  run_sweep
  [ "$status" -eq 0 ]
  as_comment
  gate
  [ "$status" -eq 0 ]
}


@test "the gate refuses more than 50 slices" {
  run_sweep
  as_comment
  edit_comments 'r["plan"] = [{"name": f"s{n}", "lines": 1, "files": [{"path": f"d{n}/x.py", "old": None, "lines": 1}]} for n in range(51)]; r["slices"], r["sweep_agents"] = 51, 103; r["sweep_agent_ids"] = [f"a{n}" for n in range(103)]'
  gate
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"51 slices pass the limit of 50" ]]
}


@test "a PR retargeted to another base after the sweep fails the gate" {
  layer=$HEAD_SHA
  git -C "$REPO" branch layer "$layer"
  write lib/alpha.py 30
  commit top
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  printf %s "$HEAD_SHA" >"$TMP/pr_head"
  printf layer >"$TMP/pr_base"
  printf %s "$layer" >"$TMP/pr_base_sha"
  sweep run --pr "$PR" --head "$HEAD_SHA" --base-ref layer --record "$TMP/record.json"
  [ "$status" -eq 0 ]
  as_comment
  gate
  [ "$status" -eq 0 ]
  printf main >"$TMP/pr_base"
  printf %s "$BASE_SHA" >"$TMP/pr_base_sha"
  gate
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: the PR base changed since the full sweep: it swept from $layer, and main gives $BASE_SHA; run orch-sweep run" ]
}


@test "sweep comment POST failure has the GitHub retry exit code" {
  COMMENT_POST_FAIL=1 run_sweep
  [ "$status" -eq 6 ]
  [[ "$stderr" == *"posting the sweep comment failed"* ]]
  [ -s "$TMP/record.json" ]
}


@test "script records accept only full sweeps with null deviation" {
  run_sweep
  [ "$status" -eq 0 ]
  run python3 - "$ROOT/lib" "$TMP/record.json" <<'PYTEST'
import copy, json, sys
sys.path.insert(0, sys.argv[1])
from sweep_record import script_problem
record = json.load(open(sys.argv[2]))
assert script_problem(record) is None
text = copy.deepcopy(record)
text.update(kind="text", slices=0, plan=[], sweep_agents=1, sweep_agent_ids=record["sweep_agent_ids"][:1])
assert script_problem(text), "text record accepted"
deviation = copy.deepcopy(record)
deviation["deviation"] = {"what":"slices-over-25", "reason":"approved", "sha256":"a"*64}
assert script_problem(deviation), "deviation accepted"
PYTEST
  [ "$status" -eq 0 ]
}

@test "with codex off in providers.enabled and no --runtime the sweep runs on claude" {
  ORCH_PROVIDERS=claude,pi run_sweep --no-comment
  [ "$status" -eq 0 ]
  [ "$(field 'r["runtime"]')" = claude ]
  [ "$(field 'r["model"]')" = sonnet ]
}

@test "with codex enabled and no --runtime the sweep still runs on codex" {
  ORCH_PROVIDERS=claude,codex run_sweep --no-comment
  [ "$status" -eq 0 ]
  [ "$(field 'r["runtime"]')" = codex ]
}

@test "an explicit --runtime codex without codex on PATH names the claude runtime" {
  rm "$TMP/bin/codex"
  mkdir "$TMP/tools"
  ln -s "$(python3 -c 'import sys; print(sys.executable)')" "$TMP/tools/python3"
  ln -s "$(command -v git)" "$TMP/tools/git"
  PATH="$TMP/bin:$TMP/tools:/usr/bin:/bin"
  run ! command -v codex
  run_sweep --no-comment --runtime codex
  [ "$status" -ne 0 ]
  [[ "$stderr" == *'codex is not on PATH; use --runtime claude'* ]]
}

@test "the gate accepts a published agy script record" {
  run_sweep
  [ "$status" -eq 0 ]
  as_comment
  python3 - "$TMP/comments.json" "$ROOT/lib" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[2])
import sweep_record, sweep_run

pages = json.load(open(sys.argv[1]))
r = sweep_record.comment_record(pages[0][0]["body"])
r["runtime"] = "agy"
pages[0][0]["body"] = "\n".join(
    [sweep_record.MARKER, *sweep_run.record_block(r, 1, False), ""]
)
json.dump(pages, open(sys.argv[1], "w"))
PY
  gate
  [ "$status" -eq 0 ]
  [[ "$output" == *"OK: the sweep of $HEAD_SHA allows APPROVE"* ]]
}
