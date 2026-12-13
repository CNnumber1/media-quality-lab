"""The ladder solver must pick rungs under a constraint without inventing data.

Four behaviours are pinned here because each one is a way this kind of module
usually lies:

* a target quality above every measured point yields ``None``, not a clamped or
  fitted rate - the curve is only allowed to answer where it was measured;
* a source that cannot meet the constraint stays in the result as unmet, so a
  partial total can never be mistaken for a complete one;
* the fixed ladder takes the cheapest rung that reaches the target, not its top
  rung, otherwise the baseline would be a strawman and the saving meaningless;
* the max-min bisection returns the largest *feasible* quality floor, verified
  from both sides: the answer fits the budget, and one tolerance step above it
  does not.

No video is decoded and no experiment data is read: every curve below is
hand-written so the expected numbers can be checked by arithmetic.
"""

from __future__ import annotations

import pytest

from media_quality_lab.ladder.solver import (
    DEFAULT_TOLERANCE,
    FixedLadder,
    LadderSolveError,
    QualityPoint,
    SourceCurve,
    bitrate_saving_pct,
    fixed_ladder_best_mixed_min_quality,
    fixed_ladder_max_min_quality,
    fixed_ladder_min_rate,
    solve_max_min_quality,
    solve_max_min_quality_discrete,
    solve_min_rate,
    solve_min_rate_discrete,
)


def curve(source_id: str, points: list[tuple[float, float]]) -> SourceCurve:
    """Build a curve from ``(rate_kbps, quality)`` pairs, labelled by position."""

    return SourceCurve(
        source_id=source_id,
        points=tuple(
            QualityPoint(rate_kbps=rate, quality=quality, label=f"p{index}")
            for index, (rate, quality) in enumerate(points)
        ),
    )


# --- SourceCurve: where the curve is allowed to answer ----------------------

def test_target_below_floor_returns_cheapest_measured_rate() -> None:
    measured = curve("s1", [(400.0, 70.0), (900.0, 85.0), (1800.0, 94.0)])

    hit = measured.min_rate_for_quality(60.0)

    assert hit is not None
    assert hit.rate_kbps == 400.0
    assert hit.interpolated is False


def test_target_on_a_measured_point_returns_that_point() -> None:
    measured = curve("s1", [(400.0, 70.0), (900.0, 85.0), (1800.0, 94.0)])

    hit = measured.min_rate_for_quality(85.0)

    assert hit is not None
    assert hit.rate_kbps == 900.0
    assert hit.interpolated is False
    assert hit.label == "p1"


def test_target_between_points_is_linear_interpolation() -> None:
    measured = curve("s1", [(100.0, 80.0), (200.0, 90.0)])

    hit = measured.min_rate_for_quality(85.0)

    assert hit is not None
    assert hit.rate_kbps == pytest.approx(150.0)
    assert hit.interpolated is True


def test_target_above_every_point_has_no_answer() -> None:
    measured = curve("s1", [(400.0, 70.0), (900.0, 85.0)])

    assert measured.min_rate_for_quality(90.0) is None


def test_single_point_curve_answers_only_at_or_below_its_quality() -> None:
    measured = curve("s1", [(500.0, 80.0)])

    reachable = measured.min_rate_for_quality(75.0)
    assert reachable is not None
    assert reachable.rate_kbps == 500.0
    assert measured.min_rate_for_quality(80.0) is not None
    assert measured.min_rate_for_quality(80.1) is None


def test_non_monotone_curve_interpolates_only_inside_the_bracketing_segment() -> None:
    # Quality dips in the middle: 82 at 900 kbps sits below the 300 kbps point.
    measured = curve("s1", [(300.0, 83.0), (900.0, 82.0), (1700.0, 90.0)])

    hit = measured.min_rate_for_quality(83.5)

    assert hit is not None
    # The target is bracketed by 900/82 and 1700/90, so the answer is inside that
    # segment. The 300 kbps point is excluded from the bracket because it is not
    # adjacent - assuming linearity across the dip would understate the cost.
    assert hit.rate_kbps == pytest.approx(1050.0)
    assert hit.interpolated is True
    assert measured.monotonic_in_quality is False


def test_a_normal_curve_is_reported_as_monotone() -> None:
    measured = curve("s1", [(400.0, 70.0), (900.0, 85.0), (1800.0, 94.0)])

    assert measured.monotonic_in_quality is True


