"""
Tests for the versioned generator vocabulary.

Two things are being protected here, and they pull in opposite
directions. `vocabulary-v1` must keep producing bit-identical data,
because the recorded dataset hashes and development figures depend on it.
`vocabulary-v2` must carry locator schemes the frozen lexicon cannot read,
so the rule's abstention is measured rather than assumed. Versioning is
what lets both be true at once.
"""

import pytest

from app.locator import extract_locators
from app.locator_lexicon import locator_registry
from evaluation.gated_dataset import (
    gated_development_dataset,
    generate_gated_dataset,
)
from evaluation.held_out import dataset_hash, leakage_checks, locator_pairs
from evaluation.synthetic_dataset import (
    ACTIONS,
    DEVELOPMENT,
    ELEMENTS,
    GATED_DEVELOPMENT,
    GATED_HELD_OUT,
    HELD_OUT,
    LOCATOR_DEVELOPMENT,
    LOCATOR_HELD_OUT,
    PARTITION_A,
    PARTITION_B,
    QUALIFIERS,
    SPLIT_PARTITIONS,
    SPLIT_SEEDS,
    SPLIT_VOCABULARIES,
    VOCABULARIES,
    VOCABULARY_V1,
    VOCABULARY_V2,
    Vocabulary,
    VocabularyError,
    generate_dataset,
    partition_of,
    vocabulary_for,
)

PARTITIONS = (PARTITION_A, PARTITION_B)

#: The gated development split's hash, recorded under the original
#: vocabulary. Repeated here rather than imported from `test_held_out`, so
#: this module pins it independently: two modules asserting the same value
#: from separate copies is the point.
DEVELOPMENT_DATASET_HASH = (
    "f17dc78f83191893f6b75d29db5c577a60ea6d123fc3f66b2f71c286491507c4"
)


@pytest.fixture(scope="module")
def registry():
    return locator_registry()


def valid_vocabulary(**overrides) -> dict:
    values = {
        "version": "vocabulary-test",
        "actions": ACTIONS,
        "elements": ELEMENTS,
        "locators": {
            PARTITION_A: ("bay one", "bay two"),
            PARTITION_B: ("zone north", "zone south"),
        },
        "off_schedule_phrases": ("catering invoice reconciled",),
        "filler_phrases": ("team reports that",),
    }
    values.update(overrides)
    return values


# --------------------------------------------------------------------------
# Version 1 is frozen, and bit-identical to what the index split produced.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("partition", PARTITIONS)
def test_version_one_matches_the_index_split(partition):
    # The pin. Version 1's locators are written out as data so the
    # vocabulary cannot move if `partition_of` ever changes; this asserts
    # they are exactly what the index split produced.
    assert VOCABULARIES[VOCABULARY_V1].locators_for(partition) == (
        partition_of(QUALIFIERS, partition)
    )


def test_version_one_reproduces_the_recorded_development_hash():
    # The reason versioning exists. This hash was recorded under the
    # original vocabulary and must keep reproducing.
    assert dataset_hash(gated_development_dataset()) == (
        DEVELOPMENT_DATASET_HASH
    )


@pytest.mark.parametrize(
    "split", [DEVELOPMENT, HELD_OUT, GATED_DEVELOPMENT, GATED_HELD_OUT]
)
def test_the_existing_splits_use_version_one(split):
    assert SPLIT_VOCABULARIES[split] == VOCABULARY_V1
    assert vocabulary_for(split).version == VOCABULARY_V1


# --------------------------------------------------------------------------
# Version 2 carries the schemes, and the name supply still balances.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("version", [VOCABULARY_V1, VOCABULARY_V2])
@pytest.mark.parametrize("partition", PARTITIONS)
def test_every_vocabulary_supplies_exactly_the_names_needed(
    version, partition
):
    # 5 actions x 10 elements x 12 locators = 600 = 30 projects x 20
    # activities. This is why version 2 replaces locators instead of
    # adding them: four more per partition would make 800.
    vocabulary = VOCABULARIES[version]

    assert len(vocabulary.locators_for(partition)) == 12
    assert vocabulary.name_count(partition) == 600


