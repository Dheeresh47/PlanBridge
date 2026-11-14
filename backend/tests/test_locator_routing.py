"""
Tests for step 3b: the locator verdict reaching routing, the matcher
version that records the lexicon, and the explanation it produces.

The rule itself is tested in `test_locator.py`. What is tested here is
that the verdict is computed in the one assembly path, that routing acts
on it exactly as the contract's resolution says, that it changes no score
or rank, and that the rule cannot be applied under a matcher version which
does not record the lexicon it read.
"""

from uuid import uuid4

import pytest

from app.locator_lexicon import (
    LOCATOR_REGISTRY_FINGERPRINT,
    LOCATOR_REGISTRY_VERSION,
    build_registry,
    locator_registry,
)
from app.matching import CandidateActivity, assemble_result, matching_text
from app.matching_config import (
    MATCHER_CONFIGS,
    MATCHER_LOCATOR_REGISTRIES,
    MATCHER_VERSION_1,
    MATCHER_VERSION_2,
    MATCHER_VERSION_3,
    UnknownMatcherVersion,
    config_fingerprint,
    get_matcher_config,
    locator_registry_for,
)
from app.matching_explanations import explain_result
from app.matching_routing import (
    AMBIGUOUS,
    BLOCKING_REASONS,
    IDENTIFIER_CONFLICT,
    IDENTIFIER_NOT_FOUND,
    INFORMATIONAL_REASONS,
    INSUFFICIENT_TEXT,
    LOCATOR_CONFLICT,
    LOW_CONFIDENCE,
    NO_CANDIDATES,
    OUTCOME_PRECEDENCE,
    REASON_ORDER,
    SINGLE_STRONG_CANDIDATE,
    route,
)


@pytest.fixture(scope="module")
def registry():
    return locator_registry()


@pytest.fixture(scope="module")
def config():
    return get_matcher_config(MATCHER_VERSION_3)


def activity(name: str, external_id: str = "A-1") -> CandidateActivity:
    return CandidateActivity(
        activity_id=uuid4(), external_id=external_id, name=name
    )


def assemble(
    statement: str,
    candidates: list[CandidateActivity],
    scores: list[float],
    config,
    registry=None,
    named_activity=None,
    identifier_supplied=False,
):
    """Assemble with component scores supplied directly."""
    return assemble_result(
        matching_text(statement),
        candidates,
        scores,
        scores,
        named_activity=named_activity,
        identifier_supplied=identifier_supplied,
        config=config,
        statement=statement if registry is not None else None,
        registry=registry,
    )


# --------------------------------------------------------------------------
# The reason vocabulary.
# --------------------------------------------------------------------------


def test_the_locator_conflict_reason_can_be_recorded():
    # Before this step a reason in neither the outcome precedence nor the
    # informational tuple was silently dropped, because the reason list is
    # built from REASON_ORDER.
    assert LOCATOR_CONFLICT in REASON_ORDER


def test_the_locator_conflict_reason_is_never_an_outcome():
    assert LOCATOR_CONFLICT not in OUTCOME_PRECEDENCE


def test_the_locator_conflict_reason_is_not_informational():
    # It must not be appended to INFORMATIONAL_REASONS: that tuple is
    # documented as identifier evidence, and the router uses membership in
    # it as a test on the identifier state.
    assert LOCATOR_CONFLICT not in INFORMATIONAL_REASONS
    assert LOCATOR_CONFLICT in BLOCKING_REASONS


def test_the_reason_order_is_outcomes_then_blocking_then_informational():
    assert REASON_ORDER == (
        OUTCOME_PRECEDENCE + BLOCKING_REASONS + INFORMATIONAL_REASONS
    )


def test_the_outcome_vocabulary_is_unchanged():
    # The resolution adds no outcome and changes no precedence.
    assert OUTCOME_PRECEDENCE == (
        NO_CANDIDATES,
        INSUFFICIENT_TEXT,
        IDENTIFIER_CONFLICT,
        IDENTIFIER_NOT_FOUND,
        LOW_CONFIDENCE,
        AMBIGUOUS,
        SINGLE_STRONG_CANDIDATE,
    )


# --------------------------------------------------------------------------
# Routing on the verdict.
# --------------------------------------------------------------------------


def test_a_conflict_withholds_the_strong_claim(registry, config):
    result = assemble(
        "install handrail bay one",
        [activity("install handrail bay four")],
        [1.0],
        config,
        registry,
    )
    decision = route(result, config)

    assert result.locator.conflicted
    assert decision.outcome == LOW_CONFIDENCE
    assert decision.has_reason(LOCATOR_CONFLICT)
    assert decision.escalated


