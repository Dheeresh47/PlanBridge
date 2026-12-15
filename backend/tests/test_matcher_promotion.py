"""
`planbridge-matcher-4` is the default, and behaves as it was evaluated.

The default path must apply the locator rule the version declares, and the
evaluation rounds that started from matcher-1 must keep doing so.
"""

from uuid import UUID

from app.matching import CandidateActivity, score_candidates
from app.matching_config import (
    MATCHER_VERSION_1,
    MATCHER_VERSION_4,
    config_fingerprint,
    current_matcher_config,
    get_matcher_config,
)
from app.matching_routing import LOCATOR_CONFLICT, SINGLE_STRONG_CANDIDATE, route
from evaluation.development_search import grid_configurations

BAY_FOUR = CandidateActivity(UUID(int=1), "A-1", "Install handrail bay four")


def test_new_matching_runs_use_matcher_4():
    assert current_matcher_config() is get_matcher_config(MATCHER_VERSION_4)


def test_the_default_path_withholds_a_strong_claim_on_a_locator_conflict():
    result = score_candidates("Install handrail bay one", [BAY_FOUR])
    decision = route(result)

    assert result.locator is not None and result.locator.conflicted
    assert result.top_score >= current_matcher_config().accept_floor
    assert decision.has_reason(LOCATOR_CONFLICT)
    assert decision.outcome != SINGLE_STRONG_CANDIDATE


def test_the_default_path_allows_a_strong_claim_where_locators_agree():
    result = score_candidates("Install handrail bay four", [BAY_FOUR])

    assert route(result).outcome == SINGLE_STRONG_CANDIDATE


def test_a_version_without_a_registry_still_applies_no_locator_rule():
    result = score_candidates(
        "Install handrail bay one",
        [BAY_FOUR],
        config=get_matcher_config(MATCHER_VERSION_1),
    )

    assert result.locator is None


def test_the_first_round_grid_still_starts_from_matcher_1():
    base = get_matcher_config(MATCHER_VERSION_1)

    assert [config_fingerprint(c) for c in grid_configurations()] == [
        config_fingerprint(c) for c in grid_configurations(base)
    ]
