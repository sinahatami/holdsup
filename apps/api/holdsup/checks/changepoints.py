"""Change points (P3.3, D025): where a series' trend turns, and claims that lean on one.

Cherry-picked claims often start or end at an unusual period: the top of a spike, the bottom
of a crash. Breaks are found with PELT (ruptures) on the period-to-period changes, so a steady
trend has none and a turn in it has one; a break is named by the period the trend turns at.
Peaks and troughs come from `ops.extremes`.

The flag: the claim's start or end is a peak or a trough, or within one period of a break, and
that value carries the claim. With it replaced by the typical level around it, the claim's
change goes the other way or shrinks by more than `changepoints.shrink`. A start or end that
makes the change look smaller is never flagged, and neither is a level or a rank. A trend is
read from its first value to its last.

Both ends can carry a claim together when neither does alone: a fall from a peak to a trough,
each end adding a little. When the start and the end each sit on a peak, a trough or a break,
and with both replaced by the typical levels around them the change shrinks by more than
`changepoints.shrink`, the pair is flagged.

A claim window shorter than the sweep's `min_years` is not read either, as the sweep gives it
no share: "up from 127% in 2012" to 2013 chose no window, and the usual level around its end
would take in its own start.
"""

import math
from dataclasses import dataclass
from typing import Literal

import numpy as np
import ruptures as rpt  # type: ignore[import-untyped]  # ships no type hints
from pydantic import BaseModel

from holdsup.checks.cherry_pick import own_window
from holdsup.fmt import fmt, signed, unit_suffix
from holdsup.ops import (
    ChangeKind,
    OpError,
    OpRecord,
    Period,
    Series,
    change_between,
    compound_rate,
    years_between,
)
from holdsup.ops.extremes import Extreme, extreme_at, noise_scale, typical_level
from holdsup.pipeline.claim import ClaimSpec, Direction
from holdsup.verdict.tolerances import Tolerances

# Fewer values than this show no trend worth splitting.
MIN_POINTS = 6
# Operations whose answer depends on two values, so a start or end can carry it. A trend is read
# over its window: from its first value to its last, as an absolute change.
FLAGGED_OPS = frozenset({"change", "cagr", "trend"})
# Operations whose series the heatmap shows: their breaks are marked on its axes.
SERIES_OPS = frozenset({"change", "cagr", "trend"})

Why = Literal["peak", "trough", "break"]
WHY_TEXT: dict[Why, str] = {
    "peak": "at a peak",
    "trough": "at a trough",
    "break": "where the trend turns",
}


class EndpointFlag(BaseModel):
    """A start or end that sits on a break or an extreme and carries the claim."""

    end: Literal["start", "end"]
    period: str
    why: Why
    value: float  # the series' value there
    typical: float  # the median of its neighbours within reach
    claimed: float  # the claim's change, as computed
    shifted: float  # the change with the typical level in its place


class BothEndsFlag(BaseModel):
    """A start and an end that each sit on a break or an extreme and carry the claim together,
    though neither does alone."""

    start: str
    start_why: Why
    start_typical: float  # the median of the start's neighbours within reach
    end: str
    end_why: Why
    end_typical: float
    claimed: float  # the claim's change, as computed
    shifted: float  # the change with both typical levels in place


class ChangePoints(BaseModel):
    breaks: list[str]  # the periods where the trend turns, oldest first
    flags: list[EndpointFlag]
    both: BothEndsFlag | None = None  # only when `flags` is empty


def change_points(
    claim: ClaimSpec, record: OpRecord, series: Series, *, tolerances: Tolerances
) -> ChangePoints | None:
    """Breaks in the series the claim's answer read, and the claim's start or end leaning on
    one, or both together. None for an answer that reads no window (a level, a rank, a
    comparison)."""
    if record.op not in SERIES_OPS:
        return None
    breaks = find_breaks(series)
    flags = endpoint_flags(claim, record, series, breaks, tolerances=tolerances)
    both = None if flags else both_ends_flag(claim, record, series, breaks, tolerances=tolerances)
    return ChangePoints(breaks=[str(b) for b in breaks], flags=flags, both=both)


