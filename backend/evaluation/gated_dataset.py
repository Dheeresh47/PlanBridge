"""
The gated layer: reports, origin evidence and project identifiers.

Added alongside the ungated generator rather than replacing it. The
ungated splits keep their seeds, their sizes and their generated rows
exactly as the failed round produced them, because that result stands as
the record of the ungated system. The gated splits are new, under their
own pre-registered seeds, and origin evidence is drawn from its own
random stream so that activities, text and reported activity identifiers
are exactly what the base generator produces.

Origin truth and matching truth are separate dimensions. A report either
belongs to the project it was imported into or it does not; whether its
event corresponds to a planned activity is a different question. An
off-schedule negative is origin-true, so a gate that blocked it would be
malfunctioning.
"""

from collections import Counter
from dataclasses import replace
from uuid import UUID

from numpy.random import PCG64, Generator

from evaluation.synthetic_dataset import (
    CROSS_PROJECT,
    GATED_DEVELOPMENT,
    GATED_HELD_OUT,
    LOCATOR_DEVELOPMENT,
    LOCATOR_HELD_OUT,
    SPLIT_PARTITIONS,
    SPLIT_SEEDS,
    DatasetValidationError,
    OriginCounts,
    SyntheticDataset,
    SyntheticProject,
    SyntheticReport,
    _identifier,
    generate_dataset,
    validate_dataset,
)


# Pre-registered minimum sizes for a gated split.
GATED_MIN_PROJECTS = 30
GATED_MIN_ACTIVITIES = 600
GATED_MIN_POSITIVES = 700
GATED_MIN_NEGATIVES = 350
GATED_MIN_EVENTS = 1050

# Realized per-project counts. The minimums do not divide evenly by 30
# projects, and a minimum is a floor rather than a target, so these are
# the smallest whole numbers that clear every one: 30 x 20 = 600
# activities, 30 x 24 = 720 positives, 30 x 12 = 360 negatives, and 1080
# events.
GATED_PROJECTS = 30
GATED_ACTIVITIES_PER_PROJECT = 20
GATED_POSITIVES_PER_PROJECT = 24
GATED_NEGATIVES_PER_PROJECT = 12

#: Share of projects carrying an identifier. Without the remainder the
#: uncomparable path would never be exercised.
PROJECT_IDENTIFIER_SHARE = 0.80

# Origin evidence proportions, cumulative, fixed before any run.
# Reports that do belong: 55 per cent name the project's own code, 40 per
# cent name nothing, 5 per cent name a different existing project's code.
ORIGIN_TRUE_OWN_THRESHOLD = 0.55
ORIGIN_TRUE_NONE_THRESHOLD = 0.95

# Cross-project reports: 50 per cent name the project they actually
# describe, 35 per cent name nothing, 15 per cent name the project they
# were imported into.
CROSS_DESCRIBED_THRESHOLD = 0.50
CROSS_NONE_THRESHOLD = 0.85

#: Share of the described-project group naming a code no project holds.
#: The contract calls for "a share" without fixing one. It is diagnostic
#: only: such a report computes to conflict either way, so no criterion
#: can turn on this number.
CROSS_NONEXISTENT_SHARE = 0.20

#: Prefix reserved for a project code no project holds.
NONEXISTENT_PROJECT_PREFIX = "ZZP"

# Generated evidence kinds.
ORIGIN_OWN_CODE = "own_project_code"
ORIGIN_NO_CODE = "no_project_code"
ORIGIN_OTHER_PROJECT_CODE = "other_project_code"
ORIGIN_DESCRIBED_PROJECT_CODE = "described_project_code"
ORIGIN_SELECTED_PROJECT_CODE = "selected_project_code"
ORIGIN_NONEXISTENT_PROJECT_CODE = "nonexistent_project_code"

ORIGIN_EVIDENCE_KINDS = (
    ORIGIN_OWN_CODE,
    ORIGIN_NO_CODE,
    ORIGIN_OTHER_PROJECT_CODE,
    ORIGIN_DESCRIBED_PROJECT_CODE,
    ORIGIN_SELECTED_PROJECT_CODE,
    ORIGIN_NONEXISTENT_PROJECT_CODE,
)

