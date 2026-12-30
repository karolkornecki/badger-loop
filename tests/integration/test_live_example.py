import os
import subprocess
import sys
from pathlib import Path

EXAMPLE = Path(__file__).parents[2] / "examples" / "email-empty" / "project"


def test_rl_35_01_controlled_example_has_passing_baseline_and_expected_failure(
    tmp_path,
):
    from shutil import copytree

    project = tmp_path / "project"
    copytree(EXAMPLE, project)
    env = os.environ | {
        "PYTHONPATH": str(project),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    }
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    baseline = subprocess.run(
        argv, cwd=project, env=env, capture_output=True, check=False
    )
    assert baseline.returncode == 0, baseline.stdout
    with (project / "tests/test_email.py").open("a") as tests:
        tests.write(
            '\n\ndef test_empty_email():\n    assert is_valid_email("") is False\n'
        )
    red = subprocess.run(argv, cwd=project, env=env, capture_output=True, check=False)
    assert red.returncode == 1
    assert b"assert True is False" in red.stdout