def find_breaks(series: Series) -> list[Period]:
    """The periods where the trend turns: PELT with a squared-error cost on the changes from
    one period to the next, and a BIC-like penalty, 2 log(n) σ², with σ the robust noise of
    those changes. A level jump turns the trend twice, just before and after it."""
    periods = [p for p, _ in series.points]
    if len(periods) < MIN_POINTS:
        return []
    diffs = np.diff(np.asarray([v for _, v in series.points], dtype=float))
    sigma = noise_scale([float(d) for d in diffs])
    floor = 1e-12 * max(1.0, float(np.max(np.abs(diffs)))) ** 2  # a noiseless series
    penalty = 2 * math.log(len(diffs)) * max(sigma**2, floor)
    starts: list[int] = rpt.Pelt(model="l2", min_size=2, jump=1).fit(diffs).predict(pen=penalty)
    # A new run of changes from diffs[i] (values[i] to values[i + 1]): the trend turns at i.
    return [periods[i] for i in starts[:-1]]


def endpoint_flags(
    claim: ClaimSpec,
    record: OpRecord,
    series: Series,
    breaks: list[Period],
    *,
    tolerances: Tolerances,
) -> list[EndpointFlag]:
    """The claim's start and end that sit on a break or an extreme and carry the claim."""
    ends = _ends(claim, record, series, breaks, tolerances)
    if ends is None:
        return []
    flags = []
    for which, e in (("start", ends.start), ("end", ends.end)):
        shifted = ends.shifted(record, start=which == "start", end=which == "end")
        if e.why is None or e.typical is None or shifted is None:
            continue
        if _carries(record, ends.claimed, shifted, ends.direction, tolerances.changepoints.shrink):
            flags.append(
                EndpointFlag(
                    end="start" if which == "start" else "end",
                    period=str(e.period),
                    why=e.why,
                    value=e.value,
                    typical=e.typical,
                    claimed=ends.claimed,
                    shifted=shifted,
                )
            )
    return flags


def both_ends_flag(
    claim: ClaimSpec,
    record: OpRecord,
    series: Series,
    breaks: list[Period],
    *,
    tolerances: Tolerances,
) -> BothEndsFlag | None:
    """The start and end together: each on a break or an extreme, and both replaced by their
    typical levels shrinking the change by more than `changepoints.shrink`. `change_points`
    asks only when neither end carries the claim alone, so an end that makes the change look
    smaller leaves too little for the pair (for a change in points or an amount, the pair's
    shift is the sum of the two)."""
    ends = _ends(claim, record, series, breaks, tolerances)
    if ends is None:
        return None
    start, end = ends.start, ends.end
    if start.why is None or end.why is None or start.typical is None or end.typical is None:
        return None
    together = ends.shifted(record, start=True, end=True)
    if together is None or not _carries(
        record, ends.claimed, together, ends.direction, tolerances.changepoints.shrink
    ):
        return None
    return BothEndsFlag(
        start=str(start.period),
        start_why=start.why,
        start_typical=start.typical,
        end=str(end.period),
        end_why=end.why,
        end_typical=end.typical,
        claimed=ends.claimed,
        shifted=together,
    )


@dataclass(frozen=True)
class _End:
    period: Period
    value: float  # the series' value there, as the claim's answer read it
    why: Why | None  # a peak, a trough or a break; None if it is none of them
    typical: float | None  # the median of its neighbours within reach


@dataclass(frozen=True)
class _Ends:
    direction: Direction
    claimed: float
    start: _End
    end: _End

    def shifted(self, record: OpRecord, *, start: bool, end: bool) -> float | None:
        """The change with the typical level in place of the start, the end or both; None
        where a typical level is missing or the operation has no answer."""
        a = self.start.typical if start else self.start.value
        b = self.end.typical if end else self.end.value
        if a is None or b is None:
            return None
        try:
            return _rerun(record, a, b, self.start.period, self.end.period)
        except OpError:
            return None