#: Offset for the origin stream, so adding origin generation cannot
#: disturb the draws that produce activities, text and reported activity
#: identifiers.
ORIGIN_STREAM_OFFSET = 1

# Expected states, named here rather than imported from `app.origin`: the
# point of comparing the two is that they were derived separately.
EXPECTED_VERIFIED = "verified"
EXPECTED_UNVERIFIED = "unverified"
EXPECTED_CONFLICT = "conflict"


def project_identifier(partition: str, index: int) -> str:
    """
    A project's code, carrying its partition so the splits cannot collide.

    The contract requires that no normalized project identifier occurs in
    both splits. Embedding the partition makes that structural, rather
    than a property to be rechecked by generating the other split, which
    is not permitted before a configuration qualifies.
    """
    return f"{partition}-P{index:03d}"


def expected_state(
    reported: str | None,
    project_code: str | None,
) -> str:
    """
    The state this evidence determines, derived independently.

    A deliberate second derivation of the contract's precedence, for the
    cases a generator can produce: no generated report carries a human
    assertion, because reviewer behaviour is not simulated. Comparing it
    against `app.origin.compute_origin_state` is therefore a real check
    between two implementations rather than a restatement of one.
    """
    normalized_report = (reported or "").strip().lower()
    normalized_project = (project_code or "").strip().lower()

    if not normalized_report:
        return EXPECTED_UNVERIFIED

    if not normalized_project:
        return EXPECTED_UNVERIFIED

    if normalized_report == normalized_project:
        return EXPECTED_VERIFIED

    return EXPECTED_CONFLICT


def origin_true(kind: str) -> bool:
    """
    Whether a report of this event kind belongs to its project.

    Positives and off-schedule negatives belong; the contract says so of
    both. A textless negative is a stress case from this project whose
    text is unusable, so it belongs too. The contract names only
    cross-project reports as origin-false and does not place textless
    either way, so this reading is recorded here rather than assumed
    silently.
    """
    return kind != CROSS_PROJECT


#: Every split carrying a report layer. The two `locator_*` splits belong
#: to the round the 2026-11-09 amendment governs: they are declared here so
#: the revised search can name them, and they carry **no seed** until
#: commit B2 draws one, so `generate_dataset` refuses them with an error
#: naming B2. Nothing in this module can generate them.
GATED_SPLITS = (
    GATED_DEVELOPMENT,
    GATED_HELD_OUT,
    LOCATOR_DEVELOPMENT,
    LOCATOR_HELD_OUT,
)


