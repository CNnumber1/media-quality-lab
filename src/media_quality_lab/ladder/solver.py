"""Pick ladder rungs under a constraint, instead of just measuring them.

W1 and W2 built the ruler: for six sources and two encoding curves this project
can say what a bitrate actually costs and what it actually buys in VMAF v1.
This module spends that budget on the question an encoding strategist is
actually asked - *given a constraint, which rungs do I ship?* - and on how much
that saves against the fixed ladder everyone ships today.

Two problems are solved here, and the difference between them matters:

* :func:`solve_min_rate` - minimise total bitrate subject to ``quality >=
  target``. The constraint decouples across sources, so the optimum is
  closed-form: take every clip's own minimum rate. No search, no heuristic,
  nothing to tune. It is exact for the curves it is given.
* :func:`solve_max_min_quality` - maximise the *worst* clip's quality subject to
  a total bitrate budget. This one does not decouple: cheap clips can be starved
  to buy quality where quality is expensive, and the answer is a bisection on
  the quality floor, leaning on the fact that the budget required to guarantee
  a floor is monotone in that floor.

The fixed ladder - one set of target bitrates shared by every clip, whatever the
content - is implemented as :class:`FixedLadder`, because it is the baseline and
the baseline deserves the same rigour as the solver. Its defining property is
exactly the thing per-title encoding removes: identical target rates, wildly
different delivered quality.

Three rules carried over from the measurement layer:

* **Nothing is extrapolated.** A quality target that no measured point reaches
  yields ``None``, never a clamped or fitted number.
* **Failures stay visible.** A source that cannot meet the constraint is listed
  as unmet and keeps its identity. It is never dropped from a total that would
  then look cheaper than it really is.
* **No invented constraint.** The target quality and the bitrate budget are
  arguments. This module has no default "good enough" score and no default
  budget.

Measured and computed values only. Nothing here is a statement about user QoE,
subjective quality, or whether any of these rungs is acceptable in production.
"""

from __future__ import annotations

import itertools
import statistics
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

#: Bisection stops when the remaining quality interval is this narrow.
DEFAULT_TOLERANCE = 1e-3

#: Number of bisection steps after which the interval is accepted as-is.
DEFAULT_MAX_ITERATIONS = 200

#: Enumeration cap for the mixed-rung baseline. The search is
#: ``rungs ** sources``, which is only sane for a handful of clips; beyond this
#: the caller must use a real solver rather than silently waiting forever.
DEFAULT_MAX_ENUMERATION = 1_000_000


class LadderSolveError(RuntimeError):
    """A curve, ladder or constraint cannot be used as written."""


@dataclass(frozen=True)
class QualityPoint:
    """One measured encoding point: what it costs, and what it buys."""

    rate_kbps: float
    quality: float
    label: str = ""

    def __post_init__(self) -> None:
        if not self.rate_kbps > 0:
            raise LadderSolveError(f"码率必须为正：{self.rate_kbps!r}")


@dataclass(frozen=True)
class RateHit:
    """A rate that meets a quality target, and how it was obtained."""

    rate_kbps: float
    target_quality: float
    interpolated: bool
    label: str


@dataclass(frozen=True)
class Rung:
    """One chosen rung for one source."""

    source_id: str
    rate_kbps: float
    quality: float
    label: str
    interpolated: bool


