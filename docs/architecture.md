# Architecture and workflow

[Documentation index](README.md)

<a id="s1"></a>
## Product scope and starting point

### Two layers of TDD

1. **BadgerLoop as a tool.** One run adds exactly one new, executable test case to the user's project. Handling an empty email address is one example. Production changes must implement the behavior without introducing regressions.
2. **Developing BadgerLoop.** Each backlog task has several independent scenarios. Pick the first unmet scenario and write one failing test. Once it passes, improve the code structure, run the regression suite, and move on to the next scenario. Add failing tests one at a time as you work through the task.

### Agreed requirements and defaults

| Area | Rule |
|---|---|
| Implementation | Three fresh Codex SOL sessions, one each for RED, GREEN, and REFACTOR. Refactoring has its own set of skills. |
| Standards | Applicable project instructions, including AGENTS.md. A change to the standards during a run requires rebuilding the context. |
| Initial review | Codex Astra, with at most three invocations, including the first. |
| Final review | OpenCode Opus, with a separate limit of three invocations, including the first. |
| Fixes | Codex SOL responds to each finding individually. It can make a fix or explain why no change is needed. |
| Communication | Each step has its own request and result files. Only the controller writes the loop state. Steps do not depend on session memory. |
| Completion | A human receives the final result. There is no automatic commit, push, merge, publishing, or deployment. |

**Design decisions.** The first profile runs on Linux with Python and pytest. Opus resolves any remaining Astra findings. Automated work stops after the third Opus rejection. REFACTOR runs once, even when it concludes with a justified no-change result. After a fix, review returns to the appropriate reviewer. In the first version, the RED test is frozen, and any needed correction to it requires a human decision. Files are never reverted automatically. Performance thresholds and operational limits are proposed values to calibrate.

**Outside the first release** are agents working concurrently on the same tree, automatic migration of interrupted runs from the reference prototype, changes to submodules, handling multiple new cases in one run, dynamic provider switching, and automatic approval of changes.

### What to reuse from the reference prototype

