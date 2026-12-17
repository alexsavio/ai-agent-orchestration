#!/usr/bin/env bats
# shellcheck disable=SC2154 # run --separate-stderr sets stderr.

bats_require_minimum_version 1.5.0

setup() {
  unset AGY_ESCAPE_MADE
  ROOT=$(cd "$BATS_TEST_DIRNAME/.." && pwd -P)
  # No '.' and no empty segment: a child path must match CODEX_PATH.
  local parent="${TMPDIR:-/tmp}"
  parent="${parent%/}"
  TMP=$(mktemp -d "$parent/sweep-record-bats-XXXXXX")
  REPO="$TMP/repo"
  git init -q "$REPO"
  for n in zero first second third; do
    git -C "$REPO" -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m "$n"
  done
  ZERO_SHA=$(git -C "$REPO" rev-parse HEAD~3)
  FIRST_SHA=$(git -C "$REPO" rev-parse HEAD~2)
  HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
  REC="$TMP/record.json"
  SESSION=11111111-2222-3333-4444-555555555555
  export CLAUDE_CONFIG_DIR="$TMP/claude" CODEX_HOME="$TMP/codex"
  export AGY_CONVERSATIONS_DIR="$TMP/agy" AGY_HOME="$TMP/agy-home"
}

teardown() {
  rm -rf "$TMP"
  if [ -n "${AGY_ESCAPE_MADE:-}" ]; then
    rm -rf "$AGY_ESCAPE_MADE"
    unset AGY_ESCAPE_MADE
  fi
}

# record <findings> <ids-json> [head]: writes the record file; BASE overrides its base.
record() {
  cat >"$REC" <<JSON
{"head": "${3:-$HEAD_SHA}", "base": "${BASE:-$ZERO_SHA}", "findings": $1, "validator_ids": $2, "extra": "ignored"}
JSON
}

# claude_agent <id> [brief] [later]: a Claude subagent transcript of SESSION.
claude_agent() {
  local dir="$CLAUDE_CONFIG_DIR/projects/-some-project/$SESSION/subagents"
  mkdir -p "$dir"
  printf '{"type":"user","message":{"role":"user","content":"%s"' "${2:-finalize-sweep validator $HEAD_SHA}" >"$dir/agent-$1.jsonl"
  printf '%s\n' '}}' >>"$dir/agent-$1.jsonl"
  [ -z "${3:-}" ] || printf '{"type":"assistant","message":{"content":"%s"}}\n' "$3" >>"$dir/agent-$1.jsonl"
}

# codex_agent <agent-path> <parent> [thread-id]: a Codex child rollout.
codex_agent() {
  local dir="$CODEX_HOME/sessions/2026/11/06"
  local thread_id=${3:-child-thread-id}
  mkdir -p "$dir"
  printf '{"type":"session_meta","payload":{"id":"child-thread-id","source":{"subagent":{"thread_spawn":{"parent_thread_id":"%s","agent_path":"%s"}}}}}\n' \
    "$2" "$1" >"$dir/rollout-2026-11-06T10-00-00-$thread_id.jsonl"
  printf '%s\n' '{"type":"event_msg","payload":{"type":"agent_message","encrypted_content":"gAAAA..."}}' >>"$dir/rollout-2026-11-06T10-00-00-$thread_id.jsonl"
}

# agy_agent <id> [brief] [role]: an agy conversation transcript.
agy_agent() {
  mkdir -p "$AGY_CONVERSATIONS_DIR"
  python3 - "$AGY_CONVERSATIONS_DIR/$1.db" "${2:-finalize-sweep validator $HEAD_SHA
session: $SESSION}" "${3:-user}" <<'PY'
import sqlite3, sys

def field(number, value):
    def varint(number):
        out = bytearray()
        while True:
            byte = number & 127
            number >>= 7
            out.append(byte | (128 if number else 0))
            if not number:
                return bytes(out)
    value = value if isinstance(value, bytes) else value.encode()
    return varint(number << 3 | 2) + varint(len(value)) + value

database, brief, role = sys.argv[1:]
connection = sqlite3.connect(database)
connection.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_payload BLOB)")
if role == "system":
    payload = b"\x08\x65" + field(114, field(1, brief))
else:
    payload = field(19, field(2, brief))
connection.execute("INSERT INTO steps VALUES (0, ?)", (payload,))
connection.commit()
connection.close()
PY
}

check() {
  cd "$REPO" || return 1
  local -a args=(check --record "$REC" --head "${PR_HEAD:-$HEAD_SHA}")
  [ -z "${EXPECT_BASE:-}" ] || args+=(--base "$EXPECT_BASE")
  [ -z "${SESSION_ARG-x}" ] || args+=(--session "${SESSION_ARG:-$SESSION}")
  [ -z "${NO_TRANSCRIPTS:-}" ] || args+=(--no-transcripts)
  run --separate-stderr "$ROOT/orch-sweep-record" "${args[@]}"
}

@test "a missing record fails with one stderr line" {
  check
  [ "$status" -eq 1 ]
  [ "$output" = "" ]
  [ "$stderr" = "ERROR: $REC: no sweep record" ]
}

@test "a record that is not JSON fails" {
  printf 'not json' >"$REC"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == "ERROR: $REC: not valid JSON"* ]]
}

@test "a record that is not an object fails" {
  printf '[1]' >"$REC"
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: the record must be a JSON object" ]
}

@test "a record without a field fails naming it" {
  printf '{"head": "%s", "base": "%s", "findings": 0}' "$HEAD_SHA" "$ZERO_SHA" >"$REC"
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: missing field validator_ids" ]
}

@test "a head that is not a full SHA fails" {
  record 0 '[]' abc123
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"head 'abc123' is not a full 40-character SHA" ]]
}

