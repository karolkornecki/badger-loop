# Workspace isolation and validation

[Documentation index](README.md)

<a id="s7"></a>
## Git, isolation, and TDD evidence

### Repository and snapshots

The first profile starts from a specified Git revision and a clean working tree. Keep reset and clean out of operations on the user's repository. If uncommitted changes exist, stop before incurring costs and list the conflicts. Create a private source copy with its own Git object store and no remote write configuration. A worktree alternative requires protection of the shared Git directory and separate permissions. The controller writes Git metadata. Provide the user with the copy, base commit, patch, and verification instructions.

**Snapshot.** Run the commands below from the copy's root in the controller process. TEMP_INDEX is a nonexistent file in a private temporary directory outside the tree. Set the variable only for these commands. Disable external diff programs and unapproved Git filters. The controller supplies the IDs.

```bash
GIT_INDEX_FILE="$TEMP_INDEX" git read-tree "$BASE_COMMIT"
GIT_INDEX_FILE="$TEMP_INDEX" git add -A -- .
TREE=$(GIT_INDEX_FILE="$TEMP_INDEX" git write-tree)
git diff --no-ext-diff --no-textconv --no-renames --name-status -z "$BEFORE" "$TREE" --
git diff --no-ext-diff --no-textconv --binary "$BASE_COMMIT" "$TREE" -- > "$PATCH"
```

Compare tree IDs to capture the full working tree, including changes absent from HEAD. The temporary index includes new, unignored files. Record base, red, green, refactor, the result of each fix, and final. Keep references to trees and binary patches against the baseline in private storage for the retention period. Test reconstruction in a clean copy. Unreachable Git objects can be pruned. Read filenames as NUL-delimited records.

**Restrictions.** Reject paths outside the allowed set, symbolic links in any path segment, unauthorized file type or mode changes, submodules, and unsupported binary files. Treat a rename as a deletion and an addition. Check ignored files and the environment independently. Place caches and test outputs outside the source tree. Exclude secrets, user data, and environment files from the diff sent to the model. Stop before sending any disallowed content.

### Permission boundaries

| Actor | Source access | Other permissions |
|---|---|---|
| Controller | Read and manage copies, verify changes | Write state and Git metadata, supervise processes |
| SOL RED | Writes only to approved test files | No writes to production code, policy, skills, or metadata |
| SOL GREEN, REFACTOR, FIX | Writes only to approved production files | Tests, standards, configuration, and dependencies are frozen |
| Astra and Opus | Read allowed code and prepared evidence | No editing, delegation, or tools that can bypass read-only access |
| Test runner | Isolated copy, with writes to separate temporary directories | No model credentials or remote write access. Network access is disabled by default. |

Enforce these rules at the container level or in an equivalent environment. If a tool cannot safely limit writes to specific files, accept changes from a disposable copy only after verifying the full diff. Transfer only allowed files. Run agents with API access separately from project code. Limit memory, CPU, log size, and runtime. Pass only required environment variables. Filter logs before publishing them. Check that the repository does not enable unapproved hooks, plugins, or commands. Stop preflight if the required isolation profile is unavailable.

### pytest contract

In the reference profile, use a trusted pytest plugin supplied by the controller. Load it explicitly through process arguments. Record the list of node IDs after collection and capture reports for setup, call, and teardown. Keep the machine-readable report separate from stdout. Obtain the exception type from the hook that reports test execution. For every command, keep the argv after redacting secrets, environment version, exit code, elapsed time, tree, test count, statuses, and evidence files. Results produced while running project code can be subject to deliberate manipulation. Use isolation, protect configuration, and check the diff independently.

| Stage | Check | Passing condition |
|---|---|---|
| Baseline | Collection B, full suite, and required checks | B is nonempty, with no errors or unresolved baseline failures in the initial profile |
| RED | Collection R, test changes, and separate execution of the new node ID | R minus B contains exactly one ID, B minus R is empty, and there are no duplicates. The new test fails in call with the expected error type and pattern. Existing tests pass. |
| GREEN | Same node ID with the test unchanged, full suite, and required checks | Production code has changed, collection matches R exactly, the new case ran and passed, and all required checks pass |
| REFACTOR and FIX | Compare against the previous snapshot, the frozen test, and R | Same collection, no new skips, unchanged assertions, and passing required checks |
| VALIDATE | Fresh execution of checks on the tree Opus approved | No cached test results, no changes to inputs, a complete report, and a reproducible patch |

At RED, also detect removal or weakening of existing tests. In the Python profile, allow only one new test function and necessary imports without side effects. Compare the AST of existing definitions, decorators, fixtures, and module-level code. Refer ambiguous cases to a human. After RED, freeze the contents of the test and configuration files. Parametrization that produces two node IDs violates the one-case requirement.

Exit code 1 alone does not establish RED. Import, setup, teardown, and collection errors, no tests, timeouts, skip, xfail, and xpass do not qualify as the expected RED failure. A new test that already passes leads to NEEDS_HUMAN_ATTENTION. Keep production code free of artificial failures. If two verification runs produce different results, mark the test as unstable and stop automatic acceptance.
