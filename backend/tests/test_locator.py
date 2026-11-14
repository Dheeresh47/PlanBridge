"""
Tests for locator extraction and the conflict test.

Pure tests: no database, no dataset, no score. Every case runs against the
frozen `locator-lexicon-v1` registry unless it needs vocabulary the frozen
lexicon deliberately lacks, in which case it builds a registry in the
test rather than editing a frozen file.

The contract's two tables — "Ambiguity always resolves to abstention" and
"Edge cases" — are covered row by row, because they are the specification
this module implements.
"""

import pytest

from app.locator import (
    ABSTAINED,
    AGREEMENT,
    AMBIGUOUS_TOKEN,
    CONFLICT,
    KIND_SETS_DISJOINT,
    MAX_EDIT_DISTANCE,
    MIN_FUZZY_LENGTH,
    NOT_LOCATOR_BEARING_CANDIDATE,
    NOT_LOCATOR_BEARING_STATEMENT,
    RESOLUTION_ORDER,
    VALUE_FAMILY_DISJOINT,
    LocatorVerdict,
    compare_locators,
    extract_locators,
    locator_verdict,
)
from app.locator_lexicon import (
    LOCATOR_REGISTRY_VERSION,
    build_registry,
    load_locator_registry,
)


@pytest.fixture(scope="module")
def registry():
    return load_locator_registry()


def verdict(statement, candidate, registry):
    return locator_verdict(statement, candidate, registry)


# --------------------------------------------------------------------------
# Extraction.
# --------------------------------------------------------------------------


def test_it_extracts_a_kind_and_a_value(registry):
    found = extract_locators("install handrail bay one", registry)

    assert found.kinds == {"bay"}
    assert found.values == {"ordinal": {"one"}}
    assert found.locator_bearing


def test_unrecognized_tokens_are_ignored(registry):
    # "install", "handrail" and "urgently" are not locator vocabulary.
    found = extract_locators("install handrail urgently bay one", registry)

    assert found.kinds == {"bay"}
    assert found.values == {"ordinal": {"one"}}


def test_extraction_is_order_insensitive(registry):
    # Load-bearing. A positional variant was measured and wrongly withheld
    # 28 of 263 true claims, because reordered text breaks adjacency.
    straight = extract_locators("erect bay drainage three run", registry)
    shuffled = extract_locators("three run erect drainage bay", registry)

    assert straight.kinds == shuffled.kinds == {"bay"}
    assert straight.values == shuffled.values == {"ordinal": {"three"}}


def test_extraction_applies_its_own_normalization(registry):
    # Hyphens become spaces, so this yields two tokens and both resolve.
    # "install" is used rather than "pour", which collides with the
    # ordinal value "four" — see the known-defect tests at the end.
    found = extract_locators("install slab BAY-ONE", registry)

    assert found.kinds == {"bay"}
    assert found.values == {"ordinal": {"one"}}


def test_several_locators_on_one_side_all_extract(registry):
    found = extract_locators("install bay one and bay two", registry)

    assert found.kinds == {"bay"}
    assert found.values == {"ordinal": {"one", "two"}}


def test_a_side_with_kinds_but_no_values_is_not_locator_bearing(registry):
    # The `PARTIAL` transformation produces exactly this: text truncated
    # to a bare kind.
    found = extract_locators("commission balustrade grid", registry)

    assert found.kinds == {"grid"}
    assert found.values == {}
    assert not found.locator_bearing


def test_a_side_with_values_but_no_kinds_is_not_locator_bearing(registry):
    found = extract_locators("poured one and two yesterday", registry)

    assert found.kinds == frozenset()
    assert found.values == {"ordinal": {"one", "two"}}
    assert not found.locator_bearing


def test_text_with_no_locator_vocabulary_extracts_nothing(registry):
    found = extract_locators("catering invoice reconciled", registry)

    assert found.kinds == frozenset()
    assert found.values == {}
    assert not found.locator_bearing


@pytest.mark.parametrize("text", [None, "", "   ", "!!! ???"])
def test_empty_text_extracts_nothing(registry, text):
    found = extract_locators(text, registry)

    assert not found.locator_bearing