def _ends(
    claim: ClaimSpec,
    record: OpRecord,
    series: Series,
    breaks: list[Period],
    tolerances: Tolerances,
) -> _Ends | None:
    """The claim's start and end as the flags read them, or None when they are not read."""
    direction = claim.assertion.direction
    read = endpoint_values(claim, record, series, min_years=tolerances.sweep.min_years)
    if direction is None or read is None:
        return None
    start, end, a, b = read
    reach = tolerances.sweep.reach * series.frequency.per_year

    def at(period: Period, value: float) -> _End:
        why = _why(series, period, breaks, reach)
        return _End(period, value, why, typical_level(series, period, reach))

    return _Ends(direction, _rerun(record, a, b, start, end), at(start, a), at(end, b))


def endpoint_values(
    claim: ClaimSpec, record: OpRecord, series: Series, *, min_years: float
) -> tuple[Period, Period, float, float] | None:
    """The start and end the claim's answer leans on, and the series' values there; None when
    they are not looked at: a change, growth rate or trend claimed to rise or fall, read from
    the series at its own frequency, over a window of at least `min_years` (the sweep's), with
    a value at both ends."""
    if record.op not in FLAGGED_OPS or claim.assertion.direction not in (
        Direction.UP,
        Direction.DOWN,
    ):
        return None
    try:
        start, end = own_window(record, series)
    except OpError:
        return None
    if years_between(start, end) < min_years:
        return None
    if record.op == "trend":
        a, b = series.get(start), series.get(end)
        return None if a is None or b is None else (start, end, a, b)
    return start, end, record.inputs[0].value, record.inputs[1].value


def flag_text(flag: EndpointFlag, unit: str | None) -> str:
    """The flag as the verdict's reason says it, with numbers only from the flag."""
    verb = "starts" if flag.end == "start" else "ends"
    u = unit_suffix(unit)
    return (
        f"it {verb} {WHY_TEXT[flag.why]} ({flag.period}): from the usual level around then, "
        f"{fmt(flag.typical)}, the change is {signed(flag.shifted)}{u} rather than "
        f"{signed(flag.claimed)}{u}"
    )


def both_text(flag: BothEndsFlag, unit: str | None) -> str:
    """The pair as the verdict's reason says it, with numbers only from the flag."""
    u = unit_suffix(unit)
    return (
        f"it starts {WHY_TEXT[flag.start_why]} ({flag.start}) and ends {WHY_TEXT[flag.end_why]} "
        f"({flag.end}): from the usual levels around them, {fmt(flag.start_typical)} and "
        f"{fmt(flag.end_typical)}, the change is {signed(flag.shifted)}{u} rather than "
        f"{signed(flag.claimed)}{u}"
    )


def _why(series: Series, at: Period, breaks: list[Period], reach: int) -> Why | None:
    extreme = extreme_at(series, at, reach)
    if extreme is not None:
        return "peak" if extreme is Extreme.PEAK else "trough"
    if any(abs(at.ordinal - b.ordinal) <= 1 for b in breaks):
        return "break"
    return None


def _rerun(record: OpRecord, a: float, b: float, start: Period, end: Period) -> float:
    """The claim's change from `a` to `b` over its own window, by its own operation."""
    if record.op == "cagr":
        return compound_rate(a, b, years_between(start, end))
    if record.op == "trend":
        return change_between(a, b, ChangeKind.ABSOLUTE)
    return change_between(a, b, ChangeKind(str(record.args["kind"])))


def _carries(
    record: OpRecord, claimed: float, shifted: float, direction: Direction, shrink: float
) -> bool:
    """Whether the typical level in place of the endpoint turns the change around or shrinks
    it by more than `shrink`, measured in the claimed direction. A ratio is compared on a log
    scale, so halving and doubling are the same size."""
    sign = 1.0 if direction is Direction.UP else -1.0
    if record.op == "change" and str(record.args["kind"]) == ChangeKind.RATIO:
        if claimed <= 0 or shifted <= 0:
            return False
        claimed, shifted = math.log(claimed), math.log(shifted)
    size, new = sign * claimed, sign * shifted
    if size <= 0:
        return False  # the claim's own window does not move the claimed way
    return new < (1 - shrink) * size
