"""
The blind-spot sensitivity scenarios, as an exact re-cut of one split.

The contract fixes the method: each scenario share *s* in {0.05, 0.10,
0.20} is evaluated against **the same generated split** the baseline uses.
For every report the evidence kind and the expected origin state are
recomputed with the blind-spot cut at *s* in place of 0.15, admission is
re-derived from those recomputed states, and every metric is recomputed
over the resulting admitted set.

A scenario is a **deterministic derived view** of the baseline dataset. It
is not a second dataset and not a second generation procedure. No
generated row changes and the split keeps the single dataset hash it is
recorded under.

**Why the re-cut is exact rather than an approximation.** The generator
consumes one uniform draw per report unconditionally, before any branch,
and the two bands the share parameter moves between — naming nothing, and
naming the destination project — consume no further randomness. The
`described_project_code` band, which does consume more, sits below the cut
and is never crossed by moving it. Every report therefore keeps its own
draw, its activity, its text, its transformation and its reported activity
identifier, and the only thing that changes is which of those two bands a
report falls in.

**Eligibility is read at the baseline and nowhere else.** A scenario
reports an ordinary 95 per cent Wilson interval on its own claim count and
nothing further: no scenario-specific cluster bootstrap, no
scenario-specific design-effect calculation, and no scenario-specific
application of the 1.5 threshold. That boundary is the one "Scope of the
design-effect safeguard over the sensitivity scenarios" settles, and
nothing here may qualify or disqualify a configuration.
"""

from dataclasses import dataclass, replace
from typing import Mapping, Sequence

from evaluation.gated_dataset import (
    CROSS_DESCRIBED_THRESHOLD,
    CROSS_NONE_THRESHOLD,
    ORIGIN_NO_CODE,
    ORIGIN_SELECTED_PROJECT_CODE,
    count_origin,
    expected_state,
    origin_true,
)
from evaluation.synthetic_dataset import SyntheticDataset


#: The baseline blind-spot share. **The only share at which a
#: configuration's eligibility is determined.** It is a parameter of the
#: dataset the round is evaluated on, not one reading among several.
BASELINE_BLIND_SPOT_SHARE = round(1.0 - CROSS_NONE_THRESHOLD, 10)

#: Sensitivity analysis only. None of these can qualify a configuration,
#: and none can disqualify one.
SENSITIVITY_SHARES = (0.05, 0.10, 0.20)

#: The share whose failure is reported as fragility rather than as a
#: disqualification.
ROBUSTNESS_SHARE = 0.20

BASELINE_LABEL = "safeguard-governed eligibility bound"
SCENARIO_LABEL = "ordinary Wilson bound"


class SensitivityError(ValueError):
    """Raised for a re-cut that cannot be performed as specified."""


@dataclass(frozen=True)
class ScenarioDataset:
    """One scenario's derived view, with what the re-cut moved."""

    share: float
    dataset: SyntheticDataset
    #: Reports whose evidence kind the re-cut changed.
    moved_reports: int
    #: Reports in the blind-spot band at this share.
    blind_spot_band: int

    @property
    def baseline(self) -> bool:
        return self.share == BASELINE_BLIND_SPOT_SHARE

    @property
    def label(self) -> str:
        return BASELINE_LABEL if self.baseline else SCENARIO_LABEL


