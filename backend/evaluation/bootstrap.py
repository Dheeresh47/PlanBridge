"""
The project-level cluster bootstrap, as a diagnostic.

Every parameter here is pre-registered by the contract, so that a run
cannot choose a method after seeing a result. Nothing in this module is
tunable: the seed, the replicate count, the resampling unit, the
statistic, the percentile estimator and the library version are all fixed,
and a caller passes only the data.

**It is a diagnostic, not the criterion.** Wilson is the criterion. This
interval is computed every run and reported alongside Wilson whatever the
design effect turns out to be, so the decision to compute it can never
depend on a result. It becomes binding only where the estimated design
effect exceeds 1.5, and then only in the direction that makes the gate
harder to pass — which is a composition this module does not perform.
Whether the safeguard binds belongs to the run's eligibility logic.

**Its limitations are recorded rather than discovered later.** At low
error counts many replicates contain no errors, so the lower bound
collapses to zero and the upper tail is unstable. Percentile cluster
bootstraps are weak below roughly thirty clusters, and this project has
twenty-four projects holding a claim on the first gated development
split — so the method is weakest precisely in the regime it is used in.
That is why it is a safeguard rather than the primary method.
"""

from dataclasses import dataclass
from typing import Sequence

import numpy as np
from numpy.random import default_rng

from evaluation.clustering import ClusterCounts


#: Seeds only the resampling of projects inside this diagnostic interval.
#: Registered by the 2026-11-09 amendment, and **not** a dataset seed: it
#: is unrelated to the development and held-out seeds, it never influences
#: which data is generated, and changing it could move an interval's third
#: decimal place but no row of any split.
BOOTSTRAP_SEED = 20261109

BOOTSTRAP_REPLICATES = 4000

LOWER_PERCENTILE = 2.5
UPPER_PERCENTILE = 97.5

#: Linear interpolation between the two nearest order statistics, which is
#: Hyndman and Fan type 7. Passed explicitly on every call: NumPy offers
#: thirteen estimators, and a later change to its default must not move a
#: frozen interval.
PERCENTILE_METHOD = "linear"

#: The version pinned in `backend/requirements.txt`. A test asserts the two
#: agree, so this constant cannot drift from the pin it names.
PINNED_NUMPY_VERSION = "2.5.4"

#: Enough head-room that a terminating input never hits it, so the limit
#: changes no computed value. It exists only so that a pathological input
#: raises instead of looping forever.
MAX_REDRAW_FACTOR = 100

AVAILABLE = "available"
#: No claim in any project, so there is no ratio to resample.
NO_CLAIMS = "no_claims"
#: No project at all.
NO_PROJECTS = "no_projects"


class BootstrapError(RuntimeError):
    """Raised for a bootstrap that cannot be run as specified."""


@dataclass(frozen=True)
class BootstrapInterval:
    """
    One cluster-bootstrap interval, with everything needed to audit it.

    `lower` and `upper` are the 2.5th and 97.5th percentiles of the
    replicate statistics. `redraws` reports how many degenerate replicates
    were discarded, which the contract requires be reported rather than
    silently absorbed.
    """

    lower: float | None
    upper: float | None
    #: The ratio estimator on the observed data, for comparison.
    point_estimate: float | None
    replicates: int
    redraws: int
    #: Resampling units per replicate: the split's full project count.
    projects: int
    #: Projects holding at least one claim. Reported because the method is
    #: weak below roughly thirty of them.
    clusters: int
    claims: int
    false_claims: int
    seed: int
    numpy_version: str
    availability: str

    @property
    def available(self) -> bool:
        return self.availability == AVAILABLE

    @property
    def reproducible(self) -> bool:
        """
        Whether this run used the pinned NumPy version.

        A run under any other version is **non-reproducible and ineligible
        for configuration selection** until the discrepancy is resolved.
        That is a disqualification, not a caveat attached to an otherwise
        usable result, and nothing here authorizes changing the pin.
        """
        return self.numpy_version == PINNED_NUMPY_VERSION

    @property
    def underpowered(self) -> bool:
        """
        Whether the cluster count is in the regime the method is weak in.

        Reported, never acted on: the contract records this as a known
        limitation of the safeguard, not as a reason to skip it.
        """
        return self.clusters < 30


