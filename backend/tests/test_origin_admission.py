"""
Tests for the origin gate's admission decision.

Pure, so no database. The load-bearing properties are that the decision is
total over every origin state, that only `verified` permits candidates, and
that the gate's outcomes stay out of the activity-routing precedence.
"""

import pytest

from app.matching_routing import (
    INFORMATIONAL_REASONS,
    OUTCOME_PRECEDENCE,
    REASON_ORDER,
)
from app.origin import (
    CONFLICT,
    HUMAN_CONFIRMATION,
    HUMAN_REJECTION,
    ORIGIN_STATES,
    UNVERIFIED,
    VERIFIED,
    AssertionRecord,
    OriginState,
    compute_origin_state,
)
from app.origin_admission import (
    ADMITTED,
    GATE_OUTCOMES,
    ORIGIN_CONFLICT,
    ORIGIN_UNVERIFIED,
    AdmissionDecision,
    OriginAdmissionError,
    admit,
)


class TestSeparationFromRouting:
    """The gate is a stage, not a routing reason."""

    def test_gate_outcomes_are_not_routing_outcomes(self):
        assert not set(GATE_OUTCOMES) & set(OUTCOME_PRECEDENCE)

    def test_gate_outcomes_are_not_routing_reasons(self):
        assert not set(GATE_OUTCOMES) & set(REASON_ORDER)
        assert not set(GATE_OUTCOMES) & set(INFORMATIONAL_REASONS)

    def test_the_routing_precedence_is_untouched(self):
        # Pinned so adding a gate outcome to it fails here.
        assert OUTCOME_PRECEDENCE == (
            "no_candidates",
            "insufficient_text",
            "identifier_conflict",
            "identifier_not_found",
            "low_confidence",
            "ambiguous",
            "single_strong_candidate",
        )

    def test_admission_does_not_import_the_matcher(self):
        import ast
        import inspect

        import app.origin_admission

        tree = ast.parse(inspect.getsource(app.origin_admission))
        modules: list[str] = []

        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                modules.append(node.module or "")
            elif isinstance(node, ast.Import):
                modules += [alias.name for alias in node.names]

        assert "app.origin" in modules
        assert not [name for name in modules if "matching" in name]


class TestAdmission:
    def test_verified_is_admitted(self):
        decision = admit(compute_origin_state("P-1", "P-1"))

        assert decision.outcome == ADMITTED
        assert decision.admitted is True
        assert decision.held_for_origin_review is False
        assert decision.blocked is False

    def test_unverified_is_held_for_origin_review(self):
        decision = admit(compute_origin_state(None, None))

        assert decision.outcome == ORIGIN_UNVERIFIED
        assert decision.admitted is False
        assert decision.held_for_origin_review is True
        assert decision.blocked is False

    def test_a_source_conflict_is_blocked(self):
        decision = admit(compute_origin_state("P-2", "P-1"))

        assert decision.outcome == ORIGIN_CONFLICT
        assert decision.blocked is True
        assert decision.admitted is False

    def test_a_rejected_origin_is_blocked(self):
        decision = admit(
            compute_origin_state(
                None, "P-1", [AssertionRecord(1, HUMAN_REJECTION)]
            )
        )

        assert decision.outcome == ORIGIN_CONFLICT

    def test_a_confirmed_origin_is_admitted(self):
        decision = admit(
            compute_origin_state(
                "P-1", None, [AssertionRecord(1, HUMAN_CONFIRMATION)]
            )
        )

        assert decision.outcome == ADMITTED

    def test_the_decision_carries_the_state_it_was_taken_from(self):
        state = compute_origin_state("P-1", "P-1")

        assert admit(state).origin is state

    def test_every_origin_state_maps_to_exactly_one_outcome(self):
        outcomes = set()

        for state in ORIGIN_STATES:
            decision = admit(
                OriginState(state=state, basis=None, reason="probe")
            )
            outcomes.add(decision.outcome)

        assert outcomes == set(GATE_OUTCOMES)

    def test_an_unknown_state_is_an_error_not_an_admission(self):
        # The gate must never fall through to admitting a report.
        with pytest.raises(OriginAdmissionError):
            admit(
                OriginState(state="something_else", basis=None, reason="x")
            )

    def test_the_decision_is_deterministic(self):
        state = compute_origin_state("P-1", "P-1")

        assert admit(state) == admit(state)


class TestCandidatesWithheld:
    """
    Candidates are permitted only for a verified origin.

    Withholding them is part of the gate: a ranked list shown while asking
    which project a report belongs to invites the reviewer to answer from
    similarity, and that answer would be recorded as independent human
    confirmation.
    """

    @pytest.mark.parametrize(
        "reported, project, expected",
        [
            ("P-1", "P-1", True),
            (None, None, False),
            ("P-1", None, False),
            ("P-2", "P-1", False),
        ],
    )
    def test_candidates_permitted_only_when_admitted(
        self, reported, project, expected
    ):
        decision = admit(compute_origin_state(reported, project))

        assert decision.candidates_permitted is expected
        assert decision.candidates_permitted is decision.admitted

    def test_a_blocked_decision_never_permits_candidates(self):
        for state in (UNVERIFIED, CONFLICT):
            decision = admit(
                OriginState(state=state, basis=None, reason="probe")
            )

            assert decision.candidates_permitted is False

    def test_the_decision_carries_no_activity_evidence(self):
        decision = admit(compute_origin_state("P-1", "P-1"))

        assert set(vars(decision)) == {"outcome", "origin"}
        assert not hasattr(decision, "candidates")
        assert not hasattr(decision, "scored")


class TestDecisionType:
    def test_it_is_immutable(self):
        decision = admit(compute_origin_state("P-1", "P-1"))

        with pytest.raises(Exception):
            decision.outcome = ORIGIN_CONFLICT

    def test_it_is_comparable_by_value(self):
        state = compute_origin_state("P-1", "P-1")

        assert AdmissionDecision(
            outcome=ADMITTED, origin=state
        ) == AdmissionDecision(outcome=ADMITTED, origin=state)
