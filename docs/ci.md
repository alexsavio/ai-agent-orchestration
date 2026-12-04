# CI selection

Each validation runner runs ShellCheck, Ruff and the CI dependency-map tests.
`scripts/ci/select-tests.py` emits separate `ubuntu_suites` and `macos_suites`
lists. For PRs, Ubuntu selects checks from changed paths.

| Paths | Selected checks |
| --- | --- |
| `lib/sweep_record.py`, `orch-sweep`, `orch-sweep-record` | sweep-record and sweep-run Bats |
| `lib/sweep_run.py`, `docs/sweep-script.md` | sweep-run Bats |
| `chrome/pr-tabs/**` | extension lint, types, tests and build |
| `chrome/pr-tabs/host/**` | also chrome-host Bats and native-host Python tests |
| Extension manifest | also chrome-host Bats (checks the extension ID) |
| `tests/*.bats` | that Bats suite |
| Guard source | both guard Python suites plus first-run, installer and settings Bats |
| agy guard adapter source | agy guard Python tests plus first-run and installer Bats |
| Guard and agy guard test files | the corresponding guard Python suite |
| To-do panel test, JS, HTML and Python | Node panel tests for the JS and its tests, watcher Python tests for the panel source files |
| Gemini launcher | gemini-start Bats |
| agy settings helper | gemini-start and installer Bats |
| agy signal wrapper | orch-signal-agy, gemini-start and installer Bats |
| Settings and update views, update checks, inbox, feed action patterns and Codex subagent tracking | watcher Python tests |
| agy conversation lookup | watcher Python tests and close-worker, sweep-record and sweep-run Bats |
| Close worker Python entry point | watcher Python tests and close-worker Bats |
| Review dispatch script | review-prs Bats |
| Sweep agent test fixture | sweep-run Bats |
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
The short suite also covers changes to the settings and update views,
update checks, inbox notifier, close-worker entry point, agy sandbox settings
and signal wrapper, and the sweep agent fixture.
Changes to the test runner, shared installer fixtures and isolation helpers, or CI
configuration also select the short suite, which runs Bats cases tagged
`macos` and selected watcher tests. Unknown paths select the short suite.
Portable-only changes such as extension UI, command-policy Python, sweep-record
tests, Linux services and documentation skip the required macOS job.

PRs compare their head with the merge base of the PR's base and head. Renames
include both the old and new path. Deletions count too. Unavailable history or a
failed selector job falls back to full Ubuntu and short macOS on PRs. Main pushes
and manual dispatch run both full suites.

The required job names remain `Validate (macos-latest)` and
`Validate (ubuntu-latest)`. A macOS job skipped by its job condition is a successful
required check in GitHub. Adding the `full-macos` label triggers the optional
full macOS workflow. A PR carrying that label also runs the pilot on open,
reopen and new commits. Required PR validation runs on open, reopen and new
commits. There are no workflow-level path filters.
