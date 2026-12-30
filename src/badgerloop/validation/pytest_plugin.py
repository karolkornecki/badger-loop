"""Controller-supplied pytest plugin for phase-level evidence."""

import json
import os
import platform
from pathlib import Path

import pytest


def pytest_addoption(parser):
    parser.addoption("--badgerloop-report", type=Path, required=True)
    parser.addoption("--badgerloop-node-id", default=None)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    node_id = config.getoption("--badgerloop-node-id")
    if node_id is not None:
        selected = [item for item in items if item.nodeid == node_id]
        deselected = [item for item in items if item.nodeid != node_id]
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected


def pytest_configure(config):
    config.pluginmanager.register(
        _EvidencePlugin(config.getoption("--badgerloop-report"))
    )


class _EvidencePlugin:
    def __init__(self, path):
        self.path = path
        self.node_ids = []
        self.reports = []
        self.collection_errors = []

    def pytest_collection_finish(self, session):
        self.node_ids = [item.nodeid for item in session.items]

    def pytest_collectreport(self, report):
        if report.failed:
            self.collection_errors.append(report.nodeid)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        outcome = yield
        report = outcome.get_result()
        self.reports.append(
            {
                "node_id": report.nodeid,
                "phase": report.when,
                "outcome": report.outcome,
                "exception_type": call.excinfo.typename if call.excinfo else None,
                "message": str(call.excinfo.value) if call.excinfo else None,
                "was_xfail": hasattr(report, "wasxfail"),
            }
        )

    def pytest_sessionfinish(self, session, exitstatus):
        descriptor = os.open(
            self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(
                {
                    "version": 1,
                    "python_version": platform.python_version(),
                    "pytest_version": pytest.__version__,
                    "exit_code": int(exitstatus),
                    "node_ids": self.node_ids,
                    "reports": self.reports,
                    "collection_errors": self.collection_errors,
                },
                file,
                sort_keys=True,
            )
