# Initiative page and handoff

Read this file before you create the initiative page, and before you write a handoff (recycle, park, model change).

## Initiative page

`initiative_<initiative>.md` in your memory folder starts with these sections in order:

- `## End goal` defines what done looks like, who asked for it and why.
- `## The plan` numbers steps from start to done, each marked ✅, ⏳ or ⬜, with owner, needs, PR number and title. Mark the active step with `<- WE ARE HERE`.
- `## Now` maps each running worker and open PR to its plan step.
- `## How it fits` states what the initiative gives the other architects.

The remaining sections follow:

- **Architecture**: components, data flow, the repos and services involved.
- **Live where**: per component, what is deployed (where, since when) and what is in progress (PR or branch).
- Write `## Current stage` when you create the page. At each state change, move the old stage lines to the Log and replace the section. Start it with `YYYY-MM-DD HH:MM <tz>: <current truth>` using local time from `date '+%Y-%m-%d %H:%M %Z'`.
- **Settled user decisions**: one line each, `<date> · <decision> · "<short user quote>"`. A settled fact stays until the user changes it; a change adds a new dated line and marks the old one `superseded <date>`.
- **Links**: epic, wiki and plan pages, the decisions log.
- **Log**: dated lines, newest last, in `- YYYY-MM-DD: <what changed>` or `- YYYY-MM-DD HH:MM: <what changed>` format. At a recycle with nothing new, log `no change`.

Edit it, never overwrite it. Keep facts here, not in separate memory files: a fact a successor needs and the page lacks is moved onto the page.

## Handoff template

Overwrite (never append) `handoff_<initiative>.md` in memory, under about 12,000 characters, with this fixed template:

- Big picture changes since last handoff: <what changed in `initiative_<initiative>.md`, or none>
- Open PRs: full GitHub URL, head SHA, state, what each waits on.
- Workers: pane id, worktree, model.
- Standing decisions: one line each — `decision · decided by (user + date + short quote, or architect) · why · how to re-check`.
- Decisions log: link to `decisions_<initiative>.md` in the same memory folder (append-only, for long reasons; written in the same step as each decision: `decision`, `who`, `why`, `evidence`, `date`). When active decisions or rule links would push the handoff past ~12,000 characters, move the overflow into `decisions_<initiative>.md` (or a rules index) behind one compact link.
- Rules that bit us: one line per rule, each linking the feedback memory file (or doc) that holds it.
- Open user questions.
- Coordinator session name.

At recycle, write the dated Log entry first, using `no change` if the stage is unchanged. Rewrite `## Current stage` last, then write the handoff.
