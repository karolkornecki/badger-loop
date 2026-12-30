# Run protocol and recovery

[Documentation index](README.md)

<a id="s5"></a>
## File protocol and data models

### Run directory layout

```text
runs/<run_id>/
  lock                         # controller lock
  state.json                   # sole source for decisions
  task.json, config.json       # normalized, without secrets
  baseline.json, skills.json, instructions.json
  steps/<step_id>/
    request.json               # written once by the controller
    prompt.txt                 # context prepared for the role
    events.jsonl, stderr.log   # filtered process output
    raw.json                   # final response before normalization
    checks/                    # separate test, lint, and scope results
    result.json                # complete verified result
  diffs/                       # patches between snapshots and against the baseline
  history.jsonl, metrics.json  # views that can be regenerated
  report.md, report.json, final.patch
  cancel.request               # optional operator signal
```

Each step has its own random ID. CLI output goes first to a private adapter directory. Only the controller can publish requests, results, state, and metrics. The model receives a view of the input file or its contents on stdin. The model has no permission to write state. The controller builds the next request from approved data. This is how harnesses communicate, even after a session is lost.

### State after reserving the first Astra review

IDs and hashes in the examples are shortened for readability. Production models validate full UUIDs and full Git object IDs in the repository's format. The state and result examples show the relevant fields for one step. Persisted records include the complete history and evidence references.

```json
{
  "schema_version": 4,
  "run_id": "run-01",
  "revision": 8,
  "status": "RUNNING",
  "phase": "ASTRA",
  "pending": "step-04",
  "base_commit": "c0",
  "tree": "t3",
  "trees": {"base": "t0", "red": "t1", "green": "t2", "refactor": "t3"},
  "test_id": "tests/test_email.py::test_empty_email",
  "counts": {"ASTRA": 1, "OPUS": 0, "sessions": 4},
  "findings": {},
  "approval": null,
  "history": ["step-01", "step-02", "step-03"],
  "usage": {"total_tokens": 36000, "complete": true},
  "config_digest": "cfg1",
  "task_digest": "task1"
}
```

The initial state has phase=PREFLIGHT, revision=0, empty counters, history, and findings, and status RUNNING. Set pending, test_id, approval, and snapshots that are not yet known to null. Each write increments revision by one. Also record CLI versions, instruction and skill digests, UTC timestamps, elapsed runtime, and the reason for stopping. Verify each counter separately against history and pending. The sessions counter includes review rounds.

### Request and result for the same review

```json
{
  "schema_version": 4,
  "run_id": "run-01",
  "step_id": "step-04",
  "phase": "ASTRA",
  "role": "reviewer",
  "model_alias": "astra",
  "round": 1,
  "tree_before": "t3",
  "review_mode": "FULL",
  "task_ref": "task.json",
  "diff_ref": "diffs/base-t3.patch",
  "evidence_refs": ["steps/step-01/checks/red.json", "steps/step-02/checks/suite.json"],
  "open_findings": [],
  "allowed_files": [],
  "skills": []
}
```

```json
{
  "schema_version": 4,
  "run_id": "run-01",
  "step_id": "step-04",
  "phase": "ASTRA",
  "tree_before": "t3",
  "response": {
    "verdict": "CHANGES_REQUIRED",
    "decisions": [],
    "new": [
      {
        "severity": "MAJOR",
        "path": "src/email_check.py",
        "line": 4,
        "problem": "The condition also changes the result for a non-empty address.",
        "evidence": "The branch returns False for a@b.pl.",
        "suggestion": "Restrict the new branch to the empty string."
      }
    ]
  },
  "facts": {
    "ok": true,
    "exit_code": 0,
    "tree_after": "t3",
    "changed_files": [],
    "scope_ok": true,
    "review_mode": "FULL"
  },
  "usage": {
    "input_total": 12000,
    "cache_read": 8000,
    "cache_write": null,
    "output_total": 1000,
    "reasoning_subset": 400,
    "elapsed_ms": 29000,
    "complete": true
  }
}
```

The example shows a reviewer finding. SOL must check the hypothesis even if the baseline check does not substantiate it. The agent generates only response. The adapter binds it to a specific process and request. Metadata, facts, and usage come from the controller and tools. Reject attempts by the model to supply those fields.

### Types and validation

