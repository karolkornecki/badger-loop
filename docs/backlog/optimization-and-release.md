# Optimizations and release

[Backlog index](README.md) · [Documentation index](../README.md)

<a id="rl31"></a>
## RL-31 · Compact context and repeat reviews

**P1** · Dependencies — [RL-15](agents-and-review.md#rl15), [RL-21](agents-and-review.md#rl21), [RL-23](agents-and-review.md#rl23), [RL-26](operations.md#rl26) · Modules — `context/build.py`

Add a compact mode and allow Astra to review deltas. Keep Opus reviews full.

**Acceptance criterion.** Comparing inputs shows that unnecessary data was omitted while required findings and evidence were retained.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-31-01 | U | Soft threshold exceeded | Build the prompt | Less unnecessary data, with required rules and open disputes still present |
| RL-31-02 | I | Subsequent Astra after a local fix, with deltas enabled | Prepare the diff | Diff from the last tree Astra reviewed, SOL answers, and access to the full code |
| RL-31-03 | I | Public API changed or the previous snapshot is missing | Select mode | FULL even with delta mode enabled |
| RL-31-04 | U | Subsequent Opus after a fix | Select mode | FULL against the original baseline |
| RL-31-05 | U | Full diff exceeds the size limit and no complete alternate channel exists | Prepare | Stop without recording a full review |

<a id="rl32"></a>
## RL-32 · Conditional skills and parameter selection

**P1** · Dependencies — [RL-10](validation.md#rl10), [RL-19](agents-and-review.md#rl19), [RL-30](operations.md#rl30) · Modules — `context/skills.py, config.py`

Implement the minimum mandatory set and deterministic selection rules. Record the selected names.

**Acceptance criterion.** Selection consumes no additional session and is reproducible from the inputs.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-32-01 | U | Production change and the production_changed rule | Select skills | Mandatory preserve-behavior and optional simplify are each selected once |
| RL-32-02 | U | Optional rule is not satisfied | Select skills | Only mandatory skills are selected |
| RL-32-03 | U | Unsupported rule name or model parameter | Run preflight | Explicit configuration error without silently changing parameters |
| RL-32-04 | E | Two REFACTOR instructions | Compare invocation counts | One REFACTOR session, names in the audit record, and no REFACTOR skills in FIX |

<a id="rl33"></a>
## RL-33 · Parallel checks and local caching

**P2** · Dependencies — [RL-14](validation.md#rl14), [RL-28](operations.md#rl28), [RL-30](operations.md#rl30) · Modules — `validation/checks.py`

Separate independent checks and allow optional caching with a complete key. Disable caching for RED and final validation.

**Acceptance criterion.** The speedup preserves decisions and the inputs to other checks.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-33-01 | I | Two independent checks and a test barrier | Start in parallel | Both start before the barrier is released and use separate directories |
| RL-33-02 | I | One check fails | Aggregate | The group fails and logs are preserved |
| RL-33-03 | U | Tool version, dependencies, or environment change | Compute the key | A new key even though the tree is identical |
| RL-33-04 | I | Matching cache entry in RED or VALIDATE | Execute checks | Fresh evidence from an actual execution |

<a id="rl34"></a>
## RL-34 · Review session resumption experiment

**P2** · Dependencies — [RL-28](operations.md#rl28), [RL-30](operations.md#rl30), [RL-31](#rl31) · Modules — `execution/, accounting/benchmark.py`

Compare resuming the same role with starting a fresh session under the same file protocol.

**Acceptance criterion.** The option starts disabled, and cost and accuracy can be compared across both variants.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-34-01 | U | Different role, model, run, or instruction version | Attempt to resume | The unrelated session is rejected |
| RL-34-02 | K | Matching previous review session | Build the invocation | An explicit ID is used, without a global lookup for the latest session |
| RL-34-03 | E | Resumed reviewer session | Complete the round | The counter increases, request and result are complete, and incremental usage is correct |
| RL-34-04 | E | CLI resumption support is unconfirmed before startup | Select mode | Fresh session from files under a single reservation |

<a id="rl35"></a>
## RL-35 · Live integration trials and release automation

**P1** · Dependencies — [RL-28](operations.md#rl28), [RL-29](operations.md#rl29), [RL-30](operations.md#rl30), [RL-31](#rl31), [RL-32](#rl32) · Modules — `tests/live/, CI, documentation`

Pin versions, preserve anonymized fixtures, and add conditional tests and installation instructions.

**Acceptance criterion.** Offline tests work without keys. A separate profile verifies the providers and the full run with real tools.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-35-01 | I | Clean CI environment without secrets | Install from the lockfile and run offline tests | All required tests run without a paid session |
| RL-35-02 | L | Approved SOL model and controlled repository | Run RED, GREEN, and REFACTOR | Three distinct sessions, test evidence, and explicit skills only in REFACTOR |
| RL-35-03 | L | Astra with a read-only policy | Review a controlled change | Correct contract, unchanged tree, and usage recorded or explicitly unavailable |
| RL-35-04 | L | Opus with real OpenCode | Review a controlled change | Unambiguous response, JSONL sample saved, and read-only profile verified |
| RL-35-05 | L | Complete configuration and a limited budget | Run the full workflow on the example project | The report matches the actual decision, without forcing APPROVED or changing the source repository |

<a id="rl36"></a>
## RL-36 · Pilot and decision on enabling optimizations

**P1** · Dependencies — [RL-35](#rl35) · Modules — `examples/, accounting/benchmark.py`

Compare variants on the agreed dataset and report results separately for time, resource use, and quality.

**Acceptance criterion.** Document a decision based on comparable trials and human review.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-36-01 | U | Unpaired tasks in the two variants | Build the comparison | Missing pairs are counted and incomparable results are excluded from conclusions |
| RL-36-02 | I | Same input dataset with fixed outcomes | Recompute the report twice | Identical medians, p95 values, and success counts |
| RL-36-03 | L | Approved pilot of 20–30 tasks | Compare the baseline and compact profiles | Report shows time distribution, costs, errors, acceptances, and missing data |
| RL-36-04 | U | Fewer tokens with worse correctness | Choose the default profile | The optimization is not promoted |
