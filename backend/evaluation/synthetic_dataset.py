"""
Deterministic synthetic datasets for matching evaluation.

The generator is independent of production matching: it imports no scorer,
no router and no matcher configuration. Validation borrows the production
text normalization, because a second normalizer could disagree with the
matcher about whether two activity names are the same.

Determinism comes from one numpy Generator per dataset and identifiers
derived with uuid5. Nothing here uses module-level randomness, and no
identifier is drawn from uuid4.

The vocabulary is partitioned at the vocabulary level rather than filtered
after generation: development draws from partition A, held-out from
partition B, and their element lists are disjoint, so no generation path can
produce an activity name shared between the splits. The six transformation
kinds are algorithms rather than vocabulary and are shared by both splits.

Evaluation coverage limitation
------------------------------
Negative events receive only non-existent identifiers, and every textless
event is a negative, so no generated event is both textless and naming an
eligible activity. The `identifier_matched_without_text` routing reason is
therefore never exercised by evaluation data. Unit tests establish that the
routing condition works; this evaluation does not measure it, and no claim
that evaluation validates every routing path is warranted.
"""

from dataclasses import dataclass
from math import floor
from types import MappingProxyType
from typing import Mapping
from uuid import NAMESPACE_URL, UUID, uuid5

from numpy.random import PCG64, Generator

from app.matching import matching_text


DEVELOPMENT = "development"
HELD_OUT = "held_out"

DEVELOPMENT_SEED = 20261101
HELD_OUT_SEED = 20261102

PARTITION_A = "A"
PARTITION_B = "B"

#: The gated splits. New seeds, because a revised design is evaluated
#: against new splits: the ungated seeds above stay as the record of the
#: round that failed, and 20261102 remains ungenerated.
GATED_DEVELOPMENT = "gated_development"
GATED_HELD_OUT = "gated_held_out"

GATED_DEVELOPMENT_SEED = 20261103
GATED_HELD_OUT_SEED = 20261104

#: The splits of the round the locator rule governs. Their seeds are **D**
#: and **H**, drawn and recorded by commit B2 on 2026-11-15 under the
#: method commit B1 pre-registered.
LOCATOR_DEVELOPMENT = "locator_development"
LOCATOR_HELD_OUT = "locator_held_out"

#: **D**, the development seed. Drawn by `secrets.randbelow` as candidate
#: pair 1 of 10, the first to pass Stage A. Chosen by no person. See
#: `docs/phase-b2-seed-draw.md` for the verbatim execution record.
LOCATOR_DEVELOPMENT_SEED = 173816561

#: **H**, the held-out seed, from the same candidate pair.
#:
#: **H is spent the moment held-out dataset generation begins** — not when
#: a run completes, not when a result is produced. Held-out generation may
#: not begin before Phase C step 6 has completed, which is the freeze
#: point.
#:
#: It is therefore recorded here as a value and **deliberately kept out of
#: `SPLIT_SEEDS`**, so that no ordinary call can generate that split. A
#: seed in `SPLIT_SEEDS` is one any caller may generate from, and for a
#: held-out split whose generation is irreversible that is the wrong
#: default: an incidental call — a test, a helper, a fixture — would spend
#: H without anyone deciding to. Generating it requires naming this
#: constant explicitly at the authorized step.
LOCATOR_HELD_OUT_SEED = 611310571

SPLIT_SEEDS: Mapping[str, int] = {
    DEVELOPMENT: DEVELOPMENT_SEED,
    HELD_OUT: HELD_OUT_SEED,
    GATED_DEVELOPMENT: GATED_DEVELOPMENT_SEED,
    GATED_HELD_OUT: GATED_HELD_OUT_SEED,
    LOCATOR_DEVELOPMENT: LOCATOR_DEVELOPMENT_SEED,
    # LOCATOR_HELD_OUT is absent on purpose. See LOCATOR_HELD_OUT_SEED.
}

#: The hash the Stage A validation-only generation recorded for the
#: development split under **D**. Step 4 regenerates that split from the
#: committed seed and **confirms its hash equals this value**; a mismatch
#: means the generator changed after Phase B and halts the round.
STAGE_A_DEVELOPMENT_HASH = (
    "cd5a7c48f47ac577095d7c863adec1fd8e540f49c1401274038309981c14283f"
)

SPLIT_PARTITIONS: Mapping[str, str] = {
    DEVELOPMENT: PARTITION_A,
    HELD_OUT: PARTITION_B,
    GATED_DEVELOPMENT: PARTITION_A,
    GATED_HELD_OUT: PARTITION_B,
    LOCATOR_DEVELOPMENT: PARTITION_A,
    LOCATOR_HELD_OUT: PARTITION_B,
}

#: Namespace for uuid5, so identifiers are reproducible across runs.
ID_NAMESPACE = uuid5(NAMESPACE_URL, "https://planbridge.local/evaluation")

# Contract minimums, per split.
MIN_PROJECTS = 20
MIN_ACTIVITIES = 400
MIN_POSITIVES = 400
MIN_NEGATIVES = 200
MIN_EVENTS = 600