def generate_gated_dataset(
    split: str = GATED_DEVELOPMENT,
    validation_seed: int | None = None,
    held_out_seed: int | None = None,
) -> SyntheticDataset:
    """
    A gated split: the ungated dataset plus its report layer.

    `validation_seed` is Stage A's validation-only override, refused by
    `generate_dataset` for every split but `locator_development` and for
    any split whose seed is already recorded. The origin-evidence stream
    is offset from whichever seed is in force, so a validation-only split
    is byte-identical to the recorded split generated under the same
    value.
    """
    if split not in GATED_SPLITS:
        raise ValueError(
            f"{split!r} is not a gated split; expected one of "
            f"{list(GATED_SPLITS)}."
        )

    base = generate_dataset(
        split,
        projects=GATED_PROJECTS,
        activities_per_project=GATED_ACTIVITIES_PER_PROJECT,
        positives_per_project=GATED_POSITIVES_PER_PROJECT,
        negatives_per_project=GATED_NEGATIVES_PER_PROJECT,
        validation_seed=validation_seed,
        held_out_seed=held_out_seed,
    )

    rng = Generator(PCG64(base.seed + ORIGIN_STREAM_OFFSET))
    partition = SPLIT_PARTITIONS[split]

    coded_count = int(PROJECT_IDENTIFIER_SHARE * len(base.projects))
    coded_indexes = {
        int(index)
        for index in rng.choice(
            len(base.projects), size=coded_count, replace=False
        )
    }

    projects = tuple(
        replace(
            project,
            external_id=(
                project_identifier(partition, index)
                if index in coded_indexes
                else None
            ),
        )
        for index, project in enumerate(base.projects)
    )

    codes: dict[UUID, str | None] = {
        project.project_id: project.external_id for project in projects
    }
    project_of_activity: dict[UUID, UUID] = {
        activity.activity_id: project.project_id
        for project in projects
        for activity in project.activities
    }
    coded_projects = [
        project for project in projects if project.external_id is not None
    ]

    reports: list[SyntheticReport] = []
    events = []

    for index, event in enumerate(base.events):
        own_code = codes[event.project_id]
        belongs = origin_true(event.kind)
        draw = float(rng.random())

        if belongs:
            if draw < ORIGIN_TRUE_OWN_THRESHOLD:
                evidence_kind = ORIGIN_OWN_CODE
                reported = own_code
            elif draw < ORIGIN_TRUE_NONE_THRESHOLD:
                evidence_kind = ORIGIN_NO_CODE
                reported = None
            else:
                # A filing or transcription error: legitimate work naming
                # another project, which the gate then wrongly blocks.
                evidence_kind = ORIGIN_OTHER_PROJECT_CODE
                others = [
                    project
                    for project in coded_projects
                    if project.project_id != event.project_id
                ]
                reported = others[
                    int(rng.integers(0, len(others)))
                ].external_id
        elif draw < CROSS_DESCRIBED_THRESHOLD:
            donor = project_of_activity.get(event.source_activity_id)
            donor_code = codes.get(donor)
            nonexistent = float(rng.random()) < CROSS_NONEXISTENT_SHARE

            if donor_code is None or nonexistent:
                evidence_kind = ORIGIN_NONEXISTENT_PROJECT_CODE
                reported = f"{NONEXISTENT_PROJECT_PREFIX}-{index:04d}"
            else:
                evidence_kind = ORIGIN_DESCRIBED_PROJECT_CODE
                reported = donor_code
        elif draw < CROSS_NONE_THRESHOLD:
            evidence_kind = ORIGIN_NO_CODE
            reported = None
        else:
            # The gate's blind spot, generated on purpose: a report
            # describing another project's work while naming the project
            # it was imported into. No evidence distinguishes it from a
            # legitimate report.
            evidence_kind = ORIGIN_SELECTED_PROJECT_CODE
            reported = own_code

            if reported is None:
                # The project has no code, so there is nothing to name.
                evidence_kind = ORIGIN_NO_CODE

        report_id = _identifier(split, "report", index)
        reports.append(
            SyntheticReport(
                report_id=report_id,
                project_id=event.project_id,
                event_id=event.event_id,
                origin_true=belongs,
                reported_project_id=reported,
                evidence_kind=evidence_kind,
                expected_state=expected_state(reported, own_code),
                origin_draw=draw,
            )
        )
        events.append(replace(event, report_id=report_id))

    return replace(
        base,
        projects=projects,
        events=tuple(events),
        reports=tuple(reports),
        origin_counts=count_origin(projects, tuple(reports)),
    )


def count_origin(
    projects: tuple[SyntheticProject, ...],
    reports: tuple[SyntheticReport, ...],
) -> OriginCounts:
    """Realized origin counts. Reported, never assumed."""
    codes = {
        project.project_id: project.external_id for project in projects
    }
    coded = sum(
        1 for project in projects if project.external_id is not None
    )

    return OriginCounts(
        reports=len(reports),
        projects_with_identifier=coded,
        projects_without_identifier=len(projects) - coded,
        origin_true_reports=sum(
            1 for report in reports if report.origin_true
        ),
        origin_false_reports=sum(
            1 for report in reports if not report.origin_true
        ),
        evidence_kinds=dict(
            Counter(report.evidence_kind for report in reports)
        ),
        expected_states=dict(
            Counter(report.expected_state for report in reports)
        ),
        blind_spot_reports=sum(
            1
            for report in reports
            if not report.origin_true
            and report.evidence_kind == ORIGIN_SELECTED_PROJECT_CODE
            and codes[report.project_id] is not None
        ),
    )


