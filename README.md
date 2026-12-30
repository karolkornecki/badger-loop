# BadgerLoop

**Write. Verify. Refine.**

BadgerLoop is a multi-agent, TDD-first development orchestrator designed to turn a single software requirement into a tested, reviewed code change. It coordinates Codex and OpenCode through a deterministic, file-based workflow and leaves the final decision to a human reviewer.

> **Project status:** The production CLI, durable workflow, isolation, validation, accounting and offline adapter contracts are implemented. The locked offline CI suite is available. Full release acceptance awaits approved live provider trials and the human-reviewed optimization pilot.

## Why BadgerLoop?

AI coding agents can produce changes quickly, but their output still needs independent verification. BadgerLoop separates test writing, implementation, refactoring and review into distinct stages. Each stage has its own instructions, permitted changes and verifiable exit conditions.

The goal is to deliver a small, reproducible change with evidence of correctness, rather than an unbounded sequence of agent-generated edits.

## Development workflow

A single run targets exactly one new executable test case.

```mermaid
flowchart TD
    Start[Task + AGENTS.md] --> Red[SOL implementer · RED]
    Red --> R{Expected test failure?}
    R -->|Yes| Green[SOL implementer · GREEN]
    Green --> G{Tests pass?}
    G -->|Yes| Refactor[SOL implementer · REFACTOR]
    Skills[Dedicated refactoring skills] --> Refactor
    Refactor --> V{Validation passes?}
    V -->|Yes| Astra[Astra reviewer · Review]
    Astra -->|Blocking findings and rounds remain| FixA[SOL implementer · Resolve findings]
    FixA -->|Validate| Astra
    Astra -->|Approved or third review completed| Opus[Opus final reviewer · Final review]
    Opus -->|Blocking findings and rounds remain| FixO[SOL implementer · Resolve findings]
    FixO -->|Validate| Opus
    Opus -->|Approved| Final[Independent final validation]
    Final -->|Pass| Human[Ready for human review]
    R -->|No| Stop[Stop and report]
    G -->|No| Stop
    V -->|No| Stop
    Opus -->|Third review rejected| Stop
    Final -->|Fail| Stop
```

| Stage | Harness / model | Responsibility |
|---|---|---|
| RED | Configured implementer (SOL) | Add one test and demonstrate its expected failure. |
| GREEN | Configured implementer (SOL) | Make the smallest production change that passes the test. |
| REFACTOR | Configured implementer (SOL) | Improve the implementation using dedicated skills, preserving behavior. A justified no-change result is valid. |
| REVIEW | Configured reviewer (Astra) | Independently assess the change, with up to three review rounds. |
| FIX | Configured implementer (SOL) | Address each finding or explain, with evidence, why a change is unnecessary. |
| FINAL REVIEW | Configured final reviewer (Opus) | Review the full change and resolve outstanding findings, with up to three review rounds. |
| VALIDATE | BadgerLoop | Run project checks independently and verify the exact reviewed version. |

A successful run uses **5–13 agent sessions**, depending on the number of review rounds. Local validation does not require an additional model session. Failed or interrupted runs may stop earlier.

## Design

- **Deterministic orchestration.** A Python state machine controls transitions, iteration limits and terminal outcomes.
- **File-based handoffs.** Each step has its own request, response and validation evidence. Agents do not own workflow state.
- **Persistent checkpoints.** Atomic state writes, locking and Git tree snapshots support diagnosis and safe resumption.
- **Project standards.** Applicable `AGENTS.md` instructions and role-specific skills guide the agents.
- **Independent verification.** The controller checks actual test results, change scope and reviewed Git trees.
- **Bounded reviews.** Astra and Opus each have a three-review limit, including their first review. Unresolved findings never silently disappear.
- **Human approval.** No automatic commit, push, merge or deployment. Success means ready for human review.
- **Resource accounting.** The production design includes per-stage token usage, cache statistics, timeouts, budget checks and selective context assembly.

### File-based protocol

