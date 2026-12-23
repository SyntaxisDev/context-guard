# Principles of good testing

Good tests provide justified confidence that software fulfills its intended contract while minimizing the cost of verification and maintenance.

## Principles

1. **Meaningful** — Every test should protect a requirement, invariant, meaningful failure mode or regression. Do not write tests merely to increase assertion counts or coverage.
2. **Behavioural** — Test observable behaviour and contractual guarantees rather than incidental implementation details. Tests should survive refactoring that preserves behaviour.
3. **Faithful** — Exercise real implementations and representative conditions where practical. Prefer real dependencies to fakes, and realistic fakes to mocks. Use mocks when isolation, safety or otherwise inaccessible failure conditions justify them.
4. **Independent** — Derive expected results from the intended contract, not from the implementation under test. Avoid reproducing production logic in test assertions or constructing fixtures that guarantee success.
5. **Focused** — Test at the simplest level that provides sufficient confidence. Verify integration boundaries where component-level tests cannot establish the required guarantee.
6. **Reliable** — Tests should be repeatable, isolated, self-checking and independent of incidental environment state. Failures should indicate a meaningful problem.
7. **Maintainable** — Keep tests clear, concise and resilient to legitimate changes. Avoid duplicated coverage, unnecessary fixtures and excessive test infrastructure.
8. **Efficient** — Minimize feedback time and resource consumption without sacrificing meaningful confidence.

## Scope and dependencies

Trust documented contracts of established external dependencies. Test how our software uses them, not whether those dependencies independently fulfill their own contracts.

Validate meaningful assumptions at integration boundaries. Do not claim that simulated behaviour establishes real-world integration or operational guarantees.

Use static analysis, type systems and other automated checks where they provide stronger or simpler guarantees than runtime tests.

## Proportionality and tradeoffs

Scale verification to the likelihood and consequences of failure, complexity, reversibility and importance of the behaviour.

Prioritize essential contracts, meaningful boundary conditions, failure handling and regressions. Avoid exhaustive combinations when they provide no additional confidence.

Use coverage measurements and targeted fault injection to identify weaknesses, not as objectives to maximize.

Review tests as critically as production code. Consolidate or remove tests that provide no additional confidence.

A test should justify its existence through the meaningful defect it could reveal. The objective is confidence in correctness, not the largest possible test suite.
