from threading import Barrier

from badgerloop.execution.process import RawRun
from badgerloop.validation.evidence import run_required_checks


def test_rl_33_01_and_02_parallel_failure_preserves_both_logs(tmp_path):
    ready = Barrier(2, timeout=3)

    def execute(argv):
        ready.wait()
        return RawRun(int(argv[0] == "fail"), argv[0].encode(), b"", 1, "exited")

    results = list(
        run_required_checks(
            [("fail",), ("pass",)], "tree", tmp_path, execute, parallel=True
        )
    )
    assert [result.ok for result in results] == [False, True]
    assert [result.stdout_path.read_bytes() for result in results] == [b"fail", b"pass"]
    assert results[0].stdout_path.parent != results[1].stdout_path.parent


def test_rl_33_03_and_04_cache_identity_and_fresh_phases():
    from badgerloop.validation.cache import CheckCache, check_cache_key

    def key(**changes):
        inputs = {
            "tree": "tree",
            "argv": ["lint"],
            "image": "image",
            "config": "config",
            "environment": {"PATH": "/bin"},
            "tool_versions": {"lint": "1"},
        }
        return check_cache_key(**(inputs | changes))

    assert key(image="other") != key()
    assert key(tool_versions={"lint": "2"}) != key()
    assert key(environment={"PATH": "/usr/bin"}) != key()
    calls = []

    def execute():
        calls.append(True)
        return RawRun(0, b"ok", b"", 5, "exited")

    cache = CheckCache()
    assert not cache.run("GREEN", key(), execute).cached
    assert cache.run("REFACTOR", key(), execute).cached
    assert not cache.run("RED", key(), execute).cached
    assert not cache.run("VALIDATE", key(), execute).cached
    assert len(calls) == 3
