# Performance and budgets

[Documentation index](README.md)

<a id="s10"></a>
## Performance, tokens, and time

### What to measure

Record agent sessions, provider requests, tool calls, and local processes separately. Measure elapsed process time from start to finish, and separately measure test time, prompt construction, wait time, and total run time. Use a monotonic clock for durations and UTC timestamps for correlation. When resuming, include runtime already consumed. Record failed and cancelled invocations even if there is no applied domain result.

| Metric | Calculation |
|---|---|
| input_total | All input tokens after normalizing provider semantics, including reused context |
| cache_read, cache_write | Subsets accounted for under the provider's rules. Count them only once in input_total. |
| output_total, reasoning_subset | All output and its explicitly reported reasoning subset. If the provider reports the categories separately, the adapter normalizes them before aggregation. |
| total_tokens | input_total + output_total. If either is missing, the sum is incomplete. |
| cache_hit_ratio | Sum of cache_read divided by sum of input_total across records where both values are present, provided the denominator is positive |
| Cost | Sum of disjoint categories × corresponding dated model rates in the stated currency, after unit conversion. Missing rates or plan-based billing mean there is no verified amount. |
| Cost per accepted task | Total cost of all attempts in the group divided by the number of tasks accepted by a human. Return null if the denominator is zero. |

For Codex, read usage from turn.completed. For each pinned version, use a sample to establish whether a record is an increment or a cumulative total. For cumulative totals, use the last reliable total or differences between successive values for the same counter. Apply the same approach to OpenCode. Count either partial events or the final summary to avoid double counting. Give each observation a stable key consisting of run_id, step_id, and either the event ID or its position in one durable stream. Persist observations once. Account-wide statistics cannot establish usage for an individual task.

For example, 12,000 input tokens including 8,000 cache_read, plus 1,000 output tokens including 400 reasoning_subset, total 13,000 tokens with a 66.67% cache read ratio. If the provider reports 4,000 regular input tokens and 8,000 cache read tokens separately, normalization must produce the same result. Record null for unavailable data. Preserve the difference between unknown usage and zero.

### Deciding whether to start another session

1. Check that the transition is allowed and check cancellation, remaining time, session count, and review counter. Local validation and report generation consume no sessions.
2. With unknown_usage=stop, incomplete usage blocks the next session and yields BUDGET_EXCEEDED with reason USAGE_UNKNOWN. Missing cache read data still allows a total token check when total input and output are known.
3. At soft_tokens, switch to a more compact context while retaining all applicable rules and evidence. Before the step, calculate the forecast as usage so far + target_tokens for the phase + reserve. Set the reserve to opus_reserve before each session other than OPUS, including OPUS_FIX. The OPUS forecast includes its own target without a second reserve.
4. If the forecast exceeds hard_tokens or the time or session limit has been reached, skip the model invocation. A forecast equal to the limit is allowed. A rejected start leaves counters unchanged. If actual session usage exceeds hard_tokens, retain evidence, report BUDGET_EXCEEDED, and withhold success.
5. The CLI may provide actual usage only at completion. This mechanism limits subsequent invocations, and charges can still grow while a process is running. An absolute spending limit requires additional enforcement by the provider.

### Context, diffs, and caching

| Phase | Required material | What can be omitted |
|---|---|---|
| RED | Criterion, standards, similar test, and relevant API excerpt | Logs from past runs and REFACTOR skills |
| GREEN | Frozen test, RED failure message, required contract, and production files | Full logs of passing tests elsewhere in the suite |
| REFACTOR | Diff through GREEN, test, selected skills, allowed files, and invariants | Internal UUIDs, hash manifests, and CLI history |
| First Astra review and Opus | Full diff from baseline, TDD evidence, separate diff from GREEN, and open findings | Unrelated logs and conversation history |
| Subsequent Astra review | If enabled, delta from its previous review, SOL answers, all open findings, and access to the full code | Closed disputes that do not affect the current scope |
| FIX | Findings with evidence, relevant excerpts, latest changes, and constraints | Other skills and full reviewer conversations |

Put stable instructions first and variable data second. Treat cache hits and sharing across models as unverified. Require full Opus review in every round in the initial profile. When using Astra deltas, fall back to the full diff if the public contract, dependencies, or module boundaries change, if the previous snapshot is missing, or if the scope is uncertain. If required material is too large, provide verified portions with an index. Stop the step if a complete review remains impossible. Never truncate a required diff silently.

Use fresh sessions by default. The opt-in `review.reuse_sessions` experiment resumes Opus only after the pinned OpenCode CLI advertises `--session`. The exact session must match the run, role, model, CLI and stable instruction prefix. Each invocation consumes a round and records its own usage. Astra remains fresh until its resumption and incremental usage contract is verified. A local-check cache is optional. Its key includes the tree, command, tool versions, dependencies, configuration, environment, and test profile. Run fresh checks for the first RED failure and for final validation. Run checks concurrently only when they use independent input copies and output directories.

### Measurement plan

Collect 20–30 comparable tasks across at least three complexity levels. Use the same revisions, models, budgets, and criteria in the control and optimized variants. The experiment requires separate approval of usage. Report the median, nearest-rank p95, distribution of review rounds, percentage of missing data, number of human acceptances, regressions, and cost per accepted task. Report cold-cache and warm-cache results separately. The previously discussed 30–40% range is a hypothesis. Claim savings only after measuring them. Enable an optimization only if it preserves correctness and all required checks.

### Versioned rate exports

Use `badgerloop report RUN_ID --rates rates.json --format json` to attach an operator-approved rate schedule to a run. Rates are decimal currency units per million tokens, with a schedule version, effective date and currency. Example rates are illustrative.

```json
{
  "version": "example-v1",
  "effective_date": "2026-01-01",
  "currency": "USD",
  "rates": [
    {
      "harness": "opencode",
      "model_id": "provider/model",
      "billing": "metered",
      "input_rate": "3",
      "cache_read_rate": "0.3",
      "cache_write_rate": "4",
      "output_rate": "15"
    }
  ]
}
```

The recorded schedule is used for later offline report regeneration. Subscription billing, absent category rates and incomplete usage produce null cost estimates with a reason. Measured provider usage and local-check timings are reported separately from estimated costs.

Repeated Astra reviews can opt into delta input with `review.astra_delta: true`. The controller records the selected baseline tree and diff in the frozen request. A delta requires a previous accepted Astra review followed by a verified FIX, an available previous tree, and changes confined to existing Python implementation files with unchanged declarations, public documentation and imports. Changes to declarations, imports, file boundaries or uncertain comparisons select FULL. Opus always receives the original baseline diff. At the soft token threshold, compact prompts omit receipt bookkeeping and insignificant JSON whitespace while preserving the applicable instructions, full required diff or selected delta, evidence and open disputes.
