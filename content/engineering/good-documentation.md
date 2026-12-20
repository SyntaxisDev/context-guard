# Principles of good documentation

Good documentation enables its intended reader to understand, use, maintain or reason about its subject without unnecessary effort or prior context.

## Principles

1. **Accurate** — Reflect the current state of the subject. Distinguish implemented behaviour, intended behaviour, assumptions and unresolved questions.
2. **Purposeful** — Include information that serves a concrete reader need. Do not document something merely because it was investigated, discussed or implemented.
3. **Self-contained** — Make the document understandable to a reader who was not present when it was written. Avoid unexplained references to previous decisions, conversations or implementations.
4. **Concise** — Communicate necessary information with the least overall complexity. Avoid repetition, excessive justification and incidental detail.
5. **Coherent** — Organize information by subject and responsibility, not by the chronological order in which it was discovered.
6. **Maintainable** — Give information a clear authoritative location. Avoid duplicating facts that must subsequently be maintained in multiple places.
7. **Actionable** — Where appropriate, provide clear instructions, examples, requirements and expected outcomes.

## Documentation evolves with its subject

Treat documentation as a living representation of its subject, not an append-only record of development.

When making changes:

- Find the appropriate existing location for the information.
- Revise affected sections rather than appending explanations of what changed.
- Remove obsolete information and reconcile contradictions.
- Preserve relevant context and rationale, not incidental implementation history.
- Read the resulting document from the perspective of someone encountering it for the first time.

Describe what exists, how it works and why important decisions matter. Avoid explaining what no longer exists unless that knowledge serves a current purpose, such as migration or compatibility.

## Separate current state from history

Use version control to record changes over time. Use changelogs, decision records and migration guides when their distinct purposes justify them.

Do not turn ordinary documentation into a chronological account of implementation, investigation or conversation.

Investigation evidence belongs in documentation only when it provides lasting value, such as establishing a guarantee, explaining a non-obvious constraint or supporting reproducibility.

## Proportionality

Scale documentation to the complexity, audience and consequences of its subject.

The effort required to investigate or implement something does not determine how much documentation it needs.

Prefer improving existing documentation over creating new documents. Every document and section should have a concrete, defensible purpose.
