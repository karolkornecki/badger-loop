"""Opt-in per-runtime cache for successful independent local checks."""

import json
from dataclasses import replace
from hashlib import sha256

from badgerloop.execution.process import RawRun


def check_cache_key(*, tree, argv, image, config, environment, tool_versions):
    payload = {
        "tree": tree,
        "argv": list(argv),
        "image": image,
        "config": config,
        "environment": environment,
        "tool_versions": tool_versions,
    }
    return sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


class CheckCache:
    def __init__(self):
        self._results: dict[str, RawRun] = {}

    def run(self, phase, key, execute):
        if phase not in ("GREEN", "REFACTOR", "ASTRA_FIX", "OPUS_FIX"):
            return execute()
        if key in self._results:
            return replace(self._results[key], elapsed_ms=0, cached=True)
        result = execute()
        if result.ok:
            self._results[key] = result
        return result