#: Share of negative events generated with no usable text.
TEXTLESS_SHARE = 0.02

POSITIVE = "positive"
OFF_SCHEDULE = "off_schedule"
CROSS_PROJECT = "cross_project"
TEXTLESS = "textless"

IDENTIFIER_CORRECT = "correct"
IDENTIFIER_INCORRECT_EXISTING = "incorrect_existing"
IDENTIFIER_NONEXISTENT = "nonexistent"
IDENTIFIER_NONE = "none"

VERBATIM = "verbatim"
TYPO = "typo"
REORDER = "reorder"
ABBREVIATE = "abbreviate"
PARTIAL = "partial"
FILLER = "filler"
NOT_DERIVED = "not_derived"

#: Shared by both partitions: these are algorithms, not vocabulary.
TRANSFORMATIONS = (VERBATIM, TYPO, REORDER, ABBREVIATE, PARTIAL, FILLER)

# Identifier draw thresholds, cumulative.
POSITIVE_CORRECT_THRESHOLD = 0.25
POSITIVE_INCORRECT_THRESHOLD = 0.35
NEGATIVE_NONEXISTENT_THRESHOLD = 0.15

#: Prefix reserved for identifiers that name nothing.
NONEXISTENT_PREFIX = "ZZ"

ACTIONS = (
    "install", "pour", "erect", "commission", "survey",
    "seal", "inspect", "backfill", "fix", "test",
)

ELEMENTS = (
    "roof membrane", "foundation slab", "window glazing", "handrail",
    "cladding panel", "drainage run", "ductwork riser", "cable tray",
    "floor screed", "balustrade",
    "parapet flashing", "sump pump", "fire damper", "lift guide",
    "curtain wall", "soffit board", "retaining wall", "pile cap",
    "ring beam", "stair flight",
)

QUALIFIERS = (
    "bay one", "bay two", "bay three", "bay four",
    "level one", "level two", "level three", "level four",
    "grid alpha", "grid bravo", "grid charlie", "grid delta",
    "zone north", "zone south", "zone east", "zone west",
    "block red", "block blue", "block green", "block amber",
    "wing upper", "wing lower", "core central", "core service",
)

OFF_SCHEDULE_PHRASES = (
    "catering invoice reconciled", "site permit renewed",
    "insurance certificate filed", "staff induction completed",
    "visitor log archived", "stationery order placed",
    "payroll query resolved", "canteen rota published",
    "parking allocation revised", "training record updated",
    "notice board replaced", "first aid kit restocked",
    "mileage claim approved", "supplier contact changed",
    "badge printer serviced", "waste collection rescheduled",
)

FILLER_PHRASES = (
    "team reports that", "update for the week",
    "noted on site that", "per the daily log",
    "confirmed by phone that", "as discussed",
    "handover note says", "progress call recorded",
    "site diary entry", "foreman confirms",
    "weekly summary states", "verbal update that",
)

#: Each normalizes to the empty string under the production normalizer.
TEXTLESS_TEXTS = ("", "   ", "---", "!!! ???")


VOCABULARY_V1 = "vocabulary-v1"
VOCABULARY_V2 = "vocabulary-v2"

#: Partition A's locators under `vocabulary-v1`, written out rather than
#: derived. They are exactly the first half of `QUALIFIERS`, which is what
#: the index split produced, and a test pins them to that derivation. Held
#: as data so that this vocabulary cannot move if `partition_of` ever
#: changes: the recorded hashes and figures depend on it.
_V1_LOCATORS_A = (
    "bay one", "bay two", "bay three", "bay four",
    "level one", "level two", "level three", "level four",
    "grid alpha", "grid bravo", "grid charlie", "grid delta",
)

#: Partition B's locators under `vocabulary-v1`: the second half.
_V1_LOCATORS_B = (
    "zone north", "zone south", "zone east", "zone west",
    "block red", "block blue", "block green", "block amber",
    "wing upper", "wing lower", "core central", "core service",
)

#: Partition A's locators under `vocabulary-v2`. Chainage replaces the
#: `level` locators of version 1: the frozen lexicon knows neither the kind
#: nor the values, where `level one` carried a kind it does not know but an
#: ordinal value it does, so an unrecognized value token was never
#: exercised there.
_V2_LOCATORS_A = (
    "bay one", "bay two", "bay three", "bay four",
    "grid alpha", "grid bravo", "grid charlie", "grid delta",
    "chainage 1200", "chainage 1400", "chainage 1600", "chainage 1800",
)

#: Partition B's locators under `vocabulary-v2`. Room numbering and drawing
#: references replace `wing` and `core`.
_V2_LOCATORS_B = (
    "zone north", "zone south", "zone east", "zone west",
    "block red", "block blue", "block green", "block amber",
    "room 101", "room 102",
    "drawing a101", "drawing a102",
)


class VocabularyError(ValueError):
    """Raised for a vocabulary that cannot be used as specified."""


