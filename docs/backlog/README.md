# Implementation backlog

[Documentation index](../README.md)

<a id="s12"></a>
The [GitHub issue tracker](https://github.com/karolkornecki/badger-loop/issues) holds the backlog. Each issue includes its dependencies, acceptance criterion, and Given / When / Then scenarios. Numbers indicate the suggested order. Dependencies show the minimum required contracts. Independent module tests may use test doubles. P0 is required for the first safe run, P1 is required for the full release, and P2 covers optional optimizations after measurement. See [Test levels](../testing.md#test-levels) for the codes used in the scenario tables.

**36 tasks and 181 scenarios** · U — 54 · I — 72 · K — 14 · E — 36 · L — 5

A — Foundations and durability · B — Repository and validation · C — Agents and review · D — Operations and accounting · E — Optimizations and release

| Group | Task | Priority | Scenarios |
|---|---|---|---:|
| A | [RL-01 · Models and versioning](https://github.com/karolkornecki/badger-loop/issues/1) | P0 | 5 |
| A | [RL-02 · Configuration and task](https://github.com/karolkornecki/badger-loop/issues/2) | P0 | 5 |
| A | [RL-03 · Deterministic state machine](https://github.com/karolkornecki/badger-loop/issues/3) | P0 | 5 |
| A | [RL-04 · State store and locking](https://github.com/karolkornecki/badger-loop/issues/4) | P0 | 5 |
| A | [RL-05 · Step reservation and at-most-once result application](https://github.com/karolkornecki/badger-loop/issues/5) | P0 | 5 |
| A | [RL-06 · Recovery and consistency checks](https://github.com/karolkornecki/badger-loop/issues/6) | P0 | 5 |
| B | [RL-07 · Isolated environment and system preflight](https://github.com/karolkornecki/badger-loop/issues/7) | P0 | 5 |
| B | [RL-08 · Git snapshots and patch](https://github.com/karolkornecki/badger-loop/issues/8) | P0 | 5 |
| B | [RL-09 · Allowed changes policy](https://github.com/karolkornecki/badger-loop/issues/9) | P0 | 5 |
| B | [RL-10 · Instructions and skill manifest](https://github.com/karolkornecki/badger-loop/issues/10) | P0 | 5 |
| B | [RL-11 · Process startup and supervision](https://github.com/karolkornecki/badger-loop/issues/11) | P0 | 5 |
| B | [RL-12 · pytest profile and baseline](https://github.com/karolkornecki/badger-loop/issues/12) | P0 | 5 |
| B | [RL-13 · RED gate](https://github.com/karolkornecki/badger-loop/issues/13) | P0 | 6 |
| B | [RL-14 · GREEN gate and regression validation](https://github.com/karolkornecki/badger-loop/issues/14) | P0 | 6 |
| C | [RL-15 · Building context for each role](https://github.com/karolkornecki/badger-loop/issues/15) | P0 | 5 |
| C | [RL-16 · Codex adapter for SOL and Astra](https://github.com/karolkornecki/badger-loop/issues/16) | P0 | 5 |
| C | [RL-17 · OpenCode adapter for Opus](https://github.com/karolkornecki/badger-loop/issues/17) | P0 | 5 |
| C | [RL-18 · Separate RED and GREEN sessions](https://github.com/karolkornecki/badger-loop/issues/18) | P0 | 4 |
| C | [RL-19 · Dedicated REFACTOR agent](https://github.com/karolkornecki/badger-loop/issues/19) | P0 | 6 |
| C | [RL-20 · Findings and disputes ledger](https://github.com/karolkornecki/badger-loop/issues/20) | P0 | 6 |
| C | [RL-21 · Astra review loop](https://github.com/karolkornecki/badger-loop/issues/21) | P0 | 4 |
| C | [RL-22 · SOL responses to findings](https://github.com/karolkornecki/badger-loop/issues/22) | P0 | 6 |
| C | [RL-23 · Final Opus review](https://github.com/karolkornecki/badger-loop/issues/23) | P0 | 5 |
| C | [RL-24 · Final validation and report](https://github.com/karolkornecki/badger-loop/issues/24) | P0 | 5 |
| D | [RL-25 · Usage and time normalization](https://github.com/karolkornecki/badger-loop/issues/25) | P0 | 6 |
| D | [RL-26 · Limits and Opus reserve](https://github.com/karolkornecki/badger-loop/issues/26) | P0 | 6 |
| D | [RL-27 · CLI and full controller](https://github.com/karolkornecki/badger-loop/issues/27) | P0 | 5 |
| D | [RL-28 · End-to-end workflows without models](https://github.com/karolkornecki/badger-loop/issues/28) | P0 | 6 |
| D | [RL-29 · Artifact retention and protection](https://github.com/karolkornecki/badger-loop/issues/29) | P0 | 4 |
| D | [RL-30 · Cost and performance report](https://github.com/karolkornecki/badger-loop/issues/30) | P1 | 5 |
| E | [RL-31 · Compact context and repeat reviews](https://github.com/karolkornecki/badger-loop/issues/31) | P1 | 5 |
| E | [RL-32 · Conditional skills and parameter selection](https://github.com/karolkornecki/badger-loop/issues/32) | P1 | 4 |
| E | [RL-33 · Parallel checks and local caching](https://github.com/karolkornecki/badger-loop/issues/33) | P2 | 4 |
| E | [RL-34 · Review session resumption experiment](https://github.com/karolkornecki/badger-loop/issues/34) | P2 | 4 |
| E | [RL-35 · Live integration trials and release automation](https://github.com/karolkornecki/badger-loop/issues/35) | P1 | 5 |
| E | [RL-36 · Pilot and decision on enabling optimizations](https://github.com/karolkornecki/badger-loop/issues/36) | P1 | 4 |
