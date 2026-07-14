# Issue tracker: Local Markdown

Issues and implementation specs for this repository live as Markdown files under `.scratch/`.

Long-lived plans remain under `docs/7-DEVELOPMENT/plans/`. When a plan enters implementation, create a scoped spec under `.scratch/` and reference the original plan instead of moving it.

## Conventions

- One feature per directory: `.scratch/<feature-slug>/`
- The spec is `.scratch/<feature-slug>/spec.md`
- Implementation issues are one file per ticket at `.scratch/<feature-slug>/issues/<NN>-<slug>.md`, numbered from `01`
- Never combine all tickets into one file
- Triage state is recorded as a `Status:` line near the top of each issue
- Comments and conversation history are appended under a `## Comments` heading

## When a skill says "publish to the issue tracker"

Create a file under `.scratch/<feature-slug>/`, creating the directory when needed.

## When a skill says "fetch the relevant ticket"

Read the referenced file. The user will normally provide its path or issue number.

## Wayfinding operations

- Map: `.scratch/<effort>/map.md`
- Child ticket: `.scratch/<effort>/issues/<NN>-<slug>.md`
- Ticket type: `Type: research|prototype|grilling|task`
- Ticket state: `Status: claimed|resolved`
- Dependencies: `Blocked by: NN, NN`
- Frontier: the first open, unblocked and unclaimed ticket by number
- Claim: set `Status: claimed` before beginning work
- Resolve: append the result under `## Answer`, set `Status: resolved`, and update the map's decisions