def validate_gated_dataset(dataset: SyntheticDataset) -> None:
    """
    Check a gated split against its pre-registered parameters.

    Minimum sizes are floors, so exceeding them passes. What is checked
    exactly is the structure the evaluation depends on: one report per
    event, a minority of projects without an identifier, and at least one
    blind-spot report, because a split that failed to generate any would
    silently stop measuring the gate's limit.
    """
    failures: list[str] = []
    counts = dataset.counts
    origin = dataset.origin_counts

    if origin is None:
        raise DatasetValidationError(
            "A gated split must carry origin counts."
        )

    for name, actual, minimum in (
        ("projects", counts.projects, GATED_MIN_PROJECTS),
        ("activities", counts.activities, GATED_MIN_ACTIVITIES),
        ("positives", counts.positives, GATED_MIN_POSITIVES),
        ("negatives", counts.negatives, GATED_MIN_NEGATIVES),
        ("events", counts.events, GATED_MIN_EVENTS),
    ):
        if actual < minimum:
            failures.append(f"{actual} {name}, fewer than {minimum}.")

    if origin.reports != counts.events:
        failures.append(
            f"{origin.reports} reports for {counts.events} events; v1.0 "
            "generates one event per report."
        )

    expected_coded = int(PROJECT_IDENTIFIER_SHARE * counts.projects)

    if origin.projects_with_identifier != expected_coded:
        failures.append(
            f"{origin.projects_with_identifier} projects carry an "
            f"identifier; {expected_coded} expected."
        )

    if origin.projects_without_identifier == 0:
        failures.append(
            "Every project carries an identifier, so the uncomparable "
            "path is never exercised."
        )

    if origin.blind_spot_reports == 0:
        failures.append(
            "No cross-project report names the project it was imported "
            "into, so the gate's blind spot is never measured."
        )

    identifiers = [
        project.external_id
        for project in dataset.projects
        if project.external_id is not None
    ]

    if len(set(identifiers)) != len(identifiers):
        failures.append("Project identifiers are not unique.")

    if not all(
        identifier.startswith(f"{dataset.partition}-")
        for identifier in identifiers
    ):
        failures.append(
            "A project identifier does not carry its partition, so the "
            "splits could collide."
        )

    if failures:
        raise DatasetValidationError(
            "Gated dataset validation failed: " + " ".join(failures)
        )


def gated_development_dataset() -> SyntheticDataset:
    """The gated development split, generated and validated."""
    dataset = generate_gated_dataset(GATED_DEVELOPMENT)
    validate_dataset(dataset)
    validate_gated_dataset(dataset)
    return dataset


def locator_held_out_dataset(seed: int) -> SyntheticDataset:
    """
    The revised round's held-out split. **Generating it spends H.**

    The seed is a required argument, not read from `SPLIT_SEEDS`, and it
    must equal the value commit B2 recorded. Both conditions exist for the
    same reason: the generation is irreversible, so it must be an act a
    caller performs deliberately rather than one that can happen in
    passing. Nothing in this module calls it.

    It may not be called before Phase C step 6 has completed, and the
    caller must apply **Stage B structural acceptance** to the result
    before any run. Stage B is a mandatory gate: on failure the split is
    quarantined with its hash and the failure evidence, H joins the
    retired splits, and no replacement seed may be drawn.
    """
    dataset = generate_gated_dataset(LOCATOR_HELD_OUT, held_out_seed=seed)
    validate_dataset(dataset)
    validate_gated_dataset(dataset)
    return dataset


def locator_development_dataset() -> SyntheticDataset:
    """
    The revised round's development split, generated and validated.

    Its seed is **D**, which commit B2 draws and records. Until then
    `generate_dataset` refuses this split with an error naming B2, so
    calling this raises rather than generating anything. That refusal is
    deliberate: it is what keeps step 3's code unable to produce a
    dataset.
    """
    dataset = generate_gated_dataset(LOCATOR_DEVELOPMENT)
    validate_dataset(dataset)
    validate_gated_dataset(dataset)
    return dataset
