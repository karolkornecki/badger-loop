# CLI and configuration

[Documentation index](README.md)

<a id="s4"></a>
## User interface and configuration

### Intended CLI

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

- **doctor** checks syntax, versions, program availability, rules, skills, and isolation. It displays “unverified” for model access when checking access would require a request. It starts no paid session.
- **run --dry-run** plans phases, paths, and budget without invoking models or running project tests. **run** prints the run_id and report location and performs the full run. Machine-readable mode writes one JSON object to stdout. Diagnostics go to stderr.
- **status** reads the latest complete state without blocking the agent. **resume** verifies version identity, resources, and pending. Completed runs stay closed. **report** and **metrics** work offline.
- **cancel** publishes a stop request in a separate file. The controller checks for it between steps and while supervising a process. It stops descendants, preserves evidence for inspection, and starts no further model. If the controller cannot confirm termination, diagnostics are required.

| run/resume exit code | Status | Operator action |
|---:|---|---|
| 0 | READY_FOR_HUMAN_REVIEW | Open the report and review the patch. |
| 2 | NEEDS_HUMAN_ATTENTION | Resolve the dispute, investigate the test that already passes, or address the scope blocker. |
| 3 | FAILED | Inspect the evidence for the test, configuration, or process failure. |
| 4 | RECOVERY_REQUIRED | Verify the incomplete step and artifact integrity. |
| 5 | BUDGET_EXCEEDED | Review usage and decide whether to start a new run. |
| 6 | CANCELLED | Inspect the changes made before cancellation. |
| 7 | BUSY | Another controller holds the lock. Leave the state untouched. |

RUNNING is an active run status. BUSY describes an attempt to acquire a lock. Read commands return 0 after a successful read regardless of the task status. Report a missing or invalid report as a delivery error with exit code 3, and allow regeneration without new sessions.

### Example badgerloop.yaml

```yaml
version: 4
repo: ./example-project
runs_dir: ./var/badger-loop/runs
workspace_dir: ./var/badger-loop/workspaces
isolation_profile: linux-isolated
models:
  sol: {harness: codex, id_env: SOL_MODEL}
  astra: {harness: codex, id_env: ASTRA_MODEL}
  opus: {harness: opencode, id_env: OPUS_MODEL, agent: badgerloop-reviewer}
review:
  astra_limit: 3
  opus_limit: 3
  astra_delta: false
  opus_require_full: true
  reuse_sessions: false
refactor:
  mandatory_skills: [badgerloop-preserve-behavior]
  optional_skills:
    - {name: badgerloop-simplify, when: production_changed}
validation:
  profile: pytest
  suite: [python3, -m, pytest, -q]
  checks:
    - [python3, -m, ruff, check, .]
  parallel: false
  cache_checks: false
budget:
  max_sessions: 13
  soft_tokens: 120000
  hard_tokens: 200000
  opus_reserve: 25000
  unknown_usage: stop
  step_seconds: 900
  run_seconds: 1800
  output_bytes_per_stream: 8388608
  target_tokens:
    RED: 10000
    GREEN: 15000
    REFACTOR: 18000
    ASTRA: 20000
    ASTRA_FIX: 12000
    OPUS: 25000
    OPUS_FIX: 12000
retention_days: 14
```

Read configuration from a source the operator trusts. Resolve global paths relative to the configuration directory. Keep the state store and working copies outside the source repository. Validate types without converting strings to numbers, require unique keys and reject unknown fields, and enforce positive limits, 1–3 rounds, 5–13 sessions, soft_tokens ≤ hard_tokens, and opus_reserve < hard_tokens. The operator approves isolation profiles and commands independently of the task text. Commands are argument arrays. The example assumes Ruff is installed. For a project without Ruff, use its required checks.

The SOL_MODEL, ASTRA_MODEL, and OPUS_MODEL variables must contain actual IDs available to the account. OpenCode requires a provider and model ID. A missing variable or silent model substitution stops the invocation. Keep credentials out of YAML, prompts, state, and reports.

### Example task.yaml

```yaml
id: email-empty
goal: "Add one test for rejecting an empty email address and implement the behavior using TDD."
acceptance: "is_valid_email('') returns False. The existing behavior for a@b.pl stays the same."
test_paths: [tests/test_email.py]
production_paths: [src/email_check.py]
expected_red:
  kind: AssertionError
  message_contains: "assert True is False"
  phase: call
```

This task targets the [end-to-end example project](testing.md#first-end-to-end-example). Match the failure signature to the stable output and version of the test runner. Paths are exact names relative to the project root. The first version accepts no globs. The lists are disjoint. Expanding the scope or changing the expected failure requires a newly approved task definition. The id field is a label, and the controller generates its own run_id.

For the Linux container runtime, provide a locally installed, operator-approved image containing the pinned Codex and OpenCode CLIs, Git, the configured Python test runner, and required check executables. Select it with `--image IMAGE` or `BADGERLOOP_IMAGE`; otherwise the isolation profile name is used as the local image name. No image is pulled automatically. Provider credentials are passed only to agent containers through the supported provider environment variables. Additional approved provider variable names can be listed in `BADGERLOOP_PROVIDER_ENV` (comma separated). Validation containers run offline with no provider credentials.

Read commands locate run directories using `--runs-dir PATH`, `BADGERLOOP_RUNS_DIR`, or the configured runs directory. Completed runs remain available for offline report and metrics generation.

The mandatory REFACTOR list must include `badgerloop-preserve-behavior`. The current optional rule is `production_changed`; selected skills are deduplicated in configuration order and recorded in the request, skill check and report. SOL and Astra use Codex without an agent override. Opus uses OpenCode with the `badgerloop-reviewer` agent. Unsupported model fields and selection rules are configuration errors before any session starts.

Optional `validation.parallel` runs independent required checks in isolated read-only containers with separate output directories. `validation.cache_checks` reuses successful required-check evidence within a running controller on matching immutable inputs, and records cache hits explicitly. RED, baseline, pytest evidence and final validation always execute fresh. Enable these experimental options only for deterministic checks.