@pytest.mark.parametrize("partition", PARTITIONS)
def test_version_two_keeps_the_eight_four_balance(registry, partition):
    # Eight locators the frozen lexicon can read, four it cannot. The
    # balance keeps the development and held-out runs comparable: a
    # one-sided lexicon would leave one split entirely out-of-lexicon and
    # measure a different mechanism there.
    locators = VOCABULARIES[VOCABULARY_V2].locators_for(partition)
    bearing = [
        locator
        for locator in locators
        if extract_locators(locator, registry).locator_bearing
    ]

    assert len(bearing) == 8
    assert len(locators) - len(bearing) == 4


@pytest.mark.parametrize(
    "partition, schemes",
    [
        (PARTITION_A, {"chainage"}),
        (PARTITION_B, {"room", "drawing"}),
    ],
)
def test_version_two_carries_the_reserved_schemes(partition, schemes):
    kinds = {
        locator.split()[0]
        for locator in VOCABULARIES[VOCABULARY_V2].locators_for(partition)
    }

    assert schemes <= kinds


def test_version_two_schemes_are_unknown_in_kind_and_value(registry):
    # Stronger than what they replace. Version 1's out-of-lexicon locators
    # in partition A carried a kind the lexicon does not know but an
    # ordinal value it does, so an unrecognized value token was never
    # exercised. These are unknown in both.
    for locator in ("chainage 1200", "room 101", "drawing a101"):
        found = extract_locators(locator, registry)

        assert found.kinds == frozenset()
        assert found.values == {}
        assert not found.locator_bearing


def test_version_two_drops_the_kinds_the_lexicon_excludes():
    kinds = {
        locator.split()[0]
        for partition in PARTITIONS
        for locator in VOCABULARIES[VOCABULARY_V2].locators_for(partition)
    }

    assert not {"level", "wing", "core"} & kinds


def test_the_registry_is_keyed_by_version():
    for version, vocabulary in VOCABULARIES.items():
        assert vocabulary.version == version


# --------------------------------------------------------------------------
# The leakage property, asserted at registration.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("version", [VOCABULARY_V1, VOCABULARY_V2])
def test_no_locator_is_shared_between_partitions(version):
    vocabulary = VOCABULARIES[version]
    first = set(vocabulary.locators_for(PARTITION_A))
    second = set(vocabulary.locators_for(PARTITION_B))

    assert not first & second


@pytest.mark.parametrize("version", [VOCABULARY_V1, VOCABULARY_V2])
def test_no_kind_is_shared_between_partitions(version):
    # Not required by the contract, which forbids only a shared value
    # under a shared kind, but true of both vocabularies and worth
    # pinning: it is what makes the fourth leakage check trivially safe.
    vocabulary = VOCABULARIES[version]
    first = {
        locator.split()[0] for locator in vocabulary.locators_for(PARTITION_A)
    }
    second = {
        locator.split()[0] for locator in vocabulary.locators_for(PARTITION_B)
    }

    assert not first & second


def test_a_vocabulary_sharing_a_locator_is_refused():
    with pytest.raises(VocabularyError, match="shares the locators"):
        Vocabulary(
            **valid_vocabulary(
                locators={
                    PARTITION_A: ("bay one", "bay two"),
                    PARTITION_B: ("bay one", "zone north"),
                }
            )
        )


def test_the_same_value_under_different_kinds_is_permitted():
    # The boundary of the rule, which is easy to over-tighten. The
    # contract forbids a value shared under the **same** kind. "one"
    # under `bay` in one partition and under `zone` in the other is not
    # that, and leaks nothing the locator rule reads: the rule compares a
    # value family only where both sides mention it, and these sides are
    # in different splits, which are never compared with each other.
    vocabulary = Vocabulary(
        **valid_vocabulary(
            locators={
                PARTITION_A: ("bay one", "bay two"),
                PARTITION_B: ("zone one", "zone three"),
            }
        )
    )

    assert vocabulary.locators_for(PARTITION_B) == ("zone one", "zone three")