def test_quality_at_rate_interpolates_inside_the_measured_span() -> None:
    measured = curve("s1", [(100.0, 80.0), (200.0, 90.0)])

    assert measured.quality_at_rate(150.0) == pytest.approx(85.0)
    assert measured.quality_at_rate(100.0) == pytest.approx(80.0)
    assert measured.quality_at_rate(200.0) == pytest.approx(90.0)


def test_quality_at_rate_refuses_to_extrapolate() -> None:
    measured = curve("s1", [(100.0, 80.0), (200.0, 90.0)])

    assert measured.quality_at_rate(50.0) is None
    assert measured.quality_at_rate(5000.0) is None


def test_curve_exposes_its_own_bounds() -> None:
    measured = curve("s1", [(900.0, 85.0), (400.0, 70.0), (1800.0, 94.0)])

    assert measured.min_rate == 400.0
    assert measured.quality_floor == 70.0
    assert measured.max_quality == 94.0
    assert [point.rate_kbps for point in measured.ordered] == [400.0, 900.0, 1800.0]


def test_empty_curve_is_rejected() -> None:
    with pytest.raises(LadderSolveError):
        SourceCurve("s1", ())


def test_non_positive_rate_is_rejected() -> None:
    with pytest.raises(LadderSolveError):
        QualityPoint(rate_kbps=0.0, quality=80.0)


# --- solve_min_rate: exact because the constraint decouples ---------------

def test_min_rate_costs_only_what_each_source_needs() -> None:
    curves = [
        curve("easy", [(300.0, 84.0), (800.0, 92.0)]),
        curve("hard", [(400.0, 60.0), (1100.0, 85.0), (2200.0, 95.0)]),
    ]

    solution = solve_min_rate(curves, target_quality=85.0)

    assert solution.feasible is True
    assert solution.unmet_sources == ()
    rates = {rung.source_id: rung.rate_kbps for rung in solution.rungs}
    # "easy" only needs part of the way from 300/84 to 800/92: 362.5 kbps.
    assert rates["easy"] == pytest.approx(362.5)
    # "hard" lands exactly on its 1100/85 measurement.
    assert rates["hard"] == pytest.approx(1100.0)
    assert solution.total_rate_kbps == pytest.approx(1462.5)
    assert solution.min_quality == pytest.approx(85.0)


def test_min_rate_reports_an_unreachable_source_instead_of_faking_it() -> None:
    curves = [
        curve("ok", [(300.0, 84.0), (800.0, 92.0)]),
        curve("capped", [(300.0, 60.0), (800.0, 70.0)]),
    ]

    solution = solve_min_rate(curves, target_quality=85.0)

    assert solution.feasible is False
    assert solution.unmet_sources == ("capped",)
    # Only the source that met the constraint contributes: summing in "capped"
    # would make an infeasible plan look cheaper than it is.
    assert [rung.source_id for rung in solution.rungs] == ["ok"]
    assert solution.total_rate_kbps == pytest.approx(362.5)


def test_min_rate_marks_interpolated_rungs() -> None:
    curves = [curve("s1", [(100.0, 80.0), (200.0, 90.0)])]

    solution = solve_min_rate(curves, target_quality=85.0)

    assert solution.rungs[0].interpolated is True
    assert solution.interpolated_count == 1


# --- solve_min_rate_discrete: the same constraint, encoder output only -----

def test_discrete_solver_never_invents_a_rate() -> None:
    curves = [curve("s1", [(100.0, 80.0), (200.0, 90.0)])]

    continuous = solve_min_rate(curves, target_quality=85.0)
    discrete = solve_min_rate_discrete(curves, target_quality=85.0)

    # The interpolating solver buys half a step; the discrete one must round up
    # to the measured point that actually satisfies the target.
    assert continuous.total_rate_kbps == pytest.approx(150.0)
    assert discrete.total_rate_kbps == pytest.approx(200.0)
    assert discrete.rungs[0].interpolated is False
    assert discrete.rungs[0].quality == pytest.approx(90.0)


