"""Command-line entry point for BadgerLoop."""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

import yaml

from badgerloop.accounting.benchmark import RateSchedule
from badgerloop.config import _load_yaml, load_config, load_task
from badgerloop.domain.models import RunState
from badgerloop.report import render_report
from badgerloop.storage.recovery import render_views
from badgerloop.storage.redaction import redact_text
from badgerloop.storage.state import (
    BusyError,
    RecoveryRequiredError,
    StateStore,
    _publish_file,
)

EXIT_CODES = {
    "READY_FOR_HUMAN_REVIEW": 0,
    "NEEDS_HUMAN_ATTENTION": 2,
    "FAILED": 3,
    "RECOVERY_REQUIRED": 4,
    "BUDGET_EXCEEDED": 5,
    "CANCELLED": 6,
    "BUSY": 7,
}


def _parser():
    parser = argparse.ArgumentParser(
        prog="badgerloop", description="A TDD-first development orchestrator."
    )
    commands = parser.add_subparsers(dest="command")
    for name in ("doctor", "run"):
        command = commands.add_parser(name)
        command.add_argument("--config", type=Path, default=Path("badgerloop.yaml"))
        command.add_argument("--image", default=os.environ.get("BADGERLOOP_IMAGE"))
        command.add_argument("--json", action="store_true")
        if name == "run":
            command.add_argument("--task", type=Path, required=True)
            command.add_argument("--revision", default="HEAD")
            command.add_argument("--dry-run", action="store_true")
    for name in ("status", "resume", "report", "metrics", "cancel"):
        command = commands.add_parser(name)
        command.add_argument("run_id", type=UUID)
        command.add_argument("--runs-dir", type=Path)
        command.add_argument("--config", type=Path, default=Path("badgerloop.yaml"))
        command.add_argument("--json", action="store_true")
        if name == "report":
            command.add_argument("--format", choices=("md", "json"), default="md")
            command.add_argument("--rates", type=Path)
    return parser


def _store(args):
    root = args.runs_dir or os.environ.get("BADGERLOOP_RUNS_DIR")
    if root is None:
        if args.config.is_file():
            root = args.config.resolve().parent / _load_yaml(args.config)["runs_dir"]
        else:
            root = Path("var/badger-loop/runs")
    return StateStore(Path(root).resolve() / str(args.run_id))


def _status(store, state: RunState):
    data = state.model_dump(mode="json")
    reviewer = state.phase.removesuffix("_FIX")
    data["round"] = (
        getattr(state.counts, reviewer) if reviewer in ("ASTRA", "OPUS") else None
    )
    data["report"] = str(store.run_dir / "report.md")
    return data


def _emit(data, machine=True):
    if machine:
        print(json.dumps(data, sort_keys=True))
    else:
        print(json.dumps(data, indent=2, sort_keys=True))


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    try:
        if args.command in ("doctor", "run"):
            return _start(args)
        store = _store(args)
        state = store.load()
        if args.command == "status":
            _emit(_status(store, state), args.json)
        elif args.command == "cancel":
            if state.status == "RUNNING":
                _publish_file(store.run_dir / "cancel.request", b"cancel\n")
            _emit(_status(store, state), args.json)
        elif args.command == "metrics":
            _, metrics = render_views(state, store.run_dir / "steps")
            _emit(json.loads(metrics), args.json)
        elif args.command == "report":
            rates = (
                RateSchedule.model_validate_json(args.rates.read_bytes())
                if args.rates
                else None
            )
            data = render_report(store, rates=rates)
            if args.json or args.format == "json":
                _emit(data)
            else:
                print((store.run_dir / "report.md").read_text(), end="")
        elif args.command == "resume":
            if state.status == "RUNNING":
                from badgerloop.runtime import resume_run

                state = resume_run(store)
            _emit(_status(store, state), args.json)
            return EXIT_CODES.get(state.status, 4)
        return 0
    except BusyError as error:
        return _error(args, "BUSY", error)
    except RecoveryRequiredError as error:
        return _error(args, "RECOVERY_REQUIRED", error)
    except (OSError, ValueError, RuntimeError, KeyError, yaml.YAMLError) as error:
        return _error(args, "FAILED", error)


def _error(args, status, error):
    from badgerloop.runtime import _credentials

    message = redact_text(str(error), tuple(_credentials().values()))
    print(message, file=sys.stderr)
    _emit({"status": status, "error": message}, args.json)
    return EXIT_CODES[status]


def _start(args):
    from badgerloop.runtime import doctor, start_run

    config = load_config(args.config, os.environ)
    task = load_task(args.task) if args.command == "run" else None
    image = args.image or config.isolation_profile
    if args.command == "doctor" or args.dry_run:
        data = doctor(config, image, task=task)
        _emit(data, args.json)
        return 0
    store = StateStore.create(config.runs_dir)
    print(
        f"Run {store.run_id}; report {store.run_dir / 'report.md'}",
        file=sys.stderr,
        flush=True,
    )
    state = start_run(store, config, task, args.revision, image)
    _emit(_status(store, state), args.json)
    return EXIT_CODES.get(state.status, 4)