@pytest.mark.parametrize(
    "locators, message",
    [
        ({PARTITION_A: ("bay one",)}, "declares no locators"),
        (
            {PARTITION_A: (), PARTITION_B: ("zone north",)},
            "empty locator list",
        ),
        (
            {
                PARTITION_A: ("bay one", "bay one"),
                PARTITION_B: ("zone north",),
            },
            "repeats a locator",
        ),
    ],
)
def test_a_structurally_invalid_vocabulary_is_refused(locators, message):
    with pytest.raises(VocabularyError, match=message):
        Vocabulary(**valid_vocabulary(locators=locators))


def test_a_vocabulary_needs_a_version():
    with pytest.raises(VocabularyError, match="needs a version"):
        Vocabulary(**valid_vocabulary(version=""))


def test_an_unknown_partition_has_no_locators():
    with pytest.raises(VocabularyError, match="declares no locators"):
        VOCABULARIES[VOCABULARY_V2].locators_for("Z")


# --------------------------------------------------------------------------
# The new splits exist but cannot be generated.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "split, partition",
    [(LOCATOR_DEVELOPMENT, PARTITION_A), (LOCATOR_HELD_OUT, PARTITION_B)],
)
def test_the_new_splits_are_declared(split, partition):
    assert SPLIT_PARTITIONS[split] == partition
    assert SPLIT_VOCABULARIES[split] == VOCABULARY_V2
    assert vocabulary_for(split).version == VOCABULARY_V2


@pytest.mark.parametrize("split", [LOCATOR_DEVELOPMENT, LOCATOR_HELD_OUT])
def test_the_new_splits_have_no_seed(split):
    # D and H are drawn and recorded by commit B2, which has not run.
    assert split not in SPLIT_SEEDS


@pytest.mark.parametrize("split", [LOCATOR_DEVELOPMENT, LOCATOR_HELD_OUT])
def test_generating_a_seedless_split_is_refused(split):
    # Refused rather than defaulted. Substituting a seed would be exactly
    # the hand-picked value the pre-registration exists to prevent, and
    # this refusal is what stops step 3's code generating anything.
    with pytest.raises(ValueError, match="No seed is recorded for split"):
        generate_dataset(split)


def test_the_refusal_names_the_commit_that_draws_the_seed():
    with pytest.raises(ValueError, match="commit B2"):
        generate_dataset(LOCATOR_DEVELOPMENT)


def test_an_unknown_split_is_still_an_unknown_split():
    # Distinct from a known split with no seed, so the two cannot be
    # confused by a caller or by a reader of the message.
    with pytest.raises(ValueError, match="Unknown split"):
        generate_dataset("not_a_split")


# --------------------------------------------------------------------------
# The fourth leakage check.
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def gated_pair():
    return gated_development_dataset(), generate_gated_dataset(
        GATED_HELD_OUT
    )


def test_the_leakage_report_has_four_checks(gated_pair):
    development, held_out = gated_pair

    assert len(leakage_checks(development, held_out)) == 4


def test_the_locator_check_is_reported_and_passes(gated_pair):
    development, held_out = gated_pair
    checks = {check.name: check for check in leakage_checks(*gated_pair)}
    locator = checks[
        "no locator value is shared between the splits under the same "
        "locator kind"
    ]

    assert locator.passed
    assert "0 shared locators" in locator.detail


def test_locator_pairs_recovers_every_locator(gated_pair):
    # Read from the activity names rather than the vocabulary, so the
    # check validates the data instead of trusting the declaration.
    development, held_out = gated_pair

    for dataset in (development, held_out):
        declared = vocabulary_for(dataset.split).locators_for(
            dataset.partition
        )
        expected = {
            (locator.split()[0], " ".join(locator.split()[1:]))
            for locator in declared
        }

        assert locator_pairs(dataset) == expected


def test_the_locator_check_fails_on_a_shared_split(gated_pair):
    # Compared with itself, every locator is shared, so the check must
    # fail. A check that cannot fail is not a check.
    development, _ = gated_pair
    checks = {
        check.name: check
        for check in leakage_checks(development, development)
    }
    locator = checks[
        "no locator value is shared between the splits under the same "
        "locator kind"
    ]

    assert not locator.passed
    assert "12 shared locators" in locator.detail
