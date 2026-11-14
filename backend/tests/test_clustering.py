"""
Tests for the intraclass correlation and the design effect.

Pure arithmetic, so the expected values here are computed independently —
by hand from the contract's formulas, in exact fractions where the
arithmetic allows — rather than by running the module and recording what
it said. A test that records its subject's output proves only that the
output is stable.

The degenerate cases carry most of the weight. The contract is exact that
an unavailable correlation is **not** zero and that the safeguard's 1.5
trigger then cannot fire, which must be reported as its own state rather
than read as "below 1.5". A caller that confuses the two would silently
skip the safeguard.
"""

from fractions import Fraction
from uuid import UUID

import pytest

from evaluation.clustering import (
    AVAILABLE,
    DESIGN_EFFECT_TRIGGER,
    NO_CLAIMS,
    NO_WITHIN_CLUSTER_VARIATION,
    TOO_FEW_CLUSTERS,
    ClusterCounts,
    ClusteringError,
    cluster_counts,
    compute_clustering,
)


def project(index: int) -> UUID:
    return UUID(int=index)


def counts(*pairs: tuple[int, int]) -> tuple[ClusterCounts, ...]:
    """Cluster counts from (claims, false_claims) pairs, one per project."""
    return tuple(
        ClusterCounts(
            project_id=project(index), claims=claims, false_claims=false
        )
        for index, (claims, false) in enumerate(pairs, start=1)
    )


def expected(*pairs: tuple[int, int]) -> dict[str, Fraction | None]:
    """
    The contract's formulas, evaluated independently in exact fractions.

    Written out from the document rather than from the module, so the two
    are genuinely separate derivations of the same arithmetic.
    """
    with_claims = [pair for pair in pairs if pair[0] > 0]
    k = len(with_claims)
    n = [claims for claims, _ in with_claims]
    y = [false for _, false in with_claims]
    total = sum(n)

    if k < 2 or total == k:
        return {"icc": None, "deff": None}

    pooled = Fraction(sum(y), total)
    rates = [Fraction(false, claims) for claims, false in with_claims]

    between = Fraction(
        sum(claims * (rate - pooled) ** 2 for claims, rate in zip(n, rates))
    ) / (k - 1)
    within = Fraction(
        sum(claims * rate * (1 - rate) for claims, rate in zip(n, rates))
    ) / (total - k)
    corrected = (
        Fraction(total) - Fraction(sum(claims**2 for claims in n), total)
    ) / (k - 1)

    denominator = between + (corrected - 1) * within

    if denominator == 0:
        return {"icc": None, "deff": None}

    icc = max(Fraction(0), (between - within) / denominator)

    return {
        "icc": icc,
        "deff": 1 + (corrected - 1) * icc,
        "msb": between,
        "msw": within,
        "m0": corrected,
    }


# --------------------------------------------------------------------------
# The arithmetic, against an independent derivation.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pairs",
    [
        ((10, 1), (10, 1), (10, 1)),
        ((10, 0), (10, 5), (10, 10)),
        ((6, 1), (18, 2), (11, 0), (9, 3)),
        ((4, 2), (7, 1), (13, 4), (2, 0), (9, 9)),
        ((20, 3), (5, 0), (5, 0), (5, 0), (5, 1)),
    ],
)
def test_the_estimator_matches_the_contract_formulas(pairs):
    diagnostic = compute_clustering(counts(*pairs))
    reference = expected(*pairs)

    assert diagnostic.available
    assert diagnostic.intraclass_correlation == pytest.approx(
        float(reference["icc"])
    )
    assert diagnostic.design_effect == pytest.approx(
        float(reference["deff"])
    )
    assert diagnostic.between_cluster_mean_square == pytest.approx(
        float(reference["msb"])
    )
    assert diagnostic.within_cluster_mean_square == pytest.approx(
        float(reference["msw"])
    )
    assert diagnostic.corrected_cluster_size == pytest.approx(
        float(reference["m0"])
    )


def test_the_corrected_size_is_not_the_plain_mean():
    # The whole reason m₀ is specified. With claim counts of 2 and 18 the
    # plain mean is 10, which overstates the effective cluster size.
    diagnostic = compute_clustering(counts((2, 1), (18, 2)))

    assert diagnostic.corrected_cluster_size == pytest.approx(
        float(Fraction(20) - Fraction(2**2 + 18**2, 20))
    )
    assert diagnostic.corrected_cluster_size < 10.0


