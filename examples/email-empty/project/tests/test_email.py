from src.email_check import is_valid_email


def test_known_email():
    assert is_valid_email("a@b.pl") is True