def _unavailable(
    counts: Sequence[ClusterCounts], reason: str
) -> BootstrapInterval:
    with_claims = [cluster for cluster in counts if cluster.claims > 0]

    return BootstrapInterval(
        lower=None,
        upper=None,
        point_estimate=None,
        replicates=0,
        redraws=0,
        projects=len(counts),
        clusters=len(with_claims),
        claims=sum(cluster.claims for cluster in counts),
        false_claims=sum(cluster.false_claims for cluster in counts),
        seed=BOOTSTRAP_SEED,
        numpy_version=np.__version__,
        availability=reason,
    )


def cluster_bootstrap(
    counts: Sequence[ClusterCounts],
    replicates: int = BOOTSTRAP_REPLICATES,
    seed: int = BOOTSTRAP_SEED,
) -> BootstrapInterval:
    """
    Resample projects with replacement and bound the false-claim ratio.

    The resampling unit is the **project**: every claim belonging to a
    resampled project is included, and projects are drawn with
    replacement. Each replicate draws **the split's full project count**,
    claim-free projects included, because a claim-free project is a
    possible draw and excluding it would understate the variance.

    The statistic is the **ratio estimator** — total false claims over
    total claims across the resampled projects — not the mean of
    per-project rates, which would weight a six-claim project like an
    eighteen-claim one.

    A replicate whose resampled projects hold no claim at all has no ratio
    to compute. It is **discarded and redrawn**, and the number of redraws
    is reported.

    `replicates` and `seed` are parameters only so that a test can show
    the interval responds to them as a bootstrap should. **A run uses the
    registered defaults**; passing anything else produces a figure that is
    not the contract's diagnostic.
    """
    if not counts:
        return _unavailable(counts, NO_PROJECTS)

    if replicates < 1:
        raise BootstrapError(
            f"A bootstrap needs at least one replicate; got {replicates}."
        )

    claims = np.array([cluster.claims for cluster in counts], dtype=np.int64)
    false_claims = np.array(
        [cluster.false_claims for cluster in counts], dtype=np.int64
    )

    total_claims = int(claims.sum())

    if total_claims == 0:
        # Every replicate would degenerate, so there is nothing to
        # resample. Refused up front rather than redrawn forever.
        return _unavailable(counts, NO_CLAIMS)

    # NumPy's modern generator, seeded as the contract names it. In this
    # NumPy version `default_rng(seed)` and `Generator(PCG64(seed))` agree,
    # because both route the integer through a SeedSequence; the contract
    # names the former, so that is what is used.
    rng = default_rng(seed)
    units = len(counts)

    statistics = np.empty(replicates, dtype=np.float64)
    drawn = 0
    redraws = 0
    limit = replicates * MAX_REDRAW_FACTOR

    while drawn < replicates:
        if redraws > limit:
            raise BootstrapError(
                f"Discarded {redraws} degenerate replicates while seeking "
                f"{replicates}; the cluster counts cannot support a "
                "bootstrap."
            )

        selection = rng.integers(0, units, size=units)
        resampled_claims = int(claims[selection].sum())

        if resampled_claims == 0:
            redraws += 1
            continue

        statistics[drawn] = (
            int(false_claims[selection].sum()) / resampled_claims
        )
        drawn += 1

    # Sorted explicitly, so the interval visibly does not depend on draw
    # order. `np.percentile` would sort internally in any case.
    ordered = np.sort(statistics)
    lower, upper = np.percentile(
        ordered,
        [LOWER_PERCENTILE, UPPER_PERCENTILE],
        method=PERCENTILE_METHOD,
    )

    with_claims = [cluster for cluster in counts if cluster.claims > 0]

    return BootstrapInterval(
        lower=float(lower),
        upper=float(upper),
        point_estimate=int(false_claims.sum()) / total_claims,
        replicates=replicates,
        redraws=redraws,
        projects=units,
        clusters=len(with_claims),
        claims=total_claims,
        false_claims=int(false_claims.sum()),
        seed=seed,
        numpy_version=np.__version__,
        availability=AVAILABLE,
    )
