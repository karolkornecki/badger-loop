"""Shared validation of isolated invocation directory boundaries."""

from pathlib import Path


def separate_directories(
    workspace: Path, state_dir: Path, staging_root: Path
) -> tuple[Path, Path, Path]:
    try:
        paths = tuple(
            path.resolve(strict=True) for path in (workspace, state_dir, staging_root)
        )
    except OSError as error:
        raise ValueError(
            "workspace, state and staging directories must exist"
        ) from error
    if not all(path.is_dir() for path in paths):
        raise ValueError("workspace, state and staging must be directories")
    for index, first in enumerate(paths):
        for second in paths[index + 1 :]:
            if first.is_relative_to(second) or second.is_relative_to(first):
                raise ValueError(
                    "workspace, state and staging directories must be disjoint"
                )
    return paths
