# Repository and validation

[Backlog index](README.md) · [Documentation index](../README.md)

<a id="rl07"></a>
## RL-07 · Isolated environment and system preflight

**P0** · Dependencies — [RL-02](foundations.md#rl02) · Modules — `workspace/isolation.py`

Create a private copy of the verified revision and configure permission profiles and cleanup.

**Acceptance criterion.** System tests confirm isolation, and unavailable isolation prevents the run from starting.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-07-01 | I | Clean repository and a valid profile | Create and edit the copy | The source HEAD, index, and files stay unchanged |
| RL-07-02 | I | Untracked user file before startup | Run preflight | The conflict is displayed and the file is preserved |
| RL-07-03 | I | Required profile is unavailable | Attempt to start a run | FAILED before the first session |
| RL-07-04 | I | Review process tries to write to code and state | Perform the controlled attempt in isolation | Writes are blocked in both locations |
| RL-07-05 | I | Test process reads its environment | Run it | The test provider secret and credential directory are absent |

<a id="rl08"></a>
## RL-08 · Git snapshots and patch

**P0** · Dependencies — [RL-07](#rl07) · Modules — `workspace/git.py`

Port snapshot from the reference prototype and add durable references, diffs, and reconstruction.

**Acceptance criterion.** Applying the patch in a clean copy reproduces the expected tree and leaves the operator's index unchanged.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-08-01 | I | New untracked test file | Take a snapshot | The file appears in the diff and the real index is unchanged |
| RL-08-02 | I | Filenames with a space and a newline | Read the NUL-delimited list | Each name is reconstructed without splitting |
| RL-08-03 | I | An addition, deletion, and rename | Compare snapshots | The complete list includes all affected paths |
| RL-08-04 | I | Saved GREEN version and a later edit | Reconstruct in a new copy | The tree SHA matches GREEN, and the current edit is preserved |
| RL-08-05 | I | Final patch against the baseline | Apply to a clean copy | The tree is identical to the one approved by Opus |

<a id="rl09"></a>
## RL-09 · Allowed changes policy

**P0** · Dependencies — [RL-08](#rl08) · Modules — `workspace/scope.py`

Check role scope, file types, instructions, secrets, and whether paths escape the repository.

**Acceptance criterion.** Violations never reach the next agent or the final patch.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-09-01 | U | Absolute path, parent segment, or glob | Validate | Every variant is rejected |
| RL-09-02 | I | Symlink in a parent directory of an allowed file | Prepare a write | Access outside the copy is blocked |
| RL-09-03 | I | GREEN changed a test file or AGENTS.md | Compare trees | FAILED with the path that violates scope |
| RL-09-04 | I | New file with a dummy secret | Build review material | The handoff is blocked and the value is absent from user logs |
| RL-09-05 | I | Reviewer changed the tree despite the policy | Verify the result | Approval is withheld and the process stops |

<a id="rl10"></a>
## RL-10 · Instructions and skill manifest

**P0** · Dependencies — [RL-02](foundations.md#rl02), [RL-09](#rl09) · Modules — `context/instructions.py, context/skills.py`

Resolve rules for each path and freeze the manifests before RED.

**Acceptance criterion.** Both harnesses receive consistent instructions for the paths in scope. Skill contents are verified.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-10-01 | I | Root AGENTS.md and local AGENTS.override.md | Build context for the subdirectory | Both applicable layers in the correct order |
| RL-10-02 | I | Required skill missing or two sources with the same name | Run preflight | Error with the skill name before the first session |
| RL-10-03 | I | A skill resource file changed after GREEN | Prepare REFACTOR | Startup is refused because the manifest does not match |
| RL-10-04 | I | A symbolic link in the skill directory | Build the manifest | No reads outside the approved scope |
| RL-10-05 | U | Rules apply only to another subdirectory | Build context | The local rule is excluded for unrelated files |

<a id="rl11"></a>
## RL-11 · Process startup and supervision

**P0** · Dependencies — [RL-07](#rl07) · Modules — `execution/process.py`

Handle argv, cwd, stdin, limits, streams, cancellation, exit codes, and descendant processes.

**Acceptance criterion.** A test with a helper process leaves no descendants and does not deadlock.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-11-01 | I | An argument contains spaces and shell metacharacters | Start the helper program | The program receives one unchanged value |
| RL-11-02 | I | A program writes heavily to stdout and stderr | Read output | Both streams are complete within the limit |
| RL-11-03 | I | A descendant remains active after the timeout | Terminate the group | No descendants remain active, and the timeout code is preserved |
| RL-11-04 | I | Process returns valid JSON and exit code 1 | Normalize | Normalization reports a failure |
| RL-11-05 | I | Byte limit is exceeded | Handle the stream | Controlled error, and the truncated result is rejected |

<a id="rl12"></a>
## RL-12 · pytest profile and baseline

**P0** · Dependencies — [RL-08](#rl08), [RL-11](#rl11) · Modules — `validation/pytest_plugin.py, validation/evidence.py`

Collect node IDs, phase reports, and stable evidence. Run the baseline before RED.

**Acceptance criterion.** Each result is linked to its code version, command, and status.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-12-01 | I | Example repository | Collect and run the baseline | One known node ID, one pass, and a recorded tree |
| RL-12-02 | I | A baseline test fails | Run preflight | FAILED without invoking SOL |
| RL-12-03 | I | No tests collected | Run preflight for the first-release profile | No tests is distinguished from a valid baseline |
| RL-12-04 | I | Fixture error in setup or teardown | Analyze the reports | Correct phase identified, with no evidence of an assertion failure |
| RL-12-05 | I | Exit code 0 and an incomplete report | Verify | Rejection for missing reliable evidence |

<a id="rl13"></a>
## RL-13 · RED gate

**P0** · Dependencies — [RL-09](#rl09), [RL-12](#rl12) · Modules — `validation/checks.py`

Verify exactly one new test, the correct failure reason, and unchanged behavior of existing tests.

**Acceptance criterion.** GREEN can start only after an allowed, controlled failure.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-13-01 | I | Empty email example | Add and run one assertion | Expected failure in call, with test_id and red_tree recorded |
| RL-13-02 | I | Two new node IDs from parametrization | Collect | Rejection despite there being only one function |
| RL-13-03 | I | The new test passes immediately | Check RED | NEEDS_HUMAN_ATTENTION and no production change |
| RL-13-04 | I | Import error, mismatched assertion failure, skip, or xfail | Verify each variant | None can open GREEN |
| RL-13-05 | I | An existing assertion changes when a new function is added | Compare ASTs | Violation despite a valid test ID count |
| RL-13-06 | I | Production change made alongside the test | Verify scope | FAILED and zero GREEN invocations |

<a id="rl14"></a>
## RL-14 · GREEN gate and regression validation

**P0** · Dependencies — [RL-13](#rl13) · Modules — `validation/checks.py`

Prevent edits to the test and run the same case, full collection, and required checks.

**Acceptance criterion.** Create the GREEN snapshot only after the entire set passes.

| ID | Level | Given | When | Then |
|---|---|---|---|---|
| RL-14-01 | I | Minimal fix from the example | Validate | Two passing cases and green_tree recorded |
| RL-14-02 | I | Same ID with a weakened assertion | Check frozen contents | FAILED even though the runner reports a pass |
| RL-14-03 | I | The new test passes and an old test fails | Run the full suite | No transition to refactoring |
| RL-14-04 | I | Collection changes and omits the new test | Validate | Exit code 0 is insufficient for success |
| RL-14-05 | I | Tests pass and lint fails | Aggregate checks | FAILED with the name of the failing check |
| RL-14-06 | I | Two conflicting observations of the same case | Verify with a control run | Report instability and withhold automatic acceptance |
