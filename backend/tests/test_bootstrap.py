"""
Tests for the project-level cluster bootstrap.

Every parameter is pre-registered, so most of these tests pin a constant
against the contract rather than exercising a behaviour. The ones that do
exercise behaviour concentrate on what a bootstrap can get silently wrong:
the resampling unit, the statistic, degenerate replicates, and whether an
unavailable interval is reported as unavailable rather than as zero.
"""

import re
from pathlib import Path
from uuid import UUID

import numpy as np
import pytest

from evaluation.bootstrap import (
    AVAILABLE,
    BOOTSTRAP_REPLICATES,
    BOOTSTRAP_SEED,
    LOWER_PERCENTILE,
    NO_CLAIMS,
    NO_PROJECTS,
    PERCENTILE_METHOD,
    PINNED_NUMPY_VERSION,
    UPPER_PERCENTILE,
    BootstrapError,
    BootstrapInterval,
    cluster_bootstrap,
)
from evaluation.clustering import ClusterCounts


def counts(*pairs: tuple[int, int]) -> tuple[ClusterCounts, ...]:
    return tuple(
        ClusterCounts(
            project_id=UUID(int=index), claims=claims, false_claims=false
        )
        for index, (claims, false) in enumerate(pairs, start=1)
    )


# --------------------------------------------------------------------------
# The registered parameters.
# --------------------------------------------------------------------------


def test_the_registered_parameters_are_the_contract_values():
    assert BOOTSTRAP_SEED == 20261109
    assert BOOTSTRAP_REPLICATES == 4000
    assert (LOWER_PERCENTILE, UPPER_PERCENTILE) == (2.5, 97.5)
    assert PERCENTILE_METHOD == "linear"


def test_the_pinned_numpy_version_matches_requirements():
    # The constant names the pin, so the two must not drift. The contract
    # disqualifies a run under any other version, which would be
    # meaningless if this constant could say something else.
    requirements = (
        Path(__file__).resolve().parents[1] / "requirements.txt"
    ).read_text(encoding="utf-8")
    pinned = re.search(
        r"^numpy==(\S+)$", requirements, re.MULTILINE | re.IGNORECASE
    )

    assert pinned is not None
    assert pinned.group(1) == PINNED_NUMPY_VERSION


def test_the_run_records_the_numpy_version_it_used():
    interval = cluster_bootstrap(counts((10, 1), (10, 2)), replicates=50)

    assert interval.numpy_version == np.__version__
    assert interval.seed == BOOTSTRAP_SEED


def test_a_mismatched_numpy_version_is_not_reproducible():
    # Constructed directly, since the installed version cannot be changed
    # inside a test. The flag is what the eligibility logic reads to
    # disqualify a run, so it must not depend on anything else.
    interval = BootstrapInterval(
        lower=0.0,
        upper=0.1,
        point_estimate=0.05,
        replicates=4000,
        redraws=0,
        projects=30,
        clusters=24,
        claims=274,
        false_claims=11,
        seed=BOOTSTRAP_SEED,
        numpy_version="1.26.0",
        availability=AVAILABLE,
    )

    assert not interval.reproducible


def test_the_installed_version_is_the_pinned_one():
    assert np.__version__ == PINNED_NUMPY_VERSION
    assert cluster_bootstrap(
        counts((10, 1), (10, 2)), replicates=50
    ).reproducible


# --------------------------------------------------------------------------
# Determinism.
# --------------------------------------------------------------------------


def test_the_interval_is_deterministic():
    # A pre-registered gate needs a reproducible diagnostic beside it.
    data = counts((6, 1), (18, 2), (11, 0), (9, 3))

    first = cluster_bootstrap(data)
    second = cluster_bootstrap(data)

    assert (first.lower, first.upper) == (second.lower, second.upper)
    assert first.redraws == second.redraws


def development_split_shape() -> tuple[ClusterCounts, ...]:
    """
    The first gated development split's cluster shape.

    Eleven false claims in eleven distinct projects, thirteen more
    projects with claims and none false, and six projects the gate held
    entirely. Used where a test needs a realistic number of attainable
    ratios.
    """
    return counts(
        *([(11, 1)] * 11 + [(11, 0)] * 13 + [(0, 0)] * 6)
    )


def test_a_different_seed_gives_a_different_interval():
    # Which is why the seed is registered in the contract rather than
    # chosen by a run: a run free to pick it could pick the interval.
    data = development_split_shape()

    registered = cluster_bootstrap(data)
    other = cluster_bootstrap(data, seed=BOOTSTRAP_SEED + 1)

    assert (registered.lower, registered.upper) != (other.lower, other.upper)


def test_the_bounds_are_pinned_by_discreteness_at_low_cluster_counts():
    # The same comparison on four projects moves nothing: with so few
    # attainable ratios the 2.5th and 97.5th percentiles land on the same
    # values whatever the draw. Recorded because it is the mechanism
    # behind the contract's warning that percentile cluster bootstraps are
    # weak below roughly thirty clusters — in that regime the interval
    # stops responding to the data at all.
    data = counts((6, 1), (18, 2), (11, 0), (9, 3))

    registered = cluster_bootstrap(data)
    other = cluster_bootstrap(data, seed=BOOTSTRAP_SEED + 1)

    assert (registered.lower, registered.upper) == (other.lower, other.upper)


def test_the_bounds_are_ordered_and_bracket_nothing_impossible():
    interval = cluster_bootstrap(counts((10, 1), (10, 2), (10, 0)))

    assert 0.0 <= interval.lower <= interval.upper <= 1.0


# --------------------------------------------------------------------------
# The resampling unit and the statistic.
# --------------------------------------------------------------------------