@dataclass(frozen=True)
class SourceCurve:
    """The measured rate-quality points of one source.

    Points need not arrive sorted, and their quality need not be monotone in
    rate - measurement decides that, not this class. The rate returned for a
    quality target is always the cheapest *measured-or-interpolated* rate whose
    quality reaches the target, so a non-monotone curve yields a conservative
    answer rather than a plausible-looking wrong one.
    """

    source_id: str
    points: tuple[QualityPoint, ...]

    def __post_init__(self) -> None:
        if not self.points:
            raise LadderSolveError(f"源 {self.source_id!r} 没有任何测量点")

    @property
    def ordered(self) -> tuple[QualityPoint, ...]:
        """Points sorted by rate, ascending."""

        return tuple(sorted(self.points, key=lambda point: point.rate_kbps))

    @property
    def max_quality(self) -> float:
        """Best quality any measured point reaches."""

        return max(point.quality for point in self.points)

    @property
    def min_rate(self) -> float:
        """Cheapest measured rate on this curve."""

        return min(point.rate_kbps for point in self.points)

    @property
    def quality_floor(self) -> float:
        """Quality of the cheapest measured point."""

        return self.ordered[0].quality

    @property
    def monotonic_in_quality(self) -> bool:
        """Whether quality rises with rate across every measured step.

        A non-monotone curve is still usable - the solver simply answers within
        the segment that brackets the target - but it has to be *reported*,
        because more bitrate buying less quality is normally a measurement defect
        rather than unusual content.
        """

        ordered = self.ordered
        return all(
            right.quality >= left.quality
            for left, right in zip(ordered, ordered[1:], strict=False)
        )

    def min_rate_for_quality(self, target: float) -> RateHit | None:
        """Cheapest rate reaching ``target``; ``None`` if nothing does.

        Interpolation is linear between the two measured points that bracket the
        target and is never extrapolated: a target above every point's quality
        has no answer on this curve.
        """

        ordered = self.ordered
        reached = [point for point in ordered if point.quality >= target]

        if not reached:
            return None

        hit = reached[0]
        if hit.quality == target or hit is ordered[0]:
            # The target lands on a measured point: that point *is* the answer,
            # so it is not labelled as an interpolation.
            return RateHit(hit.rate_kbps, target, False, hit.label)

        left = ordered[ordered.index(hit) - 1]
        span = hit.quality - left.quality
        if span <= 0:
            # Equal-quality neighbours: no gradient to interpolate along, so the
            # measured point is the only defensible answer.
            return RateHit(hit.rate_kbps, target, False, hit.label)

        fraction = (target - left.quality) / span
        rate = left.rate_kbps + fraction * (hit.rate_kbps - left.rate_kbps)
        return RateHit(rate, target, True, f"{left.label}~{hit.label}")

    def quality_at_rate(self, rate_kbps: float) -> float | None:
        """Quality at ``rate_kbps``; ``None`` when the rate is off the curve."""

        ordered = self.ordered
        if rate_kbps < ordered[0].rate_kbps or rate_kbps > ordered[-1].rate_kbps:
            return None

        for left, right in zip(ordered, ordered[1:], strict=False):
            if left.rate_kbps <= rate_kbps <= right.rate_kbps:
                span = right.rate_kbps - left.rate_kbps
                if span <= 0:
                    return right.quality
                fraction = (rate_kbps - left.rate_kbps) / span
                return left.quality + fraction * (right.quality - left.quality)

        return ordered[-1].quality


@dataclass(frozen=True)
class FixedLadder:
    """One set of target bitrates shared by every source.

    ``rates`` and ``qualities`` are keyed by source id and positionally aligned
    with ``rung_kbps``: entry ``i`` is what source ``s`` actually spent and
    actually got at target rung ``i``. Shared targets plus per-source outcomes is
    the whole point of the baseline - it is why two clips at the same nominal
    rung can differ by tens of VMAF points.
    """

    rung_kbps: tuple[float, ...]
    rates: dict[str, tuple[float, ...]]
    qualities: dict[str, tuple[float, ...]]

    def __post_init__(self) -> None:
        if not self.rung_kbps:
            raise LadderSolveError("固定阶梯至少要有一个档位")
        if set(self.rates) != set(self.qualities):
            raise LadderSolveError("固定阶梯的码率表与质量表覆盖的源不一致")

        for source_id, row in self.rates.items():
            if len(row) != len(self.rung_kbps):
                raise LadderSolveError(
                    f"源 {source_id!r} 的码率行长度 {len(row)} 与档位数 "
                    f"{len(self.rung_kbps)} 不一致"
                )
        for source_id, row in self.qualities.items():
            if len(row) != len(self.rung_kbps):
                raise LadderSolveError(
                    f"源 {source_id!r} 的质量行长度 {len(row)} 与档位数 "
                    f"{len(self.rung_kbps)} 不一致"
                )

    @property
    def sources(self) -> tuple[str, ...]:
        return tuple(sorted(self.rates))

    def total_rate_at_rung(self, index: int) -> float:
        """Sum of measured rates when every source takes rung ``index``."""

        return sum(self.rates[source_id][index] for source_id in self.sources)

    def min_quality_at_rung(self, index: int) -> float:
        """Worst delivered quality when every source takes rung ``index``."""

        return min(self.qualities[source_id][index] for source_id in self.sources)

    def best_uniform_rung_within_budget(self, budget_kbps: float) -> int | None:
        """Highest worst-quality rung whose total cost fits ``budget_kbps``.

        A fixed ladder can only move all sources together, so "the best fixed
        ladder inside a budget" is a choice among ``rung_count`` options, not a
        search. Ties go to the cheaper rung. ``None`` means no rung fits.
        """

        best: int | None = None
        best_floor = float("-inf")
        best_cost = float("inf")

        for index in range(len(self.rung_kbps)):
            cost = self.total_rate_at_rung(index)
            if cost > budget_kbps:
                continue
            floor = self.min_quality_at_rung(index)
            if floor > best_floor or (floor == best_floor and cost < best_cost):
                best = index
                best_floor = floor
                best_cost = cost

        return best


