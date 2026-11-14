"""
Intraclass correlation and the design effect, over project clusters.

Pure arithmetic. This module takes per-project strong-claim counts and
returns the contract's two diagnostics. It reads no dataset, runs no
matcher, resamples nothing and makes no eligibility decision.

**It is the single authoritative estimator.** The contract states so
explicitly: no other formula for either quantity appears in that document,
and in particular the design effect is **not** computed from a plain mean
cluster size, which overstates the effective size when claim counts per
project differ — as they do, 6 to 18 on the first gated split.

**Unavailable is not zero.** Where fewer than two projects hold a claim
the between-cluster mean square is undefined, so the correlation is
*unavailable* and the design effect with it. The safeguard's 1.5 trigger
then cannot fire, and that is reported as its own state rather than read
as "below 1.5". A caller that treats an unavailable design effect as
passing has misread this module.

**What this module does not decide.** Whether the safeguard binds, and
which upper bound governs the false-strong-match gate, belong to the
run's eligibility logic. The contract limits the safeguard to the
baseline, and nothing here knows about baselines, scenarios or gates.
"""

from dataclasses import dataclass
from typing import Mapping, Sequence
from uuid import UUID


#: The safeguard's trigger. Above this, the larger of the Wilson and
#: cluster upper bounds governs the gate; at or below it, the cluster
#: interval stays a reported diagnostic. Fixed by the contract.
DESIGN_EFFECT_TRIGGER = 1.5

#: Why the estimate is unavailable, when it is.
AVAILABLE = "available"
#: Fewer than two projects hold a claim, so the between-cluster mean
#: square has no degrees of freedom.
TOO_FEW_CLUSTERS = "fewer_than_two_clusters_with_claims"
#: Every cluster holds exactly one claim, so the within-cluster mean
#: square has no degrees of freedom.
NO_WITHIN_CLUSTER_VARIATION = "no_within_cluster_degrees_of_freedom"
#: No claim at all, so there is nothing to cluster.
NO_CLAIMS = "no_claims"


class ClusteringError(ValueError):
    """Raised for cluster counts that cannot describe a real split."""


@dataclass(frozen=True)
class ClusterCounts:
    """One project's strong claims, and how many of them were false."""

    project_id: UUID
    claims: int
    false_claims: int

    def __post_init__(self) -> None:
        if self.claims < 0 or self.false_claims < 0:
            raise ClusteringError(
                f"Project {self.project_id} cannot have negative counts: "
                f"{self.false_claims} false of {self.claims}."
            )

        if self.false_claims > self.claims:
            raise ClusteringError(
                f"Project {self.project_id} has {self.false_claims} false "
                f"claims among {self.claims} claims."
            )

    @property
    def rate(self) -> float | None:
        """This cluster's false-claim rate, or None with no claims."""
        if self.claims == 0:
            return None

        return self.false_claims / self.claims


@dataclass(frozen=True)
class ClusteringDiagnostic:
    """
    The contract's per-run clustering diagnostic.

    `clusters` and `claims` are *k* and *N*, counted over the projects that
    hold at least one claim. Projects with none contribute no information
    to the correlation and are excluded here, though the bootstrap still
    resamples them, because a claim-free project is a possible draw.
    """

    #: k, projects holding at least one strong claim.
    clusters: int
    #: N, strong claims across those projects.
    claims: int
    false_claims: int
    #: Claims per project, reported every run as the contract requires.
    claims_per_project: Mapping[UUID, int]
    #: Projects resampled by the bootstrap, including claim-free ones.
    projects: int
    between_cluster_mean_square: float | None
    within_cluster_mean_square: float | None
    #: m₀, the unequal-size corrected cluster size.
    corrected_cluster_size: float | None
    #: Truncated at zero. None means unavailable, never zero.
    intraclass_correlation: float | None
    #: None means unavailable, never 1.0.
    design_effect: float | None
    #: `AVAILABLE`, or why not.
    availability: str

    @property
    def available(self) -> bool:
        return self.availability == AVAILABLE

    @property
    def exceeds_trigger(self) -> bool | None:
        """
        Whether the design effect exceeds 1.5.

        **None where the design effect is unavailable**, which a caller
        must report explicitly rather than read as False. The contract is
        exact about this: the trigger "cannot fire, which is reported
        explicitly rather than read as 'below 1.5'".
        """
        if self.design_effect is None:
            return None

        return self.design_effect > DESIGN_EFFECT_TRIGGER

    @property
    def pooled_rate(self) -> float | None:
        """p̂, the pooled false-claim rate, or None with no claims."""
        if self.claims == 0:
            return None

        return self.false_claims / self.claims