@test "a record with no findings and no validators passes and ignores extra fields" {
  record 0 '[]'
  check
  [ "$status" -eq 0 ]
  [ "$output" = "OK: $REC covers $HEAD_SHA" ]
}

@test "findings and no validator id fail" {
  record 4 '[]'
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: 4 findings and no validator id" ]
}

@test "findings that are negative or not an integer fail" {
  record -1 '[]'
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: findings must be a non-negative integer" ]
  record true '[]'
  check
  [ "$status" -eq 1 ]
}

@test "validator_ids that is not a list of strings fails" {
  record 1 '"agent-1"'
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator_ids must be a list of strings" ]
}

@test "a stale head fails and an ancestor head lists the commits since" {
  record 0 '[]' "$FIRST_SHA"
  check
  [ "$status" -eq 0 ]
  [[ "$output" == "OK: $REC swept $FIRST_SHA; commits since:"* ]]
  [[ "$output" == *second* && "$output" == *third* ]]
  PR_HEAD=$FIRST_SHA check
  [ "$status" -eq 0 ]
  [ "$output" = "OK: $REC covers $FIRST_SHA" ]
  record 0 '[]'
  PR_HEAD=$FIRST_SHA check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"not an ancestor of the PR head"* ]]
}

@test "a base that is not an ancestor of the head fails" {
  BASE=$HEAD_SHA record 0 '[]' "$FIRST_SHA"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"is not an ancestor of the swept $FIRST_SHA" ]]
}

@test "head equal to base fails" {
  BASE=$HEAD_SHA record 0 '[]'
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: head equals base; the sweep covered an empty diff" ]
}

@test "a SHA git cannot resolve fails" {
  record 0 '[]' 1111111111111111111111111111111111111111
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"git cannot resolve 1111111111111111111111111111111111111111" ]]
}

@test "--base must equal the record's base" {
  record 0 '[]'
  EXPECT_BASE=$FIRST_SHA check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: base $ZERO_SHA, expected $FIRST_SHA" ]
  EXPECT_BASE=$ZERO_SHA check
  [ "$status" -eq 0 ]
}

@test "a Claude subagent transcript of the session that names the head passes" {
  claude_agent a1b2c3
  record 2 '["a1b2c3"]'
  check
  [ "$status" -eq 0 ]
  [ "$output" = "OK: $REC covers $HEAD_SHA" ]
}

@test "a Codex encrypted child rollout validates by its task name" {
  codex_agent "/root/finalize_sweep_validator_${HEAD_SHA:0:12}" "$SESSION"
  record 2 "[\"/root/finalize_sweep_validator_${HEAD_SHA:0:12}\"]"
  check
  [ "$status" -eq 0 ]
}

@test "an agy conversation transcript that names the head passes" {
  local id=11111111-1111-1111-1111-111111111111
  agy_agent "$id"
  record 2 "[\"$id\"]"
  check
  [ "$status" -eq 0 ]
  [ "$output" = "OK: $REC covers $HEAD_SHA" ]
}

@test "an agy subagent system message with the validator brief passes" {
  local id=11111111-1111-1111-1111-111111111111
  agy_agent "$id" "" system
  record 2 "[\"$id\"]"
  check
  [ "$status" -eq 0 ]
  [ "$output" = "OK: $REC covers $HEAD_SHA" ]
}

@test "an agy subagent system message without the markers fails the brief check" {
  local id=11111111-1111-1111-1111-111111111111
  agy_agent "$id" "ordinary task" system
  record 2 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator $id brief must include finalize-sweep validator and name $HEAD_SHA and the line session: $SESSION" ]
}

@test "a Claude system message cannot serve as a validator brief" {
  local dir="$CLAUDE_CONFIG_DIR/projects/-some-project/$SESSION/subagents"
  mkdir -p "$dir"
  printf '{"type":"system","message":{"role":"system","content":"finalize-sweep validator %s\\nsession: %s"}}\n' \
    "$HEAD_SHA" "$SESSION" >"$dir/agent-a1b2c3.jsonl"
  record 2 '["a1b2c3"]'
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator a1b2c3 brief must include finalize-sweep validator and name $HEAD_SHA" ]
}

@test "an agy transcript without a validator brief fails clearly" {
  local id=11111111-1111-1111-1111-111111111111
  agy_agent "$id" "ordinary task"
  record 2 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"brief must include finalize-sweep validator"* ]]
}

@test "an agy transcript from another session fails" {
  local id=11111111-1111-1111-1111-111111111111
  agy_agent "$id"
  record 2 "[\"$id\"]"
  SESSION_ARG=99999999-9999-9999-9999-999999999999 check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"the line session: 99999999-9999-9999-9999-999999999999" ]]
}

@test "an agy transcript cannot bind a session in prose or as a prefix" {
  local id=11111111-1111-1111-1111-111111111111
  agy_agent "$id" "finalize-sweep validator $HEAD_SHA
note: worker $SESSION asked
session: ${SESSION}0"
  record 2 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator $id brief must include finalize-sweep validator and name $HEAD_SHA and the line session: $SESSION" ]
}

@test "an agy transcript with a NULL payload fails cleanly" {
  local id=11111111-1111-1111-1111-111111111111
  agy_agent "$id"
  python3 - "$AGY_CONVERSATIONS_DIR/$id.db" <<'PY'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as connection:
    connection.execute("UPDATE steps SET step_payload = NULL")
PY
  record 2 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"agy conversation cannot read: step payload is not a blob"* ]]
  [[ "$stderr" != *"Traceback"* ]]
}

@test "a Codex validator path must name the swept head" {
  codex_agent /root/correctness "$SESSION"
  record 2 '["/root/correctness"]'
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: Codex validator /root/correctness must start with /root/finalize_sweep_validator_${HEAD_SHA:0:12}" ]
}