@dataclass(frozen=True)
class Solution:
    """What a strategy chose, and what it cost.

    ``total_rate_kbps`` sums only the sources that met the constraint. When
    ``feasible`` is false the total is **not** comparable with a feasible
    total - ``unmet_sources`` says who is missing.
    """

    strategy: str
    rungs: tuple[Rung, ...]
    total_rate_kbps: float
    mean_quality: float
    min_quality: float
    feasible: bool
    unmet_sources: tuple[str, ...]
    target_quality: float | None = None
    budget_kbps: float | None = None
    iterations: int = 0
    elapsed_ms: float = 0.0

    @property
    def source_count(self) -> int:
        return len(self.rungs)

    @property
    def interpolated_count(self) -> int:
        return sum(1 for rung in self.rungs if rung.interpolated)


def _summarise(
    strategy: str,
    rungs: Sequence[Rung],
    unmet: Sequence[str],
    *,
    target_quality: float | None,
    budget_kbps: float | None,
    iterations: int,
    elapsed_ms: float,
) -> Solution:
    # Only sources that met the constraint contribute to the totals: a partial
    # sum labelled as the whole would understate what the strategy costs.
    return Solution(
        strategy=strategy,
        rungs=tuple(rungs),
        total_rate_kbps=sum(rung.rate_kbps for rung in rungs),
        mean_quality=(statistics.fmean(rung.quality for rung in rungs) if rungs else 0.0),
        min_quality=(min(rung.quality for rung in rungs) if rungs else 0.0),
        feasible=not unmet,
        unmet_sources=tuple(unmet),
        target_quality=target_quality,
        budget_kbps=budget_kbps,
        iterations=iterations,
        elapsed_ms=elapsed_ms,
    )


def solve_min_rate(
    curves: Iterable[SourceCurve],
    target_quality: float,
) -> Solution:
    """Minimise total bitrate subject to every source reaching ``target_quality``.

    The constraint is per-source, so this is exact: each clip independently takes
    its own cheapest rate that reaches the target. Any source whose curve tops
    out below the target is reported as unmet rather than given a fabricated
    rate.
    """

    started = time.perf_counter()
    rungs: list[Rung] = []
    unmet: list[str] = []

    for curve in curves:
        hit = curve.min_rate_for_quality(target_quality)
        if hit is None:
            unmet.append(curve.source_id)
            continue
        rungs.append(
            Rung(
                source_id=curve.source_id,
                rate_kbps=hit.rate_kbps,
                quality=target_quality,
                label=hit.label,
                interpolated=hit.interpolated,
            )
        )

    return _summarise(
        "per_title_min_rate",
        rungs,
        unmet,
        target_quality=target_quality,
        budget_kbps=None,
        iterations=0,
        elapsed_ms=(time.perf_counter() - started) * 1000.0,
    )


