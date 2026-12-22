# BadgerLoop documentation

BadgerLoop automates one TDD cycle for one behavior in a Git repository. The user supplies a task, expected behavior, and allowed scope. A successful run produces an isolated working copy, a patch, and a report for human review.

Start with the architecture and workflow, then review the example task in the CLI guide. The backlog contains **36 tasks and 181 test scenarios**. Each scenario is a starting point for one RED → GREEN → REFACTOR cycle. Begin with [RL-01](https://github.com/karolkornecki/badger-loop/issues/1) and follow the listed dependencies.

| Topic | What it covers |
|---|---|
| [Architecture and workflow](architecture.md) | Scope, defaults, component boundaries, phases, and transitions |
| [CLI and configuration](cli-and-configuration.md) | Commands, exit codes, and example configuration and task |
| [Run protocol and recovery](run-protocol.md) | Artifact layout, schemas, atomic writes, and resumption |
| [Workspace isolation and validation](workspace-and-validation.md) | Git snapshots, permissions, and pytest evidence |
| [Agent integration and review](agents-and-review.md) | Harnesses, skills, reviewer roles, and dispute resolution |
| [Performance and budgets](performance.md) | Usage accounting, token limits, context selection, and benchmarking |
| [Development and testing](testing.md) | End-to-end example, test levels, and TDD procedure |
| [Implementation backlog](backlog/README.md) | GitHub issue index with priorities and scenario counts |
| [Release and acceptance](release.md) | Milestones, traceability, handoff, and technical references |
