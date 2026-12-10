#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$ROOT"
jobs=${ORCH_TEST_JOBS:-1}
[ -n "${ORCH_TEST_JOBS:-}" ] || [ "${CI:-}" != true ] || jobs=$(sysctl -n hw.ncpu 2>/dev/null || nproc 2>/dev/null || echo 1)
suites=${AO_TEST_SUITES:-all}
case " $suites " in
  *' all '*|*' todo-panel '*)
    command -v node >/dev/null 2>&1 || { printf 'node not found; the to-do panel page logic tests need it\n' >&2; exit 1; }
    ;;
esac
bats_files=()
set --
for suite in $suites; do
  case "$suite" in
    all) bats_files=(tests/*.bats); break ;;
    macos-short) bats_files=(tests/*.bats); set -- --filter-tags macos; break ;;
    bats:*)
      file="tests/${suite#bats:}.bats"
      [ -f "$file" ] || { printf 'Unknown suite: %s\n' "$suite" >&2; exit 1; }
      bats_files+=("$file")
      ;;
  esac
done
if [ "${#bats_files[@]}" -gt 0 ]; then
  if [ "$jobs" -gt 1 ] && grep -q '^GNU parallel' < <(parallel --version 2>/dev/null); then
    bats --jobs "$jobs" "$@" "${bats_files[@]}"
  else
    [ "$jobs" -le 1 ] || printf 'GNU parallel not found; bats runs one test at a time\n'
    bats "$@" "${bats_files[@]}"
  fi
fi
case " $suites " in *' all '*|*' guard '*) python3 tests/guard-bash.test.py ;; esac
case " $suites " in *' all '*|*' guard-agy '*) python3 tests/guard-bash-agy.test.py ;; esac
case " $suites " in *' all '*|*' todo-panel '*) node --test tests/todo-panel.test.js ;; esac
case " $suites " in
  *' all '*|*' watchers '*) (cd coordinator/watchers && python3 run_tests.py) ;;
  *' pr-tabs-host '*) (cd coordinator/watchers && python3 run_tests.py test_pr_tabs.py) ;;
  *' macos-short '*)
    (
      cd coordinator/watchers
      python3 run_tests.py --cases \
        test_platform.PlatformTests.test_macos_native_metrics_and_clock \
        test_runtime.RuntimeTests.test_timeout_stops_descendant_with_inherited_pipe \
        test_runtime.RuntimeTests.test_c_backstop_runs_without_python_signal_handler \
        test_runtime.RuntimeTests.test_spawn_alarm_cleans_every_registered_process_group_member \
        test_prs_watch.PrsWatchTests.test_hung_child_is_killed_and_next_cycle_saves_a_snapshot \
        test_github_poll_review.ReviewTests.test_ctrl_c_stops_the_private_cli_group_in_every_capture_adapter \
        test_github_poll_sleep.SleepDeadlineTests.test_supervisor_sleep_deadline_kills_child_group \
        test_github_poll_sleep.SleepDeadlineTests.test_sigkill_supervisor_or_capture_group_still_cleans_cli_descendants
    )
    ;;
esac