@test "an id with no transcript fails" {
  record 2 '["ghost"]'
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator ghost is no supported Claude or Codex subagent transcript or agy conversation of session $SESSION; Pi and Cursor validators are unsupported" ]
}

@test "a transcript of another session fails" {
  claude_agent a1b2c3
  record 2 '["a1b2c3"]'
  SESSION_ARG=other-session check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator a1b2c3 is no supported Claude or Codex subagent transcript or agy conversation of session other-session; Pi and Cursor validators are unsupported" ]
}

@test "a Codex rollout spawned by another thread fails" {
  codex_agent "/root/finalize_sweep_validator_${HEAD_SHA:0:12}" some-other-thread
  record 2 "[\"/root/finalize_sweep_validator_${HEAD_SHA:0:12}\"]"
  check
  [ "$status" -eq 1 ]
}

@test "a malformed Codex rollout is skipped" {
  local id=/root/correctness
  mkdir -p "$CODEX_HOME/sessions/2026/11/06"
  printf '%s\n' '{"type":"session_meta","payload":{"id":"child-thread-id","source":{"subagent":{"thread_spawn":[]}}}}' >"$CODEX_HOME/sessions/2026/11/06/rollout-2026-11-06T10-00-00-child-thread-id.jsonl"
  record 2 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator $id is no supported Claude or Codex subagent transcript or agy conversation of session $SESSION; Pi and Cursor validators are unsupported" ]
}

@test "a Claude SHA outside the validator brief fails" {
  claude_agent a1b2c3 'sweep slice comments' "finalize-sweep validator $HEAD_SHA"
  record 2 '["a1b2c3"]'
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator a1b2c3 brief must include finalize-sweep validator and name $HEAD_SHA" ]
}

@test "a Claude validator brief may use text blocks" {
  local dir="$CLAUDE_CONFIG_DIR/projects/-some-project/$SESSION/subagents"
  mkdir -p "$dir"
  printf '{"type":"user","message":{"role":"user","content":[{"type":"text","text":"finalize-sweep validator "},{"type":"text","text":"%s"}]}}\n' "$HEAD_SHA" >"$dir/agent-a1b2c3.jsonl"
  record 2 '["a1b2c3"]'
  check
  [ "$status" -eq 0 ]
}

@test "a newer valid Codex rollout wins over an older same-path rollout" {
  local dir="$CODEX_HOME/sessions/2026/11/06"
  local id="/root/finalize_sweep_validator_${HEAD_SHA:0:12}"
  codex_agent "$id" "$SESSION" 0-old
  touch -t 200001010000 "$dir/rollout-2026-11-06T10-00-00-0-old.jsonl"
  codex_agent "$id" "$SESSION" z-new
  record 2 "[\"$id\"]"
  check
  [ "$status" -eq 0 ]
}

@test "a transcript written before the head commit fails" {
  claude_agent a1b2c3
  touch -t 200001010000 "$CLAUDE_CONFIG_DIR/projects/-some-project/$SESSION/subagents/agent-a1b2c3.jsonl"
  record 2 '["a1b2c3"]'
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator a1b2c3 was written before commit $HEAD_SHA" ]
}

@test "an unreadable transcript fails with one ERROR line" {
  mkdir -p "$CLAUDE_CONFIG_DIR/projects/-some-project/$SESSION/subagents/agent-a1b2c3.jsonl"
  record 2 '["a1b2c3"]'
  check
  [ "$status" -eq 1 ]
  [ "${stderr#"ERROR: $REC: validator a1b2c3 transcript cannot read: "}" != "$stderr" ]
  [ "$(printf '%s\n' "$stderr" | wc -l | tr -d ' ')" -eq 1 ]
}

@test "a transcript that does not name the head fails" {
  claude_agent a1b2c3 'finalize-sweep validator some other commit'
  record 2 '["a1b2c3"]'
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator a1b2c3 brief must include finalize-sweep validator and name $HEAD_SHA" ]
}

@test "an id with a path separator fails" {
  record 2 '["../x"]'
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"is not a plain id" ]]
}

@test "findings without --session fail" {
  claude_agent a1b2c3
  record 2 '["a1b2c3"]'
  SESSION_ARG='' check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: --session <worker session id> is required" ]
}

@test "--no-transcripts accepts the ids unresolved and says so" {
  record 2 '["ghost"]'
  NO_TRANSCRIPTS=1 SESSION_ARG='' check
  [ "$status" -eq 0 ]
  [ "$output" = "OK: $REC covers $HEAD_SHA; attestation only" ]
}

@test "a missing --head fails with one ERROR line and exit 1" {
  run --separate-stderr "$ROOT/orch-sweep-record" check --record "$REC"
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: the following arguments are required: --head" ]
}

@test "an unknown subcommand fails with one ERROR line and exit 1" {
  run --separate-stderr "$ROOT/orch-sweep-record" bogus
  [ "$status" -eq 1 ]
  [ "$(printf '%s\n' "$stderr" | grep -c '^ERROR:')" = 1 ]
}

@test "a control character in a usage error is escaped" {
  run --separate-stderr "$ROOT/orch-sweep-record" "$(printf 'bad\nsub')"
  [ "$status" -eq 1 ]
  [ "$(printf '%s\n' "$stderr" | wc -l | tr -d ' ')" -eq 1 ]
}

@test "the checker runs through a symlink" {
  mkdir "$TMP/bin"
  ln -s "$ROOT/orch-sweep-record" "$TMP/bin/orch-sweep-record"
  record 0 '[]'
  cd "$REPO" || return 1
  run "$TMP/bin/orch-sweep-record" check --record "$REC" --head "$HEAD_SHA"
  [ "$status" -eq 0 ]
}