# --------------------------------------------------------------------------
# Typographic tolerance, and its limits.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "token, family, value",
    [
        ("alph", "nato", "alpha"),
        ("brav", "nato", "bravo"),
        ("char", "nato", "charlie"),
        ("delt", "nato", "delta"),
        ("thre", "ordinal", "three"),
        ("nort", "compass", "north"),
        ("gree", "colour", "green"),
    ],
)
def test_an_abbreviated_value_resolves(registry, token, family, value):
    # The generator's ABBREVIATE transformation truncates to four
    # characters, so these are the forms real generated text carries.
    found = extract_locators(f"grid {token}", registry)

    assert found.values == {family: {value}}


@pytest.mark.parametrize("token, value", [("bavo", "bravo"), ("alpa", "alpha")])
def test_a_single_character_typo_resolves(registry, token, value):
    # Both tokens are shorter than their canonical term, which is what the
    # asymmetric rule requires. The generator's TYPO transformation deletes
    # a character, so every typo it produces is of this shape.
    found = extract_locators(f"grid {token}", registry)

    assert found.values == {"nato": {value}}


@pytest.mark.parametrize("token", ["alpba", "alpaa", "bravu", "nozth"])
def test_an_equal_length_near_miss_does_not_resolve(registry, token):
    # The cost of the asymmetry, pinned. A substitution or transposition of
    # equal length abstains where a symmetric rule would have matched. The
    # generator never produces one; real text will, and abstention is the
    # safe direction.
    found = extract_locators(f"grid {token}", registry)

    assert found.values == {}


def test_a_damaged_short_token_resolves_to_nothing(registry):
    # "east" is four characters, so a typo leaves three, and the contract
    # requires an exact match below four. The value is simply lost, which
    # makes the side non-locator-bearing: an abstention, not a conflict.
    found = extract_locators("survey duct zone est", registry)

    assert found.kinds == {"zone"}
    assert found.values == {}
    assert not found.locator_bearing


def test_a_damaged_four_character_kind_resolves_to_nothing(registry):
    # "grid" damaged to "gid" is three characters and matches nothing, so
    # the kind is lost and the rule abstains rather than conflicting.
    found = extract_locators("survey tray gid alpha", registry)

    assert found.kinds == frozenset()
    assert not found.locator_bearing


def test_short_canonical_tokens_require_an_exact_match(registry):
    # "bay" is three characters. "bat" must not resolve to it.
    found = extract_locators("install bat one", registry)

    assert found.kinds == frozenset()


def test_the_edit_distance_limit_is_one(registry):
    assert MAX_EDIT_DISTANCE == 1
    assert MIN_FUZZY_LENGTH == 4
    # "alpa" is distance 1 from the longer "alpha" and resolves; "alpb"
    # is distance 2 from it and does not.
    assert extract_locators("grid alpa", registry).values == {
        "nato": {"alpha"}
    }
    assert extract_locators("grid alpb", registry).values == {}


def test_the_resolution_order_is_recorded(registry):
    assert RESOLUTION_ORDER == (
        "exact token match",
        "alias-table lookup",
        "prefix match",
        "edit-distance match",
    )


def test_an_exact_match_beats_a_near_miss(registry):
    # Both "one" and "two" exist. An exact "two" must not resolve to "one"
    # by any later step.
    found = extract_locators("bay two", registry)

    assert found.values == {"ordinal": {"two"}}


# --------------------------------------------------------------------------
# The conflict test. The contract's edge-case table, row by row.
# --------------------------------------------------------------------------


def test_same_family_different_values_conflict(registry):
    result = verdict(
        "install handrail bay one", "install handrail bay four", registry
    )

    assert result.outcome == CONFLICT
    assert result.reason == VALUE_FAMILY_DISJOINT
    assert result.conflicting_families == ("ordinal",)
    assert not result.kind_conflict


def test_different_kinds_same_value_conflict(registry):
    # A bay and a zone are different places, even sharing a value family
    # would not save it — here the kind sets are disjoint.
    result = verdict("pour slab bay one", "pour slab zone north", registry)

    assert result.outcome == CONFLICT
    assert result.kind_conflict
    assert result.reason == KIND_SETS_DISJOINT


def test_identical_locators_agree(registry):
    result = verdict(
        "install handrail bay one", "install handrail bay one", registry
    )

    assert result.outcome == AGREEMENT
    assert result.reason == ""


def test_partial_overlap_is_not_a_conflict(registry):
    # The decision the rule turns on. Statement {one, two} against
    # candidate {one, three}: they share "one", so the comparison is not
    # disjoint. Extra values make it ambiguous about scope, not
    # contradictory about place.
    result = verdict(
        "install bay one and bay two",
        "install bay one and bay three",
        registry,
    )

    assert result.outcome == AGREEMENT
    assert result.conflicting_families == ()


