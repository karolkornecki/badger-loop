# Release and acceptance

[Documentation index](README.md)

<a id="s13"></a>
## Implementation plan and acceptance

### Milestones

| Milestone | Tasks | Exit criterion |
|---|---|---|
| M1. Durable controller | RL-01–06 | Transitions and a simulated failure produce one applied result. |
| M2. Verified test evidence | RL-07–14 | Clean baseline, one controlled failure, confirmed GREEN, and a reproducible tree. |
| M3. Roles and review | RL-15–24 | One dedicated REFACTOR, findings can be closed, both review limits are enforced, and the final report can be verified. |
| M4. Offline candidate | RL-25–29 | CLI completes all workflows without providers. Budgets, protections, and diagnostics work. |
| M5. Full release | RL-30–32, RL-35–36 | Verified integrations and a documented pilot. The results determine which options to enable. |
| M6. Experimental options | RL-33–34 | Enable only after independently ruling out regressions and measuring benefits. M5 can proceed without them. |

**First implementation step.** Run the reference prototype's characterization tests. Create a new package and test directory and retain the old version for comparison. For RL-01-01, record the expected state model. Run the single test and implement the smallest model that satisfies the assertion. Then add RL-01-02. Repeat for subsequent cases.

### Completion criteria for every task

- [ ] Every scenario in the task has a test or documented evidence from an external trial. Test names or metadata identify the corresponding ID.
- [ ] RED evidence describes the correct reason for failure. For a characterization test, the record confirms that the behavior existed before the change.
- [ ] After GREEN and REFACTOR, the task's scenarios and the existing regression suite pass. The change follows project standards.
- [ ] Failures preserve observable diagnostic data. Avoid unnecessary sessions, lost history, and exposed secrets.
- [ ] Format changes are reflected in the schema, examples, documentation, fixtures, and compatibility tests.
- [ ] A human can reproduce the result without knowledge from a previous model conversation.

### Traceability matrix

| Requirement | Verification tasks |
|---|---|
| One behavior and exactly one new test | RL-12–14, RL-18, RL-28 |
| File-based communication and failure recovery | RL-01, RL-03–06, RL-27–28 |
| AGENTS.md compliance and skill selection | RL-09–10, RL-15, RL-19, RL-32 |
| Separate SOL roles and sessions | RL-16, RL-18–19, RL-22, RL-35 |
| Limits and resolution of findings | RL-20–23, RL-28 |
| Isolation and preservation of user work | RL-07–11, RL-24, RL-29 |
| OpenCode Opus and evidence of final approval | RL-17, RL-23–24, RL-35 |
| Time, tokens, budgets, and measurement of impact | RL-25–26, RL-30–34, RL-36 |
| Handoff to a human and reproducible patch | RL-08, RL-24, RL-27–29 |

### Minimum handoff report

Start the report with the result, followed by task and run IDs, the goal, the private copy's path, the base commit, final tree, files, and patch. For each phase, provide evidence and outcome, model, round, elapsed time, and available usage data. Show open blockers, advisory findings, disputes with rationales, and missing measurements separately. On failure, identify the last verified snapshot and actions available to the operator. Mark human review complete only after the human has decided.

The summary below shows the result from the [end-to-end example](testing.md#first-end-to-end-example) without a cost forecast.

```text
READY_FOR_HUMAN_REVIEW
Task email-empty. New test test_empty_email.
Baseline 1/1. RED 1 expected failure. GREEN 2/2. REFACTOR no changes.
Astra 1/3 APPROVED. Opus 1/3 APPROVED. Open blockers 0.
Final validation 2/2. Agent sessions 5.
The full report, evidence, and final.patch are in the run directory.
The code awaits human review. No commit or push was performed.
```

Human review should cover whether the test is meaningful, whether assertions were weakened, the scope of production changes, resolved disputes, and whether the patch matches the approved tree. The user can inspect the patch with git apply --stat and check whether it applies in a clean copy at the baseline with git apply --check. Pass the path to final.patch to both commands. The user decides whether to apply it.

### Verification limits of this document

This document describes a design and tests to execute. The backlog scenarios describe expected behavior for the planned release. Verification covered the 24 existing tests for the reference prototype. The [end-to-end example](testing.md#first-end-to-end-example) was run in a temporary directory using unittest.FunctionTestCase. It confirmed 1/1 at baseline, one expected failure after adding the case, and 2/2 after changing the function. pytest and OpenCode were absent from that environment. Verification of the pytest report format, actual skill execution, provider compatibility on the user's accounts, and live session costs remains pending.

<a id="s14"></a>
## Technical sources and verification references

The specification is based on the local reference prototype and vendor documentation. Record CLI versions and event formats alongside contract tests. The limit policy, directory layout, roles, and acceptance process are BadgerLoop design decisions.

- Event stream, final output, and schema. [Codex — non-interactive mode](https://developers.openai.com/codex/noninteractive/)
- Instruction hierarchy and scope. [Codex — AGENTS.md](https://developers.openai.com/codex/guides/agents-md/)
- SKILL.md files, explicit invocation, and activation policy. [Codex — skills](https://developers.openai.com/codex/skills/)
- Shared prefix and usage tracking. [OpenAI — prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching/)
- run, files, agent selection, and JSON format. [OpenCode — CLI](https://opencode.ai/docs/cli/commands)
- Review profile and model ID verification. [OpenCode — permissions](https://opencode.ai/docs/permissions/), [OpenCode — models](https://opencode.ai/docs/models/)
- Collection and phase reporting. [pytest — exit codes](https://docs.pytest.org/en/stable/reference/exit-codes.html), [pytest — API](https://docs.pytest.org/en/stable/reference/reference.html)
- Index snapshots and comparisons. [Git — write-tree](https://git-scm.com/docs/git-write-tree), [Git — diff](https://git-scm.com/docs/git-diff)
