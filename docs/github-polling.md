# GitHub polling

The watcher command runner, standalone `prs.py`, and focus check share `lib/github_poll.py`. Audit, pulls, workers, and the optional service PR watcher use the command runner. `github-write` is the installed shared entry point for GitHub writes and Actions dispatches; raw `gh` reads still do not participate.

For an additional monitor or shell wait loop, invoke:

```sh
python3 <orch-root>/lib/github_poll.py api repos/owner/repo/pulls/123
```

Keep the command's exit status. A nonzero exit means the read failed; retain saved evidence, and report repeated failures. Prefer existing pulls/PR watcher events over another monitor. Shell pipelines need `set -o pipefail` so a failed read cannot become a successful empty result.

For a write or Actions call, use the sibling command and set its timeout below the caller's own timeout:

```sh
github-write --timeout 240 api -X POST repos/owner/repo/issues --input -
github-write --timeout 240 workflow run validate.yml --repo owner/repo
```

`github-write pr ready` and `github-write pr merge` check the current head with
the [acceptance gate](orch-gate.md) after taking the write lock and waiting
for any shared cooldown. Both accept a PR URL, number, branch, or the current
branch. Merge supplies the verified SHA to `gh pr merge --match-head-commit`.
Withdrawing from review with `--undo` or canceling auto-merge with
`--disable-auto` uses ordinary write admission.

It takes a machine-shared write lock (one retrying write globally), uses the same cooldown state as readers, and holds that lock while waiting. At most four started attempts occur in one call; the total wait and execution stay within `--timeout` (300 seconds by default, capped at 600). On a confirmed secondary-limit, abuse-detection 403, or 429 it honours `Retry-After`, then a primary-limit reset with zero remaining, else backs off from 60 seconds exponentially, with 0–5 seconds of jitter. After a successful gate check, a busy or cooling write admission ends the invocation with `write not attempted`. Retrying the command starts a fresh gate check. Other writes retry a busy admission until the write deadline. A peer blocked on `github-write.lock` reports its holder PID and age from `github-write-holder.json`. A successful write resets the shared exponent. A permission 403 or any non-limit error fails immediately. Timeouts and transport failures are never replayed because the server may already have applied the write. Test-only `GITHUB_WRITE_BACKOFF_BASE` and `GITHUB_WRITE_JITTER_MAX` shorten the fallback delay.

## Admission and retries

All participating processes for the OS user share a lock in `~/.cache/orch-github-poll`. Contenders poll with `LOCK_NB` every 50ms for at most 15 seconds, bounded below the caller's timeout (9.75 seconds for a 10-second worker read). Exhaustion raises `Busy`; cooldown raises `Cooldown` immediately. Both remain failed reads. Busy diagnostics name the holder PID and age, with `stuck` after 60 seconds. Inspect that PID before acting. For a confirmed stuck holder, run `kill <pid>`; if it is stopped, `kill -CONT <pid>` lets the pending termination run. Audit and pulls retain evidence and emit READFAIL only after three consecutive busy passes for a source. An active READFAIL stays active through contention; changed error details do not repeat the alert. Holder diagnostics use a separate delimited field, so alert source identities and exact recovery messages remain stable. Saved legacy evidence survives cooldown and other failed rechecks.

Admission sleeps only the remainder of three seconds since the last start. An idle system has no spacing delay. Shared monotonic start times bound cadence independently of wall-clock changes; a monotonic reset uses one conservative three-second wait. Wall-clock start times remain in the state for inspection. Starts are separated by at least three seconds: at most 20 participating CLI starts in a half-open 60-second interval, with one CLI active. These bounds cover participating CLI calls only, not HTTP requests or raw `gh`; pagination and CLI internal requests can multiply HTTP traffic. There is no FIFO or polling-latency guarantee.

Each call has zero helper retries. Continuous monitors retry on their existing cadence indefinitely. `Retry-After` takes precedence, then `x-ratelimit-reset` only when `x-ratelimit-remaining` is zero. Otherwise backoff grows exponentially from 60 to 3,600 seconds. Every server-provided delay is capped at 3,600 seconds before uniform 1–5 second jitter. Success resets the exponent. Stored cooldowns farther than 3,605 seconds ahead are discarded. A permission-only 403 remains a failed read without cooldown; GraphQL rate-limit diagnostics count even with HTTP 200.