def test_agreement_leaves_the_strong_claim(registry, config):
    result = assemble(
        "install handrail bay four",
        [activity("install handrail bay four")],
        [1.0],
        config,
        registry,
    )
    decision = route(result, config)

    assert result.locator.agreed
    assert decision.outcome == SINGLE_STRONG_CANDIDATE
    assert not decision.has_reason(LOCATOR_CONFLICT)


def test_abstention_leaves_the_strong_claim(registry, config):
    # No locator on the statement, so the rule abstains and the outcome is
    # whatever it would have been. Absence of evidence is not disagreement.
    result = assemble(
        "install handrail",
        [activity("install handrail bay four")],
        [1.0],
        config,
        registry,
    )
    decision = route(result, config)

    assert result.locator.abstained
    assert decision.outcome == SINGLE_STRONG_CANDIDATE


def test_without_a_registry_the_rule_does_not_apply(registry):
    # The same event under a version that records no lexicon. This is what
    # keeps the recorded ungated and first-gated rounds reproducible.
    unaware = get_matcher_config(MATCHER_VERSION_1)
    result = assemble(
        "install handrail bay one",
        [activity("install handrail bay four")],
        [1.0],
        unaware,
    )
    decision = route(result, unaware)

    assert result.locator is None
    assert decision.outcome == SINGLE_STRONG_CANDIDATE
    assert not decision.has_reason(LOCATOR_CONFLICT)


def test_the_rule_is_what_changes_the_outcome(registry, config):
    # The pair of runs that isolates the rule: identical inputs, one with
    # the registry and one without. Nothing else differs.
    unaware = get_matcher_config(MATCHER_VERSION_1)
    candidates = [activity("install handrail bay four")]

    with_rule = assemble(
        "install handrail bay one", candidates, [1.0], config, registry
    )
    without_rule = assemble(
        "install handrail bay one", candidates, [1.0], unaware
    )

    assert route(with_rule, config).outcome == LOW_CONFIDENCE
    assert route(without_rule, unaware).outcome == SINGLE_STRONG_CANDIDATE


# --------------------------------------------------------------------------
# The rule changes no score, rank or stored position.
# --------------------------------------------------------------------------


def test_the_verdict_changes_no_score_or_ranking(registry, config):
    candidates = [
        activity("install handrail bay four", "A-1"),
        activity("install handrail bay two", "A-2"),
    ]
    scores = [0.9, 0.8]
    unaware = get_matcher_config(MATCHER_VERSION_1)

    with_rule = assemble(
        "install handrail bay one", candidates, scores, config, registry
    )
    without_rule = assemble(
        "install handrail bay one", candidates, scores, unaware
    )

    assert with_rule.scored == without_rule.scored
    assert with_rule.stored == without_rule.stored
    assert with_rule.top_score == without_rule.top_score
    assert with_rule.margin == without_rule.margin
    assert with_rule.identifier_state == without_rule.identifier_state


def test_a_blocked_candidate_keeps_its_place_in_the_stored_list(
    registry, config
):
    candidates = [activity("install handrail bay four")]
    result = assemble(
        "install handrail bay one", candidates, [0.95], config, registry
    )

    assert len(result.stored) == 1
    assert result.stored[0].combined_score == pytest.approx(0.95)
    assert result.stored[0].scored_position == 1


# --------------------------------------------------------------------------
# Interaction with the precedence. The reason survives being outranked.
# --------------------------------------------------------------------------


def test_the_reason_survives_an_identifier_conflict(registry, config):
    # The contract: a locator conflict never displaces a higher-precedence
    # outcome, and the reason survives in the reason list in that case.
    leader = activity("install handrail bay four", "A-1")
    named = activity("install handrail bay two", "A-2")
    result = assemble(
        "install handrail bay one",
        [leader, named],
        [0.9, 0.8],
        config,
        registry,
        named_activity=named,
        identifier_supplied=True,
    )
    decision = route(result, config)

    assert decision.outcome == IDENTIFIER_CONFLICT
    assert decision.has_reason(LOCATOR_CONFLICT)
    assert not decision.has_reason(LOW_CONFIDENCE)


def test_the_reason_survives_a_not_found_identifier(registry, config):
    result = assemble(
        "install handrail bay one",
        [activity("install handrail bay four")],
        [0.9],
        config,
        registry,
        named_activity=None,
        identifier_supplied=True,
    )
    decision = route(result, config)

    assert decision.outcome == IDENTIFIER_NOT_FOUND
    assert decision.has_reason(LOCATOR_CONFLICT)