def test_a_single_shared_member_clears_a_comparison(registry):
    result = verdict(
        "install bay one two three", "install bay three", registry
    )

    assert result.outcome == AGREEMENT


def test_a_statement_spanning_two_bays_against_one_of_them_agrees(registry):
    # A statement covering bays one and two, against a schedule activity
    # for bay one, is ordinary reporting. Manufacturing a conflict there
    # would withhold a correct claim because the statement covered more
    # ground than the activity.
    result = verdict(
        "install bay one and bay two", "install bay one", registry
    )

    assert result.outcome == AGREEMENT


@pytest.mark.parametrize(
    "statement, candidate, reason",
    [
        ("install handrail", "install handrail bay one",
         NOT_LOCATOR_BEARING_STATEMENT),
        ("install handrail bay one", "install handrail",
         NOT_LOCATOR_BEARING_CANDIDATE),
        ("install handrail", "install handrail",
         NOT_LOCATOR_BEARING_STATEMENT),
        ("commission balustrade grid", "commission balustrade bay four",
         NOT_LOCATOR_BEARING_STATEMENT),
    ],
)
def test_a_missing_locator_abstains(registry, statement, candidate, reason):
    result = verdict(statement, candidate, registry)

    assert result.outcome == ABSTAINED
    assert result.reason == reason
    assert result.conflicting_families == ()


def test_the_bare_kind_case_abstains_rather_than_conflicting(registry):
    # Recorded in the audit as the rule's measured cost: a reading that
    # admitted bare kinds into the kind-set comparison would find a
    # conflict here, and one such case sits among the inspected split's
    # eleven false strong claims. Abstention is the chosen behaviour
    # because a partial extraction is an uncertainty.
    result = verdict(
        "update for the week commission balustrade grid",
        "commission balustrade bay four",
        registry,
    )

    assert result.outcome == ABSTAINED


def test_an_out_of_lexicon_scheme_abstains(registry):
    # chainage, room numbering and drawing references are reserved as
    # out-of-lexicon schemes, so the rule must abstain on them rather than
    # inventing a conflict from a lexicon gap.
    result = verdict(
        "backfill trench chainage 1200", "backfill trench chainage 1400",
        registry,
    )

    assert result.outcome == ABSTAINED


def test_typographic_variation_is_not_a_conflict(registry):
    result = verdict("survey tray grid alph", "survey tray grid alpha",
                     registry)

    assert result.outcome == AGREEMENT


def test_an_abbreviated_candidate_is_not_a_conflict(registry):
    result = verdict("survey tray grid charlie", "survey tray grid char",
                     registry)

    assert result.outcome == AGREEMENT


def test_a_conflict_in_any_one_family_conflicts(registry):
    # Two families compared; the ordinal one agrees and the compass one is
    # disjoint. The overall verdict is a conflict.
    statement = extract_locators("bay one zone north", registry)
    candidate = extract_locators("bay one zone south", registry)
    result = compare_locators(statement, candidate, registry)

    assert result.outcome == CONFLICT
    assert result.conflicting_families == ("compass",)


def test_conflicting_families_are_reported_in_registry_order(registry):
    statement = extract_locators("bay one zone north block red", registry)
    candidate = extract_locators("bay four zone south block blue", registry)
    result = compare_locators(statement, candidate, registry)

    assert result.outcome == CONFLICT
    # ordinal, compass, colour is the registry's declaration order.
    assert result.conflicting_families == ("ordinal", "compass", "colour")


def test_a_family_only_one_side_mentions_is_not_compared(registry):
    # The statement names a colour, the candidate does not. Only
    # comparisons both sides make count, so the shared ordinal family
    # decides and the colour is ignored.
    statement = extract_locators("bay one block red", registry)
    candidate = extract_locators("bay one", registry)
    result = compare_locators(statement, candidate, registry)

    assert result.outcome == AGREEMENT


# --------------------------------------------------------------------------
# Ambiguity. Every case abstains.
# --------------------------------------------------------------------------