def test_discrete_solver_reports_the_measured_quality_it_paid_for() -> None:
    curves = [curve("s1", [(400.0, 70.0), (900.0, 92.0)])]

    solution = solve_min_rate_discrete(curves, target_quality=88.0)

    assert solution.feasible is True
    assert solution.total_rate_kbps == pytest.approx(900.0)
    # 92 is the quality of the rung that was bought, not the 88 that was asked.
    assert solution.rungs[0].quality == pytest.approx(92.0)
    assert solution.min_quality == pytest.approx(92.0)


def test_discrete_solver_reports_an_unreachable_source_instead_of_faking_it() -> None:
    curves = [
        curve("ok", [(300.0, 84.0), (800.0, 92.0)]),
        curve("capped", [(300.0, 60.0), (800.0, 70.0)]),
    ]

    solution = solve_min_rate_discrete(curves, target_quality=85.0)

    assert solution.feasible is False
    assert solution.unmet_sources == ("capped",)
    assert [rung.source_id for rung in solution.rungs] == ["ok"]
    assert solution.total_rate_kbps == pytest.approx(800.0)


def test_discrete_solver_picks_the_cheapest_qualifying_measured_point() -> None:
    curves = [curve("s1", [(200.0, 90.0), (500.0, 95.0), (900.0, 97.0)])]

    solution = solve_min_rate_discrete(curves, target_quality=94.0)

    assert solution.total_rate_kbps == pytest.approx(500.0)


def test_discrete_saving_is_never_larger_than_the_interpolated_one() -> None:
    curves = [
        curve("a", [(300.0, 84.0), (800.0, 92.0)]),
        curve("b", [(400.0, 60.0), (1100.0, 85.0), (2200.0, 95.0)]),
    ]

    continuous = solve_min_rate(curves, target_quality=85.0)
    discrete = solve_min_rate_discrete(curves, target_quality=85.0)

    # Asking for encoder output can only cost more than asking for a model.
    assert discrete.total_rate_kbps >= continuous.total_rate_kbps


# --- FixedLadder: the baseline, held to the same standard -----------------

def ladder_fixture() -> FixedLadder:
    return FixedLadder(
        rung_kbps=(1500.0, 1000.0, 600.0, 300.0),
        rates={
            "easy": (1375.0, 924.0, 553.0, 279.0),
            "hard": (1378.0, 924.0, 553.0, 274.0),
        },
        qualities={
            "easy": (96.6, 93.6, 88.6, 79.6),
            "hard": (87.4, 82.5, 74.7, 59.4),
        },
    )


def test_fixed_ladder_takes_the_cheapest_rung_that_qualifies() -> None:
    solution = fixed_ladder_min_rate(ladder_fixture(), target_quality=85.0)

    chosen = {rung.source_id: rung.rate_kbps for rung in solution.rungs}
    assert chosen["easy"] == 553.0  # 600k rung already delivers 88.6
    assert chosen["hard"] == 1378.0  # only the top rung delivers 87.4


def test_fixed_ladder_reports_sources_no_rung_can_satisfy() -> None:
    solution = fixed_ladder_min_rate(ladder_fixture(), target_quality=90.0)

    assert solution.feasible is False
    assert solution.unmet_sources == ("hard",)
    assert [rung.source_id for rung in solution.rungs] == ["easy"]


def test_fixed_ladder_rejects_misaligned_rows() -> None:
    with pytest.raises(LadderSolveError):
        FixedLadder(
            rung_kbps=(1500.0, 1000.0),
            rates={"s1": (1375.0,)},
            qualities={"s1": (90.0, 85.0)},
        )


def test_fixed_ladder_rejects_sources_present_in_only_one_table() -> None:
    with pytest.raises(LadderSolveError):
        FixedLadder(
            rung_kbps=(1500.0,),
            rates={"s1": (1375.0,)},
            qualities={"s2": (90.0,)},
        )


def test_fixed_ladder_rejects_an_empty_rung_list() -> None:
    with pytest.raises(LadderSolveError):
        FixedLadder(rung_kbps=(), rates={}, qualities={})


def test_uniform_rung_choice_maximises_worst_quality_within_budget() -> None:
    ladder = ladder_fixture()
    # Top rung costs 2753, second rung 1848 - only one fits.
    assert ladder.best_uniform_rung_within_budget(2800.0) == 0
    assert ladder.best_uniform_rung_within_budget(1900.0) == 1
    assert ladder.best_uniform_rung_within_budget(10.0) is None


