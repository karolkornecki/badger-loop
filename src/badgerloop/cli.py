"""Command-line entry point for BadgerLoop."""

import argparse
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="badgerloop",
        description="A TDD-first development orchestrator.",
    )
    parser.parse_args(argv)
    parser.print_help()