def ambiguous_registry():
    """
    A registry whose two families hold values one edit apart.

    Built here rather than by editing a frozen document: the frozen
    lexicon has no such collision, which the registry's own tests assert.
    """
    lexicon = {
        "schema_version": 1,
        "registry_version": LOCATOR_REGISTRY_VERSION,
        "kinds": [
            {"id": "bay", "canonical": "bay", "description": ""},
            {"id": "zone", "canonical": "zone", "description": ""},
        ],
        "value_families": [
            {"id": "first", "values": [{"id": "alpha", "canonical": "alpha"}]},
            {"id": "second", "values": [{"id": "alpna", "canonical": "alpna"}]},
        ],
        "expected_pairings": [],
    }
    aliases = {
        "schema_version": 1,
        "registry_version": LOCATOR_REGISTRY_VERSION,
        "aliases": [],
    }
    return build_registry(lexicon, aliases)


def test_a_token_matching_two_value_families_abstains():
    # "alpa" is one edit from both "alpha" and "alpna", and shorter than
    # each, so the asymmetric rule admits both and it resolves to neither.
    # The contract abstains rather than choosing.
    registry = ambiguous_registry()
    found = extract_locators("bay alpa", registry)

    assert found.ambiguous
    assert found.values == {}


def test_an_ambiguous_extraction_abstains_the_whole_comparison():
    registry = ambiguous_registry()
    result = verdict("bay alpa", "bay alpha", registry)

    assert result.outcome == ABSTAINED
    assert result.reason == AMBIGUOUS_TOKEN


def test_an_exact_match_wins_over_an_edit_distance_match():
    # "alpha" exists exactly and is one edit from "alpna". The exact match
    # wins by the resolution order, so this is not ambiguous.
    registry = ambiguous_registry()
    found = extract_locators("bay alpha", registry)

    assert not found.ambiguous
    assert found.values == {"first": {"alpha"}}


def test_an_alias_resolves_to_its_target():
    # The frozen registry has no alias, so this needs a built one. It
    # proves the alias step of the resolution order works; it does not
    # register an alias anywhere.
    lexicon = {
        "schema_version": 1,
        "registry_version": LOCATOR_REGISTRY_VERSION,
        "kinds": [{"id": "grid", "canonical": "grid", "description": ""}],
        "value_families": [
            {"id": "nato", "values": [{"id": "alpha", "canonical": "alpha"}]}
        ],
        "expected_pairings": [],
    }
    aliases = {
        "schema_version": 1,
        "registry_version": LOCATOR_REGISTRY_VERSION,
        "aliases": [
            {
                "alias": "a1",
                "target_type": "value",
                "target": "alpha",
                "source": "constructed in a test",
            }
        ],
    }
    registry = build_registry(lexicon, aliases)

    assert extract_locators("grid a1", registry).values == {
        "nato": {"alpha"}
    }
    assert verdict("grid a1", "grid alpha", registry).outcome == AGREEMENT


# --------------------------------------------------------------------------
# Invariants the rule must keep.
# --------------------------------------------------------------------------


def test_the_three_outcomes_are_the_only_ones(registry):
    with pytest.raises(ValueError, match="Unknown locator verdict"):
        LocatorVerdict(
            outcome="something_else",
            statement=extract_locators("bay one", registry),
            candidate=extract_locators("bay one", registry),
            reason="",
            conflicting_families=(),
            kind_conflict=False,
        )


def test_the_verdict_is_symmetric_for_identical_sides(registry):
    first = verdict("bay one", "bay one", registry)
    second = verdict("bay one", "bay one", registry)

    assert first.outcome == second.outcome == AGREEMENT


def test_a_conflict_is_symmetric(registry):
    forward = verdict("bay one", "bay four", registry)
    backward = verdict("bay four", "bay one", registry)

    assert forward.outcome == backward.outcome == CONFLICT


def test_the_rule_reads_no_truth_field_or_score(registry):
    # Structural: the module imports only the registry and RapidFuzz's
    # distance. Nothing from the matcher, the metrics or the generator.
    import ast
    import pathlib

    import app.locator as module

    source = pathlib.Path(module.__file__).read_text(encoding="utf-8")
    imported = {
        name.module
        for name in ast.walk(ast.parse(source))
        if isinstance(name, ast.ImportFrom) and name.module
    }

    assert imported == {"dataclasses", "typing", "rapidfuzz.distance",
                        "app.locator_lexicon"}


def test_the_rule_computes_no_score_and_no_outcome(registry):
    result = verdict("bay one", "bay four", registry)

    for forbidden in ("score", "combined_score", "rank", "outcome_precedence",
                      "escalated", "truth_activity_id"):
        assert not hasattr(result, forbidden)