def solve_min_rate_discrete(
    curves: Iterable[SourceCurve],
    target_quality: float,
) -> Solution:
    """Same constraint as :func:`solve_min_rate`, restricted to measured points.

    The interpolating solver is allowed to buy a rate the encoder never produced.
    That is a modelling choice, and against a fixed ladder with only four rungs it
    has to be paid for: part of any saving comes from the curve being sampled more
    finely, not from the rates following the content. This variant answers with
    encoder output only, so the two effects can be separated in an ablation.
    """

    started = time.perf_counter()
    rungs: list[Rung] = []
    unmet: list[str] = []

    for curve in curves:
        reached = [point for point in curve.ordered if point.quality >= target_quality]
        if not reached:
            unmet.append(curve.source_id)
            continue
        hit = min(reached, key=lambda point: point.rate_kbps)
        rungs.append(
            Rung(
                source_id=curve.source_id,
                rate_kbps=hit.rate_kbps,
                quality=hit.quality,
                label=hit.label,
                interpolated=False,
            )
        )

    return _summarise(
        "per_title_min_rate_discrete",
        rungs,
        unmet,
        target_quality=target_quality,
        budget_kbps=None,
        iterations=0,
        elapsed_ms=(time.perf_counter() - started) * 1000.0,
    )


def solve_max_min_quality(
    curves: Iterable[SourceCurve],
    budget_kbps: float,
    *,
    tolerance: float = DEFAULT_TOLERANCE,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
) -> Solution:
    """Maximise the worst source's quality within ``budget_kbps``.

    The quality floor is the decision variable. For a candidate floor ``mu`` the
    cheapest feasible allocation costs ``sum(min_rate(s, mu))``, which is
    monotone non-decreasing in ``mu`` - raising the floor can never make a clip
    cheaper. That monotonicity is what licenses bisection; the answer is the
    largest feasible floor to within ``tolerance``.

    A budget below the cost of the cheapest possible allocation is infeasible,
    and says so instead of silently returning a lower floor.
    """

    started = time.perf_counter()
    curve_list = list(curves)

    if not curve_list:
        raise LadderSolveError("没有可用的源曲线")
    if budget_kbps <= 0:
        raise LadderSolveError(f"预算必须为正：{budget_kbps!r}")

    def cost_at_floor(floor: float) -> float | None:
        total = 0.0
        for curve in curve_list:
            hit = curve.min_rate_for_quality(floor)
            if hit is None:
                return None
            total += hit.rate_kbps
        return total

    low = min(curve.quality_floor for curve in curve_list)
    high = min(curve.max_quality for curve in curve_list)

    def materialise(floor: float, iterations: int) -> Solution:
        rungs = []
        for curve in curve_list:
            hit = curve.min_rate_for_quality(floor)
            if hit is None:  # pragma: no cover - floor is bounded by max_quality
                continue
            rungs.append(
                Rung(
                    source_id=curve.source_id,
                    rate_kbps=hit.rate_kbps,
                    quality=floor,
                    label=hit.label,
                    interpolated=hit.interpolated,
                )
            )
        return _summarise(
            "per_title_max_min",
            rungs,
            (),
            target_quality=floor,
            budget_kbps=budget_kbps,
            iterations=iterations,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )

    floor_cost = cost_at_floor(low)
    if floor_cost is None or floor_cost > budget_kbps:
        # Even the cheapest allocation - every clip at its lowest measured rate -
        # does not fit. Reporting a floor here would be an invented number.
        return _summarise(
            "per_title_max_min",
            (),
            tuple(sorted(curve.source_id for curve in curve_list)),
            target_quality=None,
            budget_kbps=budget_kbps,
            iterations=0,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )

    best_cost = cost_at_floor(high)
    if best_cost is not None and best_cost <= budget_kbps:
        # Every clip can be pushed to the weakest clip's own ceiling.
        return materialise(high, 0)

    iterations = 0
    while iterations < max_iterations and (high - low) > tolerance:
        middle = (low + high) / 2.0
        cost = cost_at_floor(middle)
        iterations += 1
        if cost is not None and cost <= budget_kbps:
            low = middle
        else:
            high = middle

    return materialise(low, iterations)


def _cheapest_measured_at_floor(
    curve: SourceCurve, floor: float
) -> QualityPoint | None:
    """Cheapest actually-encoded point of this clip that reaches ``floor``."""

    for point in curve.ordered:
        if point.quality >= floor:
            return point
    return None