Parent timers bound admission and final state reads/writes while preserving existing watcher alarms. Shell, PR, and focus captures own private groups and clean them up on interruption, including signals during process creation. A call with less than two seconds left fails as Busy before starting gh. Per-call expiry is a failed read; an inherited pass deadline still ends the pass. Queueing, spacing, and execution share the caller's budget: 45 seconds for watcher/standalone/shell reads, 10 seconds for idle-worker reads, and 30 seconds for focus. Call budgets use wall-clock timestamps, with a timer checking every 250 ms so a deadline crossed during machine sleep expires promptly after wake. A parallel monotonic deadline prevents a backward wall-clock correction from extending the budget; both deadlines travel to the supervisor. Expiry disarms the timer before cleanup so another tick cannot interrupt reaping. Cadence spacing continues to use monotonic time. A small supervisor owns the inherited admission descriptor and the same absolute wall-clock deadline, bounds metadata I/O with the same periodic check, and kills its owned group on expiry even after wrapper death. Capture-launched supervisors keep `gh` in the capture's private process group, so parent cleanup still reaches the CLI and its descendants after supervisor SIGKILL. A directly invoked supervisor without an owned capture group gives its CLI a separate private group instead. Supervisor cleanup signals only an unreaped CLI; a successful wait never signals a released CLI PID. Capture cleanup kills its private group by the owned leader PID. Service SIGTERM also cleans up the active private process group. Watcher pass deadlines remain in force.

Corrupt or unreadable state is renamed to `github.json.corrupt.<timestamp>` under the lock and replaced with a 60-second recovery cooldown. Errors name the state path. Directory permissions that prevent replacement still need repair; the helper does not change permissions. Failed admission, timeout, quota, or malformed departure reads retain that entry without adding a miss, report READFAIL, and allow other PR updates to continue. A confirmed gone PR (`resource: null` or `Could not resolve to a`) follows the five-miss path, allowing other new requests to print. Scope fallback requires confirmed local repository absence.

Registered services participate after their normal upgrade/restart. **Foreground monitors need a manual restart.** Existing processes are not stopped or restarted by this change. With 10 architects and 30 workers, demand can exceed the 20-start/minute capacity: bounded waits then fail as reads, retaining evidence. At one quota point per CLI call the cap is 1,200/hour; costly queries, pagination, and raw calls can still exhaust quota.

The supervisor accepts monotonic deadlines from callers loaded before the wall-clock update. Wall-clock callers are identified by their companion `GITHUB_POLL_MONOTONIC_DEADLINE` variable. New callers keep the deadline argument numeric so a rollback to the first wall-clock release can still parse it. A launch without either deadline variable defaults to a 45-second monotonic budget. This lets an already participating foreground monitor keep polling when the supervisor file changes on disk.
Downgrades to a release before wall-clock deadlines still require a watcher restart.

| Mutation | Regression witness | Result |
| --- | --- | --- |
| Interpret an untagged legacy deadline as wall time | `RoundTwoTests.test_prs_legacy_caller_survives_supervisor_upgrade` invokes `prs.viewer_login()` with the legacy launch protocol and the current supervisor | Fails with `RuntimeError: gh deadline exceeded` before the fix; succeeds with the compatibility conversion |
| Disable the companion-variable branch with `elif False:` | `RoundTwoTests.test_untagged_wall_deadline_with_companion_bounds_supervisor` launches a slow command with an untagged wall deadline and its companion | Fails because the command completes instead of the supervisor returning deadline status 124 |
| Restore the `wall:` prefix on emitted arguments | `RoundTwoTests.test_supervised_deadline_argument_remains_numeric_for_rollback` parses the emitted argument as an older supervisor does | Fails with `ValueError` instead of accepting the numeric deadline |
| Restore a wall-clock default without a companion | `RoundTwoTests.test_supervised_default_deadline_stops_slow_child` launches a slow child with the default budget shortened through the caller's clock | Fails because the child completes instead of returning deadline status 124 |
| Convert a legacy deadline to `time.time() + 3600` | `RoundTwoTests.test_legacy_deadline_stops_slow_child_even_when_monotonic_pauses` checks a slow child with and without a paused monotonic clock | Fails in the paused-clock case because the child completes instead of returning deadline status 124 |

## Measurement

Independent review at 735d992 measured worker failures in 2–4 of 7–8 passes with two extra monitors, with a longest failure run of three. Extra monitors should not move onto this helper without accepting that cost; prefer existing watcher events. These are finite workload measurements, not a fairness guarantee.

`github.json` in the state directory records `callers` counters (`started`, `limited`, `last_started`) for admitted attempts by executable, with watcher mode included. Compare counters at two timestamps for observed admission rates. A spawn failure still counts as an admitted attempt; these are not HTTP request counters. `GITHUB_POLL_STATE_DIR` selects a different state directory for isolated tests; production pollers must share the default. Debug HTTP output is captured for response headers, then discarded; only error diagnostics reach callers.

An investigation on 2026-10-30 sampled processes for 120.46 seconds (111 samples). It observed at least six CLI processes from an ad hoc PR monitor, two from standalone `prs.py`, and one from pulls: lower bounds of 2.989, 0.996, and 0.498 calls/minute. Short processes can be missed. The ad hoc monitor's saved state had 138 reviews, 12 comments, and 92 threads, requiring five GraphQL calls per successful pass followed by a 60-second sleep. The three observed `sleep 30` loops belonged to dev-server slot wrappers.

Historical audit output confirmed rate-limit failures but lacked incident timestamps and response headers. A later healthy quota sample cannot distinguish an earlier primary-limit exhaustion from secondary limiting. Secondary limiting remains unconfirmed.

[GitHub rate-limit guidance](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) describes retry/reset headers and secondary limits.
