# Implementation backlog

[Documentation index](../README.md)

<a id="s12"></a>
Each row in a scenario table is one Given / When / Then case. Numbers indicate the suggested order. Dependencies show the minimum required contracts. Independent module tests may use test doubles. P0 is required for the first safe run, P1 is required for the full release, and P2 covers optional optimizations after measurement. See [Test levels](../testing.md#test-levels) for the code used in each scenario.

**36 tasks and 181 scenarios** · U — 54 · I — 72 · K — 14 · E — 36 · L — 5

| Group | Task | Priority | Scenarios |
|---|---|---|---:|
| A | [RL-01 · Models and versioning](foundations.md#rl01) | P0 | 5 |
| A | [RL-02 · Configuration and task](foundations.md#rl02) | P0 | 5 |
| A | [RL-03 · Deterministic state machine](foundations.md#rl03) | P0 | 5 |
| A | [RL-04 · State store and locking](foundations.md#rl04) | P0 | 5 |
| A | [RL-05 · Step reservation and at-most-once result application](foundations.md#rl05) | P0 | 5 |
| A | [RL-06 · Recovery and consistency checks](foundations.md#rl06) | P0 | 5 |
| B | [RL-07 · Isolated environment and system preflight](validation.md#rl07) | P0 | 5 |
| B | [RL-08 · Git snapshots and patch](validation.md#rl08) | P0 | 5 |
| B | [RL-09 · Allowed changes policy](validation.md#rl09) | P0 | 5 |
| B | [RL-10 · Instructions and skill manifest](validation.md#rl10) | P0 | 5 |
| B | [RL-11 · Process startup and supervision](validation.md#rl11) | P0 | 5 |
| B | [RL-12 · pytest profile and baseline](validation.md#rl12) | P0 | 5 |
| B | [RL-13 · RED gate](validation.md#rl13) | P0 | 6 |
| B | [RL-14 · GREEN gate and regression validation](validation.md#rl14) | P0 | 6 |
| C | [RL-15 · Building context for each role](agents-and-review.md#rl15) | P0 | 5 |
| C | [RL-16 · Codex adapter for SOL and Astra](agents-and-review.md#rl16) | P0 | 5 |
| C | [RL-17 · OpenCode adapter for Opus](agents-and-review.md#rl17) | P0 | 5 |
| C | [RL-18 · Separate RED and GREEN sessions](agents-and-review.md#rl18) | P0 | 4 |
| C | [RL-19 · Dedicated REFACTOR agent](agents-and-review.md#rl19) | P0 | 6 |
| C | [RL-20 · Findings and disputes ledger](agents-and-review.md#rl20) | P0 | 6 |
| C | [RL-21 · Astra review loop](agents-and-review.md#rl21) | P0 | 4 |
| C | [RL-22 · SOL responses to findings](agents-and-review.md#rl22) | P0 | 6 |
| C | [RL-23 · Final Opus review](agents-and-review.md#rl23) | P0 | 5 |
| C | [RL-24 · Final validation and report](agents-and-review.md#rl24) | P0 | 5 |
| D | [RL-25 · Usage and time normalization](operations.md#rl25) | P0 | 6 |
| D | [RL-26 · Limits and Opus reserve](operations.md#rl26) | P0 | 6 |
| D | [RL-27 · CLI and full controller](operations.md#rl27) | P0 | 5 |
| D | [RL-28 · End-to-end workflows without models](operations.md#rl28) | P0 | 6 |
| D | [RL-29 · Artifact retention and protection](operations.md#rl29) | P0 | 4 |
| D | [RL-30 · Cost and performance report](operations.md#rl30) | P1 | 5 |
| E | [RL-31 · Compact context and repeat reviews](optimization-and-release.md#rl31) | P1 | 5 |
| E | [RL-32 · Conditional skills and parameter selection](optimization-and-release.md#rl32) | P1 | 4 |
| E | [RL-33 · Parallel checks and local caching](optimization-and-release.md#rl33) | P2 | 4 |
| E | [RL-34 · Review session resumption experiment](optimization-and-release.md#rl34) | P2 | 4 |
| E | [RL-35 · Live integration trials and release automation](optimization-and-release.md#rl35) | P1 | 5 |
| E | [RL-36 · Pilot and decision on enabling optimizations](optimization-and-release.md#rl36) | P1 | 4 |
