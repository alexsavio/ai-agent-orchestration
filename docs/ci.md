# CI selection

Each validation runner runs ShellCheck, Ruff and the CI dependency-map tests.
`scripts/ci/select-tests.py` emits separate `ubuntu_suites` and `macos_suites`
lists. Ubuntu selects checks from changed paths.

| Paths | Selected checks |
| --- | --- |
| `lib/sweep_record.py`, `orch-sweep`, `orch-sweep-record` | sweep-record and sweep-run Bats |
| `lib/sweep_run.py`, `docs/sweep-script.md` | sweep-run Bats |
| `chrome/pr-tabs/**` | extension lint, types, tests and build |
| `chrome/pr-tabs/host/**` | also chrome-host Bats and native-host Python tests |
| Extension manifest | also chrome-host Bats (checks the extension ID) |
| `tests/*.bats` | that Bats suite |
| Guard source/test | guard Python tests; source also selects installer Bats |
| Watcher `test_*.py` | watcher Python suites and the corresponding integration check where mapped |
| Hog/balance/workers/audit shell entrypoints | watcher Python suites, corresponding integration check, Linux units, installer Bats |
| Watcher fixtures | watcher Python suites, installer Bats and hog/balance/workers/audit integration checks |
| `*/service/linux/**` | Linux units, installer Bats, watcher Python suites |
| Markdown, LICENSE, documentation/skill text and image assets | installer, review-prs, todo-pane, sweep-run Bats and watcher Python suites that read documentation |
| Anything else, including broadly shared libraries, installer and CI infrastructure | full suite |

PRs run the short macOS suite for shell scripts, native-host code and manifests,
macOS service templates and adapters, and process identity and signal handling.
This includes the PR watch loop (`skills/review-prs/scripts/prs.py`), GitHub
polling (`lib/github_poll.py`), and sweep code and launchers
(`lib/sweep_run.py`, `orch-sweep` and `orch-sweep-record`).
Changes to the test runner, shared installer fixtures and isolation helpers, or CI
configuration also select the short suite, which runs Bats cases tagged
`macos` and selected watcher tests. Unknown paths select the short suite.
Portable-only changes such as extension UI, command-policy Python, sweep-record
tests, Linux services and documentation skip the required macOS job.

PRs compare their head with the merge base of the PR's base and head. Pushes to
main compare the event's previous and new main SHAs. Renames include both the old
and new path. Deletions count too. Unavailable history or a failed selector job
falls back to full Ubuntu and short macOS on PRs. Main pushes always run full
macOS and keep Ubuntu path selection. Manual dispatch runs both full suites.

The required job names remain `Validate (macos-latest)` and
`Validate (ubuntu-latest)`. A macOS job skipped by its job condition is a successful
required check in GitHub. Adding the `full-macos` label triggers the optional
full macOS workflow. A PR carrying that label also runs the pilot on open,
reopen and new commits. Required PR validation runs on open, reopen and new
commits. There are no workflow-level path filters.