@test "the revived serial shape cannot pass with findings and no validator" {
  record 5 '[]'
  python3 -c 'import json,sys
p=sys.argv[1];r=json.load(open(p));r.update(clean=True,mode="serial",slices=1,sweep_agents=0,validators=0,verdicts={"CONFIRMED_NEW":5});json.dump(r,open(p,"w"))' "$REC"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'5 findings and no validator id'* ]]
}

@test "manual records ignore unrelated script-looking extra keys" {
  record 0 '[]'
  python3 -c 'import json,sys
p=sys.argv[1];r=json.load(open(p));r.update(pr="extra",model="extra",mode="serial",clean=False);json.dump(r,open(p,"w"))' "$REC"
  check
  [ "$status" -eq 0 ]
}

@test "a manual zero-finding record still verifies a validator id it lists" {
  record 0 '["ghost"]'
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *'validator ghost is no supported'* ]]
}

# agy_brain_write <id> <jsonl-lines>: writes an agy transcript_full.jsonl fixture.
agy_brain_write() {
  local dir="$AGY_HOME/brain/$1/.system_generated/logs"
  mkdir -p "$dir"
  printf '%s\n' "$2" >"$dir/transcript_full.jsonl"
}

# agy_subagent_row <source> <sender>: JSONL SYSTEM_MESSAGE row for a manual agy subagent.
agy_subagent_row() {
  python3 -c 'import json,sys; print(json.dumps({"step_index":0,"source":sys.argv[1],"type":"SYSTEM_MESSAGE","status":"DONE","content":f"The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n<SYSTEM_MESSAGE>\n[Message] timestamp=2026-11-30T06:00:00Z sender={sys.argv[2]} priority=MESSAGE_PRIORITY_HIGH content=finalize-sweep validator {sys.argv[3]}\n</SYSTEM_MESSAGE>"}))' "$1" "$2" "$HEAD_SHA"
}

# agy_input_row <content>: JSONL USER_INPUT row with this raw content.
agy_input_row() {
  python3 -c 'import json,sys; print(json.dumps({"step_index":0,"source":"USER_EXPLICIT","type":"USER_INPUT","status":"DONE","content":sys.argv[1]}))' "$1"
}

# agy_user_row <body> [suffix]: JSONL USER_INPUT row wrapping body in <USER_REQUEST>.
agy_user_row() {
  agy_input_row "<USER_REQUEST>"$'\n'"$1"$'\n'"</USER_REQUEST>${2:-}"
}

# agy_manual_check <content>: checks a manual record whose only USER_INPUT is content.
agy_manual_check() {
  local id=55555555-5555-5555-5555-555555555555
  agy_brain_write "$id" "$(agy_input_row "$1")"
  record 1 "[\"$id\"]"
  check
}

# agy_script_fixture <runtime>: writes an orch-sweep script record and its agy brain transcripts.
agy_script_fixture() {
  local runtime=$1
  python3 - "$REC" "$AGY_HOME" "$HEAD_SHA" "$ZERO_SHA" "$SESSION" "$runtime" <<'PY'
import hashlib, json, sys
from pathlib import Path

rec_path, agy_home, head, base, session, runtime = sys.argv[1:]
nonce = "0123456789abcdef0123456789abcdef"
pr = "https://github.com/acme/app/pull/1"
empty = hashlib.sha256(b"").hexdigest()
finding = {
    "id": "F1",
    "file": "lib/a.py",
    "line": 3,
    "category": "real-bug",
    "summary": "fixture finding",
    "class": "fix",
    "verdict": "CONFIRMED_NEW",
    "reason": "verified",
}
sweep_ids = [
    "aaaa0000-0000-0000-0000-000000000001",
    "aaaa0000-0000-0000-0000-000000000002",
    "aaaa0000-0000-0000-0000-000000000003",
]
val_id = "bbbb0000-0000-0000-0000-000000000001"
verdicts = {
    "CONFIRMED_NEW": 1,
    "CONFIRMED_REGRESSED": 0,
    "DISPUTED_DROP": 0,
    "RESPECT_DROP": 0,
    "ALREADY_FIXED": 0,
    "ALLOWED_PLANNED": 0,
    "PREEXISTING": 0,
    "FALSE": 0,
    "NOT_WORTH_IT": 0,
}
record = {
    "tool": "orch-sweep",
    "version": 1,
    "run_nonce": nonce,
    "pr": pr,
    "head": head,
    "base": base,
    "clean": True,
    "mode": "agents",
    "runtime": runtime,
    "model": "gemini-test",
    "kind": "full",
    "tree": {
        "head": head,
        "status": empty,
        "diff": empty,
        "cached": empty,
        "untracked": {},
        "untracked_hash": hashlib.sha256(b"{}").hexdigest(),
    },
    "slices": 1,
    "plan": [{"name": "lib", "lines": 5, "files": [{"path": "lib/a.py", "lines": 5}]}],
    "pr_text": 1,
    "sweep_agents": 3,
    "sweep_agent_ids": sweep_ids,
    "validators": 1,
    "validator_ids": [val_id],
    "findings": 1,
    "verdicts": verdicts,
    "items": [finding],
    "dropped": [],
    "open_fix": 1,
    "deviation": None,
}
Path(rec_path).write_text(json.dumps(record))

def write_transcript(agent_id, rows):
    path = Path(agy_home) / "brain" / agent_id / ".system_generated" / "logs" / "transcript_full.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")