@dataclass(frozen=True)
class Vocabulary:
    """
    One versioned generator vocabulary.

    Append-only, like the matcher configuration registry: a registered
    version is never edited, because the hashes and figures recorded under
    it would stop reproducing. A change of any kind is a new version.

    Actions, elements and phrases are held whole and split by
    `partition_of`, exactly as before. **Locators are declared per
    partition instead.** The index split divided them cleanly on kind
    boundaries only by an accident of ordering, so inserting a scheme moved
    the midpoint and silently pulled another kind's locators across. An
    explicit declaration cannot do that, and the invariants below are
    asserted rather than inferred from a list's order.
    """

    version: str
    actions: tuple[str, ...]
    elements: tuple[str, ...]
    locators: Mapping[str, tuple[str, ...]]
    off_schedule_phrases: tuple[str, ...]
    filler_phrases: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.version:
            raise VocabularyError("A vocabulary needs a version.")

        missing = {PARTITION_A, PARTITION_B} - set(self.locators)

        if missing:
            raise VocabularyError(
                f"Vocabulary {self.version!r} declares no locators for "
                f"{sorted(missing)}."
            )

        for partition, locators in self.locators.items():
            if not locators:
                raise VocabularyError(
                    f"Vocabulary {self.version!r} declares an empty locator "
                    f"list for partition {partition!r}."
                )

            if len(set(locators)) != len(locators):
                raise VocabularyError(
                    f"Vocabulary {self.version!r} repeats a locator in "
                    f"partition {partition!r}."
                )

        # The leakage property the locator rule depends on, asserted here
        # so a vocabulary cannot be registered without it. The rule reads
        # this vocabulary, so a value shared between the splits under one
        # kind would leak the distinction it is measured on.
        # A locator string is `kind value`, so a (kind, value) pair shared
        # between the partitions is a shared string. Comparing the strings
        # is therefore exactly the contract's requirement, no weaker and
        # no stronger: it refuses a value shared under the **same** kind,
        # and permits one shared under different kinds, which `bay one`
        # against `zone one` is and which leaks nothing the rule reads.
        shared = set(self.locators[PARTITION_A]) & set(
            self.locators[PARTITION_B]
        )

        if shared:
            raise VocabularyError(
                f"Vocabulary {self.version!r} shares the locators "
                f"{sorted(shared)} between its partitions, so a value "
                "would occur in both splits under one kind."
            )

    def actions_for(self, partition: str) -> tuple[str, ...]:
        # Resolved on call rather than at construction, because
        # `partition_of` is defined below this block.
        return partition_of(self.actions, partition)

    def elements_for(self, partition: str) -> tuple[str, ...]:
        return partition_of(self.elements, partition)

    def locators_for(self, partition: str) -> tuple[str, ...]:
        if partition not in self.locators:
            raise VocabularyError(
                f"Vocabulary {self.version!r} declares no locators for "
                f"partition {partition!r}."
            )

        return self.locators[partition]

    def off_schedule_for(self, partition: str) -> tuple[str, ...]:
        return partition_of(self.off_schedule_phrases, partition)

    def fillers_for(self, partition: str) -> tuple[str, ...]:
        return partition_of(self.filler_phrases, partition)

    def name_count(self, partition: str) -> int:
        """How many distinct activity names this partition can supply."""
        return (
            len(self.actions_for(partition))
            * len(self.elements_for(partition))
            * len(self.locators_for(partition))
        )


def _vocabulary_v1() -> "Vocabulary":
    """
    The vocabulary the four existing splits were generated with.

    Its locators are written out above and are exactly the midpoint split
    of `QUALIFIERS`, which a test pins, so every dataset it produces is
    bit-identical to what the index split produced. That is the whole
    point: the recorded hashes `fa600e4d…` and `f17dc78f…`, and the
    development figures measured under them, must keep reproducing.

    **Never edit this.** A change here breaks a committed historical
    record.
    """
    return Vocabulary(
        version=VOCABULARY_V1,
        actions=ACTIONS,
        elements=ELEMENTS,
        locators={
            PARTITION_A: _V1_LOCATORS_A,
            PARTITION_B: _V1_LOCATORS_B,
        },
        off_schedule_phrases=OFF_SCHEDULE_PHRASES,
        filler_phrases=FILLER_PHRASES,
    )


def _vocabulary_v2() -> "Vocabulary":
    """
    The vocabulary of the round the locator rule governs.

    Identical to version 1 but for the locators, which **replace** rather
    than add: each partition must supply exactly the names the dataset
    needs, and 5 actions × 10 elements × 12 locators = 600 is the only
    arithmetic that works. The out-of-lexicon schemes therefore stand in
    for the locators whose kinds the frozen lexicon excludes, which leaves
    the 8-in-lexicon / 4-out-of-lexicon balance per partition unchanged.
    """
    return Vocabulary(
        version=VOCABULARY_V2,
        actions=ACTIONS,
        elements=ELEMENTS,
        locators={
            PARTITION_A: _V2_LOCATORS_A,
            PARTITION_B: _V2_LOCATORS_B,
        },
        off_schedule_phrases=OFF_SCHEDULE_PHRASES,
        filler_phrases=FILLER_PHRASES,
    )


#: Append-only. Never edit an entry; register a new version instead.
VOCABULARIES: Mapping[str, Vocabulary] = MappingProxyType(
    {
        VOCABULARY_V1: _vocabulary_v1(),
        VOCABULARY_V2: _vocabulary_v2(),
    }
)