def recut_blind_spot(
    dataset: SyntheticDataset,
    share: float,
) -> ScenarioDataset:
    """
    The same split with the blind-spot cut moved to `share`.

    Only cross-project reports can move, and only between the two bands
    above `CROSS_DESCRIBED_THRESHOLD`. An origin-true report is untouched,
    and so is a cross-project report in the described-or-nonexistent band.

    Freed probability mass is reallocated to the **adjacent "names
    nothing" band**, which is what a cumulative cut over a single draw
    implies. The alternative — reallocating it to the described-project
    band — is immaterial to every criterion, because a report in either
    band is not admitted: one is held, the other caught as a conflict. Only
    the reported mechanism composition would differ.
    """
    if not 0.0 <= share <= 1.0 - CROSS_DESCRIBED_THRESHOLD:
        raise SensitivityError(
            f"A blind-spot share of {share} is outside the band the cut "
            f"can move in, 0.0 to "
            f"{1.0 - CROSS_DESCRIBED_THRESHOLD:.2f}."
        )

    if not dataset.reports:
        raise SensitivityError(
            "A re-cut needs a report layer; this split has none."
        )

    codes = dataset.project_identifiers()
    # The cumulative cut: at or above this, a cross-project report names
    # the project it was imported into.
    blind_spot_cut = 1.0 - share

    reports = []
    moved = 0
    in_band = 0

    for report in dataset.reports:
        if origin_true_report(report) or (
            report.origin_draw < CROSS_DESCRIBED_THRESHOLD
        ):
            reports.append(report)
            continue

        own_code = codes[report.project_id]

        if report.origin_draw < blind_spot_cut:
            kind = ORIGIN_NO_CODE
            reported = None
        else:
            in_band += 1
            kind = ORIGIN_SELECTED_PROJECT_CODE
            reported = own_code

            if reported is None:
                # The project has no code, so there is nothing to name.
                # This is the realized-against-generated interaction, and
                # it is a property of the project rather than of the draw,
                # so it operates identically at every share.
                kind = ORIGIN_NO_CODE

        if kind != report.evidence_kind:
            moved += 1

        reports.append(
            replace(
                report,
                evidence_kind=kind,
                reported_project_id=reported,
                # Recomputed from this scenario's own counterfactual code,
                # so gate classification exactness stays exact by
                # construction.
                expected_state=expected_state(reported, own_code),
            )
        )

    derived = replace(
        dataset,
        reports=tuple(reports),
        origin_counts=count_origin(dataset.projects, tuple(reports)),
    )

    return ScenarioDataset(
        share=round(share, 10),
        dataset=derived,
        moved_reports=moved,
        blind_spot_band=in_band,
    )


def origin_true_report(report) -> bool:
    """
    Whether this report belongs to the project it was imported into.

    Read from the generated truth field rather than re-derived from the
    event kind, because the report layer records it directly. `origin_true`
    is imported alongside it so that the two definitions stay visibly
    together.
    """
    return report.origin_true


def scenario_datasets(
    dataset: SyntheticDataset,
    shares: Sequence[float] = SENSITIVITY_SHARES,
) -> tuple[ScenarioDataset, ...]:
    """Every sensitivity scenario's derived view, in the fixed order."""
    return tuple(recut_blind_spot(dataset, share) for share in shares)


def share_roles() -> Mapping[float, str]:
    """
    Each share's role, so a four-share table cannot blur them.

    The baseline determines pass and fail. The other three are sensitivity
    analysis only, and the contract requires that a table showing all four
    label the baseline as such and distinguish its interval method from
    the scenarios'.
    """
    roles = {
        BASELINE_BLIND_SPOT_SHARE: (
            "baseline - determines pass and fail, "
            f"{BASELINE_LABEL}"
        )
    }

    for share in SENSITIVITY_SHARES:
        roles[share] = (
            "sensitivity analysis only"
            + (
                " - robustness check; failure is reported as fragile and "
                "does not disqualify"
                if share == ROBUSTNESS_SHARE
                else ""
            )
            + f", {SCENARIO_LABEL}"
        )

    return roles


# Re-exported so a reader of this module sees that the band thresholds it
# re-cuts are the generator's own, not a second copy of them.
__all__ = [
    "BASELINE_BLIND_SPOT_SHARE",
    "BASELINE_LABEL",
    "CROSS_DESCRIBED_THRESHOLD",
    "CROSS_NONE_THRESHOLD",
    "ROBUSTNESS_SHARE",
    "SCENARIO_LABEL",
    "SENSITIVITY_SHARES",
    "ScenarioDataset",
    "SensitivityError",
    "origin_true",
    "recut_blind_spot",
    "scenario_datasets",
    "share_roles",
]