The planned run directory is separate from the agent's writable source tree.

```text
runs/<run-id>/
  state.json
  task.json
  lock
  steps/<step-id>/
    request.json
    result.json
    events.jsonl
    checks/
  diffs/
  metrics.json
  report.md
  final.patch
```

The controller normalizes harness output and records independently collected facts. A response from a previous step or an approval for a different source tree cannot advance the workflow.

## Getting started

### Set up the development environment

From the repository root, use [uv](https://docs.astral.sh/uv/) with Python 3.11 or newer.

```bash
uv sync --locked
uv run --locked badgerloop --help
uv run --locked pytest
uv run --locked ruff check .
```

The CLI supports the full offline-verified workflow. See [release verification and the live profile](docs/testing.md#rl-35-release-verification-and-live-profile) for the pinned image and opt-in provider tests.

### Run the reference prototype tests

The existing prototype requires Python 3.11+ and Git on a POSIX-compatible system. Run this command from the reference prototype directory.

```bash
python3 -m unittest -v
```

These tests exercise state transitions, review limits, recovery, Git snapshots, skill selection and refactoring outcomes using simulated model responses. No API credentials are required.

### Production CLI

Use the approved isolated image and explicitly configured model IDs to run the BadgerLoop workflow.

```bash
badgerloop doctor --config badgerloop.yaml
badgerloop run --config badgerloop.yaml --task task.yaml --dry-run
badgerloop run --config badgerloop.yaml --task task.yaml
badgerloop status RUN_ID --json
badgerloop resume RUN_ID
badgerloop report RUN_ID --format md
badgerloop metrics RUN_ID --json
badgerloop cancel RUN_ID
```

The production profile targets Linux, Python 3.11+, Git and pytest, with the pinned CLIs in an approved local Docker image. Select Codex or OpenCode independently for the implementer, reviewer and final reviewer, and set their model identifiers in the operator configuration environment.

## Example task

```yaml
id: email-empty
goal: "Reject an empty email address using one new test."
acceptance: "is_valid_email('') returns False. Existing behavior is preserved."
test_paths: [tests/test_email.py]
production_paths: [src/email_check.py]
expected_red:
  kind: AssertionError
  message_contains: "assert True is False"
  phase: call
```

BadgerLoop will write the test, verify RED, implement GREEN, perform the dedicated REFACTOR stage, request independent reviews, and produce a final patch and evidence report.

## Project status and roadmap

The [technical specification](docs/README.md) and [GitHub backlog index](docs/backlog/README.md) describe the plan, with **36 tasks and 181 test scenarios**.

| Milestone | Scope | Status |
|---|---|---|
| Reference prototype | State machine, checkpoints and refactoring helpers | Available, simulated agent responses |
| Durable controller | Typed contracts, persistent state and recovery | Offline verified |
| Verified TDD | Git isolation, test discovery and independent validation | Offline verified |
| Multi-harness workflow | Codex and OpenCode adapters, review loops | Offline verified, live provider trials pending |
| CLI and accounting | Reports, cancellation, time and token budgets | Offline verified |
| Optimization and release | Context selection, live integration tests and measurement | Tooling available, live pilot and human decision pending |

## Contributing

Implement the tool itself using TDD. Select one scenario from the backlog, establish the expected failure, write the smallest implementation, refactor and run regression tests. Follow applicable repository instructions and avoid unrelated changes.

Use simulated harness responses and temporary Git repositories for offline tests. Live model tests must be opt-in, with explicitly configured credentials and resource limits.

## Safety and limitations

BadgerLoop is designed to provide an auditable development workflow. Passing tests and positive model reviews do not prove that software is free of defects. The production implementation must enforce process isolation and validate changes independently. The final decision remains with the human reviewer.

Live Codex and OpenCode provider compatibility and performance remain pending approved trials. The [paired pilot comparison](docs/performance.md#rl-36-paired-pilot-comparison) keeps the baseline default until a complete pilot preserves correctness and a human selects the optimized profile.
