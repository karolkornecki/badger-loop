import pytest

from badgerloop.cli import main


def test_help_exits_successfully(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    assert exc_info.value.code == 0
    assert "usage: badgerloop" in capsys.readouterr().out