#: Which vocabulary each split is generated with. Part of a split's
#: identity, beside its seed and its partition, so a dataset cannot be
#: generated from one round's seed over another round's vocabulary.
SPLIT_VOCABULARIES: Mapping[str, str] = {
    DEVELOPMENT: VOCABULARY_V1,
    HELD_OUT: VOCABULARY_V1,
    GATED_DEVELOPMENT: VOCABULARY_V1,
    GATED_HELD_OUT: VOCABULARY_V1,
    LOCATOR_DEVELOPMENT: VOCABULARY_V2,
    LOCATOR_HELD_OUT: VOCABULARY_V2,
}


def vocabulary_for(split: str) -> Vocabulary:
    """The vocabulary a split is generated with."""
    if split not in SPLIT_VOCABULARIES:
        raise ValueError(f"Unknown split {split!r}.")

    return VOCABULARIES[SPLIT_VOCABULARIES[split]]


class DatasetValidationError(ValueError):
    """Raised when a generated dataset breaks a contract invariant."""


@dataclass(frozen=True)
class SyntheticActivity:
    activity_id: UUID
    project_id: UUID
    external_id: str
    name: str


@dataclass(frozen=True)
class SyntheticProject:
    project_id: UUID
    name: str
    activities: tuple[SyntheticActivity, ...]
    #: The project's own identifier, where it has one. None for the 20 per
    #: cent that do not, so the uncomparable path is exercised. Always None
    #: in an ungated split, which has no origin evidence at all.
    external_id: str | None = None


@dataclass(frozen=True)
class SyntheticEvent:
    event_id: UUID
    project_id: UUID
    text: str
    reported_activity_id: str | None
    #: Set only when the event describes an activity in its own project.
    #: None marks a negative, and is the single definition of one.
    truth_activity_id: UUID | None
    #: Provenance for a cross-project event: the activity the text came
    #: from, which belongs to a different project and is never a valid
    #: match for this event.
    source_activity_id: UUID | None
    kind: str
    transformation: str
    identifier_kind: str
    textless: bool
    #: The report this event was extracted from. One event per report in
    #: v1.0, because origin is decided per report. None in an ungated
    #: split, which has no report layer.
    report_id: UUID | None = None


@dataclass(frozen=True)
class DatasetCounts:
    projects: int
    activities: int
    events: int
    positives: int
    negatives: int
    textless_negatives: int
    event_kinds: Mapping[str, int]
    #: Realized identifier counts, reported per event class. A combined
    #: count would hide an unexpected distribution within one class.
    positive_identifier_kinds: Mapping[str, int]
    negative_identifier_kinds: Mapping[str, int]


@dataclass(frozen=True)
class SyntheticReport:
    """
    One imported report and the origin evidence it carries.

    Origin truth and matching truth are separate dimensions and are stored
    separately. `origin_true` says whether the report belongs to the
    project it was imported into; whether its event corresponds to a
    planned activity is the event's own `truth_activity_id`. An
    off-schedule negative is origin-true: the report belongs, the work it
    describes simply is not a planned activity.
    """

    report_id: UUID
    project_id: UUID
    event_id: UUID
    origin_true: bool
    #: The project identifier the report supplied, exactly as it would be
    #: read from the source.
    reported_project_id: str | None
    #: Which generated case this is, for diagnostics.
    evidence_kind: str
    #: The state this report's evidence determines, derived here
    #: independently of `app.origin`, so comparing the two is a real
    #: check rather than a restatement.
    expected_state: str
    #: The single uniform draw this report consumed, retained so that a
    #: sensitivity scenario can re-cut the blind-spot band exactly.
    #:
    #: The generator consumes one draw per report unconditionally, before
    #: any branch, so storing it adds no randomness and moves no generated
    #: row. It is deliberately **absent from `dataset_hash`**, which
    #: enumerates its fields explicitly: a recorded hash describes the data
    #: a split generated, and this is the draw that produced it rather
    #: than data in its own right. The recorded hashes `f17dc78f…` and
    #: `fa600e4d…` are therefore unmoved by this field.
    #:
    #: Defaulted so that a report built without one is still valid; the
    #: generator always supplies it.
    origin_draw: float = 0.0


@dataclass(frozen=True)
class OriginCounts:
    """Realized origin counts. Reported, never assumed."""

    reports: int
    projects_with_identifier: int
    projects_without_identifier: int
    origin_true_reports: int
    origin_false_reports: int
    evidence_kinds: Mapping[str, int]
    expected_states: Mapping[str, int]
    #: Cross-project reports naming the project they were imported into,
    #: where that project has an identifier to compare against. These are
    #: the gate's blind spot: it cannot tell them from a legitimate
    #: report, and they are generated on purpose so the limit is measured.
    blind_spot_reports: int


