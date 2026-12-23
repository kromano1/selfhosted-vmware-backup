"""The rule for console passwords."""

import re
from pathlib import Path

import pytest

import vmbackup
from vmbackup.auth import MIN_PASSWORD, AuthError, check_password_rules


def test_ten_characters_are_enough_and_nine_are_not():
    check_password_rules("alex", "q7-Lw2xVzK")
    for bad in ("q7-Lw2xVz", "aaaaaaaaaaaa", "alex-Lw2xVzK"):
        with pytest.raises(AuthError):
            check_password_rules("alex", bad)


def test_the_console_states_the_same_rule():
    js = (Path(vmbackup.__file__).parent / "static/app.js").read_text()
    said = [int(n) for line in js.splitlines() if 'k: "passphrase"' not in line for n in re.findall(r"At least (\d+) characters", line)]
    assert set(said) == {MIN_PASSWORD}
