"""Click parameter type for durations such as ``90s``, ``5m``, ``1h30m`` or ``2d``."""

from __future__ import annotations

from datetime import timedelta

import click
from pytimeparse.timeparse import timeparse


def parse_duration(text: str) -> timedelta | None:
    """``"1h30m"`` -> ``timedelta(hours=1, minutes=30)``; None if it is no duration."""
    seconds = timeparse(text)
    return None if seconds is None else timedelta(seconds=seconds)


class Duration(click.ParamType[timedelta]):
    """A duration with unit(s), parsed by pytimeparse, as a timedelta.

    Never negative. ``min`` is written like the value itself: ``Duration(min="1s")``.
    """

    name = "duration"

    def __init__(self, *, min: str = "0s") -> None:  # named like click.IntRange(min=)
        minimum = parse_duration(min)
        if minimum is None or minimum < timedelta(0):
            raise ValueError(f"min={min!r} is not a non-negative duration")
        self.min, self.minimum = min, minimum

    def convert(
        self, value: object, param: click.Parameter | None, ctx: click.Context | None
    ) -> timedelta:
        if isinstance(value, timedelta):
            return value
        duration = parse_duration(str(value))
        if duration is None:
            self.fail(f"{value!r} is not a duration (examples: 90s, 5m, 1h30m, 2d)", param, ctx)
        if duration < self.minimum:
            self.fail(f"{value!r} is less than the minimum of {self.min}", param, ctx)
        return duration