def solve_max_min_quality_discrete(
    curves: Iterable[SourceCurve],
    budget_kbps: float,
    *,
    tolerance: float = DEFAULT_TOLERANCE,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
) -> Solution:
    """:func:`solve_max_min_quality` restricted to measured points.

    Same decision variable - the quality floor - but the cost of a floor is the
    sum of real encoded rates, so no allocation can be bought with a rate the
    encoder was never run at. This is the honest lower bound on what per-clip
    optimisation delivers when you are not willing to re-encode a clip at a new
    operating point.
    """

    started = time.perf_counter()
    curve_list = list(curves)

    if not curve_list:
        raise LadderSolveError("没有可用的源曲线")
    if budget_kbps <= 0:
        raise LadderSolveError(f"预算必须为正：{budget_kbps!r}")

    def cost_at_floor(floor: float) -> float | None:
        total = 0.0
        for curve in curve_list:
            point = _cheapest_measured_at_floor(curve, floor)
            if point is None:
                return None
            total += point.rate_kbps
        return total

    low = min(curve.quality_floor for curve in curve_list)
    high = min(curve.max_quality for curve in curve_list)

    def materialise(floor: float, iterations: int) -> Solution:
        rungs = []
        for curve in curve_list:
            point = _cheapest_measured_at_floor(curve, floor)
            if point is None:  # pragma: no cover - floor is bounded by max_quality
                continue
            rungs.append(
                Rung(
                    source_id=curve.source_id,
                    rate_kbps=point.rate_kbps,
                    quality=point.quality,
                    label=point.label,
                    interpolated=False,
                )
            )
        return _summarise(
            "per_title_max_min_discrete",
            rungs,
            (),
            target_quality=floor,
            budget_kbps=budget_kbps,
            iterations=iterations,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )

    floor_cost = cost_at_floor(low)
    if floor_cost is None or floor_cost > budget_kbps:
        return _summarise(
            "per_title_max_min_discrete",
            (),
            tuple(sorted(curve.source_id for curve in curve_list)),
            target_quality=None,
            budget_kbps=budget_kbps,
            iterations=0,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )

    best_cost = cost_at_floor(high)
    if best_cost is not None and best_cost <= budget_kbps:
        return materialise(high, 0)

    iterations = 0
    while iterations < max_iterations and (high - low) > tolerance:
        middle = (low + high) / 2.0
        cost = cost_at_floor(middle)
        iterations += 1
        if cost is not None and cost <= budget_kbps:
            low = middle
        else:
            high = middle

    return materialise(low, iterations)


def fixed_ladder_min_rate(
    ladder: FixedLadder,
    target_quality: float,
) -> Solution:
    """Best the fixed ladder can do under ``quality >= target_quality``.

    Each source takes the cheapest rung that individually reaches the target, so
    the comparison against :func:`solve_min_rate` isolates one variable: whether
    the rate attached to a rung depends on the content. A source with no rung
    good enough is unmet - which is exactly the failure mode per-title encoding
    exists to avoid, and it must not be papered over by taking the top rung.
    """

    started = time.perf_counter()
    rungs: list[Rung] = []
    unmet: list[str] = []

    for source_id in ladder.sources:
        rates = ladder.rates[source_id]
        qualities = ladder.qualities[source_id]
        # Rungs are ordered by their *target* rate, which says nothing about the
        # order a source's measured rates come out in. The cheapest qualifying
        # rung is therefore chosen by measured cost, not by position - scanning
        # the list from the front would hand back the most expensive rung.
        qualifying = [
            index for index, quality in enumerate(qualities) if quality >= target_quality
        ]

        if not qualifying:
            unmet.append(source_id)
            continue

        chosen = min(qualifying, key=lambda index: rates[index])

        rungs.append(
            Rung(
                source_id=source_id,
                rate_kbps=rates[chosen],
                quality=qualities[chosen],
                label=f"rung{int(ladder.rung_kbps[chosen])}k",
                interpolated=False,
            )
        )

    return _summarise(
        "fixed_ladder_min_rate",
        rungs,
        unmet,
        target_quality=target_quality,
        budget_kbps=None,
        iterations=0,
        elapsed_ms=(time.perf_counter() - started) * 1000.0,
    )