for idx, agent_id in enumerate(sweep_ids):
    binding = {
        "worker_session": session,
        "head": head,
        "nonce": nonce,
        "base": base,
        "pr": pr,
        "sweep_agents": 3,
        "sweep_index": idx,
    }
    prompt = (
        f"ROLE: sweep-comments\n"
        f"finalize-sweep sweep agent {head}\n"
        f"Sweep binding: {json.dumps(binding)}\n"
    )
    items = (
        [{"file": "lib/a.py", "line": 3, "category": "real-bug", "summary": "fixture finding", "evidence": "lib/a.py:3"}]
        if idx == 0
        else []
    )
    write_transcript(
        agent_id,
        [
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "content": (
                    f"<USER_REQUEST>\n{prompt}\n</USER_REQUEST>\n"
                    "<ADDITIONAL_METADATA>\nLocal time placeholder.\n</ADDITIONAL_METADATA>"
                ),
            },
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "content": json.dumps({"findings": items}),
            },
        ],
    )

val_binding = {
    "worker_session": session,
    "head": head,
    "nonce": nonce,
    "base": base,
    "pr": pr,
}
brief_findings = [
    {"id": "F1", "file": "lib/a.py", "line": 3, "category": "real-bug", "summary": "fixture finding"}
]
val_prompt = (
    f"ROLE: validator\n"
    f"finalize-sweep validator {head}\n"
    f"Sweep binding: {json.dumps(val_binding)}\n\n"
    f"--- Findings ---\n{json.dumps(brief_findings)}"
)
write_transcript(
    val_id,
    [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "content": (
                f"<USER_REQUEST>\n{val_prompt}\n</USER_REQUEST>\n"
                "<ADDITIONAL_METADATA>\nLocal time placeholder.\n</ADDITIONAL_METADATA>\n"
                "<USER_SETTINGS_CHANGE>\nSettings placeholder.\n</USER_SETTINGS_CHANGE>"
            ),
        },
        {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "tool_calls": [
                {
                    "name": "finish",
                    "args": {
                        "verdicts": [
                            {
                                "id": "F1",
                                "verdict": "CONFIRMED_NEW",
                                "class": "fix",
                                "reason": "verified",
                            }
                        ]
                    },
                }
            ],
        },
    ],
)
PY
}

@test "an agy script record passes with finish and text answers" {
  agy_script_fixture agy
  check
  [ "$status" -eq 0 ]
  [ "$output" = "OK: $REC covers $HEAD_SHA" ]
}

@test "an unknown script runtime fails" {
  agy_script_fixture gemini
  check
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: runtime must be codex, claude or agy" ]
}

@test "an agy script transcript in the wrong root fails" {
  local fake_home="$TMP/fake-home"
  agy_script_fixture agy
  mkdir -p "$fake_home/.gemini"
  mv "$AGY_HOME" "$fake_home/.gemini/antigravity-cli"
  mkdir -p "$AGY_HOME"
  HOME="$fake_home" check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"is no supported agy brain transcript of session"* ]]
}

@test "a symlinked agy transcript is rejected" {
  agy_script_fixture agy
  local val_id=bbbb0000-0000-0000-0000-000000000001
  local target="$TMP/outside.jsonl"
  mv "$AGY_HOME/brain/$val_id/.system_generated/logs/transcript_full.jsonl" "$target"
  ln -s "$target" "$AGY_HOME/brain/$val_id/.system_generated/logs/transcript_full.jsonl"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"validator $val_id is no supported"* ]] || false
  rm -rf "$AGY_HOME/brain/$val_id"
  agy_script_fixture agy
  mv "$AGY_HOME/brain/$val_id" "$TMP/outside-dir"
  ln -s "$TMP/outside-dir" "$AGY_HOME/brain/$val_id"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"validator $val_id is no supported"* ]]
}

@test "an agy script record with no sweep agent transcript fails" {
  agy_script_fixture agy
  rm -rf "$AGY_HOME/brain/aaaa0000-0000-0000-0000-000000000003"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"sweep agent aaaa0000-0000-0000-0000-000000000003 is no supported"* ]]
}

@test "an agy runtime accepts only an agy transcript" {
  agy_script_fixture agy
  local val_id=bbbb0000-0000-0000-0000-000000000001
  python3 - "$AGY_HOME" "$CLAUDE_CONFIG_DIR" "$val_id" <<'PY'
import json, sys
from pathlib import Path

agy_home, claude_dir, val_id = sys.argv[1:]
src = Path(agy_home) / "brain" / val_id / ".system_generated" / "logs" / "transcript_full.jsonl"
rows = [json.loads(line) for line in src.read_text().splitlines()]
prompt = rows[0]["content"].split("<USER_REQUEST>\n", 1)[1].rsplit("\n</USER_REQUEST>", 1)[0]
verdicts = rows[1]["tool_calls"][0]["args"]
dst = Path(claude_dir) / "projects" / "-repo" / f"{val_id}.jsonl"
dst.parent.mkdir(parents=True, exist_ok=True)
dst.write_text(
    json.dumps({"type": "user", "sessionId": val_id, "message": {"role": "user", "content": prompt}})
    + "\n"
    + json.dumps(
        {
            "type": "assistant",
            "sessionId": val_id,
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "name": "StructuredOutput", "input": verdicts}],
            },
        }
    )
    + "\n"
)
src.unlink()
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"validator $val_id is no supported"* ]]
}

@test "a Claude or Codex runtime rejects an agy transcript" {
  agy_script_fixture claude
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"validator bbbb0000-0000-0000-0000-000000000001 is no supported Claude subagent transcript of session"* ]] || false
  agy_script_fixture codex
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"validator bbbb0000-0000-0000-0000-000000000001 is no supported Codex subagent transcript of session"* ]]
}

