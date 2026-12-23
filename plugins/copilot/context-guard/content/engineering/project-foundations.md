# Project foundations

Establish appropriate engineering foundations early in a project's lifecycle. Preventing inconsistency is generally simpler than correcting accumulated drift.

## Project initialization

When creating a new project or introducing the first implementation into a design-only project:

- Establish a clear project structure, responsibilities and entry points.
- Use appropriate language-native dependency management and reproducible environments.
- Configure formatting, linting, static analysis and testing early.
- Integrate fast checks into pre-commit hooks and comprehensive validation into CI, where supported.
- Keep tooling configuration and dependency versions under source control.
- Document the essential development, testing and execution commands.
- Establish appropriate credential protection and version-control exclusions.

## Automated enforcement

Prefer automated, reproducible enforcement over relying on manual discipline.

Use established tools rather than custom implementations when they adequately fulfill the requirements.

Reuse validation configuration across local development, pre-commit and CI. Make quality checks part of the normal workflow rather than optional maintenance activities.

Evaluate their value over the lifetime of the project, including the prevention of future drift.

## Existing projects

Respect established project conventions and tooling.

When foundations are missing or inconsistent, improve them proportionately to the project's needs. Separate mechanical formatting changes from functional changes where practical.

## Proportionality

Apply the Principles of Good Code.

Select tools and safeguards appropriate to the project's languages, maturity, complexity and risks.

Do not introduce unnecessary infrastructure, dependencies, frameworks or automation. A design-only project does not need the same tooling as an operational application.

Establish foundations when they become relevant, before significant implementation accumulates.
