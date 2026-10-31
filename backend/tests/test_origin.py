"""
Tests for the computed origin state.

Pure, so no database: the five-step precedence is exercised branch by
branch, including the orderings that the first draft of the rule got wrong.

Two properties get their own tests because the contract rests on them: a
source conflict cannot be overridden by a confirmation, and a confirmation
works where the project has no identifier to compare against.
"""

import pytest

from app.matching import matching_text
from app.origin import (
    ASSERTION_BASES,
    CONFLICT,
    HUMAN_CONFIRMATION,
    HUMAN_REJECTION,
    IDENTIFIER_NOT_COMPARABLE,
    NO_ORIGIN_EVIDENCE,
    ORIGIN_STATES,
    REVIEWER_REJECTED_ORIGIN,
    SOURCE_IDENTIFIER,
    SOURCE_NAMES_ANOTHER_PROJECT,
    UNVERIFIED,
    VERIFIED,
    AssertionRecord,
    OriginError,
    compute_origin_state,
    effective_assertion,
    normalize_identifier,
)


def confirmation(sequence=1):
    return AssertionRecord(sequence=sequence, basis=HUMAN_CONFIRMATION)


def rejection(sequence=1):
    return AssertionRecord(sequence=sequence, basis=HUMAN_REJECTION)


class TestVocabulary:
    def test_states_are_the_contract_states(self):
        assert set(ORIGIN_STATES) == {VERIFIED, UNVERIFIED, CONFLICT}

    def test_bases_are_the_contract_bases(self):
        assert ASSERTION_BASES == (HUMAN_CONFIRMATION, HUMAN_REJECTION)