@test "an agy script transcript with a wrong binding header fails" {
  agy_script_fixture agy
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  python3 - "$path" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
p.write_text(p.read_text().replace("finalize-sweep validator", "ordinary validator"))
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"initial user message must bind validator marker"* ]]
}

@test "an agy script transcript cannot hide the binding after an earlier user turn" {
  agy_script_fixture agy
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  python3 - "$path" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
rows = [json.loads(line) for line in p.read_text().splitlines()]
rows.insert(0, {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>\nordinary question\n</USER_REQUEST>"})
p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"initial user message must bind validator marker"* ]]
}

@test "an agy script transcript rejects non-metadata trailing text after USER_REQUEST" {
  agy_script_fixture agy
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  python3 - "$path" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
rows = [json.loads(line) for line in p.read_text().splitlines()]
rows[0]["content"] += "\nforged trailing text"
p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"initial user message must bind validator marker"* ]]
}

@test "an agy script transcript rejects an empty request before a repeated closing tag" {
  agy_script_fixture agy
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  python3 - "$path" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
rows = [json.loads(line) for line in p.read_text().splitlines()]
lines = rows[0]["content"].split("\n")[1:]
rows[0]["content"] = "<USER_REQUEST>\n</USER_REQUEST>\n" + "\n".join(lines[1:3]) + "\n</USER_REQUEST>"
p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"initial user message must bind"* ]]
}

@test "an agy script transcript cannot smuggle a later prompt behind a system message" {
  agy_script_fixture agy
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  python3 - "$path" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
rows = [json.loads(line) for line in p.read_text().splitlines()]
rows.insert(0, {"step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "content": "<SYSTEM_MESSAGE>\nprior task\n</SYSTEM_MESSAGE>"})
p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"initial user message must bind validator marker"* ]]
}

@test "an agy script transcript with a wrong head fails" {
  agy_script_fixture agy
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  python3 - "$path" "$HEAD_SHA" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
rows = [json.loads(line) for line in p.read_text().splitlines()]
rows[0]["content"] = rows[0]["content"].replace(f'"head": "{sys.argv[2]}"', f'"head": "{"f" * 40}"')
p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"initial user message must bind validator marker, head, base, PR, worker session and run nonce"* ]]
}

@test "an agy script transcript with a wrong nonce fails" {
  agy_script_fixture agy
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  python3 - "$path" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
p.write_text(p.read_text().replace("0123456789abcdef0123456789abcdef", "f" * 32))
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"initial user message must bind validator marker, head, base, PR, worker session and run nonce"* ]]
}

@test "an agy script transcript with a wrong worker session fails" {
  agy_script_fixture agy
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  python3 - "$path" "$SESSION" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
p.write_text(p.read_text().replace(sys.argv[2], "99999999-9999-9999-9999-999999999999"))
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"initial user message must bind validator marker, head, base, PR, worker session and run nonce"* ]]
}

@test "an agy script transcript with a missing answer fails" {
  agy_script_fixture agy
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  python3 - "$path" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
rows = [json.loads(line) for line in p.read_text().splitlines()]
p.write_text(json.dumps(rows[0]) + "\n")
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"transcript cannot read:"* ]]
}

@test "an agy script transcript ignores non-finish tool calls as answers" {
  agy_script_fixture agy
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  python3 - "$path" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
rows = [json.loads(line) for line in p.read_text().splitlines()]
rows[1]["tool_calls"][0]["name"] = "send_message"
p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"transcript cannot read:"* ]]
}

@test "an agy script transcript whose finish answer disagrees with the record fails" {
  agy_script_fixture agy
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  python3 - "$path" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
rows = [json.loads(line) for line in p.read_text().splitlines()]
rows[1]["tool_calls"][0]["args"]["verdicts"][0]["reason"] = "different reason"
p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
PY
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"differs from transcript"* ]]
}

@test "an agy script transcript written before the swept commit fails" {
  agy_script_fixture agy
  touch -t 200001010000 "$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"was written before commit $HEAD_SHA"* ]]
}

@test "a manual agy subagent brain transcript bound by sender passes" {
  local id=22222222-2222-2222-2222-222222222222
  agy_brain_write "$id" "$(agy_subagent_row SYSTEM "$SESSION")"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 0 ]
}

@test "a manual agy subagent brain transcript from another sender fails" {
  local id=22222222-2222-2222-2222-222222222222
  agy_brain_write "$id" "$(agy_subagent_row SYSTEM 99999999-9999-9999-9999-999999999999)"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"from session $SESSION"* ]]
}

@test "a manual agy subagent brain transcript rejects a non-SYSTEM source" {
  local id=22222222-2222-2222-2222-222222222222
  agy_brain_write "$id" "$(agy_subagent_row USER_EXPLICIT "$SESSION")"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"the line session: $SESSION"* ]]
}

@test "a manual agy brain USER_INPUT transcript requires the exact session line" {
  local id=33333333-3333-3333-3333-333333333333
  local good bad
  good=$(agy_user_row "finalize-sweep validator $HEAD_SHA"$'\n'"session: $SESSION")
  agy_brain_write "$id" "$good"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 0 ]
  bad=$(agy_user_row "ROLE: validator"$'\n'"finalize-sweep validator $HEAD_SHA"$'\n'"Sweep binding: {\"worker_session\":\"$SESSION\"}")
  agy_brain_write "$id" "$bad"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"the line session: $SESSION"* ]]
}