def test_a_score_based_low_confidence_also_records_the_reason(
    registry, config
):
    # Below the accept floor, so low_confidence applies on the score. The
    # locator reason is recorded alongside, which is what distinguishes the
    # two situations the overloaded outcome now carries.
    result = assemble(
        "install handrail bay one",
        [activity("install handrail bay four")],
        [0.40],
        config,
        registry,
    )
    decision = route(result, config)

    assert decision.outcome == LOW_CONFIDENCE
    assert decision.has_reason(LOCATOR_CONFLICT)


def test_an_ambiguous_event_keeps_its_outcome(registry, config):
    # The rule is a precondition on the strong claim alone. Ambiguity sits
    # below low_confidence in the precedence and is not displaced, and
    # low_confidence must not be added on its account.
    candidates = [
        activity("install handrail bay four", "A-1"),
        activity("install handrail bay two", "A-2"),
    ]
    result = assemble(
        "install handrail bay one", candidates, [0.90, 0.88], config, registry
    )
    decision = route(result, config)

    assert decision.outcome == AMBIGUOUS
    assert decision.has_reason(LOCATOR_CONFLICT)
    assert not decision.has_reason(LOW_CONFIDENCE)


def test_no_verdict_is_computed_without_a_leader(registry, config):
    # Nothing to compare against, so the rule is not consulted. That is a
    # fourth state, distinct from an abstention.
    empty = assemble("install handrail bay one", [], [], config, registry)

    assert empty.locator is None
    assert route(empty, config).outcome == NO_CANDIDATES


def test_no_verdict_is_computed_for_textless_input(registry, config):
    result = assemble("   ", [activity("install handrail bay four")], [1.0],
                      config, registry)

    assert result.locator is None
    assert route(result, config).outcome == INSUFFICIENT_TEXT


# --------------------------------------------------------------------------
# The matcher version records the lexicon, and nothing historical moved.
# --------------------------------------------------------------------------


def test_the_new_version_is_registered():
    assert MATCHER_VERSION_3 in MATCHER_CONFIGS
    assert get_matcher_config(MATCHER_VERSION_3).provisional


def test_the_new_version_records_the_frozen_registry():
    assert locator_registry_for(MATCHER_VERSION_3) == (
        LOCATOR_REGISTRY_VERSION,
        LOCATOR_REGISTRY_FINGERPRINT,
    )


def test_the_earlier_versions_record_no_registry():
    assert locator_registry_for(MATCHER_VERSION_1) is None
    assert locator_registry_for(MATCHER_VERSION_2) is None


def test_an_unknown_version_has_no_registry_answer():
    with pytest.raises(UnknownMatcherVersion):
        locator_registry_for("planbridge-matcher-does-not-exist")


def test_the_frozen_configuration_fingerprint_is_unmoved():
    # The reason the registry lives beside MatcherConfig rather than inside
    # it. config_fingerprint digests every field, so a new field would have
    # changed this value — which names the configuration the recorded
    # held-out failure ran under and is pinned by three test modules.
    assert config_fingerprint(get_matcher_config(MATCHER_VERSION_2)) == (
        "3531abb9325096c53ecb28212167e16ffda93ca6474cba96d1a74f58e4d27806"
    )


def test_the_provisional_configuration_fingerprint_is_unmoved():
    assert config_fingerprint(get_matcher_config(MATCHER_VERSION_1)) == (
        "7870b9c57574056f04af267ddc2f3df82084eac37cbb6e53765bafe373b75760"
    )


def test_the_new_version_changes_no_threshold():
    # It is a behavioural version, not a parameter choice. The searched
    # dimensions are re-derived by the gated search.
    third = get_matcher_config(MATCHER_VERSION_3)
    first = get_matcher_config(MATCHER_VERSION_1)

    assert third.fuzzy_weight == first.fuzzy_weight
    assert third.tfidf_weight == first.tfidf_weight
    assert third.candidate_floor == first.candidate_floor
    assert third.accept_floor == first.accept_floor
    assert third.margin == first.margin
    assert third.stored_candidates == first.stored_candidates


def test_the_registry_mapping_is_append_only_in_shape():
    # Every key is a registered version, and every value names the frozen
    # registry. A mapping entry for an unregistered version would make the
    # guard in assembly unreachable.
    for version, declared in MATCHER_LOCATOR_REGISTRIES.items():
        assert version in MATCHER_CONFIGS
        assert declared == (
            LOCATOR_REGISTRY_VERSION,
            LOCATOR_REGISTRY_FINGERPRINT,
        )