def test_fixed_ladder_max_min_is_infeasible_when_no_rung_fits() -> None:
    solution = fixed_ladder_max_min_quality(ladder_fixture(), budget_kbps=10.0)

    assert solution.feasible is False
    assert solution.unmet_sources == ("easy", "hard")
    assert solution.rungs == ()


def test_fixed_ladder_max_min_reports_the_worst_source_of_the_chosen_rung() -> None:
    solution = fixed_ladder_max_min_quality(ladder_fixture(), budget_kbps=1900.0)

    assert solution.feasible is True
    assert solution.min_quality == pytest.approx(82.5)
    assert solution.total_rate_kbps == pytest.approx(1848.0)


# --- solve_max_min_quality: bisection, checked from both sides -----------

def bisection_curves() -> list[SourceCurve]:
    return [
        curve("easy", [(200.0, 80.0), (400.0, 90.0)]),
        curve("hard", [(600.0, 75.0), (1200.0, 90.0)]),
    ]


def cost_of_floor(curves: list[SourceCurve], floor: float) -> float:
    total = 0.0
    for one in curves:
        hit = one.min_rate_for_quality(floor)
        assert hit is not None
        total += hit.rate_kbps
    return total


def test_max_min_returns_the_ceiling_when_budget_is_ample() -> None:
    solution = solve_max_min_quality(bisection_curves(), budget_kbps=10000.0)

    assert solution.feasible is True
    assert solution.target_quality == pytest.approx(90.0)
    assert solution.iterations == 0


def test_max_min_is_infeasible_below_the_cheapest_allocation() -> None:
    solution = solve_max_min_quality(bisection_curves(), budget_kbps=500.0)

    assert solution.feasible is False
    assert solution.unmet_sources == ("easy", "hard")
    assert solution.total_rate_kbps == 0.0


def test_max_min_floor_is_feasible_and_maximal() -> None:
    curves = bisection_curves()

    solution = solve_max_min_quality(curves, budget_kbps=1000.0)
    floor = solution.target_quality

    assert floor is not None
    assert solution.feasible is True
    assert cost_of_floor(curves, floor) <= 1000.0
    # One tolerance step higher must not fit, otherwise the floor was not maximal.
    assert cost_of_floor(curves, floor + DEFAULT_TOLERANCE) > 1000.0
    for rung in solution.rungs:
        assert rung.quality == pytest.approx(floor)


def test_max_min_floor_never_drops_when_the_budget_grows() -> None:
    curves = bisection_curves()
    floors = [
        solve_max_min_quality(curves, budget_kbps=budget).target_quality
        for budget in (800.0, 1200.0, 1600.0, 2000.0)
    ]

    assert None not in floors
    assert floors == sorted(floors)


def test_max_min_rejects_an_empty_source_set() -> None:
    with pytest.raises(LadderSolveError):
        solve_max_min_quality([], budget_kbps=1000.0)


def test_max_min_rejects_a_non_positive_budget() -> None:
    with pytest.raises(LadderSolveError):
        solve_max_min_quality(bisection_curves(), budget_kbps=0.0)


# --- solve_max_min_quality_discrete: the same floor, encoder output only ----

def test_discrete_max_min_never_reports_a_floor_it_did_not_measure() -> None:
    curves = bisection_curves()

    solution = solve_max_min_quality_discrete(curves, budget_kbps=1000.0)

    assert solution.feasible is True
    # The reported floor is the worst measured quality actually paid for, so it
    # can only land on a value some point was encoded at.
    measured = {point.quality for one in curves for point in one.points}
    assert solution.target_quality in measured
    assert solution.total_rate_kbps > 0.0
    for rung in solution.rungs:
        assert rung.interpolated is False


def test_discrete_max_min_never_beats_the_interpolated_ceiling() -> None:
    curves = bisection_curves()

    continuous = solve_max_min_quality(curves, budget_kbps=1000.0)
    discrete = solve_max_min_quality_discrete(curves, budget_kbps=1000.0)

    assert continuous.target_quality is not None
    assert discrete.target_quality is not None
    assert discrete.target_quality <= continuous.target_quality + DEFAULT_TOLERANCE


def test_discrete_max_min_is_infeasible_below_the_cheapest_allocation() -> None:
    solution = solve_max_min_quality_discrete(bisection_curves(), budget_kbps=500.0)

    assert solution.feasible is False
    assert solution.unmet_sources == ("easy", "hard")