- Files use UTF-8 without a BOM and contain one JSON object unless the extension is JSONL. Reject unknown and duplicate keys, NaN, Infinity, empty required rationales, unknown versions, mismatched types, and multiple documents. Use strict and extra=forbid in Pydantic. Check for duplicate keys before converting to a dictionary.
- The common request and result header contains schema_version, run_id, step_id, phase, and tree_before. Also verify the current pending value, the SHA-256 digest of the frozen request recorded in state at reservation time, and that the file comes from the expected directory. Reference paths are relative to the run directory. Reject paths outside it, symbolic links, and absolute paths.
- Include allowed_files for roles that write, and include green_tree and the list of skill names for REFACTOR. For review include mode, round, and all open findings. For FIX include all findings with their IDs. round is null outside review. Represent absent lists as empty arrays. Store large evidence artifacts in referenced files.
- Each Facts object contains ok, exit_code, tree_after, changed_files, and scope_ok. For RED, require test_id, added_ids, removed_ids, expected_failure, and evidence of the failure. A failed or blocked attempt that identified no test records test_id as null. For GREEN, REFACTOR, FIX, and VALIDATE, require test_id, test_frozen, passed, suite_passed, checks_passed, and references to results. REFACTOR adds skills_ok. Review requires review_mode and an unchanged tree. Validate conditional facts according to the phase.
- Infrastructure errors use a separate Failure type with a code, phase, log reference, and indicators for whether the process terminated and its effects are known. Do not fabricate a response. A schema error or uncertain result after invocation starts leaves pending in place for diagnosis.
- The domain model is the source of the schemas. Export separate files for RED, GREEN, REFACTOR, REVIEW, and FIX. For each object, set additionalProperties=false, list required fields explicitly, define enum values, and specify which fields accept null. Validate dependencies between fields locally as well when the provider accepts only a subset of JSON Schema.

| Role | Model response fields | Allowed values and checks |
|---|---|---|
| RED | verdict, reason | TEST_WRITTEN or BLOCKED. The collector computes the ID. |
| GREEN | verdict, reason | IMPLEMENTED or BLOCKED. Success requires a production code change. |
| REFACTOR | verdict, reason, evidence | REFACTORED, NO_CHANGE, or BLOCKED. Every outcome requires a nonempty rationale and evidence. |
| REVIEW | verdict, decisions[], new[] | APPROVED or CHANGES_REQUIRED. A decision contains id, action = CLOSE or KEEP, and reason. A new finding has the fields shown in the example. |
| FIX | verdict, answers[] | RESPONDED. Each answer contains id, action, reason, and evidence. Report an inability to fix a finding as BLOCKED on that finding. |
| VALIDATE | No model | Internal CHECKED result derived from the actual checks. |

When generating schemas, keep the full state schema out of the material sent to the model. By default, limit descriptive fields to 4,000 characters each and new findings to 50 per round. Report an oversized result explicitly. Preserve all blocking findings instead of truncating them silently.

<a id="s6"></a>
## Reliability, concurrency, and resumption

1. Acquire exclusive file locks for the run and its associated working copy. Hold them from the initial read through process termination and result application. Use flock on a local filesystem for synchronization. The presence of a lock file alone does not establish that a process is running.
2. Read state and verify its schema, version, snapshot, and limits. If pending exists, use the recovery procedure. Check for cancellation and verify the time remaining.
3. Build the request in a new directory. After writing the request durably, atomically publish the state with pending and the counter reservation. Start the process only after reservation is complete. An orphaned directory created before reservation cannot authorize a start.
4. Collect logs, process status, independent checks, the result, and usage. Write result.json exactly once. For durable files, write to a temporary file in the same directory, flush and fsync it, rename it atomically, and fsync the directory. Restrict directory permissions to the owner.
5. Check IDs, the result, state conditions, and the current snapshot. In one state write, append the step to history, update status and phase, record usage, and clear pending. Then regenerate the history log and report. Use a single authoritative state file.
6. On process shutdown, save the patches designated for retention and the report. Release the lock even when an exception occurs. Reading corrupt state never triggers automatic initialization.

| Situation | resume behavior |
|---|---|
| No pending step, complete history, and matching tree | Prepare the next allowed step. |
| Pending step with a valid result, and the tree matches tree_after | Apply the result once without invoking a model. |
| Pending step with a missing or corrupt result | Set RECOVERY_REQUIRED. Preserve the directory and counter, and check descendant processes. |
| Result already in history | Leave counters, cost, and phase untouched. The report can be regenerated. |
| Prompt, skill, instruction, or code version differs from the expected version | Stop resumption. Identify the specific conflict and preserve the evidence. |
| Unknown state after a timeout | Stop the process group. If the state is uncertain after interruption, proceed to diagnosis. |
| Terminal state | Read the result without performing new work. |

To recover a run, the operator first verifies that the old process has stopped. If a complete, trustworthy result exists, the operator can retry consume alone. Otherwise, preserve the patch, archive the run, and start a new one from a verified baseline. Leave counters and approvals as recorded. The mechanism applies a result once. An external CLI invocation may already have occurred when a failure intervenes.

### Artifact protection and retention

Controller-published files use owner-only permissions. Provider credential values and recognizable credential forms are redacted from logs, agent responses, evidence and prompt context before they become reusable artifacts. Immutable task and configuration inputs containing sensitive material are rejected before publication. Keep the retained private copy and its Git metadata alongside the run record for patch reconstruction.

The retention API in `badgerloop.storage.retention` provides `plan_cleanup(config)` for a read-only preview. Age is measured from the recorded state update time, or the state file's modification time for older records. RUNNING, RECOVERY_REQUIRED, NEEDS_HUMAN_ATTENTION, pending and locked runs remain protected regardless of age. Only verified UUID-named managed run directories and their registered private copies can become eligible. Symbolic links, unrecognized artifacts and inconsistent ownership are reported and exclude the affected run. `apply_cleanup(config, run_ids)` requires an explicit selection of eligible run IDs and rechecks eligibility under the run and supervisor locks. No automatic cleanup takes place.
