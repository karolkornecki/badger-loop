"""Conservative selection of a full or incremental review baseline."""

import ast
from dataclasses import dataclass
from pathlib import Path

from badgerloop.config import Task
from badgerloop.domain.models import ReviewMode, ReviewPhase
from badgerloop.workspace._git import GitError, run_git
from badgerloop.workspace.git import changes


@dataclass(frozen=True)
class ReviewSelection:
    mode: ReviewMode
    base_tree: str


class _Interface(ast.NodeTransformer):
    """Retain declarations and documentation while dropping function bodies."""

    def visit_FunctionDef(self, node):
        node.body = (
            node.body[:1] if ast.get_docstring(node, clean=False) is not None else []
        )
        return node

    visit_AsyncFunctionDef = visit_FunctionDef


def _interface(source: bytes) -> tuple[str, tuple[str, ...]]:
    tree = ast.parse(source)
    imports = tuple(
        ast.dump(node)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
    )
    return ast.dump(_Interface().visit(tree)), imports


def select_review_mode(
    repo: Path,
    task: Task,
    *,
    phase: ReviewPhase,
    baseline_tree: str,
    current_tree: str,
    previous_tree: str | None,
    delta_enabled: bool,
) -> ReviewSelection:
    """Use a delta only for a known Astra snapshot with unchanged Python interfaces."""
    full = ReviewSelection("FULL", baseline_tree)
    if phase != "ASTRA" or not delta_enabled or previous_tree is None:
        return full
    try:
        run_git(repo, "cat-file", "-e", f"{previous_tree}^{{tree}}")
        for change in changes(repo, previous_tree, current_tree):
            if (
                change.status != "M"
                or change.path not in task.production_paths
                or not change.path.endswith(".py")
            ):
                return full
            before = run_git(repo, "show", f"{previous_tree}:{change.path}")
            after = run_git(repo, "show", f"{current_tree}:{change.path}")
            if _interface(before) != _interface(after):
                return full
    except (GitError, SyntaxError, UnicodeError, ValueError):
        return full
    return ReviewSelection("DELTA", previous_tree)