| Component | State after inspecting the prototype | Change required for the initial release |
|---|---|---|
| core.py | init, prepare, advance, and consume functions, locking, atomic writes, counters, and step IDs | Versioning, the full contract, input validation, operational statuses, and reliable evidence |
| refactor.py | Skill manifest, prompt, path comparison, and scope checks | Separate metadata from the prompt and protect each stage and parent paths |
| refactor.schema.json and two skills | Example response format and instructions for SOL | Schemas for all roles, skill selection, and integration tests |
| test_core.py | All 24 tests passed during verification. Model responses are simulated, and one test uses real Git. | Retain coverage of existing behavior. Add a real test runner, CLI recordings, and live model trials. |
| Integration | The prototype lacks full execution adapters, an application CLI, budget accounting, and system isolation | Implement these as specified in the backlog. The [CLI examples](cli-and-configuration.md#s4) describe the intended API. |

The boolean fields in the prototype's test fixtures do not establish that any tests ran. In production runs, each such field must come from an observation the controller records in the step's directory.

<a id="s2"></a>
## Runtime architecture

The controller is the only process that selects the next phase. The domain module makes decisions based on the state and verified events. Separate adapters handle I/O. Each run has one controller process and its own copy of the source tree.

```text
CLI → RunController → StateStore → state.json / steps / report
          │
          ├── Policy + StateMachine    limits, transitions, decisions on findings
          ├── GitWorkspace             baseline, snapshots, scope, patch
          ├── ValidationEngine         pytest, lint, RED and GREEN evidence
          ├── ContextBuilder           rules, skills, diff, open findings
          ├── ProcessRunner            timeouts, isolation, logs
          │     ├── CodexAdapter       SOL and Astra
          │     └── OpenCodeAdapter    Opus
          └── Accounting               events, usage, time, reserve
```

### Stack and code layout

Use Python 3.11+, Linux with a local filesystem, Git, an isolation environment approved for the host, Codex CLI, and OpenCode CLI. The proposed dependencies are Pydantic 2 in strict mode for data models, PyYAML with a safe loader, jsonschema to validate generated contracts, and pytest for tests. argparse is sufficient for the CLI. Use pathlib, subprocess, fcntl, hashlib, decimal, and time.monotonic. Record verified versions in the dependency lockfile and the CLI compatibility matrix. Unit tests require no provider accounts.

```text
pyproject.toml                    # script badgerloop = badgerloop.cli:main
src/badgerloop/
  cli.py, config.py, controller.py, report.py
  domain/models.py, domain/transitions.py, domain/findings.py
  storage/state.py, storage/receipts.py, storage/recovery.py
  workspace/git.py, workspace/isolation.py, workspace/scope.py
  execution/process.py, execution/codex.py, execution/opencode.py
  validation/pytest_plugin.py, validation/evidence.py, validation/checks.py
  context/instructions.py, context/skills.py, context/build.py
  accounting/usage.py, accounting/budget.py, accounting/benchmark.py
  prompts/                        # red, green, refactor, review, fix, final
  schemas/                        # JSON Schema generated from the models
tests/
  unit/, integration/, contract/, e2e/, live/, fixtures/
examples/                         # configuration, task, example project
.agents/skills/                   # example instructions installed in the project
```

### Module interfaces

| Function | Input → output | Guarantee |
|---|---|---|
| load_config | file, environment → Config | Validate before writing or incurring costs. Keep secrets out of the model. |
| preflight | Config, Task → Baseline | Verify a clean baseline, model settings, rules, isolation, and baseline tests. |
| prepare | State, snapshot, budget → StepRequest or Stop | Reserve exactly one step. |
| build_context | StepRequest, artifacts → PromptBundle | Use a fixed order and data limit, with no permission to modify state. |
| execute | PromptBundle, process policy → RawRun | Capture exit code, termination, raw data, and elapsed time. |
| normalize | RawRun, role contract → AgentResponse, Usage | Verify format and consistency with the invocation. |
| verify | state, response, tree after execution → Facts | Collect controller observations and references to evidence. |
| advance | State, Receipt → State | Pure, deterministic function without disk or clock reads. |
| consume | step ID, receipt, current tree → State | Apply the effects of an event at most once. |
| render_report | State, history, metrics → Markdown, JSON | Reproducible report without LLM calls. |

<a id="s3"></a>
## Workflow and states

```mermaid
flowchart TD
    A[Preflight and baseline] --> B[SOL RED]
    B --> C[Verify expected failure]
    C --> D[SOL GREEN]
    D --> E[Verify tests and record GREEN]
    E --> F[SOL REFACTOR with skills]
    F --> G[Check for regressions and verify scope]
    G --> H[Astra]
    H -->|Findings and rounds remaining| I[SOL ASTRA_FIX and validation]
    I --> H
    H -->|Approval or third round| J[Opus]
    J -->|Findings and rounds remaining| K[SOL OPUS_FIX and validation]
    K --> J
    J -->|Third rejection| L[Human decision]
    J -->|Full approval| M[Final validation]
    M -->|All conditions met| N[Ready for human review]
```

The diagram shows the usual workflow. The table covers error cases. The phase identifies the current work, and the status determines whether the run can continue. Intermediate checks belong to the step that produced the change and require no additional session.

| Phase | Responsible party and success criteria | Next phase or outcome |
|---|---|---|
| PREFLIGHT | The controller verifies configuration, baseline, and isolation | RED or FAILED before invoking a model |
| RED | SOL adds one case. The controller confirms the expected failure. | GREEN. A test that already passes → NEEDS_HUMAN_ATTENTION. Test runner failure → FAILED. |
| GREEN | SOL changes the allowed implementation. The frozen test case and required checks pass. | REFACTOR or FAILED |
| REFACTOR | SOL reports REFACTORED or NO_CHANGE in line with the diff, and the tests pass | ASTRA. BLOCKED → NEEDS_HUMAN_ATTENTION. Regression → FAILED. |
| ASTRA | Read-only review that accounts for all previous findings | APPROVED → OPUS. Findings in rounds 1–2 → ASTRA_FIX. Findings in round 3 → OPUS with all open findings. |
| ASTRA_FIX | SOL answers every finding, and the controller checks the code | ASTRA. No automatic return to REFACTOR. |
| OPUS | Read-only review with an explicit decision on every dispute | APPROVED after full review → VALIDATE. Findings in rounds 1–2 → OPUS_FIX. Findings in round 3 → NEEDS_HUMAN_ATTENTION. |
| OPUS_FIX | Same as ASTRA_FIX | OPUS |
| VALIDATE | The controller compares the snapshot, runs all required checks, and verifies the test count and evidence | READY_FOR_HUMAN_REVIEW or FAILED. An external tree change → RECOVERY_REQUIRED. |

Check integrity and scope first in every phase that modifies code. A valid BLOCKED response without disallowed changes pauses the run for a human decision. A refusal or infrastructure error does not constitute a review verdict. Approval requires a recognized verdict.

### Invariants

- A new run has two independent counters initialized to zero. Reserving a review attempt increments the corresponding counter before the CLI starts. Resuming result application leaves that counter at its reserved value. An adapter error never triggers an automatic extra call.
- Full success with A Astra reviews and O Opus reviews requires 3 + A + O + (A − 1) + (O − 1) = **1 + 2A + 2O** agent invocations, or 5–13. Internal provider requests do not count as sessions. An interrupted run may have fewer than five sessions.
- Each review covers a specific tree. Final approval comes from Opus and applies to the exact version it reviewed. Any tree change invalidates that approval. After fixes for Opus, attribute Astra's approval only to the version Astra reviewed.
- Only READY_FOR_HUMAN_REVIEW indicates success. It requires full Opus approval, no blockers, complete TDD evidence, passing final validation, and matching trees before and after validation. Verify report delivery separately.