# --------------------------------------------------------------------------
# The asymmetric edit-distance rule, and what it fixed.
#
# A symmetric edit distance resolved the generated actions `pour` to the
# ordinal `four` and `test` to the compass `west`, injecting a spurious
# value into roughly a fifth of generated text and clearing comparisons
# the rule exists to catch. The contract was amended on 2026-11-14 so that
# a near-miss resolves only where the canonical term is strictly longer.
#
# These tests pin both the fix and its cost, so neither can be undone
# silently.
# --------------------------------------------------------------------------


def test_a_plural_kind_does_not_resolve(registry):
    # The contract's own worked example for the partial-overlap decision is
    # "poured bays one and two" against a schedule activity for bay one.
    # With this lexicon that example never reaches the comparison: prefix
    # matching requires the shorter token to be at least four characters,
    # and "bay" is three, so the plural "bays" resolves to nothing. The
    # side then carries values but no kind and the rule abstains.
    #
    # Abstention is the safe direction, so this loses power rather than
    # inventing a conflict. It is pinned because the contract's example
    # reads as though it were operative.
    found = extract_locators("poured bays one and two", registry)

    assert found.kinds == frozenset()
    assert found.values == {"ordinal": {"one", "two"}}
    assert not found.locator_bearing

    result = verdict("poured bays one and two", "install bay one", registry)

    assert result.outcome == ABSTAINED


@pytest.mark.parametrize(
    "verb, spurious, family",
    [("pour", "four", "ordinal"), ("test", "west", "compass")],
)
def test_a_four_letter_verb_no_longer_collides(
    registry, verb, spurious, family
):
    # Measured, not supposed: of 125 distinct non-locator tokens in the
    # generator's vocabulary, exactly these two resolved to a frozen value
    # under a symmetric edit distance. Both are 4 characters, as are their
    # targets, so the asymmetry excludes both.
    found = extract_locators(f"{verb} handrail bay one", registry)

    assert spurious not in found.values.get(family, frozenset())
    assert found.values == {"ordinal": {"one"}}


def test_the_asymmetry_restores_the_rule_s_catch(registry):
    # The pair the rule exists to catch, with and without the colliding
    # verb. Under the symmetric rule the first of these was an agreement,
    # because "pour" injected the ordinal "four" and the two sides then
    # shared a value.
    with_verb = verdict(
        "pour handrail bay one", "install handrail bay four", registry
    )
    without_verb = verdict(
        "install handrail bay one", "install handrail bay four", registry
    )

    assert with_verb.outcome == CONFLICT
    assert without_verb.outcome == CONFLICT


def test_the_other_colliding_verb_is_also_restored(registry):
    result = verdict(
        "test duct zone north", "inspect duct zone west", registry
    )

    assert result.outcome == CONFLICT
    assert result.conflicting_families == ("compass",)


def test_no_generator_vocabulary_resolves_to_a_locator(registry):
    # The guarantee the amendment buys, asserted over the generator's whole
    # non-locator vocabulary rather than the two tokens that happened to
    # collide. Read from the generator so that adding a word there cannot
    # reintroduce the defect unnoticed.
    import re

    import evaluation.synthetic_dataset as generator
    from app.locator_lexicon import normalize_locator_token

    tokens = set()
    for pool in (
        generator.ACTIONS,
        generator.ELEMENTS,
        generator.OFF_SCHEDULE_PHRASES,
        generator.FILLER_PHRASES,
    ):
        for phrase in pool:
            tokens.update(normalize_locator_token(phrase).split())

    found = {token: extract_locators(token, registry) for token in tokens}
    collisions = {
        token: extraction
        for token, extraction in sorted(found.items())
        if extraction.kinds or extraction.values
    }

    assert collisions == {}, f"non-locator tokens resolved: {collisions}"


def test_the_asymmetry_cannot_invent_a_conflict(registry):
    # It only ever removes resolutions, so a side's value set can only
    # shrink. A smaller set can make a comparison disjoint that previously
    # intersected, which turns a missed conflict into a caught one; it
    # cannot manufacture a conflict where a side carries no locator.
    for statement, candidate in [
        ("pour handrail", "install handrail bay four"),
        ("pour handrail bay one", "install handrail bay one"),
        ("test duct zone north", "inspect duct zone north"),
    ]:
        assert verdict(statement, candidate, registry).outcome != CONFLICT
