# Operations and accounting

[Backlog index](README.md) · [Documentation index](../README.md)

<a id="rl25"></a>
## RL-25 · Usage and time normalization

**P0** · Dependencies — [RL-05](foundations.md#rl05), [RL-11](validation.md#rl11), [RL-16](agents-and-review.md#rl16), [RL-17](agents-and-review.md#rl17) · Modules — `accounting/usage.py`

Map both event formats to common units. Distinguish increments from cumulative totals. Account for errors.

**Acceptance criterion.** The [usage examples](../performance.md#what-to-measure) yield matching totals without double counting.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-25-01 | K | 12,000 input including 8,000 cached, and 1,000 output including 400 reasoning tokens | Normalize | 13,000 total and a 66.67% cache read ratio |
| RL-25-02 | K | Separate regular input of 4,000 and cache reads of 8,000 | Normalize | input_total is 12,000 |
| RL-25-03 | U | Two cumulative totals of 100 and 160 | Aggregate within one session | The resulting total is 160 |
| RL-25-04 | U | The same event IDs are loaded again | Regenerate metrics | Each event counts once |
| RL-25-05 | I | A session fails after usage was recorded | Generate the run report | Usage is visible even though the session failed |
| RL-25-06 | U | Data or pricing is unavailable | Calculate | Unknown fields are null, with no placeholder cost of zero |

<a id="rl26"></a>
## RL-26 · Limits and Opus reserve

**P0** · Dependencies — [RL-02](foundations.md#rl02), [RL-05](foundations.md#rl05), [RL-25](#rl25) · Modules — `accounting/budget.py`

Check the forecast before reservation and actual usage after the session. Record the reason for stopping.

**Acceptance criterion.** Budget decisions are deterministic, including after resumption.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-26-01 | U | Limit 200,000, usage 160,000, GREEN target 15,000, and a 25,000 reserve | Forecast | A forecast equal to the limit allows the session |
| RL-26-02 | U | Same case with usage of 160,001 | Forecast | BUDGET_EXCEEDED without incrementing the round |
| RL-26-03 | U | Usage of 175,000 and an OPUS target of 25,000 | Forecast | Opus can use the reserve without deducting it twice |
| RL-26-04 | U | No reliable usage and a stop policy | Attempt the next start | Stop with USAGE_UNKNOWN |
| RL-26-05 | U | Budget exceeded during the session | Receive the result | Facts and the overrun are persisted, with success withheld |
| RL-26-06 | U | Resume after using 1,750 of 1,800 seconds | Compute remaining time | At most 50 seconds for the next process |

<a id="rl27"></a>
## RL-27 · CLI and full controller

**P0** · Dependencies — [RL-06](foundations.md#rl06), [RL-07](validation.md#rl07), [RL-24](agents-and-review.md#rl24), [RL-26](#rl26) · Modules — `cli.py, controller.py`

Connect doctor, dry-run, run, status, resume, report, metrics, and cancel. Keep machine-readable output separate from diagnostics.

**Acceptance criterion.** The commands satisfy the [CLI contract](../cli-and-configuration.md#s4) without manual state edits.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-27-01 | E | Valid configuration | Run doctor and dry-run | Plan without model calls or project changes |
| RL-27-02 | E | Active process with a pending step | Run status --json | One object with phase and round number and no side effects |
| RL-27-03 | E | Cancellation request for an active session | Supervisor receives the signal | No next session, and CANCELLED is recorded after confirming termination |
| RL-27-04 | E | Completed run | Run resume, report, and metrics | Read the result without incurring new costs |
| RL-27-05 | E | Each terminal status and BUSY | CLI exits | Exit code matches the table and there is no misleading success message |

<a id="rl28"></a>
## RL-28 · End-to-end workflows without models

**P0** · Dependencies — [RL-27](#rl27) · Modules — `tests/e2e/`

Use two stand-in programs, realistic events, and real files, processes, Git, and pytest.

**Acceptance criterion.** Transitions are verified from invoking the CLI through generating the report, including after a failure.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-28-01 | E | Both reviewers approve immediately | Execute the full run | 5 sessions, 1 new test, and exactly 1 REFACTOR |
| RL-28-02 | E | Each reviewer rejects once and then approves | Execute the full run | 9 sessions, two fixes, and two rounds per reviewer |
| RL-28-03 | E | Each reviewer approves only in round three | Execute the full run | 13 sessions, 4 FIX steps, 3 Astra reviews, and 3 Opus reviews |
| RL-28-04 | E | Every review round rejects with different rationales | Execute the full run | 13 sessions, a human decision, and preserved blockers |
| RL-28-05 | E | Interruption after the SOL result and before applying it | Resume and finish | SOL does not repeat the edit, and the step is counted only once |
| RL-28-06 | E | A and O each range from 1 to 3 | Run all nine pairs as parameterized cases | 1 + 2A + 2O sessions and correct states |

<a id="rl29"></a>
## RL-29 · Artifact retention and protection

**P0** · Dependencies — [RL-28](#rl28) · Modules — `storage/, report.py`

Add redaction, permissions, explicit deletion rules, and retention of data needed for reconstruction.

**Acceptance criterion.** The owner can access the results, and sensitive material stays out of reports and prompts.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-29-01 | I | Dummy secret on stderr | Publish logs and report | A redaction marker replaces the value |
| RL-29-02 | I | Active run older than the retention period | Plan cleanup | Active or unresolved runs are skipped |
| RL-29-03 | I | Completed run past the retention period | Preview the plan | Only managed artifacts are listed, and user repository files are excluded |
| RL-29-04 | I | Symbolic link outside the allowed retention directory | Verify | The target is preserved and the invalid link is reported |

<a id="rl30"></a>
## RL-30 · Cost and performance report

**P1** · Dependencies — [RL-25](#rl25), [RL-27](#rl27) · Modules — `accounting/benchmark.py, report.py`

Record versioned rates, phase measurements, and aggregates. Leave subscription costs unknown where they cannot be established.

**Acceptance criterion.** The cost report distinguishes provider data, estimates, and missing measurements.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-30-01 | U | Disjoint input, cache, and output categories and example rates | Calculate with Decimal | Total matches a manual calculation that counts each category once |
| RL-30-02 | U | Sample of times from 1 to 20 seconds | Calculate statistics | Median of 10.5 seconds and nearest-rank p95 of 19 seconds |
| RL-30-03 | U | Attempts cost 60 units and 3 tasks were accepted by a human | Aggregate | 20 units per accepted task |
| RL-30-04 | U | No acceptances or incomplete cost records | Aggregate | Incomplete result or null with an explanation, without division by zero |
| RL-30-05 | I | Report covering sessions from both providers | Export | Separate rows by model and phase, with local check times shown separately |
