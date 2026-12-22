# Agents and review

[Backlog index](README.md) · [Documentation index](../README.md)

<a id="rl15"></a>
## RL-15 · Building context for each role

**P0** · Dependencies — [RL-01](foundations.md#rl01), [RL-10](validation.md#rl10) · Modules — `context/build.py, prompts/`

Build the request view and versioned prompts using the [role context matrix](../performance.md#context-diffs-and-caching).

**Acceptance criterion.** Each stage has a deterministic template containing the required data without unrelated material.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-15-01 | U | Same stable context and different session IDs | Compare prompt prefixes | Identical stable instructions and no UUID in the prefix |
| RL-15-02 | U | GREEN after RED | Build the input | Test and failure reason are present, and refactoring skills are absent |
| RL-15-03 | U | FIX with an open and a closed dispute | Build the input | All open findings and their evidence, with unrelated history omitted |
| RL-15-04 | U | The diff contains a sentence directing a state change | Render | The sentence stays in a marked data block, and the role is unchanged |
| RL-15-05 | U | The full required material exceeds the limit | Build the input | A controlled refusal or access to every part with an index, without silent truncation |

<a id="rl16"></a>
## RL-16 · Codex adapter for SOL and Astra

**P0** · Dependencies — [RL-11](validation.md#rl11), [RL-15](#rl15) · Modules — `execution/codex.py`

Handle fresh sessions, model selection, role schema, JSONL, the final output file, and write policy.

**Acceptance criterion.** Recorded fixtures and the stand-in program verify the correct invocation for each role.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-16-01 | K | RED or ASTRA request | Build argv | Correct model, workspace-write for RED, read-only for Astra, and a fresh session |
| RL-16-02 | K | Successful completion with a separate result file and tool logs | Read output | One response from the correct file and separate metrics |
| RL-16-03 | K | turn.failed or a missing completion signal | Read output | No transition to the next phase |
| RL-16-04 | K | Missing final file, empty contents, or wrong schema | Read output | Rejection without reusing a result from a previous session |
| RL-16-05 | I | Stand-in program records stdin and cwd | Invoke the adapter | Correct prompt and working copy, with state inaccessible to the agent |

<a id="rl17"></a>
## RL-17 · OpenCode adapter for Opus

**P0** · Dependencies — [RL-11](validation.md#rl11), [RL-15](#rl15) · Modules — `execution/opencode.py`

Build a parser for the pinned CLI version that identifies the message end unambiguously and retains raw events.

**Acceptance criterion.** A valid verdict can come only from the final message in the correct session.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-17-01 | K | Final message split into fragments | Read JSONL | One assembled object with text order preserved |
| RL-17-02 | K | A tool emits its own JSON containing APPROVED | The intended assistant rejects the changes | CHANGES_REQUIRED comes from the assistant |
| RL-17-03 | K | Error after partial JSON or an interrupted stream | Finish processing | The partial result is rejected |
| RL-17-04 | K | Unrelated session ID, unknown version, or two final results | Validate | Ambiguity stops the adapter |
| RL-17-05 | I | Stand-in program checks flags and read access | Start | Opus and badgerloop-reviewer are selected explicitly, with no automatic tool approvals |

<a id="rl18"></a>
## RL-18 · Separate RED and GREEN sessions

**P0** · Dependencies — [RL-14](validation.md#rl14), [RL-16](#rl16) · Modules — `controller.py`

Connect SOL to the validation gates. Each step has its own artifacts and contract.

**Acceptance criterion.** The minimal example reaches REFACTOR with a documented failure and success.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-18-01 | E | Valid start and simulated SOL | Execute the first two sessions | Two distinct step_id values, the same test_id, and evidence in the correct order |
| RL-18-02 | E | SOL returned TEST_WRITTEN without changing code | Check RED | No GREEN and no accepted failure evidence |
| RL-18-03 | E | SOL declared IMPLEMENTED despite a failing result | Check GREEN | FAILED with a log of the actual failure |
| RL-18-04 | E | SOL reported BLOCKED with a rationale and no code change | Apply the result | NEEDS_HUMAN_ATTENTION and no further sessions |

<a id="rl19"></a>
## RL-19 · Dedicated REFACTOR agent

**P0** · Dependencies — [RL-10](validation.md#rl10), [RL-18](#rl18) · Modules — `context/skills.py, controller.py`

Invoke a separate SOL session with the selected skill names. Check that the verdict matches the actual diff.

**Acceptance criterion.** REFACTOR runs once, allows a no-change outcome, and keeps the passing GREEN snapshot available.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-19-01 | E | Passing GREEN and two approved skill instructions | Start REFACTOR | One prompt contains both names and excludes the hash manifest |
| RL-19-02 | E | Tree identical to GREEN and a justified NO_CHANGE | Check | Transition to ASTRA without a forced change |
| RL-19-03 | E | NO_CHANGE with a change, or REFACTORED without a change | Validate each pair | The inconsistency stops the step |
| RL-19-04 | E | An allowed file changes and behavior is preserved | Run tests and check scope | A separate tree and refactoring diff are recorded |
| RL-19-05 | E | A test fails after the change | Check | FAILED, with GREEN and the failed attempt's diff available and no Astra invocation |
| RL-19-06 | E | Agent reports BLOCKED on an unchanged tree | Validate | NEEDS_HUMAN_ATTENTION without rollback |

<a id="rl20"></a>
## RL-20 · Findings and disputes ledger

**P0** · Dependencies — [RL-03](foundations.md#rl03) · Modules — `domain/findings.py`

Assign durable IDs, keep the change history, and verify decisions from both reviewers.

**Acceptance criterion.** Every open finding is preserved, and closing one requires a reviewer decision.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-20-01 | U | Two new Astra findings | Record them | Two unique IDs with author and round |
| RL-20-02 | U | Only MINOR and INFO findings | Evaluate APPROVED | Approval is possible and suggestions are preserved in the report |
| RL-20-03 | U | Open blocker and APPROVED verdict | Attempt to approve | Contract error |
| RL-20-04 | U | Missing, unrelated, or duplicate decision ID | Apply the review | The entire set is rejected without closing any of its findings |
| RL-20-05 | U | SOL disputes the finding | Reviewer first decides KEEP and then CLOSE | The finding remains open until CLOSE, and the history is complete |
| RL-20-06 | U | Opus takes over an Astra finding | Decide explicitly | Same ID and both authors in history |

<a id="rl21"></a>
## RL-21 · Astra review loop

**P0** · Dependencies — [RL-05](foundations.md#rl05), [RL-16](#rl16), [RL-19](#rl19), [RL-20](#rl20) · Modules — `controller.py, domain/transitions.py`

Connect FULL review input, round reservation, and transitions following Astra's decision.

**Acceptance criterion.** Astra performs up to three reviews, leaves files untouched, and leaves the other counter intact.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-21-01 | E | Approval on the first attempt | Complete ASTRA | Direct transition to OPUS without FIX |
| RL-21-02 | U | CHANGES_REQUIRED in round one or two | Controller decides | ASTRA_FIX, with the round increment deferred until the next reservation |
| RL-21-03 | U | CHANGES_REQUIRED in round three | Controller decides | OPUS receives all open findings, and there is no fourth attempt |
| RL-21-04 | I | Process error after reserving the third round | Resume | No fourth invocation, and the failure is treated as an error |

<a id="rl22"></a>
## RL-22 · SOL responses to findings

**P0** · Dependencies — [RL-14](validation.md#rl14), [RL-16](#rl16), [RL-20](#rl20) · Modules — `controller.py, domain/findings.py`

Handle both FIX phases, validation after a fix, and an answer to every finding.

**Acceptance criterion.** Preserve reviewer identity, frozen tests, and an individual status for each answer.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-22-01 | U | Two findings and one answer | Validate | Rejection without a partial state change |
| RL-22-02 | U | FIXED without a tree change | Verify | Inconsistency error |
| RL-22-03 | E | A fix and an independent dispute in the same response | Checks pass | Both findings await a decision and the run returns to the correct reviewer |
| RL-22-04 | E | DISPUTED with concrete evidence and no diff | Validate | Return to review is allowed without REFACTOR |
| RL-22-05 | E | Every finding requires a disallowed test change | SOL answers BLOCKED for all | Human decision with no further modification attempt |
| RL-22-06 | E | Regression after a fix | Run local checks | FAILED with no further review of the failing version |

<a id="rl23"></a>
## RL-23 · Final Opus review

**P0** · Dependencies — [RL-17](#rl17), [RL-21](#rl21), [RL-22](#rl22) · Modules — `controller.py, domain/transitions.py`

Require a full review of the current version and a decision on findings inherited from Astra.

**Acceptance criterion.** Only APPROVED from a full review records approval for a specific tree.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-23-01 | E | Astra leaves a dispute open after three rounds | Opus closes it with evidence | VALIDATE is allowed without another Astra review |
| RL-23-02 | E | Opus requests a change in the first round | SOL fixes the code and passes the tests | Return directly to Opus with the Astra counter unchanged |
| RL-23-03 | E | Third Opus rejection | Apply the result | NEEDS_HUMAN_ATTENTION, with no fourth round or final unreviewed fix |
| RL-23-04 | U | DELTA mode for the final Opus review | Attempt to approve | No approval |
| RL-23-05 | U | Recorded approval and a different tree | Check validity | The approval cannot authorize success |

<a id="rl24"></a>
## RL-24 · Final validation and report

**P0** · Dependencies — [RL-08](validation.md#rl08), [RL-14](validation.md#rl14), [RL-23](#rl23) · Modules — `validation/checks.py, report.py`

Run the full suite, compare snapshots, and generate Markdown, JSON, and a patch.

**Acceptance criterion.** The report ties the result, baseline, versions, tests, sessions, findings, and limitations to the specific task.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-24-01 | E | Full APPROVED and all checks passing | Finalize | READY_FOR_HUMAN_REVIEW and a patch reproducible against the baseline |
| RL-24-02 | E | Missing RED evidence or an open blocker | Finalize | Success is withheld despite the positive verdict |
| RL-24-03 | E | Validation changed code or the source changed after review | Compare snapshots | Readiness status is withheld |
| RL-24-04 | E | The last full check failed | Write the report | FAILED, with failure evidence and the version from before the check preserved |
| RL-24-05 | I | Writing the report failed after the result was persisted | Run report again | The report is regenerated without invoking another model |