@test "a manual validator path is not read outside AGY_HOME" {
  local out="$TMP/outside"
  # CODEX_PATH rejects '.' and empty segments, so a dotted TMPDIR never reaches the guard.
  if ! python3 -c 'import re,sys; raise SystemExit(0 if re.fullmatch(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", sys.argv[1]) else 1)' "$out"; then
    out=$(mktemp -d /tmp/sweep-record-bats-XXXXXX)
    AGY_ESCAPE_MADE="$out"
  fi
  python3 -c 'import re,sys; raise SystemExit(0 if re.fullmatch(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", sys.argv[1]) else 1)' "$out"
  mkdir -p "$out/.system_generated/logs"
  agy_subagent_row SYSTEM "$SESSION" >"$out/.system_generated/logs/transcript_full.jsonl"
  record 1 "[\"$out\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"is no supported"* ]]
}

@test "a stale manual agy brain transcript was written before the swept commit" {
  local id=22222222-2222-2222-2222-222222222222
  agy_brain_write "$id" "$(agy_subagent_row SYSTEM "$SESSION")"
  touch -t 200001010000 "$AGY_HOME/brain/$id/.system_generated/logs/transcript_full.jsonl"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"was written before commit $HEAD_SHA"* ]]
}

@test "a manual agy subagent brain transcript requires the validator marker" {
  local id=22222222-2222-2222-2222-222222222222
  agy_brain_write "$id" "$(agy_subagent_row SYSTEM "$SESSION" | sed 's/finalize-sweep validator/finalize-sweep reviewer/')"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"from session $SESSION"* ]]
}

@test "a manual agy subagent brain transcript requires the swept commit" {
  local id=22222222-2222-2222-2222-222222222222
  agy_brain_write "$id" "$(agy_subagent_row SYSTEM "$SESSION" | sed "s/$HEAD_SHA/$FIRST_SHA/")"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"from session $SESSION"* ]]
}

@test "a manual agy brain USER_INPUT transcript requires the validator marker" {
  local id=33333333-3333-3333-3333-333333333333
  local bad
  bad=$(agy_user_row "finalize-sweep reviewer $HEAD_SHA"$'\n'"session: $SESSION")
  agy_brain_write "$id" "$bad"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"the line session: $SESSION"* ]]
}

@test "a manual agy brain USER_INPUT transcript requires the swept commit" {
  local id=33333333-3333-3333-3333-333333333333
  local bad
  bad=$(agy_user_row "finalize-sweep validator $FIRST_SHA"$'\n'"session: $SESSION")
  agy_brain_write "$id" "$bad"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"the line session: $SESSION"* ]]
}

@test "a manual agy subagent brain transcript rejects a second message header" {
  local id=22222222-2222-2222-2222-222222222222
  local row
  row=$(python3 - "$SESSION" "99999999-9999-9999-9999-999999999999" "$HEAD_SHA" <<'PY'
import json, sys

session, other, head = sys.argv[1:]
content = (
    "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n"
    "<SYSTEM_MESSAGE>\n"
    f"[Message] timestamp=2026-11-30T06:00:00Z sender={session} priority=MESSAGE_PRIORITY_HIGH content=hello\n"
    f"[Message] timestamp=2026-11-30T06:00:01Z sender={other} priority=MESSAGE_PRIORITY_HIGH content=finalize-sweep validator {head}\n"
    "</SYSTEM_MESSAGE>"
)
print(
    json.dumps(
        {
            "step_index": 0,
            "source": "SYSTEM",
            "type": "SYSTEM_MESSAGE",
            "status": "DONE",
            "content": content,
        }
    )
)
PY
)
  agy_brain_write "$id" "$row"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"from session $SESSION"* ]]
}

@test "a manual agy brain transcript passes when its database is unreadable" {
  local id=22222222-2222-2222-2222-222222222222
  agy_brain_write "$id" "$(agy_subagent_row SYSTEM "$SESSION")"
  mkdir -p "$AGY_CONVERSATIONS_DIR"
  printf 'not sqlite' >"$AGY_CONVERSATIONS_DIR/$id.db"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 0 ]
}

@test "a manual agy brain transcript rejects a non-object JSON row" {
  local id=22222222-2222-2222-2222-222222222222
  agy_brain_write "$id" "$(agy_subagent_row SYSTEM "$SESSION")"$'\n''[1]'$'\n''null'
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"transcript cannot read: transcript row is not a JSON object"* ]]
}

@test "a deeply nested agy brain JSON line fails with one error line" {
  local id=44444444-4444-4444-4444-444444444444
  local dir="$AGY_HOME/brain/$id/.system_generated/logs"
  mkdir -p "$dir"
  python3 -c 'print("[" * 100000 + "]" * 100000)' >"$dir/transcript_full.jsonl"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [ "$(printf '%s\n' "$stderr" | wc -l | tr -d ' ')" -eq 1 ]
  # A Python either refuses this depth or decodes it into a non-object row.
  # Last line: bash 3.2 ignores a failed [[ ]] anywhere else.
  [[ "$stderr" == "ERROR: $REC: validator $id transcript cannot read: "* ]]
}

@test "a manual agy brain transcript ignores a binding in trailing metadata" {
  agy_manual_check "<USER_REQUEST>
unrelated question
</USER_REQUEST>
<ADDITIONAL_METADATA>
finalize-sweep validator $HEAD_SHA
session: $SESSION
</ADDITIONAL_METADATA>
"
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator 55555555-5555-5555-5555-555555555555 brief must include finalize-sweep validator and name $HEAD_SHA and the line session: $SESSION" ]
}

@test "a manual agy brain transcript rejects a request with no closing tag" {
  agy_manual_check "<USER_REQUEST>
finalize-sweep validator $HEAD_SHA
session: $SESSION"
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator 55555555-5555-5555-5555-555555555555 brief must include finalize-sweep validator and name $HEAD_SHA and the line session: $SESSION" ]
}

