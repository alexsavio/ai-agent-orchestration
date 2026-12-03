# PR reviews

Run `/review-prs` to list open pull requests that request your review. It shows which PRs are ready and which are drafts or blocked by CI or conflicts. Use `--repo`, `--org`, or `--all` to set the scope.

Run `/review-prs watch` to follow changes. With Codex enabled, watch mode dispatches a review for each ready PR in a Herdr pane. Before starting a review, dispatch looks for a reusable [sweep record](sweep-script.md) for the current head and runs the sweep if the record is missing or stale. Set `review.finalize_commands = []` to skip the sweep for a repo. A PR that requests your review again can be reviewed again at the same head. See the [review skill](../skills/review-prs/SKILL.md) for the dispatch and approval rules.

Run `/pr-defend` to explain a PR from its current head and show the evidence for each claim. The [PR defense skill](../skills/pr-defend/SKILL.md) records verification gaps alongside the evidence.