def test_discrete_max_min_rejects_a_non_positive_budget() -> None:
    with pytest.raises(LadderSolveError):
        solve_max_min_quality_discrete(bisection_curves(), budget_kbps=-1.0)


# --- fixed_ladder_best_mixed_min_quality: the baseline at its strongest ------

def mixed_ladder() -> FixedLadder:
    """Two sources where per-clip rung choice strictly beats one rung for all.

    At a 1400 kbps budget the uniform rule cannot afford the top rung for both
    (1850 kbps) and stalls at the low rung (worst source 70.0). Letting each clip
    pick its own rung spends the same budget as ``easy@low + hard@high`` and
    lifts the worst source to 80.0. That gap is the fixed ladder's resolution
    limit, not a solver trick.
    """

    return FixedLadder(
        rung_kbps=(1000.0, 500.0),
        rates={"easy": (900.0, 450.0), "hard": (950.0, 480.0)},
        qualities={"easy": (95.0, 85.0), "hard": (80.0, 70.0)},
    )


def test_mixed_rung_choice_beats_the_uniform_rung() -> None:
    ladder = mixed_ladder()

    uniform = fixed_ladder_max_min_quality(ladder, 1400.0)
    mixed = fixed_ladder_best_mixed_min_quality(ladder, 1400.0)

    assert uniform.min_quality == pytest.approx(70.0)
    assert mixed.feasible is True
    assert mixed.min_quality == pytest.approx(80.0)
    assert mixed.total_rate_kbps == pytest.approx(1400.0)


def test_mixed_baseline_reports_the_worst_source_not_the_mean() -> None:
    mixed = fixed_ladder_best_mixed_min_quality(mixed_ladder(), 1400.0)

    assert mixed.min_quality == pytest.approx(80.0)
    assert mixed.mean_quality == pytest.approx((85.0 + 80.0) / 2.0)


def test_mixed_baseline_prefers_the_cheaper_assignment_on_a_tie() -> None:
    # Quality is identical on both rungs here, so only cost decides; enumeration
    # order must not hand the baseline an answer that is dearer than necessary.
    ladder = FixedLadder(
        rung_kbps=(1000.0, 500.0),
        rates={"easy": (900.0, 450.0), "hard": (950.0, 480.0)},
        qualities={"easy": (80.0, 80.0), "hard": (70.0, 70.0)},
    )

    mixed = fixed_ladder_best_mixed_min_quality(ladder, 1400.0)

    assert mixed.min_quality == pytest.approx(70.0)
    assert mixed.total_rate_kbps == pytest.approx(930.0)


def test_mixed_baseline_is_infeasible_below_the_cheapest_assignment() -> None:
    mixed = fixed_ladder_best_mixed_min_quality(mixed_ladder(), 900.0)

    assert mixed.feasible is False
    assert set(mixed.unmet_sources) == {"easy", "hard"}
    assert mixed.total_rate_kbps == 0.0


def test_mixed_baseline_refuses_a_search_that_would_not_terminate() -> None:
    ladder = FixedLadder(
        rung_kbps=(1000.0, 500.0, 300.0, 200.0),
        rates={f"s{index}": (1000.0, 500.0, 300.0, 200.0) for index in range(6)},
        qualities={f"s{index}": (90.0, 80.0, 70.0, 60.0) for index in range(6)},
    )

    with pytest.raises(LadderSolveError):
        fixed_ladder_best_mixed_min_quality(ladder, 4000.0, max_enumerations=100)


def test_mixed_baseline_rejects_a_non_positive_budget() -> None:
    with pytest.raises(LadderSolveError):
        fixed_ladder_best_mixed_min_quality(mixed_ladder(), 0.0)


# --- reporting helpers ----------------------------------------------------

def test_bitrate_saving_is_positive_when_the_candidate_is_cheaper() -> None:
    assert bitrate_saving_pct(4000.0, 3200.0) == pytest.approx(20.0)
    assert bitrate_saving_pct(4000.0, 4400.0) == pytest.approx(-10.0)


def test_bitrate_saving_refuses_a_zero_baseline() -> None:
    with pytest.raises(LadderSolveError):
        bitrate_saving_pct(0.0, 100.0)
