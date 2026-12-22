# Foundations and durability

[Backlog index](README.md) · [Documentation index](../README.md)

<a id="rl01"></a>
## RL-01 · Models and versioning

**P0** · Dependencies — none · Modules — `domain/models.py, schemas/`

Define request, response, facts, error, and state types. Export separate schemas for each role.

**Acceptance criterion.** Valid fixtures pass validation. For each invalid fixture, validation reports the field name and starts no process.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-01-01 | U | Valid initial state with the current schema version | Serialize and read it back | The same state with zero counters and no pending or approval |
| RL-01-02 | U | Reference prototype state without schema_version | Load with the current state loader | Resumption is refused and the original is preserved |
| RL-01-03 | K | Result with an unknown verdict or facts in the model response | Validate the role response | Both variants are rejected before advance |
| RL-01-04 | K | JSON with a duplicate key or NaN | Decode | An unambiguous input error |
| RL-01-05 | K | Schemas generated from the models | Compare with versioned reference schemas | No unapproved differences for any role |

<a id="rl02"></a>
## RL-02 · Configuration and task

**P0** · Dependencies — [RL-01](#rl01) · Modules — `config.py`

Load YAML and resolve paths and model aliases. Freeze a configuration without secrets.

**Acceptance criterion.** The [configuration and task examples](../cli-and-configuration.md#example-badgerloopyaml) produce valid models and reproducible digests.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-02-01 | U | Valid YAML and three model variables | Load configuration | Three explicit models and paths relative to the configuration directory |
| RL-02-02 | U | Round limit of 0 or 4, negative duration, or reserve equal to the limit | Load configuration | Each variant reports the appropriate field error |
| RL-02-03 | U | Missing OPUS_MODEL | Check configuration | No fallback model and zero invocations |
| RL-02-04 | U | Same path in test_paths and production_paths | Load the task | Conflicting permissions are rejected |
| RL-02-05 | U | Unknown key, duplicate key, or object-construction tag | Parse YAML | Rejection without executing the contents |

<a id="rl03"></a>
## RL-03 · Deterministic state machine

**P0** · Dependencies — [RL-01](#rl01) · Modules — `domain/transitions.py`

Move the reference prototype's rules into advance. Separate status from phase and keep disk operations outside the function.

**Acceptance criterion.** Every allowed step has a defined successor. Errors leave the input untouched.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-03-01 | U | PREFLIGHT with valid evidence | Apply the event | Phase becomes RED, and the function itself starts no process |
| RL-03-02 | U | GREEN result when RED is expected | Apply the result | Transition error and byte-for-byte identical state |
| RL-03-03 | U | Result for a different run_id, step_id, or tree_before | Apply each fixture | No result is accepted |
| RL-03-04 | U | Terminal state | Attempt another transition | No invocation or counter increment |
| RL-03-05 | U | Identical state and result pair | Call advance twice independently | Equal outputs and unchanged input state |

<a id="rl04"></a>
## RL-04 · State store and locking

**P0** · Dependencies — [RL-01](#rl01) · Modules — `storage/state.py`

Write state atomically and protect concurrent access. Use separate step directories.

**Acceptance criterion.** Reads see either the complete old version or the complete new version. Only one controller can write.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-04-01 | I | New run directory | Initialize | A unique ID and owner-only files |
| RL-04-02 | I | Failure after file fsync and before rename | Read again | The old state is complete and valid |
| RL-04-03 | I | Process A holds the lock | Process B tries to start | BUSY and no new step directory |
| RL-04-04 | I | Process A terminated with an exception | Process B acquires the lock | The lock was released even though the lock file still exists |
| RL-04-05 | I | Corrupt state file | Load state | RECOVERY_REQUIRED without falling back to empty state |

<a id="rl05"></a>
## RL-05 · Step reservation and at-most-once result application

**P0** · Dependencies — [RL-03](#rl03), [RL-04](#rl04) · Modules — `storage/receipts.py`

Introduce prepare and consume with revision, pending, and durable reservation.

**Acceptance criterion.** Rereading state never double-counts a session, round, or usage.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-05-01 | I | First Astra review | Reserve before starting the CLI | Astra counter is 1 and pending points to the durable request |
| RL-05-02 | I | Same pending value on the next prepare | Retry | The same directory is used and a new invocation is prohibited |
| RL-05-03 | I | Valid result already in history | Repeat consume | Identical state, history, and usage total |
| RL-05-04 | I | Result in a different step directory | Read the result | Rejection with current pending preserved |
| RL-05-05 | I | Failure after creating the request but before reservation | Restart | The orphaned directory triggers neither a model invocation nor a round increment |

<a id="rl06"></a>
## RL-06 · Recovery and consistency checks

**P0** · Dependencies — [RL-05](#rl05) · Modules — `storage/recovery.py`

Implement the [resumption matrix](../run-protocol.md#s6) and regeneration of views.

**Acceptance criterion.** Uncertain state never triggers a repeat of work that writes code.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-06-01 | I | Process interrupted after publishing the result and before changing state | Resume with matching tree_after | One consume and zero repeat model calls |
| RL-06-02 | I | Pending after a code change and no response | Resume | RECOVERY_REQUIRED with the patch and reservation preserved |
| RL-06-03 | I | History applied and metrics.json missing | Regenerate views | Same totals and step order |
| RL-06-04 | I | Configuration or instruction digest changed | Resume | A conflict with its cause identified |
| RL-06-05 | I | Recorded tree_after differs from the current tree | Resume | Result is rejected and user files stay untouched |