def test_equal_cluster_sizes_make_the_correction_the_common_size():
    # With every cluster at size m, m₀ reduces to m, so the correction is
    # visible only where the sizes differ.
    diagnostic = compute_clustering(counts((5, 1), (5, 2), (5, 0)))

    assert diagnostic.corrected_cluster_size == pytest.approx(5.0)


# --------------------------------------------------------------------------
# Dispersion versus clustering, the finding the diagnostic exists to catch.
# --------------------------------------------------------------------------


def test_dispersed_errors_give_a_design_effect_near_one():
    # The first gated split's pattern: eleven false claims in eleven
    # distinct projects, none holding two. Dispersion, not clustering.
    pairs = tuple((11, 1) for _ in range(11)) + tuple(
        (11, 0) for _ in range(13)
    )
    diagnostic = compute_clustering(counts(*pairs))

    assert diagnostic.available
    assert diagnostic.design_effect < 1.5
    assert diagnostic.exceeds_trigger is False


def test_concentrated_errors_give_a_large_design_effect():
    # The mechanism the safeguard guards against: whole projects wrong,
    # others clean. Here the correlation is maximal.
    pairs = ((10, 10), (10, 10), (10, 0), (10, 0))
    diagnostic = compute_clustering(counts(*pairs))

    assert diagnostic.available
    assert diagnostic.intraclass_correlation == pytest.approx(1.0)
    assert diagnostic.design_effect > DESIGN_EFFECT_TRIGGER
    assert diagnostic.exceeds_trigger is True


def test_a_negative_correlation_is_truncated_to_zero():
    # Less within-cluster similarity than chance carries no information
    # that would widen an interval, so it is truncated rather than
    # reported negative.
    diagnostic = compute_clustering(counts((10, 5), (10, 5), (10, 5)))

    assert diagnostic.intraclass_correlation == 0.0
    assert diagnostic.design_effect == pytest.approx(1.0)
    assert diagnostic.exceeds_trigger is False


def test_the_trigger_is_strictly_above_one_point_five():
    assert DESIGN_EFFECT_TRIGGER == 1.5


# --------------------------------------------------------------------------
# Claim-free projects: excluded from the estimate, kept for the bootstrap.
# --------------------------------------------------------------------------


def test_claim_free_projects_are_excluded_from_k_and_n():
    with_empty = compute_clustering(
        counts((10, 1), (10, 2), (0, 0), (0, 0))
    )
    without = compute_clustering(counts((10, 1), (10, 2)))

    assert with_empty.clusters == 2
    assert with_empty.claims == 20
    assert with_empty.intraclass_correlation == pytest.approx(
        without.intraclass_correlation
    )
    assert with_empty.design_effect == pytest.approx(without.design_effect)


def test_claim_free_projects_stay_in_the_resampling_universe():
    # They contribute no information to the correlation, but a claim-free
    # project is a possible bootstrap draw, so it is still counted and
    # still reported.
    diagnostic = compute_clustering(counts((10, 1), (10, 2), (0, 0)))

    assert diagnostic.projects == 3
    assert diagnostic.clusters == 2
    assert diagnostic.claims_per_project[project(3)] == 0


def test_claims_per_project_is_reported_for_every_project():
    # Required every run by the contract, beside the design effect.
    diagnostic = compute_clustering(counts((6, 1), (18, 2), (0, 0)))

    assert diagnostic.claims_per_project == {
        project(1): 6,
        project(2): 18,
        project(3): 0,
    }


# --------------------------------------------------------------------------
# The degenerate cases. Unavailable is not zero.
# --------------------------------------------------------------------------


def test_no_claims_at_all_is_unavailable():
    diagnostic = compute_clustering(counts((0, 0), (0, 0)))

    assert not diagnostic.available
    assert diagnostic.availability == NO_CLAIMS
    assert diagnostic.intraclass_correlation is None
    assert diagnostic.design_effect is None
    assert diagnostic.pooled_rate is None