@dataclass(frozen=True)
class SyntheticDataset:
    split: str
    seed: int
    partition: str
    projects: tuple[SyntheticProject, ...]
    events: tuple[SyntheticEvent, ...]
    counts: DatasetCounts
    #: Empty for an ungated split, which has no report layer.
    reports: tuple[SyntheticReport, ...] = ()
    origin_counts: OriginCounts | None = None
    #: True for a split generated under Stage A's validation-only seed
    #: override.
    #:
    #: It travels with the dataset so that an artifact cannot be mistaken
    #: for one of the evaluation's own, which is the fourth of the four
    #: conditions the contract attaches to validation-only generation. A
    #: validation-only split answers the Stage A assertions and nothing
    #: else: no matcher is run over it, no metric is computed from it, no
    #: configuration is compared on it and no parameter is tuned from it.
    #: The evaluation refuses to measure one.
    validation_only: bool = False

    def reports_by_event(self) -> Mapping[UUID, SyntheticReport]:
        return {report.event_id: report for report in self.reports}

    def project_identifiers(self) -> Mapping[UUID, str | None]:
        return {
            project.project_id: project.external_id
            for project in self.projects
        }

    def activities(self) -> tuple[SyntheticActivity, ...]:
        return tuple(
            activity
            for project in self.projects
            for activity in project.activities
        )

    def activities_by_project(self) -> Mapping[UUID, tuple[SyntheticActivity, ...]]:
        return {
            project.project_id: project.activities
            for project in self.projects
        }


def partition_of(values: tuple[str, ...], partition: str) -> tuple[str, ...]:
    """
    Split a vocabulary list in half at a fixed index.

    The halves are disjoint, which is what keeps activity names from
    appearing in both splits.
    """
    half = len(values) // 2

    if partition == PARTITION_A:
        return values[:half]

    if partition == PARTITION_B:
        return values[half:]

    raise ValueError(f"Unknown vocabulary partition {partition!r}.")


def textless_count(negatives: int) -> int:
    """
    The 2 per cent textless share, rounded half up.

    Python's round() is banker's rounding, which would send some shares to
    an even neighbour. Generation and validation use this one helper.
    """
    return floor(TEXTLESS_SHARE * negatives + 0.5)


def _identifier(*parts: object) -> UUID:
    return uuid5(ID_NAMESPACE, ":".join(str(part) for part in parts))


def _apply_typo(rng: Generator, text: str) -> str:
    words = text.split()
    index = int(rng.integers(0, len(words)))
    word = words[index]

    if len(word) < 4:
        return text

    cut = int(rng.integers(1, len(word) - 1))
    words[index] = word[:cut] + word[cut + 1 :]
    return " ".join(words)


def _apply_reorder(rng: Generator, text: str) -> str:
    words = text.split()
    order = rng.permutation(len(words))
    return " ".join(words[index] for index in order)


def _apply_abbreviate(rng: Generator, text: str) -> str:
    words = text.split()
    index = int(rng.integers(0, len(words)))

    if len(words[index]) > 4:
        words[index] = words[index][:4]

    return " ".join(words)


def _apply_partial(rng: Generator, text: str) -> str:
    words = text.split()

    if len(words) < 3:
        return text

    keep = int(rng.integers(2, len(words)))
    start = int(rng.integers(0, len(words) - keep + 1))
    return " ".join(words[start : start + keep])


def _apply_filler(rng: Generator, text: str, fillers: tuple[str, ...]) -> str:
    phrase = fillers[int(rng.integers(0, len(fillers)))]
    return f"{phrase} {text}"


def _transform(
    rng: Generator,
    text: str,
    kind: str,
    fillers: tuple[str, ...],
) -> str:
    if kind == VERBATIM:
        return text
    if kind == TYPO:
        return _apply_typo(rng, text)
    if kind == REORDER:
        return _apply_reorder(rng, text)
    if kind == ABBREVIATE:
        return _apply_abbreviate(rng, text)
    if kind == PARTIAL:
        return _apply_partial(rng, text)
    if kind == FILLER:
        return _apply_filler(rng, text, fillers)

    raise ValueError(f"Unknown transformation {kind!r}.")


#: The only split a validation-only seed override may generate.
#:
#: Stage A's Group 2 and Group 3 assertions are evaluated by generating a
#: development split under a candidate seed, which the contract permits as
#: **validation-only** under four stated conditions. It permits no
#: held-out equivalent: "**No validation-only held-out generation is
#: permitted, at any stage, for any purpose.**" That prohibition is
#: enforced here rather than trusted to a caller.
VALIDATION_OVERRIDE_SPLIT = LOCATOR_DEVELOPMENT