# --------------------------------------------------------------------------
# The guard: the rule is a property of the version, not of the caller.
# --------------------------------------------------------------------------


def test_a_version_declaring_a_registry_refuses_to_run_without_one(config):
    with pytest.raises(ValueError, match="so assembly needs that registry"):
        assemble_result(
            matching_text("install handrail bay one"),
            [activity("install handrail bay four")],
            [1.0],
            [1.0],
            named_activity=None,
            identifier_supplied=False,
            config=config,
        )


def test_a_version_declaring_no_registry_refuses_to_be_given_one(registry):
    unaware = get_matcher_config(MATCHER_VERSION_1)

    with pytest.raises(ValueError, match="declares no locator"):
        assemble_result(
            matching_text("install handrail bay one"),
            [activity("install handrail bay four")],
            [1.0],
            [1.0],
            named_activity=None,
            identifier_supplied=False,
            config=unaware,
            statement="install handrail bay one",
            registry=registry,
        )


def test_the_wrong_registry_is_refused(config):
    # Same declared version, different content, so a different fingerprint.
    other = build_registry(
        {
            "schema_version": 1,
            "registry_version": LOCATOR_REGISTRY_VERSION,
            "kinds": [
                {"id": "bay", "canonical": "bay", "description": ""}
            ],
            "value_families": [
                {
                    "id": "ordinal",
                    "values": [{"id": "one", "canonical": "one"}],
                }
            ],
            "expected_pairings": [],
        },
        {
            "schema_version": 1,
            "registry_version": LOCATOR_REGISTRY_VERSION,
            "aliases": [],
        },
    )

    assert other.fingerprint != LOCATOR_REGISTRY_FINGERPRINT

    with pytest.raises(ValueError, match="was defined against"):
        assemble_result(
            matching_text("install handrail bay one"),
            [activity("install handrail bay four")],
            [1.0],
            [1.0],
            named_activity=None,
            identifier_supplied=False,
            config=config,
            statement="install handrail bay one",
            registry=other,
        )


def test_a_statement_without_a_registry_is_refused(config):
    with pytest.raises(ValueError, match="needs both the statement"):
        assemble_result(
            matching_text("install handrail bay one"),
            [activity("install handrail bay four")],
            [1.0],
            [1.0],
            named_activity=None,
            identifier_supplied=False,
            config=get_matcher_config(MATCHER_VERSION_1),
            statement="install handrail bay one",
        )


def test_an_unregistered_version_may_be_given_a_registry(registry, config):
    # Grid candidates carry versions that are not in the registry, which is
    # how the search evaluates the rule before any configuration is frozen.
    import dataclasses

    candidate = dataclasses.replace(
        config, version="development-grid/f0.50/a0.55/m0.10/c0.15"
    )
    result = assemble(
        "install handrail bay one",
        [activity("install handrail bay four")],
        [1.0],
        candidate,
        registry,
    )

    assert result.locator.conflicted


# --------------------------------------------------------------------------
# The explanation.
# --------------------------------------------------------------------------


def test_the_explanation_names_the_disagreeing_family(registry, config):
    result = assemble(
        "install handrail bay one",
        [activity("install handrail bay four")],
        [1.0],
        config,
        registry,
    )
    prose = explain_result(result, route(result, config), config)

    assert "ordinal" in prose
    assert "no strong claim is made" in prose
    assert "The score is unchanged." in prose


def test_the_explanation_names_differing_kinds(registry, config):
    result = assemble(
        "pour slab zone north",
        [activity("pour slab bay north")],
        [1.0],
        config,
        registry,
    )
    prose = explain_result(result, route(result, config), config)

    assert "different kinds of location" in prose
    assert "zone against bay" in prose


def test_the_explanation_does_not_doubt_the_score(registry, config):
    # A locator-blocked event may carry a high score. The explanation must
    # not describe the score as low, weak or uncertain.
    result = assemble(
        "install handrail bay one",
        [activity("install handrail bay four")],
        [1.0],
        config,
        registry,
    )
    prose = explain_result(result, route(result, config), config).lower()

    assert "1.00000" in prose
    for forbidden in ("low score", "weak", "uncertain", "unlikely",
                      "probably"):
        assert forbidden not in prose


def test_the_explanation_is_silent_without_a_conflict(registry, config):
    result = assemble(
        "install handrail bay four",
        [activity("install handrail bay four")],
        [1.0],
        config,
        registry,
    )
    prose = explain_result(result, route(result, config), config)

    assert "locator" not in prose.lower()