class TestNormalization:
    @pytest.mark.parametrize(
        "value, expected",
        [
            ("P-1", "p-1"),
            ("  P-1  ", "p-1"),
            ("p-1", "p-1"),
            ("P-1\t", "p-1"),
            (None, ""),
            ("", ""),
            ("   ", ""),
        ],
    )
    def test_trims_and_casefolds(self, value, expected):
        assert normalize_identifier(value) == expected

    def test_agrees_with_the_matchers_own_normalization(self):
        """
        The duplication is deliberate; this test is what keeps it honest.

        `app.origin` must not import from `app.matching`, because origin
        may never depend on the matcher. The two normalizations must still
        agree, so they are compared here on values that exercise case,
        whitespace and punctuation.
        """
        from app.matching import _normalized_identifier

        for value in (
            "P-1",
            "  P-1  ",
            "p-1",
            "ACT-001",
            "act 001",
            "",
            None,
            "\tX\n",
            "Mixed-Case-ID",
        ):
            assert normalize_identifier(value) == _normalized_identifier(
                value
            )

    def test_origin_does_not_import_the_matcher(self):
        # Structural: the gate exists because similarity cannot establish
        # origin, so this module must not reach for the matcher at all.
        # Checked over the real import statements, not the source text,
        # which mentions the rule in prose.
        import ast
        import inspect as inspect_module

        import app.origin

        tree = ast.parse(inspect_module.getsource(app.origin))
        imported: list[str] = []

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported += [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported.append(node.module or "")

        assert imported
        assert not [name for name in imported if "matching" in name]
        assert not [name for name in imported if name.startswith("app.")]


class TestAssertionRecord:
    def test_sequence_starts_at_one(self):
        with pytest.raises(OriginError):
            AssertionRecord(sequence=0, basis=HUMAN_CONFIRMATION)

    def test_unknown_basis_is_refused(self):
        with pytest.raises(OriginError):
            AssertionRecord(sequence=1, basis="approved")


class TestEffectiveAssertion:
    def test_no_assertions(self):
        assert effective_assertion([]) is None

    def test_single_assertion(self):
        only = confirmation()

        assert effective_assertion([only]) is only

    def test_highest_sequence_wins_regardless_of_input_order(self):
        first = confirmation(1)
        second = rejection(2)
        third = confirmation(3)

        assert effective_assertion([first, second, third]) is third
        assert effective_assertion([third, first, second]) is third

    def test_duplicate_sequence_is_refused(self):
        with pytest.raises(OriginError):
            effective_assertion([confirmation(1), rejection(1)])


class TestPrecedence:
    """The five steps, in order, each reached on its own terms."""

    def test_step_one_comparable_and_different_is_conflict(self):
        state = compute_origin_state("P-2", "P-1")

        assert state.state == CONFLICT
        assert state.basis == SOURCE_IDENTIFIER
        assert state.reason == SOURCE_NAMES_ANOTHER_PROJECT
        assert state.verified is False

    def test_step_two_comparable_and_equal_is_verified(self):
        state = compute_origin_state("P-1", "P-1")

        assert state.state == VERIFIED
        assert state.basis == SOURCE_IDENTIFIER
        assert state.verified is True

    def test_step_two_ignores_case_and_surrounding_whitespace(self):
        state = compute_origin_state("  p-1  ", "P-1")

        assert state.state == VERIFIED
        assert state.basis == SOURCE_IDENTIFIER

    def test_step_three_confirmation_without_identifier_is_verified(self):
        state = compute_origin_state(None, "P-1", [confirmation()])

        assert state.state == VERIFIED
        assert state.basis == HUMAN_CONFIRMATION
        assert state.reason == HUMAN_CONFIRMATION

    def test_step_three_rejection_is_conflict(self):
        state = compute_origin_state(None, "P-1", [rejection()])

        assert state.state == CONFLICT
        assert state.basis == HUMAN_REJECTION
        assert state.reason == REVIEWER_REJECTED_ORIGIN

    def test_step_four_uncomparable_identifier_is_unverified(self):
        state = compute_origin_state("P-1", None)

        assert state.state == UNVERIFIED
        assert state.basis is None
        assert state.reason == IDENTIFIER_NOT_COMPARABLE

    def test_step_five_no_evidence_is_unverified(self):
        state = compute_origin_state(None, None)

        assert state.state == UNVERIFIED
        assert state.basis is None
        assert state.reason == NO_ORIGIN_EVIDENCE

    def test_step_five_covers_a_project_identifier_with_no_report_one(self):
        # The project has a code; the report named nothing. There is
        # nothing to compare, and nobody has asserted anything.
        state = compute_origin_state(None, "P-1")

        assert state.state == UNVERIFIED
        assert state.reason == NO_ORIGIN_EVIDENCE

    @pytest.mark.parametrize("blank", ["", "   ", "\t"])
    def test_blank_identifiers_count_as_absent(self, blank):
        assert compute_origin_state(blank, "P-1").reason == (
            NO_ORIGIN_EVIDENCE
        )
        assert compute_origin_state("P-1", blank).reason == (
            IDENTIFIER_NOT_COMPARABLE
        )


class TestSourceEvidenceOutranksAssertions:
    """Comparable source evidence always precedes a human assertion."""

    def test_a_confirmation_cannot_override_a_source_conflict(self):
        state = compute_origin_state("P-2", "P-1", [confirmation()])

        assert state.state == CONFLICT
        assert state.reason == SOURCE_NAMES_ANOTHER_PROJECT

    def test_the_assertion_against_a_conflict_is_reported(self):
        state = compute_origin_state("P-2", "P-1", [confirmation()])

        assert state.assertion_against_source_conflict is True

    def test_the_indicator_is_absent_without_an_assertion(self):
        state = compute_origin_state("P-2", "P-1")

        assert state.assertion_against_source_conflict is False

    def test_the_indicator_never_appears_on_a_verified_state(self):
        state = compute_origin_state("P-1", "P-1", [confirmation()])

        assert state.state == VERIFIED
        assert state.assertion_against_source_conflict is False

    def test_a_rejection_cannot_override_matching_source_evidence(self):
        # Step 2 precedes step 3, so a reviewer cannot reject a report the
        # source identifies as belonging here. Blocking it is a correction
        # question, not a state question.
        state = compute_origin_state("P-1", "P-1", [rejection()])

        assert state.state == VERIFIED
        assert state.basis == SOURCE_IDENTIFIER


class TestConfirmationWorksWithoutAComparableIdentifier:
    """
    The case the first draft of the rule got wrong.

    A report naming a code in a project that has none was permanently
    unverified, because every identifier-supplied case was consumed before
    the assertion was consulted.
    """

    def test_confirmation_verifies_a_report_with_an_uncomparable_id(self):
        state = compute_origin_state("P-1", None, [confirmation()])

        assert state.state == VERIFIED
        assert state.basis == HUMAN_CONFIRMATION

    def test_rejection_conflicts_a_report_with_an_uncomparable_id(self):
        state = compute_origin_state("P-1", None, [rejection()])

        assert state.state == CONFLICT
        assert state.reason == REVIEWER_REJECTED_ORIGIN

    def test_without_an_assertion_it_stays_unverified(self):
        state = compute_origin_state("P-1", None)

        assert state.state == UNVERIFIED
        assert state.reason == IDENTIFIER_NOT_COMPARABLE


class TestCorrectionHistory:
    def test_the_latest_assertion_decides(self):
        state = compute_origin_state(
            None, "P-1", [confirmation(1), rejection(2)]
        )

        assert state.state == CONFLICT
        assert state.reason == REVIEWER_REJECTED_ORIGIN

    def test_a_correction_can_itself_be_corrected(self):
        state = compute_origin_state(
            None, "P-1", [confirmation(1), rejection(2), confirmation(3)]
        )

        assert state.state == VERIFIED
        assert state.basis == HUMAN_CONFIRMATION

    def test_history_order_does_not_matter(self):
        history = [rejection(2), confirmation(3), confirmation(1)]

        assert compute_origin_state(None, "P-1", history).state == VERIFIED


class TestDeterminism:
    def test_the_same_evidence_always_yields_the_same_state(self):
        for _ in range(3):
            assert compute_origin_state(
                "P-1", "P-1", [confirmation()]
            ) == compute_origin_state("P-1", "P-1", [confirmation()])

    def test_state_is_a_value_and_carries_no_similarity_evidence(self):
        state = compute_origin_state("P-1", "P-1")
        fields = set(vars(state))

        # Nothing derived from the matcher may appear on an origin state.
        assert fields == {
            "state",
            "basis",
            "reason",
            "assertion_against_source_conflict",
        }

    def test_activity_text_plays_no_part(self):
        # A sanity check on the separation: identical activity-like text
        # cannot change an origin state, because it is never read.
        normalized = matching_text("install roof membrane")

        assert normalized
        assert compute_origin_state(None, None).state == UNVERIFIED