def generate_dataset(
    split: str = DEVELOPMENT,
    projects: int = MIN_PROJECTS,
    activities_per_project: int = MIN_ACTIVITIES // MIN_PROJECTS,
    positives_per_project: int = MIN_POSITIVES // MIN_PROJECTS,
    negatives_per_project: int = MIN_NEGATIVES // MIN_PROJECTS,
    validation_seed: int | None = None,
    held_out_seed: int | None = None,
) -> SyntheticDataset:
    """
    Generate one split deterministically from its own recorded seed.

    The split determines both the seed and the vocabulary partition, so a
    dataset cannot be generated from one split's seed over the other's
    vocabulary.

    `validation_seed` is the **validation-only** override Stage A needs,
    and nothing else may use it. A candidate seed has to produce a
    development split before its Group 2 and Group 3 assertions can be
    evaluated, and at that moment no seed is recorded. Three guards keep
    it from becoming a general escape hatch:

    - it is refused for every split but `locator_development`, so no
      held-out split can be generated under it at any stage, for any
      purpose;
    - it is refused where a seed **is** already recorded, so it can never
      silently displace a committed seed; and
    - the dataset it produces is labelled `validation_only=True`, which
      travels with the dataset and which the evaluation refuses to
      measure.

    Everything else is unchanged: the same stream, the same partition, the
    same vocabulary. A validation-only split generated under the seed that
    is later recorded is byte-identical to the recorded one, which is what
    lets step 4 check its hash against Stage A's.
    """
    if split not in SPLIT_PARTITIONS:
        raise ValueError(f"Unknown split {split!r}.")

    if held_out_seed is not None:
        # The authorized held-out path, and the only way that split is
        # generated. It is deliberately explicit: generating it **spends H
        # irreversibly**, so the caller must name the seed rather than
        # have it supplied from a mapping any code can read.
        if split != LOCATOR_HELD_OUT:
            raise ValueError(
                f"A held-out seed may generate only {LOCATOR_HELD_OUT!r}; "
                f"got {split!r}."
            )

        if held_out_seed != LOCATOR_HELD_OUT_SEED:
            raise ValueError(
                "The held-out split is generated only under the seed "
                "commit B2 recorded. A different value is a seed nobody "
                "drew, which is exactly what the pre-registration exists "
                "to prevent."
            )

        if validation_seed is not None:
            raise ValueError(
                "A validation-only override and the authorized held-out "
                "seed are mutually exclusive: no validation-only held-out "
                "generation is permitted, at any stage, for any purpose."
            )

    if validation_seed is not None:
        if split != VALIDATION_OVERRIDE_SPLIT:
            raise ValueError(
                f"A validation-only seed may generate only "
                f"{VALIDATION_OVERRIDE_SPLIT!r}; got {split!r}. No "
                "validation-only held-out generation is permitted, at any "
                "stage, for any purpose."
            )

        if split in SPLIT_SEEDS:
            raise ValueError(
                f"Split {split!r} already has a recorded seed, so a "
                "validation-only override must not be supplied for it. "
                "Generate it from the committed seed instead."
            )

    if (
        validation_seed is None
        and held_out_seed is None
        and split not in SPLIT_SEEDS
    ):
        if split == LOCATOR_HELD_OUT:
            # H is recorded, but held-out generation is irreversible: the
            # seed is spent the moment generation begins. It is therefore
            # not in SPLIT_SEEDS, so no incidental call can start it, and
            # the authorized step must name the seed explicitly.
            raise ValueError(
                f"Split {split!r} has a recorded seed, H, but it is "
                "deliberately absent from SPLIT_SEEDS: generating it "
                "spends H irreversibly, and that may not begin before "
                "Phase C step 6 has completed. The authorized step passes "
                "LOCATOR_HELD_OUT_SEED explicitly as `held_out_seed`; no "
                "ordinary call may generate this split."
            )

        # A known split whose seed has not been drawn. Refused rather than
        # defaulted: the seed is selected and recorded by commit B2, and
        # generating under a substitute would be exactly the hand-picked
        # value the pre-registration exists to prevent.
        raise ValueError(
            f"No seed is recorded for split {split!r}. Its seed is drawn "
            "and recorded by commit B2, which has not run. Generation "
            "cannot default or substitute one."
        )

    if held_out_seed is not None:
        seed = held_out_seed
    elif validation_seed is not None:
        seed = validation_seed
    else:
        seed = SPLIT_SEEDS[split]
    partition = SPLIT_PARTITIONS[split]
    vocabulary = vocabulary_for(split)
    rng = Generator(PCG64(seed))

    actions = vocabulary.actions_for(partition)
    elements = vocabulary.elements_for(partition)
    qualifiers = vocabulary.locators_for(partition)
    off_schedule = vocabulary.off_schedule_for(partition)
    fillers = vocabulary.fillers_for(partition)

    names = tuple(
        f"{action} {element} {qualifier}"
        for action in actions
        for element in elements
        for qualifier in qualifiers
    )
    required = projects * activities_per_project

    if len(names) < required:
        raise ValueError(
            f"Partition {partition} yields {len(names)} names, fewer than "
            f"the {required} activities required."
        )

    chosen = rng.choice(len(names), size=required, replace=False)

    built_projects: list[SyntheticProject] = []
    cursor = 0

    for index in range(projects):
        project_id = _identifier(split, "project", index)
        activities: list[SyntheticActivity] = []

        for number in range(activities_per_project):
            name = names[int(chosen[cursor])]
            cursor += 1
            activities.append(
                SyntheticActivity(
                    activity_id=_identifier(split, "activity", index, number),
                    project_id=project_id,
                    external_id=f"A{index:02d}-{number:03d}",
                    name=name,
                )
            )

        built_projects.append(
            SyntheticProject(
                project_id=project_id,
                name=f"{split} project {index:02d}",
                activities=tuple(activities),
            )
        )

    total_negatives = projects * negatives_per_project
    textless_total = textless_count(total_negatives)
    textless_slots = {
        int(slot)
        for slot in rng.choice(
            total_negatives, size=textless_total, replace=False
        )
    }

    events: list[SyntheticEvent] = []
    negative_slot = 0

    for index, project in enumerate(built_projects):
        for number in range(positives_per_project):
            source = project.activities[
                int(rng.integers(0, len(project.activities)))
            ]
            transformation = TRANSFORMATIONS[
                int(rng.integers(0, len(TRANSFORMATIONS)))
            ]
            text = _transform(rng, source.name, transformation, fillers)

            draw = float(rng.random())

            if draw < POSITIVE_CORRECT_THRESHOLD:
                identifier_kind = IDENTIFIER_CORRECT
                reported = source.external_id
            elif draw < POSITIVE_INCORRECT_THRESHOLD:
                identifier_kind = IDENTIFIER_INCORRECT_EXISTING
                others = [
                    activity
                    for activity in project.activities
                    if activity.activity_id != source.activity_id
                ]
                reported = others[
                    int(rng.integers(0, len(others)))
                ].external_id
            else:
                identifier_kind = IDENTIFIER_NONE
                reported = None

            events.append(
                SyntheticEvent(
                    event_id=_identifier(split, "positive", index, number),
                    project_id=project.project_id,
                    text=text,
                    reported_activity_id=reported,
                    truth_activity_id=source.activity_id,
                    source_activity_id=source.activity_id,
                    kind=POSITIVE,
                    transformation=transformation,
                    identifier_kind=identifier_kind,
                    textless=False,
                )
            )

        for number in range(negatives_per_project):
            slot = negative_slot
            negative_slot += 1

            source_activity_id: UUID | None = None

            if slot in textless_slots:
                kind = TEXTLESS
                transformation = NOT_DERIVED
                text = TEXTLESS_TEXTS[
                    int(rng.integers(0, len(TEXTLESS_TEXTS)))
                ]
            elif float(rng.random()) < 0.5:
                kind = OFF_SCHEDULE
                transformation = NOT_DERIVED
                phrase = off_schedule[
                    int(rng.integers(0, len(off_schedule)))
                ]
                qualifier = qualifiers[
                    int(rng.integers(0, len(qualifiers)))
                ]
                text = f"{phrase} {qualifier}"
            else:
                kind = CROSS_PROJECT
                other_projects = [
                    candidate
                    for candidate in built_projects
                    if candidate.project_id != project.project_id
                ]
                donor = other_projects[
                    int(rng.integers(0, len(other_projects)))
                ]
                borrowed = donor.activities[
                    int(rng.integers(0, len(donor.activities)))
                ]
                transformation = TRANSFORMATIONS[
                    int(rng.integers(0, len(TRANSFORMATIONS)))
                ]
                text = _transform(
                    rng, borrowed.name, transformation, fillers
                )
                source_activity_id = borrowed.activity_id

            if float(rng.random()) < NEGATIVE_NONEXISTENT_THRESHOLD:
                identifier_kind = IDENTIFIER_NONEXISTENT
                reported = f"{NONEXISTENT_PREFIX}-{slot:04d}"
            else:
                identifier_kind = IDENTIFIER_NONE
                reported = None

            events.append(
                SyntheticEvent(
                    event_id=_identifier(split, "negative", index, number),
                    project_id=project.project_id,
                    text=text,
                    reported_activity_id=reported,
                    # A cross-project source activity is not a valid match
                    # for this event, so the truth stays None.
                    truth_activity_id=None,
                    source_activity_id=source_activity_id,
                    kind=kind,
                    transformation=transformation,
                    identifier_kind=identifier_kind,
                    textless=(kind == TEXTLESS),
                )
            )

    return SyntheticDataset(
        split=split,
        seed=seed,
        partition=partition,
        projects=tuple(built_projects),
        events=tuple(events),
        counts=_count(tuple(built_projects), tuple(events)),
        validation_only=validation_seed is not None,
    )