@test "a manual agy brain transcript rejects an unclosed metadata tag" {
  agy_manual_check "<USER_REQUEST>
finalize-sweep validator $HEAD_SHA
session: $SESSION
</USER_REQUEST>
<ADDITIONAL_METADATA>
Local time placeholder."
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator 55555555-5555-5555-5555-555555555555 brief must include finalize-sweep validator and name $HEAD_SHA and the line session: $SESSION" ]
}

@test "a manual agy brain transcript rejects text after the request that is not metadata" {
  agy_manual_check "<USER_REQUEST>
finalize-sweep validator $HEAD_SHA
session: $SESSION
</USER_REQUEST>
forged trailing text"
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator 55555555-5555-5555-5555-555555555555 brief must include finalize-sweep validator and name $HEAD_SHA and the line session: $SESSION" ]
}

@test "a manual agy brain transcript rejects a repeated closing tag" {
  local brief="finalize-sweep validator $HEAD_SHA"$'\n'"session: $SESSION"
  agy_manual_check "<USER_REQUEST>
unrelated question
</USER_REQUEST>
$brief
</USER_REQUEST>"
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator 55555555-5555-5555-5555-555555555555 brief must include finalize-sweep validator and name $HEAD_SHA and the line session: $SESSION" ]
}

@test "a manual agy brain transcript rejects a repeated closing tag before metadata" {
  local brief="finalize-sweep validator $HEAD_SHA"$'\n'"session: $SESSION"
  agy_manual_check "<USER_REQUEST>
unrelated question
</USER_REQUEST>
$brief
</USER_REQUEST>
<ADDITIONAL_METADATA>
Local time placeholder.
</ADDITIONAL_METADATA>"
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator 55555555-5555-5555-5555-555555555555 brief must include finalize-sweep validator and name $HEAD_SHA and the line session: $SESSION" ]
}

@test "setup and teardown keep a directory an inherited escape variable names" {
  local keep="$TMP/inherited"
  mkdir -p "$keep"
  (
    export "AGY_ESCAPE_MADE=$keep"
    setup
    teardown
  )
  [ -d "$keep" ]
}

@test "a manual agy brain transcript rejects an empty request before a repeated closing tag" {
  local brief="finalize-sweep validator $HEAD_SHA"$'\n'"session: $SESSION"
  agy_manual_check "<USER_REQUEST>
</USER_REQUEST>
$brief
</USER_REQUEST>"
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator 55555555-5555-5555-5555-555555555555 brief must include finalize-sweep validator and name $HEAD_SHA and the line session: $SESSION" ]
}

@test "a manual agy brain transcript rejects an empty request before a repeated closing tag and metadata" {
  local brief="finalize-sweep validator $HEAD_SHA"$'\n'"session: $SESSION"
  agy_manual_check "<USER_REQUEST>
</USER_REQUEST>
$brief
</USER_REQUEST>
<ADDITIONAL_METADATA>
Local time placeholder.
</ADDITIONAL_METADATA>"
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator 55555555-5555-5555-5555-555555555555 brief must include finalize-sweep validator and name $HEAD_SHA and the line session: $SESSION" ]
}

@test "a manual agy subagent brain transcript rejects a brief after the first closing tag" {
  local id=22222222-2222-2222-2222-222222222222
  local row
  row=$(python3 - "$SESSION" "$HEAD_SHA" <<'PY'
import json, sys

session, head = sys.argv[1:]
content = (
    "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n"
    "<SYSTEM_MESSAGE>\n"
    f"[Message] timestamp=2026-11-30T06:00:00Z sender={session} priority=MESSAGE_PRIORITY_HIGH content=unrelated\n"
    "</SYSTEM_MESSAGE>\n"
    f"finalize-sweep validator {head}\n"
    "</SYSTEM_MESSAGE>"
)
print(json.dumps({"step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "content": content}))
PY
)
  agy_brain_write "$id" "$row"
  record 1 "[\"$id\"]"
  check
  [ "$status" -eq 1 ]
  [[ "$stderr" == *"brief must include finalize-sweep validator"* ]]
}

@test "a manual agy brain transcript rejects a wrapper without its newline" {
  agy_manual_check "<USER_REQUEST> finalize-sweep validator $HEAD_SHA
session: $SESSION
</USER_REQUEST>"
  [ "$status" -eq 1 ]
  [ "$stderr" = "ERROR: $REC: validator 55555555-5555-5555-5555-555555555555 brief must include finalize-sweep validator and name $HEAD_SHA and the line session: $SESSION" ]
}

@test "a manual agy brain transcript allows whitespace around metadata blocks" {
  local id=55555555-5555-5555-5555-555555555555 suffix
  local block=$'\n<ADDITIONAL_METADATA>\nLocal time placeholder.\n</ADDITIONAL_METADATA>'
  record 1 "[\"$id\"]"
  for suffix in $'\n' "  $block   " "$block"$'\r\n' "$block"$'\n\n\n' $'\r'"$block"$'  \r'"$block"; do
    agy_brain_write "$id" "$(agy_user_row "finalize-sweep validator $HEAD_SHA"$'\n'"session: $SESSION" "$suffix")"
    check
    echo "suffix=$(printf '%q' "$suffix") $stderr"
    [ "$status" -eq 0 ]
  done
}

@test "an agy script record allows whitespace after the metadata blocks" {
  local path="$AGY_HOME/brain/bbbb0000-0000-0000-0000-000000000001/.system_generated/logs/transcript_full.jsonl"
  local suffix
  for suffix in $'\n' '   ' $'\r\n' $'\n\n\n'; do
    agy_script_fixture agy
    python3 - "$path" "$suffix" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
rows = [json.loads(line) for line in p.read_text().splitlines()]
rows[0]["content"] += sys.argv[2]
p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
PY
    check
    echo "suffix=$(printf '%q' "$suffix") $stderr"
    [ "$status" -eq 0 ]
  done
}
