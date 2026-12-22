# Development and testing

[Documentation index](README.md)

<a id="s11"></a>
## Development strategy and test data

### First end-to-end example

Create an independent temporary repository with an initial commit, src and tests directories, an AGENTS.md instruction file, and two skills. Run pytest from the root using python3 -m pytest. For the [example task](cli-and-configuration.md#example-taskyaml), src/email_check.py contains the following function before the run starts.

```python
def is_valid_email(value: str) -> bool:
    return True
```

Initially, tests/test_email.py contains just the following test.

```python
from src.email_check import is_valid_email


def test_known_email():
    assert is_valid_email("a@b.pl") is True
```

RED appends one function to the same file.

```python
def test_empty_email():
    assert is_valid_email("") is False
```

The expected sequence is one passing baseline test, one pass and one assertion failure after RED, and two passes after GREEN. The minimal change is `return value != ""`. A full address parser is outside the scope of the example. REFACTOR may return a justified NO_CHANGE. Astra and Opus approve, and local validation confirms two cases. The report shows five sessions and one new test. The example isolates controller behavior and leaves full email validation unspecified.

### Test levels

| Code | Level | Dependencies and evidence |
|---|---|---|
| U | Unit | Pure functions, a controlled clock, models, and event factories |
| I | Integration | Temporary directory, real Git, pytest, and helper processes. No external services. |
| K | Contract | Explicit JSON and JSONL fixtures. Before release, also include anonymized recordings from pinned CLI versions. |
| E | Offline end-to-end | Temporary repository, real validation, and deterministic programs standing in for Codex and OpenCode |
| L | Live model trials | Separate profile, required accounts, time and cost limits, and opt-in execution |

Shared test utilities should provide the example repository, a clock that can be advanced, an ID generator, a script of responses for successive phases, an argv log, a controllable write interruption point, and a function to compute the expected tree. Tests may write only to temporary directories. Use real subprocesses in I and E. Success tests should also verify that no unnecessary invocation occurred and the main repository stayed untouched.

### Procedure for one scenario

1. Choose a task whose dependencies are complete. If the scenario already passes in the reference prototype, retain it as a characterization test. Preserve the existing behavior without introducing an artificial failure.
2. For a new requirement, write a test such as `test_rl_01_01` and run only that case. Verify why it fails. Record the scenario ID and RED evidence.
3. Implement the minimum behavior the test requires. Run that case and related tests. Save the GREEN evidence.
4. Simplify the code while preserving behavior. Run regression tests before marking the scenario complete.
5. Close the task once every scenario and its acceptance criterion pass. Update the compatibility matrix if the external contract changed.

```bash
python3 -m pytest -q -k test_rl_01_01
python3 -m pytest -q tests/unit tests/contract
python3 -m pytest -q tests/integration tests/e2e
python3 -m pytest -q -m "not live"
```

The last command requires registration of the live marker. Run live model trials only under the separate configuration. To run the reference prototype tests, use `python3 -m unittest -v` from the prototype directory.