def _count(
    projects: tuple[SyntheticProject, ...],
    events: tuple[SyntheticEvent, ...],
) -> DatasetCounts:
    positives = [e for e in events if e.truth_activity_id is not None]
    negatives = [e for e in events if e.truth_activity_id is None]

    def tally(selected, attribute):
        counts: dict[str, int] = {}

        for event in selected:
            key = getattr(event, attribute)
            counts[key] = counts.get(key, 0) + 1

        return dict(sorted(counts.items()))

    return DatasetCounts(
        projects=len(projects),
        activities=sum(len(p.activities) for p in projects),
        events=len(events),
        positives=len(positives),
        negatives=len(negatives),
        textless_negatives=sum(1 for e in negatives if e.textless),
        event_kinds=tally(events, "kind"),
        positive_identifier_kinds=tally(positives, "identifier_kind"),
        negative_identifier_kinds=tally(negatives, "identifier_kind"),
    )


def validate_dataset(dataset: SyntheticDataset) -> None:
    """Raise if the dataset breaks any contract invariant."""
    failures: list[str] = []

    # Recomputed from the events rather than read from the dataset, so a
    # summary that disagrees with its own events cannot pass validation.
    counts = _count(dataset.projects, dataset.events)

    if counts != dataset.counts:
        failures.append("reported counts disagree with the events")

    for label, actual, minimum in (
        ("projects", counts.projects, MIN_PROJECTS),
        ("activities", counts.activities, MIN_ACTIVITIES),
        ("positives", counts.positives, MIN_POSITIVES),
        ("negatives", counts.negatives, MIN_NEGATIVES),
        ("events", counts.events, MIN_EVENTS),
    ):
        if actual < minimum:
            failures.append(
                f"{label}: {actual} is below the minimum of {minimum}"
            )

    activities = dataset.activities()
    by_project = dataset.activities_by_project()

    project_ids = [p.project_id for p in dataset.projects]
    if len(set(project_ids)) != len(project_ids):
        failures.append("project identifiers are not unique")

    activity_ids = [a.activity_id for a in activities]
    if len(set(activity_ids)) != len(activity_ids):
        failures.append("activity identifiers are not unique")

    normalized = [matching_text(a.name) for a in activities]
    if len(set(normalized)) != len(normalized):
        failures.append("normalized activity names are not unique")

    # No two projects may share a normalized activity name.
    seen: dict[str, UUID] = {}

    for activity in activities:
        key = matching_text(activity.name)
        owner = seen.get(key)

        if owner is not None and owner != activity.project_id:
            failures.append(
                f"normalized name {key!r} appears in two projects"
            )

        seen.setdefault(key, activity.project_id)

    # Every name must come from this split's vocabulary partition, which is
    # what makes cross-split disjointness checkable without the other split.
    allowed_elements = partition_of(ELEMENTS, dataset.partition)
    for activity in activities:
        if not any(element in activity.name for element in allowed_elements):
            failures.append(
                f"activity {activity.external_id} uses an element outside "
                f"partition {dataset.partition}"
            )

    external_ids = {a.external_id: a for a in activities}

    for event in dataset.events:
        if event.project_id not in by_project:
            failures.append(f"event {event.event_id} names no known project")
            continue

        project_activities = by_project[event.project_id]
        project_ids_here = {a.activity_id for a in project_activities}
        project_external = {a.external_id for a in project_activities}

        if event.truth_activity_id is not None:
            # A positive must resolve inside its own project, so a
            # cross-project source can never be read as a valid match.
            if event.truth_activity_id not in project_ids_here:
                failures.append(
                    f"positive {event.event_id} resolves outside its project"
                )

        if event.kind == CROSS_PROJECT:
            if event.truth_activity_id is not None:
                failures.append(
                    f"cross-project event {event.event_id} has a truth"
                )
            if event.source_activity_id is None:
                failures.append(
                    f"cross-project event {event.event_id} lost provenance"
                )
            elif event.source_activity_id in project_ids_here:
                failures.append(
                    f"cross-project event {event.event_id} borrowed from "
                    "its own project"
                )

        if event.textless != (event.kind == TEXTLESS):
            failures.append(f"event {event.event_id} mislabels textlessness")

        if event.textless:
            if matching_text(event.text) != "":
                failures.append(
                    f"textless event {event.event_id} has usable text"
                )
            if event.truth_activity_id is not None:
                failures.append(
                    f"textless event {event.event_id} is not a negative"
                )

        kind = event.identifier_kind
        reported = event.reported_activity_id

        if kind == IDENTIFIER_NONE and reported is not None:
            failures.append(f"event {event.event_id} reports an unexpected id")

        if kind == IDENTIFIER_CORRECT:
            truth = next(
                (
                    a
                    for a in project_activities
                    if a.activity_id == event.truth_activity_id
                ),
                None,
            )
            if truth is None or reported != truth.external_id:
                failures.append(
                    f"event {event.event_id} claims a correct id that is not "
                    "its truth activity"
                )

        if kind == IDENTIFIER_INCORRECT_EXISTING:
            truth = next(
                (
                    a
                    for a in project_activities
                    if a.activity_id == event.truth_activity_id
                ),
                None,
            )
            if reported not in project_external:
                failures.append(
                    f"event {event.event_id} names a missing activity as an "
                    "existing one"
                )
            elif truth is not None and reported == truth.external_id:
                failures.append(
                    f"event {event.event_id} names its truth activity as an "
                    "incorrect one"
                )

        if kind == IDENTIFIER_NONEXISTENT and reported in external_ids:
            failures.append(
                f"event {event.event_id} names an activity that exists"
            )

    expected_textless = textless_count(counts.negatives)
    if counts.textless_negatives != expected_textless:
        failures.append(
            f"textless negatives: {counts.textless_negatives} where "
            f"{expected_textless} were required"
        )

    if failures:
        raise DatasetValidationError(
            "; ".join(sorted(set(failures))[:10])
        )


def development_dataset() -> SyntheticDataset:
    """The development split, generated and validated."""
    dataset = generate_dataset(DEVELOPMENT)
    validate_dataset(dataset)
    return dataset
