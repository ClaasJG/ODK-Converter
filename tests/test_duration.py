from datetime import timedelta

import click
import pytest

from odk_converter.duration import Duration


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("90s", timedelta(seconds=90)),
        ("1h30m", timedelta(hours=1, minutes=30)),
        ("0.5h", timedelta(minutes=30)),
        ("2d", timedelta(days=2)),
        ("10 minutes", timedelta(minutes=10)),
        ("0s", timedelta(0)),
    ],
)
def test_parses_durations(text: str, expected: timedelta) -> None:
    assert Duration().convert(text, None, None) == expected


@pytest.mark.parametrize("text", ["60", "x", "-5m", ""])
def test_rejects_no_unit_garbage_and_negative(text: str) -> None:
    with pytest.raises(click.BadParameter):
        Duration().convert(text, None, None)


def test_minimum_is_written_like_a_value() -> None:
    one_second = Duration(min="1s")
    assert one_second.convert("1s", None, None) == timedelta(seconds=1)
    with pytest.raises(click.BadParameter, match="less than the minimum of 1s"):
        one_second.convert("0.5s", None, None)


@pytest.mark.parametrize("bad_min", ["1", "-1s", "soon"])
def test_invalid_minimum_fails_at_definition(bad_min: str) -> None:
    with pytest.raises(ValueError, match="min="):
        Duration(min=bad_min)