def test_a_single_cluster_is_unavailable():
    # k = 1, so the between-cluster mean square has no degrees of freedom.
    diagnostic = compute_clustering(counts((10, 3), (0, 0), (0, 0)))

    assert not diagnostic.available
    assert diagnostic.availability == TOO_FEW_CLUSTERS
    assert diagnostic.intraclass_correlation is None
    assert diagnostic.design_effect is None


def test_one_claim_per_cluster_is_unavailable():
    # N = k, so the within-cluster mean square has no degrees of freedom.
    diagnostic = compute_clustering(counts((1, 0), (1, 1), (1, 0)))

    assert not diagnostic.available
    assert diagnostic.availability == NO_WITHIN_CLUSTER_VARIATION
    assert diagnostic.intraclass_correlation is None
    assert diagnostic.design_effect is None


def test_no_variation_of_either_kind_is_unavailable():
    # Every cluster's rate equals the pooled rate and no claim is partly
    # false, so the ratio is 0/0: undefined, not zero.
    diagnostic = compute_clustering(counts((5, 0), (5, 0), (5, 0)))

    assert not diagnostic.available
    assert diagnostic.intraclass_correlation is None
    assert diagnostic.design_effect is None


@pytest.mark.parametrize(
    "pairs",
    [
        ((0, 0),),
        ((10, 3),),
        ((1, 0), (1, 1)),
        ((5, 0), (5, 0)),
    ],
)
def test_the_trigger_cannot_fire_when_unavailable(pairs):
    # The contract's exact requirement: the trigger "cannot fire, which is
    # reported explicitly rather than read as 'below 1.5'". None is that
    # explicit state, and it is not False.
    diagnostic = compute_clustering(counts(*pairs))

    assert diagnostic.design_effect is None
    assert diagnostic.exceeds_trigger is None
    assert diagnostic.exceeds_trigger is not False


def test_an_unavailable_diagnostic_still_reports_its_counts():
    # Unavailable is a statement about the estimate, not a refusal to
    # report. The claim counts are still needed by the run's report.
    diagnostic = compute_clustering(counts((10, 3), (0, 0)))

    assert diagnostic.claims == 10
    assert diagnostic.false_claims == 3
    assert diagnostic.projects == 2
    assert diagnostic.claims_per_project[project(1)] == 10


# --------------------------------------------------------------------------
# Input validation.
# --------------------------------------------------------------------------


def test_more_false_claims_than_claims_is_refused():
    with pytest.raises(ClusteringError, match="false"):
        ClusterCounts(project_id=project(1), claims=3, false_claims=4)


@pytest.mark.parametrize(
    "claims, false", [(-1, 0), (0, -1), (-5, -5)]
)
def test_negative_counts_are_refused(claims, false):
    with pytest.raises(ClusteringError, match="negative"):
        ClusterCounts(
            project_id=project(1), claims=claims, false_claims=false
        )


def test_a_repeated_project_is_refused():
    # One row per project. A repeat would double-count a cluster and
    # silently change k.
    duplicated = (
        ClusterCounts(project_id=project(1), claims=5, false_claims=1),
        ClusterCounts(project_id=project(1), claims=5, false_claims=1),
    )

    with pytest.raises(ClusteringError, match="more than once"):
        compute_clustering(duplicated)


def test_a_cluster_rate_is_unavailable_without_claims():
    assert (
        ClusterCounts(
            project_id=project(1), claims=0, false_claims=0
        ).rate
        is None
    )


# --------------------------------------------------------------------------
# Building counts from per-project tallies.
# --------------------------------------------------------------------------


def test_cluster_counts_includes_every_project_in_either_tally():
    built = cluster_counts(
        {project(1): 5, project(2): 0}, {project(1): 2, project(3): 0}
    )

    assert {cluster.project_id for cluster in built} == {
        project(1),
        project(2),
        project(3),
    }


def test_cluster_counts_defaults_a_missing_tally_to_zero():
    built = cluster_counts({project(1): 5}, {})
    first = next(
        cluster for cluster in built if cluster.project_id == project(1)
    )

    assert first.claims == 5
    assert first.false_claims == 0


def test_cluster_counts_is_ordered_deterministically():
    first = cluster_counts({project(3): 1, project(1): 1}, {})
    second = cluster_counts({project(1): 1, project(3): 1}, {})

    assert [cluster.project_id for cluster in first] == [
        cluster.project_id for cluster in second
    ]
