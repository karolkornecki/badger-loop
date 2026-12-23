import pytest

from badgerloop.workspace import scope


@pytest.mark.parametrize(
    "path",
    [
        "/src/app.py",
        "C:/src/app.py",
        r"..\app.py",
        "src/../app.py",
        "../app.py",
        "src/*.py",
        "src/?.py",
        "src/[ab].py",
    ],
)
def test_rl_09_01_scope_requires_an_exact_repository_relative_path(path):
    with pytest.raises(scope.ScopeError):
        scope.validate_path(path)
