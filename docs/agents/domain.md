# Domain Docs

How the engineering skills consume this repository's domain documentation.

## Before exploring

Read the following when relevant:

- `CONTEXT.md` at the repository root, if it exists
- Decision records under `docs/7-DEVELOPMENT/decisions/`

If `CONTEXT.md` does not exist, proceed silently. Do not create it upfront. The domain-modeling workflow creates it lazily when project terminology actually needs to be recorded.

## Layout

This is a single-context repository:

```text
/
├── CONTEXT.md                         # created lazily
├── docs/
│   └── 7-DEVELOPMENT/
│       └── decisions/                 # existing ADRs and PDRs
├── open_notebook/
└── frontend/
```

## Use the glossary's vocabulary

When `CONTEXT.md` defines a domain concept, use that term consistently in issues, code, tests and documentation.

If a required concept is missing, reconsider whether new terminology is necessary or record the gap for domain modeling.

## Flag decision conflicts

If proposed work contradicts an existing ADR or PDR, surface the conflict explicitly instead of silently overriding the decision.