def _unavailable(
    counts: Sequence[ClusterCounts],
    with_claims: Sequence[ClusterCounts],
    reason: str,
) -> ClusteringDiagnostic:
    return ClusteringDiagnostic(
        clusters=len(with_claims),
        claims=sum(cluster.claims for cluster in with_claims),
        false_claims=sum(cluster.false_claims for cluster in with_claims),
        claims_per_project={
            cluster.project_id: cluster.claims for cluster in counts
        },
        projects=len(counts),
        between_cluster_mean_square=None,
        within_cluster_mean_square=None,
        corrected_cluster_size=None,
        intraclass_correlation=None,
        design_effect=None,
        availability=reason,
    )


def compute_clustering(
    counts: Sequence[ClusterCounts],
) -> ClusteringDiagnostic:
    """
    The intraclass correlation and the design effect, as the contract
    states them.

    Let the clusters be the projects with at least one strong claim. For
    cluster *i* of *k*, with *n_i* claims and *y_i* false claims,
    *N* = Σ *n_i*, *p̂_i* = *y_i* / *n_i* and *p̂* = Σ *y_i* / *N*:

        MSB = ( Σ n_i ( p̂_i − p̂ )² ) / ( k − 1 )
        MSW = ( Σ n_i p̂_i ( 1 − p̂_i ) ) / ( N − k )
        m₀  = ( N − ( Σ n_i² ) / N ) / ( k − 1 )
        ICC = max( 0, ( MSB − MSW ) / ( MSB + ( m₀ − 1 ) × MSW ) )
        deff = 1 + ( m₀ − 1 ) × ICC

    A negative correlation estimate is truncated to zero: less
    within-cluster similarity than chance carries no information that
    would widen an interval.
    """
    seen: set[UUID] = set()

    for cluster in counts:
        if cluster.project_id in seen:
            raise ClusteringError(
                f"Project {cluster.project_id} appears more than once; "
                "cluster counts must be one row per project."
            )

        seen.add(cluster.project_id)

    with_claims = [cluster for cluster in counts if cluster.claims > 0]

    if not with_claims:
        return _unavailable(counts, with_claims, NO_CLAIMS)

    k = len(with_claims)

    if k < 2:
        # MSB has k - 1 = 0 degrees of freedom.
        return _unavailable(counts, with_claims, TOO_FEW_CLUSTERS)

    n = [cluster.claims for cluster in with_claims]
    y = [cluster.false_claims for cluster in with_claims]
    total_claims = sum(n)
    total_false = sum(y)

    if total_claims == k:
        # Every cluster holds exactly one claim, so MSW has N - k = 0
        # degrees of freedom.
        return _unavailable(
            counts, with_claims, NO_WITHIN_CLUSTER_VARIATION
        )

    pooled = total_false / total_claims
    rates = [false / claims for claims, false in zip(n, y)]

    between = (
        sum(
            claims * (rate - pooled) ** 2
            for claims, rate in zip(n, rates)
        )
        / (k - 1)
    )
    within = (
        sum(
            claims * rate * (1.0 - rate)
            for claims, rate in zip(n, rates)
        )
        / (total_claims - k)
    )
    corrected = (
        total_claims - sum(claims**2 for claims in n) / total_claims
    ) / (k - 1)

    denominator = between + (corrected - 1.0) * within

    if denominator == 0:
        # No variation of either kind: every cluster's rate equals the
        # pooled rate and no claim is partly false. The correlation is
        # undefined rather than zero, so it is reported as unavailable on
        # the same terms as the degenerate cases above.
        return ClusteringDiagnostic(
            clusters=k,
            claims=total_claims,
            false_claims=total_false,
            claims_per_project={
                cluster.project_id: cluster.claims for cluster in counts
            },
            projects=len(counts),
            between_cluster_mean_square=between,
            within_cluster_mean_square=within,
            corrected_cluster_size=corrected,
            intraclass_correlation=None,
            design_effect=None,
            availability=NO_WITHIN_CLUSTER_VARIATION,
        )

    correlation = max(0.0, (between - within) / denominator)

    return ClusteringDiagnostic(
        clusters=k,
        claims=total_claims,
        false_claims=total_false,
        claims_per_project={
            cluster.project_id: cluster.claims for cluster in counts
        },
        projects=len(counts),
        between_cluster_mean_square=between,
        within_cluster_mean_square=within,
        corrected_cluster_size=corrected,
        intraclass_correlation=correlation,
        design_effect=1.0 + (corrected - 1.0) * correlation,
        availability=AVAILABLE,
    )


def cluster_counts(
    claims_by_project: Mapping[UUID, int],
    false_claims_by_project: Mapping[UUID, int],
) -> tuple[ClusterCounts, ...]:
    """
    Build cluster counts from two per-project tallies.

    Every project in either tally is included, so a project with claims
    and no false ones is counted, and a project with neither can be passed
    in to join the bootstrap's resampling universe.
    """
    projects = sorted(
        set(claims_by_project) | set(false_claims_by_project),
        key=str,
    )

    return tuple(
        ClusterCounts(
            project_id=project_id,
            claims=claims_by_project.get(project_id, 0),
            false_claims=false_claims_by_project.get(project_id, 0),
        )
        for project_id in projects
    )