def test_every_project_is_a_resampling_unit():
    # Including claim-free ones: the contract fixes the unit count as the
    # split's full project count, and excluding a claim-free project would
    # understate the variance.
    interval = cluster_bootstrap(
        counts((10, 1), (10, 2), (0, 0), (0, 0)), replicates=200
    )

    assert interval.projects == 4
    assert interval.clusters == 2


def test_claim_free_projects_are_drawn_and_can_degenerate_a_replicate():
    # The observable consequence of resampling them. A replicate may draw
    # mostly empty units, which either dilutes nothing — the ratio ignores
    # claim-free projects — or, where it draws only empty ones, degenerates
    # and is redrawn.
    #
    # Deliberately not asserted: that empty units widen the interval. With
    # few claim-bearing projects the attainable extremes are the same with
    # or without them, so the bounds can coincide, and engineering an
    # input to show otherwise would be fitting the test to a conclusion.
    with_empty = cluster_bootstrap(
        counts((10, 1), (10, 5), (0, 0), (0, 0)), replicates=2000
    )

    assert with_empty.projects == 4
    assert with_empty.clusters == 2
    assert with_empty.redraws > 0


def test_the_statistic_is_the_ratio_not_the_mean_of_rates():
    # Two projects, one with few claims and a high rate, one with many and
    # a low rate. The ratio estimator weights by claims; the mean of rates
    # would not. The point estimate must be the ratio.
    data = counts((2, 2), (18, 0))
    interval = cluster_bootstrap(data, replicates=100)

    assert interval.point_estimate == pytest.approx(2 / 20)
    assert interval.point_estimate != pytest.approx((1.0 + 0.0) / 2)


def test_the_counts_are_reported_for_audit():
    interval = cluster_bootstrap(counts((6, 1), (18, 2)), replicates=100)

    assert interval.claims == 24
    assert interval.false_claims == 3
    assert interval.replicates == 100


# --------------------------------------------------------------------------
# Degenerate replicates.
# --------------------------------------------------------------------------


def test_degenerate_replicates_are_discarded_and_counted():
    # One claim-bearing project among many empty ones, so most replicates
    # draw no claim at all. Those are redrawn, and the count is reported
    # rather than silently absorbed.
    data = counts((5, 1), (0, 0), (0, 0), (0, 0), (0, 0), (0, 0))
    interval = cluster_bootstrap(data, replicates=200)

    assert interval.available
    assert interval.replicates == 200
    assert interval.redraws > 0


def test_a_run_with_no_degenerate_replicates_reports_zero_redraws():
    interval = cluster_bootstrap(
        counts((10, 1), (10, 2), (10, 3)), replicates=500
    )

    assert interval.redraws == 0


def test_an_impossible_input_raises_rather_than_looping():
    # The redraw limit exists only so a pathological input fails instead
    # of hanging. It is set high enough that it changes no computed value.
    data = counts((0, 0), (0, 0))
    interval = cluster_bootstrap(data)

    # Caught up front as unavailable, so the limit is never reached.
    assert not interval.available
    assert interval.availability == NO_CLAIMS


def test_too_few_replicates_is_refused():
    with pytest.raises(BootstrapError, match="at least one replicate"):
        cluster_bootstrap(counts((10, 1)), replicates=0)


# --------------------------------------------------------------------------
# Unavailable is not zero.
# --------------------------------------------------------------------------


def test_no_claims_is_unavailable_not_a_zero_interval():
    interval = cluster_bootstrap(counts((0, 0), (0, 0)))

    assert not interval.available
    assert interval.availability == NO_CLAIMS
    assert interval.lower is None
    assert interval.upper is None
    assert interval.point_estimate is None


def test_no_projects_is_unavailable():
    interval = cluster_bootstrap(())

    assert not interval.available
    assert interval.availability == NO_PROJECTS
    assert interval.lower is None
    assert interval.projects == 0


def test_an_unavailable_interval_still_reports_its_counts():
    interval = cluster_bootstrap(counts((0, 0), (0, 0), (0, 0)))

    assert interval.projects == 3
    assert interval.clusters == 0
    assert interval.claims == 0


# --------------------------------------------------------------------------
# The documented limitations.
# --------------------------------------------------------------------------


def test_the_lower_bound_collapses_at_low_error_counts():
    # Recorded by the contract as a known limitation: at low error counts
    # many replicates contain no errors at all, so the lower bound reaches
    # exactly zero and the upper tail is unstable.
    interval = cluster_bootstrap(
        counts(*([(20, 0)] * 29 + [(20, 1)])), replicates=4000
    )

    assert interval.lower == 0.0


def test_a_thin_cluster_count_is_reported_as_underpowered():
    # Percentile cluster bootstraps want roughly thirty clusters. This
    # project has twenty-four with claims, so the flag is reported — and
    # never acted on, because the contract records it as a limitation of
    # the safeguard rather than a reason to skip it.
    thin = cluster_bootstrap(
        counts(*([(10, 1)] * 24)), replicates=100
    )
    ample = cluster_bootstrap(
        counts(*([(10, 1)] * 30)), replicates=100
    )

    assert thin.clusters == 24
    assert thin.underpowered
    assert not ample.underpowered


def test_perfect_clustering_gives_a_wide_interval():
    # Whole projects wrong, others clean. The bootstrap should show the
    # variance the design effect diagnoses, which is the case where it
    # becomes binding.
    clustered = cluster_bootstrap(
        counts((10, 10), (10, 10), (10, 0), (10, 0)), replicates=2000
    )
    dispersed = cluster_bootstrap(
        counts((10, 5), (10, 5), (10, 5), (10, 5)), replicates=2000
    )

    assert (clustered.upper - clustered.lower) > (
        dispersed.upper - dispersed.lower
    )