def fixed_ladder_max_min_quality(
    ladder: FixedLadder,
    budget_kbps: float,
) -> Solution:
    """Best worst-source quality a fixed ladder reaches within ``budget_kbps``.

    The counterpart of :func:`solve_max_min_quality`, under the fixed ladder's own
    restriction: all sources move to the same rung. When no rung fits, the result
    is infeasible with every source listed as unmet.
    """

    started = time.perf_counter()
    index = ladder.best_uniform_rung_within_budget(budget_kbps)

    if index is None:
        return _summarise(
            "fixed_ladder_max_min",
            (),
            ladder.sources,
            target_quality=None,
            budget_kbps=budget_kbps,
            iterations=0,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )

    rungs = [
        Rung(
            source_id=source_id,
            rate_kbps=ladder.rates[source_id][index],
            quality=ladder.qualities[source_id][index],
            label=f"rung{int(ladder.rung_kbps[index])}k",
            interpolated=False,
        )
        for source_id in ladder.sources
    ]

    return _summarise(
        "fixed_ladder_max_min",
        rungs,
        (),
        target_quality=ladder.min_quality_at_rung(index),
        budget_kbps=budget_kbps,
        iterations=0,
        elapsed_ms=(time.perf_counter() - started) * 1000.0,
    )


def fixed_ladder_best_mixed_min_quality(
    ladder: FixedLadder,
    budget_kbps: float,
    *,
    max_enumerations: int = DEFAULT_MAX_ENUMERATION,
) -> Solution:
    """Strongest reading of the fixed ladder: per-source rung choice, still rungs.

    :func:`fixed_ladder_max_min_quality` forces every source onto one rung, which
    a fixed ladder arguably does not require - a per-title encoder served by a
    fixed ladder could still pick a different rung per clip. This baseline gives
    it exactly that freedom and brute-forces the best assignment, so the gap to
    :func:`solve_max_min_quality` cannot be dismissed as a straw man.

    What remains fixed is the only thing that matters: the rate a rung costs is
    whatever the ladder file says, independent of the content. The comparison
    then isolates one variable - whether the rate-quality curve is allowed to
    follow the content.
    """

    started = time.perf_counter()
    sources = ladder.sources
    rung_count = len(ladder.rung_kbps)

    if not sources:
        raise LadderSolveError("固定阶梯没有源")
    if budget_kbps <= 0:
        raise LadderSolveError(f"预算必须为正：{budget_kbps!r}")

    combinations = rung_count ** len(sources)
    if combinations > max_enumerations:
        raise LadderSolveError(
            f"组合数 {combinations} 超过枚举上限 {max_enumerations}；"
            "该基线只适用于少量源的对照实验"
        )

    best_choice: tuple[int, ...] | None = None
    best_total = 0.0
    best_floor = 0.0
    iterations = 0

    for choice in itertools.product(range(rung_count), repeat=len(sources)):
        iterations += 1
        total = sum(ladder.rates[source][index] for source, index in zip(sources, choice, strict=False))
        if total > budget_kbps:
            continue
        floor = min(ladder.qualities[source][index] for source, index in zip(sources, choice, strict=False))
        # Ties break towards the cheaper allocation so the baseline is never
        # handed a worse-than-necessary answer by enumeration order.
        if best_choice is None or floor > best_floor or (
            floor == best_floor and total < best_total
        ):
            best_choice = choice
            best_total = total
            best_floor = floor

    if best_choice is None:
        return _summarise(
            "fixed_ladder_best_mixed",
            (),
            sources,
            target_quality=None,
            budget_kbps=budget_kbps,
            iterations=iterations,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )

    rungs = [
        Rung(
            source_id=source,
            rate_kbps=ladder.rates[source][index],
            quality=ladder.qualities[source][index],
            label=f"rung{int(ladder.rung_kbps[index])}k",
            interpolated=False,
        )
        for source, index in zip(sources, best_choice, strict=False)
    ]

    return _summarise(
        "fixed_ladder_best_mixed",
        rungs,
        (),
        target_quality=best_floor,
        budget_kbps=budget_kbps,
        iterations=iterations,
        elapsed_ms=(time.perf_counter() - started) * 1000.0,
    )


def bitrate_saving_pct(baseline_kbps: float, candidate_kbps: float) -> float:
    """Relative bitrate change, positive when the candidate is cheaper.

    Returns ``nan``-free arithmetic by refusing a non-positive baseline: a
    percentage against zero cost is not a saving, it is a division by zero
    dressed up as a result.
    """

    if baseline_kbps <= 0:
        raise LadderSolveError(f"基线码率必须为正：{baseline_kbps!r}")
    return (baseline_kbps - candidate_kbps) / baseline_kbps * 100.0
