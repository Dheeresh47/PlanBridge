"""
Tests for the pure permitted-update rules (contract section 7).

No database, no session, no fixtures from conftest: every test calls the
rules with plain values, so these run in the unit tier.
"""

import ast
import copy
import itertools
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from app import approval_rules as rules
from app.approval_rules import (
    ApprovalPlan,
    Evidence,
    FieldWrite,
    Refusal,
    Regression,
    StoredState,
    audit_states,
    compute_regressions,
    evaluate_approval,
    is_valid_acknowledgement,
    progress_text,
    selection_record,
)
from tests.acknowledgement_cases import (
    MALFORMED_ACKNOWLEDGEMENTS,
    PROGRESS,
    SERVICE_STRICTER_REASONS,
    STATUS,
    VALID_ACKNOWLEDGEMENTS,
    with_entry,
)


D = Decimal
SOURCE = Path(rules.__file__)


def stored(status, progress):
    return StoredState(status, None if progress is None else D(str(progress)))


def event(status=None, progress=None, on=None):
    return Evidence(status, None if progress is None else D(str(progress)), on)


def run(stored_state, evidence, ack=None, latest=None):
    return evaluate_approval(stored_state, evidence, ack, latest)


def refusal(result):
    assert isinstance(result, Refusal), result
    return result


def plan(result):
    assert isinstance(result, ApprovalPlan), result
    return result


# --------------------------------------------------- the twelve examples

BOTH = {"current_progress": PROGRESS, "status": STATUS}
WITHDRAWAL_ONLY = {"status": STATUS}

# (stored, event, outcome, detail)
#   refusal detail: (reason, condition, status_source, progress_source)
#   plan detail:    (written fields, regression fields, acknowledgement)
EXAMPLES = [
    pytest.param(
        stored("in_progress", 40), event("completed", 80),
        "refused", (rules.EVIDENCE_CONFLICT, "K1", None, None),
        id="1 completed at 80 is evidence conflict K1",
    ),
    pytest.param(
        stored("completed", 100), event(None, 40),
        "refused",
        (rules.RESULTING_STATE_CONFLICT, "K1", "stored", "event"),
        id="2 progress 40 onto completed is resulting K1",
    ),
    pytest.param(
        stored("completed", 100), event("in_progress", None),
        "refused",
        (rules.RESULTING_STATE_CONFLICT, "K3", "event", "stored"),
        id="3 in_progress onto 100 is resulting K3",
    ),
    pytest.param(
        stored("in_progress", 40), event("completed", None),
        "refused",
        (rules.RESULTING_STATE_CONFLICT, "K1", "event", "stored"),
        id="4 completed onto 40 is resulting K1",
    ),
    pytest.param(
        stored("not_started", 0), event(None, 30),
        "refused",
        (rules.RESULTING_STATE_CONFLICT, "K2", "stored", "event"),
        id="5 progress 30 onto not_started is resulting K2",
    ),
    pytest.param(
        stored("completed", 100), event("unknown", 40),
        "refused",
        (rules.RESULTING_STATE_CONFLICT, "K1", "stored", "event"),
        id="6 unknown status is not written, completed stands, K1",
    ),
    pytest.param(
        stored("completed", 100), event("in_progress", 40),
        "plan",
        (("current_progress", "status"), ("current_progress", "status"), BOTH),
        id="7 both regressions, both acknowledged",
    ),
    pytest.param(
        stored("completed", 40), event("in_progress", None),
        "plan",
        (("status",), ("status",), WITHDRAWAL_ONLY),
        id="8 inconsistent stored state, completion withdrawn",
    ),
    pytest.param(
        stored("completed", 40), event(None, 100),
        "plan", (("current_progress",), (), None),
        id="9 inconsistent stored state corrected upward",
    ),
    pytest.param(
        stored("completed", 40), event(None, 60),
        "refused",
        (rules.RESULTING_STATE_CONFLICT, "K1", "stored", "event"),
        id="10 still contradictory after the write",
    ),
    pytest.param(
        stored("in_progress", 100), event("blocked", None),
        "plan", (("status",), (), None),
        id="11 blocked at 100 is no conflict",
    ),
    pytest.param(
        stored("in_progress", None), event("completed", None),
        "plan", (("status",), (), None),
        id="12 completed with unknown progress is no conflict",
    ),
]


class TestContractExamples:
    @pytest.mark.parametrize("stored_state, evidence, outcome, detail", EXAMPLES)
    def test_the_example(self, stored_state, evidence, outcome, detail):
        if outcome == "refused":
            reason, condition, status_source, progress_source = detail
            result = refusal(run(stored_state, evidence))

            assert result.reason == reason
            assert result.evidence["condition"] == condition

            if reason == rules.RESULTING_STATE_CONFLICT:
                assert result.evidence["status_source"] == status_source
                assert result.evidence["progress_source"] == progress_source
            return

        written, regression_fields, ack = detail
        result = plan(run(stored_state, evidence, ack))

        assert set(result.fields) == set(written)
        assert {r.field for r in result.regressions} == set(regression_fields)

    @pytest.mark.parametrize(
        "stored_state, evidence, ack",
        [
            pytest.param(
                stored("completed", 100), event("in_progress", 40), None,
                id="7",
            ),
            pytest.param(
                stored("completed", 40), event("in_progress", None), None,
                id="8",
            ),
        ],
    )
    def test_a_regression_without_its_acknowledgement_is_refused(
        self, stored_state, evidence, ack
    ):
        result = refusal(run(stored_state, evidence, ack))

        assert result.reason == rules.REGRESSION_NOT_ACKNOWLEDGED

    def test_example_7_needs_both_entries_not_just_one(self):
        base = (stored("completed", 100), event("in_progress", 40))

        for partial in ({"current_progress": PROGRESS}, {"status": STATUS}):
            result = refusal(run(*base, partial))

            assert result.reason == rules.REGRESSION_NOT_ACKNOWLEDGED

        assert isinstance(run(*base, BOTH), ApprovalPlan)

    def test_example_9_and_11_and_12_record_no_regression(self):
        for stored_state, evidence in (
            (stored("completed", 40), event(None, 100)),
            (stored("in_progress", 100), event("blocked", None)),
            (stored("in_progress", None), event("completed", None)),
        ):
            assert plan(run(stored_state, evidence)).regressions == ()

    def test_example_6_writes_only_progress_before_it_is_refused(self):
        """The unknown status is treated as absent, not as a status."""
        result = refusal(
            run(stored("completed", 100), event("unknown", 40))
        )

        assert result.evidence["status"] == "completed"
        assert result.evidence["progress"] == "40.00"


# ------------------------------------------------------------ conflicts

K_CASES = [
    ("completed", "99.99", "K1"),
    ("completed", "0.00", "K1"),
    ("completed", "100.00", None),
    ("not_started", "0.01", "K2"),
    ("not_started", "100.00", "K2"),
    ("not_started", "0.00", None),
    ("in_progress", "100.00", "K3"),
    ("in_progress", "99.99", None),
    ("in_progress", "0.00", None),
    ("blocked", "100.00", None),
    ("on_hold", "100.00", None),
    ("blocked", "0.00", None),
    ("on_hold", "50.00", None),
    ("unknown", "0.00", None),
    ("unknown", "100.00", None),
    ("unknown", "40.00", None),
]


class TestStageOneIncomingEvidence:
    @pytest.mark.parametrize("status, progress, condition", K_CASES)
    def test_the_three_conditions_and_their_boundaries(
        self, status, progress, condition
    ):
        # A stored state that can never conflict on its own.
        result = run(stored("blocked", None), event(status, progress))

        if condition is None:
            assert not (
                isinstance(result, Refusal)
                and result.reason == rules.EVIDENCE_CONFLICT
            )
        else:
            result = refusal(result)
            assert result.reason == rules.EVIDENCE_CONFLICT
            assert result.evidence["condition"] == condition

    def test_the_evidence_carries_both_values_examined(self):
        result = refusal(
            run(stored("blocked", None), event("completed", "80"))
        )

        assert result.evidence == {
            "condition": "K1",
            "status": "completed",
            "progress": "80.00",
        }

    def test_one_stated_value_cannot_conflict_alone(self):
        for evidence in (event("completed", None), event(None, 10)):
            result = run(stored("blocked", None), evidence)

            assert not (
                isinstance(result, Refusal)
                and result.reason == rules.EVIDENCE_CONFLICT
            )

    def test_stage_one_ignores_the_stored_values(self):
        """The stored activity cannot rescue contradictory evidence."""
        result = refusal(
            run(stored("completed", 100), event("completed", 80))
        )

        assert result.reason == rules.EVIDENCE_CONFLICT


class TestStageTwoResultingState:
    @pytest.mark.parametrize(
        "status, progress, condition",
        [case for case in K_CASES if case[0] != "unknown"],
    )
    def test_the_conditions_apply_to_the_resulting_pair(
        self, status, progress, condition
    ):
        # The stored status stands (the event states only progress), so the
        # pair is the stored status with the event's progress.
        result = run(stored(status, None), event(None, progress))

        if condition is None:
            assert not (
                isinstance(result, Refusal)
                and result.reason == rules.RESULTING_STATE_CONFLICT
            )
        else:
            result = refusal(result)
            assert result.reason == rules.RESULTING_STATE_CONFLICT
            assert result.evidence["condition"] == condition

    def test_only_the_resulting_state_is_judged_not_the_stored_one(self):
        """Examples 8, 9 and 11: contradictory stored state can be fixed."""
        assert isinstance(
            run(stored("completed", 40), event(None, 100)), ApprovalPlan
        )
        assert isinstance(
            run(stored("in_progress", 100), event("blocked", None)),
            ApprovalPlan,
        )
        assert isinstance(
            run(stored("completed", 40), event("in_progress", None),
                WITHDRAWAL_ONLY),
            ApprovalPlan,
        )

    def test_an_unknown_value_cannot_fire_a_condition(self):
        assert isinstance(
            run(stored("in_progress", None), event("completed", None)),
            ApprovalPlan,
        )
        assert isinstance(
            run(stored("completed", None), event(None, 100)), ApprovalPlan
        )

    def test_unwritten_status_keeps_the_stored_value(self):
        result = refusal(run(stored("not_started", 0), event(None, 30)))

        assert result.evidence["status"] == "not_started"
        assert result.evidence["status_source"] == "stored"
        assert result.evidence["progress"] == "30.00"
        assert result.evidence["progress_source"] == "event"

    def test_stage_one_wins_where_both_stages_would_fire(self):
        result = refusal(
            run(stored("completed", 100), event("completed", 80))
        )

        assert result.reason == rules.EVIDENCE_CONFLICT

    def test_stage_two_never_starts_from_contradictory_evidence(self):
        # Stage 2 would call this consistent (in_progress at 100 is K3, but
        # the stored state is irrelevant); the evidence is already refused.
        result = refusal(
            run(stored("not_started", 0), event("completed", 50))
        )

        assert result.reason == rules.EVIDENCE_CONFLICT

    @pytest.mark.parametrize("status", ["blocked", "on_hold"])
    def test_blocked_and_on_hold_at_100_are_not_conflicts(self, status):
        assert isinstance(
            run(stored(status, 100), event(None, 100)), ApprovalPlan
        )

    def test_in_progress_at_zero_is_not_a_conflict(self):
        assert isinstance(
            run(stored("in_progress", None), event(None, 0)), ApprovalPlan
        )


# --------------------------------------------------------- written fields


class TestWrittenFields:
    @pytest.mark.parametrize(
        "evidence, written",
        [
            (event("in_progress", None), ("status",)),
            (event(None, 50), ("current_progress",)),
            (event("in_progress", 50), ("current_progress", "status")),
            (event("unknown", 50), ("current_progress",)),
        ],
    )
    def test_a_field_is_written_only_where_the_event_states_a_value(
        self, evidence, written
    ):
        result = plan(run(stored("blocked", None), evidence))

        assert set(result.fields) == set(written)

    @pytest.mark.parametrize(
        "evidence",
        [
            event(None, None),
            event("unknown", None),
            event(None, None, date(2026, 1, 1)),
        ],
    )
    def test_nothing_to_write_is_refused(self, evidence):
        result = refusal(run(stored("in_progress", 40), evidence))

        assert result.reason == rules.NOTHING_TO_WRITE

    def test_only_two_fields_can_ever_be_written(self):
        assert rules.WRITABLE_FIELDS == ("current_progress", "status")

        result = plan(run(stored("not_started", None), event("blocked", 50)))

        assert set(result.fields) <= set(rules.WRITABLE_FIELDS)

    def test_a_stated_value_equal_to_the_stored_one_is_still_written(self):
        """The contract writes every stated field; equal values included."""
        result = plan(run(stored("in_progress", 40), event("in_progress", 40)))

        assert [(w.field, w.before, w.after) for w in result.writes] == [
            ("current_progress", D("40"), D("40")),
            ("status", "in_progress", "in_progress"),
        ]
        assert result.regressions == ()

    def test_the_plan_holds_before_and_after_for_exactly_those_fields(self):
        result = plan(run(stored("not_started", None), event("blocked", 25)))

        writes = {w.field: (w.before, w.after) for w in result.writes}

        assert writes == {
            "current_progress": (None, D("25")),
            "status": ("not_started", "blocked"),
        }

    def test_an_unwritten_field_is_absent_from_the_plan(self):
        result = plan(run(stored("in_progress", 10), event(None, 20)))

        assert result.fields == ("current_progress",)
        assert all(w.field != "status" for w in result.writes)


# ------------------------------------------------------------- regressions


class TestRegressions:
    @pytest.mark.parametrize(
        "stored_state, written_status, written_progress, expected",
        [
            (stored("in_progress", 100), None, D("40"), ["current_progress"]),
            (stored("completed", 100), "in_progress", None, ["status"]),
            (
                stored("completed", 100), "in_progress", D("40"),
                ["current_progress", "status"],
            ),
            (stored("in_progress", 40), None, D("40"), []),
            (stored("in_progress", 40), None, D("41"), []),
            (stored("in_progress", None), None, D("0"), []),
            (stored("completed", 100), "completed", None, []),
            (stored("in_progress", 100), "blocked", None, []),
            (stored("blocked", 100), "in_progress", None, []),
            (stored("completed", 100), None, None, []),
            (stored("completed", 100), "blocked", D("100"), ["status"]),
            (stored("completed", 100), "on_hold", None, ["status"]),
            (stored("completed", 100), "not_started", None, ["status"]),
        ],
    )
    def test_the_computed_regressions(
        self, stored_state, written_status, written_progress, expected
    ):
        result = compute_regressions(
            stored_state, written_status, written_progress
        )

        assert [r.field for r in result] == expected

    def test_the_values_are_fixed_two_decimal_strings(self):
        (decrease, withdrawal) = compute_regressions(
            stored("completed", 100), "in_progress", D("40")
        )

        assert (decrease.previous_value, decrease.proposed_value) == (
            "100.00", "40.00",
        )
        assert decrease.type == "progress_decrease"
        assert (withdrawal.previous_value, withdrawal.proposed_value) == (
            "completed", "in_progress",
        )
        assert withdrawal.type == "completion_withdrawn"

    def test_a_reported_unknown_never_withdraws_completion(self):
        result = plan(
            run(stored("completed", 100), event("unknown", 100))
        )

        assert result.regressions == ()
        assert result.fields == ("current_progress",)


# --------------------------------------------------------- acknowledgement


def ack_entry(base, **changes):
    return with_entry(base, **changes)


class TestAcknowledgementMatching:
    STORED = stored("completed", 100)
    EVENT = event("in_progress", 40)

    def check(self, ack):
        return run(self.STORED, self.EVENT, ack)

    def test_exact_entries_are_accepted(self):
        assert isinstance(self.check(BOTH), ApprovalPlan)

    @pytest.mark.parametrize("ack", [None])
    def test_a_regression_with_no_acknowledgement_names_the_first(self, ack):
        result = refusal(self.check(ack))

        assert result.reason == rules.REGRESSION_NOT_ACKNOWLEDGED
        assert result.evidence["field"] == "current_progress"
        assert result.evidence["previous_value"] == "100.00"
        assert result.evidence["proposed_value"] == "40.00"

    def test_one_of_two_acknowledged_names_the_missing_one(self):
        result = refusal(self.check({"current_progress": PROGRESS}))

        assert result.reason == rules.REGRESSION_NOT_ACKNOWLEDGED
        assert result.evidence["field"] == "status"

    @pytest.mark.parametrize(
        "ack, problem",
        [
            (
                {
                    "current_progress": ack_entry(
                        PROGRESS, previous_value="90.00"
                    ),
                    "status": STATUS,
                },
                "previous_value",
            ),
            (
                {
                    "current_progress": ack_entry(
                        PROGRESS, proposed_value="41.00"
                    ),
                    "status": STATUS,
                },
                "proposed_value",
            ),
            (
                {
                    "current_progress": PROGRESS,
                    "status": ack_entry(STATUS, proposed_value="blocked"),
                },
                "proposed_value",
            ),
        ],
        ids=[
            "previous value differs from stored",
            "proposed progress differs from the one written",
            "proposed status differs from the one written",
        ],
    )
    def test_an_entry_that_does_not_match_is_a_mismatch(self, ack, problem):
        result = refusal(self.check(ack))

        assert result.reason == rules.ACKNOWLEDGEMENT_MISMATCH
        assert result.evidence["problem"] == problem

    def test_an_entry_with_no_computed_regression_is_a_mismatch(self):
        result = refusal(
            run(
                stored("in_progress", 40),
                event(None, 50),
                {"current_progress": PROGRESS},
            )
        )

        assert result.reason == rules.ACKNOWLEDGEMENT_MISMATCH
        assert result.evidence["problem"] == "no_regression"

    def test_an_acknowledgement_for_no_regression_at_all_is_a_mismatch(self):
        result = refusal(
            run(stored("in_progress", 40), event(None, 50), WITHDRAWAL_ONLY)
        )

        assert result.reason == rules.ACKNOWLEDGEMENT_MISMATCH

    def test_an_empty_object_is_malformed_not_no_acknowledgement(self):
        result = refusal(
            run(stored("in_progress", 40), event(None, 50), {})
        )

        assert result.reason == rules.ACKNOWLEDGEMENT_MISMATCH
        assert result.evidence["problem"] == "malformed"

    def test_a_mismatch_takes_precedence_over_a_missing_entry(self):
        """One entry is wrong and the other regression has none."""
        result = refusal(
            self.check(
                {
                    "current_progress": ack_entry(
                        PROGRESS, previous_value="90.00"
                    )
                }
            )
        )

        assert result.reason == rules.ACKNOWLEDGEMENT_MISMATCH

    def test_a_malformed_object_takes_precedence_over_a_missing_entry(self):
        result = refusal(
            self.check({"current_progress": {**PROGRESS, "reason": " "}})
        )

        assert result.reason == rules.ACKNOWLEDGEMENT_MISMATCH
        assert result.evidence["problem"] == "malformed"

    def test_an_acknowledgement_never_overrides_either_conflict(self):
        for stored_state, evidence in (
            (stored("in_progress", 40), event("completed", 80)),
            (stored("completed", 100), event(None, 40)),
        ):
            result = refusal(run(stored_state, evidence, BOTH))

            assert result.reason in (
                rules.EVIDENCE_CONFLICT,
                rules.RESULTING_STATE_CONFLICT,
            )

    def test_the_acknowledgement_is_not_mutated(self):
        ack = copy.deepcopy(BOTH)

        self.check(ack)

        assert ack == BOTH


class TestAcknowledgementShape:
    @pytest.mark.parametrize("ack", VALID_ACKNOWLEDGEMENTS)
    def test_every_well_formed_shape_is_accepted(self, ack):
        assert is_valid_acknowledgement(ack) is True

    @pytest.mark.parametrize("ack", MALFORMED_ACKNOWLEDGEMENTS)
    def test_every_malformed_shape_is_refused(self, ack):
        assert is_valid_acknowledgement(ack) is False

    @pytest.mark.parametrize("reason", SERVICE_STRICTER_REASONS)
    def test_a_reason_with_nothing_visible_is_refused(self, reason):
        for field, base in (
            ("current_progress", PROGRESS),
            ("status", STATUS),
        ):
            ack = {field: ack_entry(base, reason=reason)}

            assert is_valid_acknowledgement(ack) is False

    def test_a_reason_with_any_visible_character_is_accepted(self):
        for reason in ("x", " ​ x ​", " ok ", "été"):
            ack = {"current_progress": ack_entry(PROGRESS, reason=reason)}

            assert is_valid_acknowledgement(ack) is True

    @pytest.mark.parametrize(
        "value",
        [None, 5, 5.0, "x", [], [PROGRESS], True, object(), b"x", {1: 2}],
    )
    def test_the_validator_is_total_it_never_raises(self, value):
        assert is_valid_acknowledgement(value) is False

    def test_malformed_input_reaches_evaluation_as_a_refusal_not_an_error(
        self,
    ):
        for ack in ([], "x", 5, {"status": []}, {"nope": PROGRESS}):
            result = refusal(
                run(stored("completed", 40), event("in_progress", None), ack)
            )

            assert result.reason == rules.ACKNOWLEDGEMENT_MISMATCH


# --------------------------------------------------------------- staleness

DAY = date(2026, 3, 10)


class TestStaleness:
    BASE = (stored("not_started", None),)

    def check(self, reported, latest):
        return run(
            *self.BASE, event("in_progress", None, reported), None, latest
        )

    def test_a_strictly_earlier_report_is_stale(self):
        result = refusal(self.check(date(2026, 3, 9), DAY))

        assert result.reason == rules.STALE_REPORT
        assert result.evidence == {
            "reported_date": "2026-03-09",
            "latest_applied_date": "2026-03-10",
        }

    def test_an_equal_date_is_permitted(self):
        assert isinstance(self.check(DAY, DAY), ApprovalPlan)

    def test_a_later_date_is_permitted(self):
        assert isinstance(self.check(date(2026, 3, 11), DAY), ApprovalPlan)

    @pytest.mark.parametrize(
        "reported, latest",
        [(None, DAY), (DAY, None), (None, None)],
        ids=["event date unknown", "no prior update", "both unknown"],
    )
    def test_the_check_does_not_apply_where_a_date_is_unknown(
        self, reported, latest
    ):
        assert isinstance(self.check(reported, latest), ApprovalPlan)

    def test_a_conflict_is_reported_before_staleness(self):
        result = refusal(
            run(
                stored("completed", 100),
                event(None, 40, date(2026, 3, 9)),
                None,
                DAY,
            )
        )

        assert result.reason == rules.RESULTING_STATE_CONFLICT

    def test_an_unacknowledged_regression_is_reported_before_staleness(self):
        result = refusal(
            run(
                stored("completed", 40),
                event("in_progress", None, date(2026, 3, 9)),
                None,
                DAY,
            )
        )

        assert result.reason == rules.REGRESSION_NOT_ACKNOWLEDGED

    def test_staleness_is_reported_when_nothing_else_fires(self):
        result = refusal(
            run(
                stored("completed", 40),
                event("in_progress", None, date(2026, 3, 9)),
                WITHDRAWAL_ONLY,
                DAY,
            )
        )

        assert result.reason == rules.STALE_REPORT


# --------------------------------------------------- invalid inputs raise


class TestInvalidInputsAreCallerErrors:
    @pytest.mark.parametrize(
        "value",
        [
            pytest.param(40.0, id="float"),
            pytest.param(40, id="int"),
            pytest.param(True, id="bool"),
            pytest.param("40.00", id="string"),
            pytest.param(D("NaN"), id="NaN"),
            pytest.param(D("sNaN"), id="signalling NaN"),
            pytest.param(D("Infinity"), id="infinity"),
            pytest.param(D("-Infinity"), id="negative infinity"),
            pytest.param(D("-0.01"), id="below zero"),
            pytest.param(D("100.01"), id="above 100"),
            pytest.param(D("1E+3"), id="exponent form above 100"),
            pytest.param(D("40.001"), id="three decimals would round"),
            pytest.param(D("40.005"), id="hidden digit"),
        ],
    )
    def test_a_bad_progress_raises_for_event_and_stored(self, value):
        with pytest.raises(ValueError):
            Evidence(progress=value)

        with pytest.raises(ValueError):
            StoredState("in_progress", value)

    @pytest.mark.parametrize(
        "value", ["Completed", "done", "", " completed", 5, True, [], b"x"]
    )
    def test_a_bad_status_raises(self, value):
        with pytest.raises(ValueError):
            Evidence(status=value)

        with pytest.raises(ValueError):
            StoredState(value, None)

    def test_a_stored_status_is_required(self):
        with pytest.raises(ValueError):
            StoredState(None, D("10"))

    @pytest.mark.parametrize(
        "value",
        [datetime(2026, 3, 10, 12, 0), "2026-03-10", 20260310, True],
    )
    def test_a_bad_date_raises(self, value):
        with pytest.raises(ValueError):
            Evidence(reported_date=value)

        with pytest.raises(ValueError):
            run(stored("not_started", None), event("blocked"), None, value)

    @pytest.mark.parametrize(
        "value, text",
        [
            (D("0"), "0.00"),
            (D("-0"), "0.00"),
            (D("0.0"), "0.00"),
            (D("5"), "5.00"),
            (D("5.5"), "5.50"),
            (D("40.00"), "40.00"),
            (D("99.99"), "99.99"),
            (D("100"), "100.00"),
            (D("1E+2"), "100.00"),
            (None, None),
        ],
    )
    def test_progress_renders_as_a_fixed_two_decimal_string(self, value, text):
        assert progress_text(value) == text

    def test_a_valid_value_with_trailing_zeros_is_accepted_exactly(self):
        assert Evidence(progress=D("40.000")).progress == D("40.000")
        assert progress_text(D("40.000")) == "40.00"


# ------------------------------------------------------------------- plan


class TestPlanContents:
    def test_the_plan_is_immutable(self):
        result = plan(run(stored("not_started", None), event("blocked", 25)))

        with pytest.raises(Exception):
            result.writes = ()

    def test_the_same_inputs_give_the_same_result(self):
        arguments = (
            stored("completed", 100), event("in_progress", 40), BOTH, DAY
        )

        assert run(*arguments) == run(*arguments)

    def test_evaluation_mutates_nothing(self):
        ack = copy.deepcopy(BOTH)
        before = copy.deepcopy(ack)

        run(stored("completed", 100), event("in_progress", 40), ack)

        assert ack == before

    def test_a_refusal_carries_plain_data(self):
        result = refusal(run(stored("completed", 100), event(None, 40)))

        assert all(
            isinstance(value, (str, type(None)))
            for value in result.evidence.values()
        )


# ------------------------------------------------------------------ audit


SELECTION = {"stored_candidate": True, "stored_rank": 2}


class TestAuditStates:
    def applied(self, stored_state, evidence, ack=None):
        return plan(run(stored_state, evidence, ack))

    def test_before_and_after_hold_exactly_the_written_fields(self):
        result = audit_states(
            self.applied(stored("in_progress", 10), event(None, 20)),
            None,
            SELECTION,
        )

        assert result.before_state == {"current_progress": "10.00"}
        assert result.after_state == {
            "current_progress": "20.00",
            "selection": SELECTION,
        }

    def test_both_fields_and_unknown_values(self):
        result = audit_states(
            self.applied(stored("not_started", None), event("blocked", 25)),
            None,
            SELECTION,
        )

        assert result.before_state == {
            "current_progress": None,
            "status": "not_started",
        }
        assert result.after_state["current_progress"] == "25.00"
        assert result.after_state["status"] == "blocked"

    def test_an_unwritten_field_never_appears(self):
        result = audit_states(
            self.applied(stored("in_progress", 10), event(None, 20)),
            None,
            SELECTION,
        )

        assert "status" not in result.before_state
        assert "status" not in result.after_state

    def test_no_progress_value_is_a_float_or_a_decimal(self):
        result = audit_states(
            self.applied(stored("not_started", 10), event("blocked", 20)),
            None,
            SELECTION,
        )

        for state in (result.before_state, result.after_state):
            for key in ("current_progress", "status"):
                assert isinstance(state[key], (str, type(None)))

    def test_the_acknowledgement_is_an_equal_independent_copy(self):
        ack = copy.deepcopy(BOTH)
        result = audit_states(
            self.applied(stored("completed", 100), event("in_progress", 40), ack),
            ack,
            SELECTION,
        )

        copied = result.after_state["regression_acknowledgements"]

        assert copied == BOTH
        assert copied is not ack
        assert copied["status"] is not ack["status"]

        copied["status"]["reason"] = "changed"
        assert ack == BOTH

    def test_the_acknowledgement_key_is_absent_where_there_is_none(self):
        result = audit_states(
            self.applied(stored("in_progress", 10), event(None, 20)),
            None,
            SELECTION,
        )

        assert "regression_acknowledgements" not in result.after_state
        assert "regression_acknowledgements" not in result.before_state

    def test_the_reserved_keys_are_never_in_the_before_state(self):
        ack = copy.deepcopy(BOTH)
        result = audit_states(
            self.applied(stored("completed", 100), event("in_progress", 40), ack),
            ack,
            SELECTION,
        )

        assert set(result.before_state) == {"current_progress", "status"}

    def test_the_selection_is_an_independent_copy(self):
        selection = dict(SELECTION)
        result = audit_states(
            self.applied(stored("in_progress", 10), event(None, 20)),
            None,
            selection,
        )

        result.after_state["selection"]["stored_rank"] = 9

        assert selection == SELECTION

    def test_the_inputs_are_not_mutated(self):
        ack = copy.deepcopy(BOTH)
        selection = dict(SELECTION)
        applied = self.applied(
            stored("completed", 100), event("in_progress", 40), ack
        )

        audit_states(applied, ack, selection)

        assert ack == BOTH
        assert selection == SELECTION
        assert applied == self.applied(
            stored("completed", 100), event("in_progress", 40), ack
        )

    def test_a_malformed_acknowledgement_is_a_caller_error(self):
        applied = self.applied(stored("in_progress", 10), event(None, 20))

        with pytest.raises(ValueError):
            audit_states(applied, {}, SELECTION)

    @pytest.mark.parametrize(
        "selection",
        [{}, {"stored_candidate": True}, {**SELECTION, "extra": 1}],
    )
    def test_a_malformed_selection_is_a_caller_error(self, selection):
        applied = self.applied(stored("in_progress", 10), event(None, 20))

        with pytest.raises(ValueError):
            audit_states(applied, None, selection)


class TestSelectionRecord:
    CANDIDATES = [("a", 1), ("b", 2), ("c", 3)]

    def test_a_stored_candidate_reports_its_rank(self):
        assert selection_record("b", self.CANDIDATES) == {
            "stored_candidate": True,
            "stored_rank": 2,
        }

    def test_an_activity_that_was_not_a_candidate_is_recorded_not_refused(self):
        assert selection_record("z", self.CANDIDATES) == {
            "stored_candidate": False,
            "stored_rank": None,
        }

    def test_no_candidates_at_all(self):
        assert selection_record("a", []) == {
            "stored_candidate": False,
            "stored_rank": None,
        }

    def test_the_result_is_independent_and_accepts_any_iterable(self):
        first = selection_record("a", iter(self.CANDIDATES))
        second = selection_record("a", iter(self.CANDIDATES))

        first["stored_rank"] = 99

        assert second["stored_rank"] == 1

    @pytest.mark.parametrize(
        "candidates",
        [
            [("a", 0)],
            [("a", -1)],
            [("a", 1.0)],
            [("a", True)],
            [("a", "1")],
            [("a", 1), ("a", 2)],
        ],
        ids=["zero", "negative", "float", "bool", "string", "duplicate"],
    )
    def test_an_inconsistent_candidate_list_is_a_caller_error(self, candidates):
        with pytest.raises(ValueError):
            selection_record("a", candidates)


# ------------------------------------------------------------- the module


class TestModuleIsPure:
    def test_it_imports_only_the_standard_library(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        imported = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])

        assert imported <= {
            "copy", "re", "unicodedata", "dataclasses", "datetime",
            "decimal", "typing",
        }

    def test_it_touches_no_database_or_clock(self):
        source = SOURCE.read_text(encoding="utf-8")

        for forbidden in (
            "sqlalchemy", "Session", "now(", "today(", "open(", "execute",
            "commit", "rollback", "random", "uuid",
        ):
            assert forbidden not in source, forbidden

    def test_the_status_vocabulary_matches_the_models(self):
        from app.models import ACTIVITY_STATUSES

        assert rules.STATUSES == ACTIVITY_STATUSES

    def test_only_the_policy_refusal_reasons_are_defined_here(self):
        assert {
            rules.EVIDENCE_CONFLICT,
            rules.RESULTING_STATE_CONFLICT,
            rules.NOTHING_TO_WRITE,
            rules.REGRESSION_NOT_ACKNOWLEDGED,
            rules.ACKNOWLEDGEMENT_MISMATCH,
            rules.STALE_REPORT,
        } == {
            "evidence_conflict",
            "resulting_state_conflict",
            "nothing_to_write",
            "regression_not_acknowledged",
            "acknowledgement_mismatch",
            "stale_report",
        }


# ---------------------------------------------- audit hardening (F1 to F3)


def good_plan():
    return plan(run(stored("in_progress", 10), event(None, 20)))


def write(field, before, after):
    return FieldWrite(field, before, after)


class TestApprovalPlanValidatesItself:
    def test_a_plan_from_evaluation_is_valid(self):
        for stored_state, evidence, ack in (
            (stored("in_progress", 10), event(None, 20), None),
            (stored("not_started", None), event("blocked", 25), None),
            (stored("completed", 100), event("in_progress", 40), BOTH),
        ):
            assert isinstance(run(stored_state, evidence, ack), ApprovalPlan)

    def test_a_hand_built_valid_plan_is_accepted(self):
        built = ApprovalPlan(
            (
                write("current_progress", D("100"), D("40")),
                write("status", "completed", "in_progress"),
            ),
            (
                Regression(
                    "progress_decrease", "current_progress", "100.00", "40.00"
                ),
                Regression(
                    "completion_withdrawn", "status", "completed",
                    "in_progress",
                ),
            ),
        )

        assert built.fields == ("current_progress", "status")

    @pytest.mark.parametrize(
        "field",
        [
            "planned_start", "planned_finish", "planned_progress",
            "external_id", "name", "description", "id", "project_id",
            "source_metadata", "regression_acknowledgements", "selection",
            "", "Status",
        ],
    )
    def test_a_field_that_may_not_be_written_is_refused(self, field):
        # Values that would be valid for a writable field, so only the
        # field name can be what refuses it.
        for before, after in (
            ("in_progress", "blocked"),
            (D("10"), D("20")),
        ):
            with pytest.raises(ValueError):
                ApprovalPlan((write(field, before, after),), ())

    def test_a_field_written_twice_is_refused(self):
        with pytest.raises(ValueError):
            ApprovalPlan(
                (
                    write("current_progress", D("1"), D("2")),
                    write("current_progress", D("1"), D("3")),
                ),
                (),
            )

    def test_a_plan_that_writes_nothing_is_refused(self):
        with pytest.raises(ValueError):
            ApprovalPlan((), ())

    @pytest.mark.parametrize(
        "bad_write",
        [
            write("current_progress", 10.0, D("20")),
            write("current_progress", D("10"), 20.0),
            write("current_progress", D("10"), None),
            write("current_progress", D("10"), D("101")),
            write("current_progress", D("NaN"), D("20")),
            write("current_progress", D("10"), D("20.001")),
            write("current_progress", "10.00", D("20")),
            write("status", None, "blocked"),
            write("status", "in_progress", None),
            write("status", "in_progress", "unknown"),
            write("status", "in_progress", "done"),
            write("status", "nope", "blocked"),
            write("status", 5, "blocked"),
            "not a write",
        ],
        ids=str,
    )
    def test_a_value_of_the_wrong_type_or_range_is_refused(self, bad_write):
        with pytest.raises(ValueError):
            ApprovalPlan((bad_write,), ())

    def test_a_status_before_value_of_unknown_is_a_real_stored_value(self):
        built = ApprovalPlan(
            (write("status", "unknown", "in_progress"),), ()
        )

        assert built.fields == ("status",)

    @pytest.mark.parametrize(
        "regressions",
        [
            pytest.param(
                (
                    Regression(
                        "progress_decrease", "current_progress", "20.00",
                        "10.00",
                    ),
                ),
                id="a regression the writes do not imply",
            ),
            pytest.param(
                (
                    Regression(
                        "progress_decrease", "current_progress", "10.00",
                        "20.00",
                    ),
                ),
                id="wrong direction",
            ),
            pytest.param(["not a tuple"], id="a list"),
            pytest.param(("not a regression",), id="not a Regression"),
        ],
    )
    def test_regressions_must_be_exactly_those_the_writes_imply(
        self, regressions
    ):
        with pytest.raises(ValueError):
            ApprovalPlan(
                (write("current_progress", D("10"), D("20")),), regressions
            )

    def test_a_missing_regression_is_refused(self):
        with pytest.raises(ValueError):
            ApprovalPlan(
                (write("current_progress", D("100"), D("40")),), ()
            )

    def test_writes_must_be_a_tuple(self):
        with pytest.raises(ValueError):
            ApprovalPlan([write("status", "in_progress", "blocked")], ())

    def test_audit_states_refuses_anything_but_a_plan(self):
        with pytest.raises(ValueError):
            audit_states("plan", None, SELECTION)


class TestAuditAcknowledgementMustMatchThePlan:
    """F1: the audit copy may only be the authorisation the plan needs."""

    def regressing(self):
        return plan(
            run(stored("completed", 100), event("in_progress", 40), BOTH)
        )

    def test_exact_acknowledgement_is_accepted_and_copied(self):
        result = audit_states(self.regressing(), BOTH, SELECTION)

        assert result.after_state["regression_acknowledgements"] == BOTH

    def test_an_acknowledgement_for_a_plan_with_no_regression_is_refused(self):
        with pytest.raises(ValueError):
            audit_states(
                good_plan(), {"current_progress": PROGRESS}, SELECTION
            )

    def test_no_acknowledgement_for_a_regressing_plan_is_refused(self):
        with pytest.raises(ValueError):
            audit_states(self.regressing(), None, SELECTION)

    @pytest.mark.parametrize(
        "ack",
        [
            {"current_progress": PROGRESS},
            {"status": STATUS},
            {"current_progress": ack_entry(PROGRESS, previous_value="90.00"),
             "status": STATUS},
            {"current_progress": PROGRESS,
             "status": ack_entry(STATUS, proposed_value="blocked")},
            {},
            [],
        ],
        ids=[
            "only progress", "only status", "wrong previous value",
            "wrong proposed value", "empty object", "array",
        ],
    )
    def test_a_partial_or_different_acknowledgement_is_refused(self, ack):
        with pytest.raises(ValueError):
            audit_states(self.regressing(), ack, SELECTION)

    def test_the_audit_check_is_the_evaluation_check(self):
        """Whatever evaluation refuses, the audit builder refuses too."""
        for ack in (None, {"status": STATUS}, {"current_progress": PROGRESS}):
            evaluated = run(
                stored("completed", 100), event("in_progress", 40), ack
            )
            assert isinstance(evaluated, Refusal)

            with pytest.raises(ValueError):
                audit_states(self.regressing(), ack, SELECTION)


class TestAuditSelectionIsStrict:
    """F2: exactly the approved shape, types and consistency."""

    @pytest.mark.parametrize(
        "selection",
        [
            {"stored_candidate": True, "stored_rank": 1},
            {"stored_candidate": True, "stored_rank": 7},
            {"stored_candidate": False, "stored_rank": None},
        ],
    )
    def test_the_approved_shapes_are_accepted(self, selection):
        result = audit_states(good_plan(), None, selection)

        assert result.after_state["selection"] == selection

    @pytest.mark.parametrize(
        "selection",
        [
            pytest.param({"stored_candidate": "yes", "stored_rank": 1}, id="string flag"),
            pytest.param({"stored_candidate": 1, "stored_rank": 1}, id="int flag"),
            pytest.param({"stored_candidate": None, "stored_rank": None}, id="null flag"),
            pytest.param({"stored_candidate": True, "stored_rank": 0}, id="rank zero"),
            pytest.param({"stored_candidate": True, "stored_rank": -5}, id="negative rank"),
            pytest.param({"stored_candidate": True, "stored_rank": 1.0}, id="float rank"),
            pytest.param({"stored_candidate": True, "stored_rank": "1"}, id="string rank"),
            pytest.param({"stored_candidate": True, "stored_rank": True}, id="bool rank"),
            pytest.param({"stored_candidate": True, "stored_rank": None}, id="candidate without rank"),
            pytest.param({"stored_candidate": False, "stored_rank": 1}, id="rank without candidate"),
            pytest.param({"stored_candidate": False, "stored_rank": 0}, id="non-candidate with rank"),
            pytest.param({"stored_candidate": True}, id="missing rank"),
            pytest.param({"stored_rank": 1}, id="missing flag"),
            pytest.param({}, id="empty"),
            pytest.param(
                {"stored_candidate": True, "stored_rank": 1, "extra": 1},
                id="extra key",
            ),
            pytest.param(None, id="None"),
            pytest.param([], id="list"),
            pytest.param("selection", id="string"),
        ],
    )
    def test_everything_else_is_refused(self, selection):
        with pytest.raises(ValueError):
            audit_states(good_plan(), None, selection)

    def test_the_helper_always_produces_an_accepted_selection(self):
        for candidates, chosen in (
            ([("a", 1), ("b", 2)], "b"),
            ([("a", 1)], "z"),
            ([], "a"),
        ):
            audit_states(
                good_plan(), None, selection_record(chosen, candidates)
            )


# ------------------------------------------- the exhaustive independent grid

STATUS_GRID = (
    "not_started", "in_progress", "completed", "blocked", "on_hold", "unknown",
)
PROGRESS_GRID = (None, D("0"), D("0.01"), D("40"), D("99.99"), D("100"))


def oracle_conflict(status, progress):
    """K1 to K3 as the contract states them; written independently."""
    if status is None or progress is None:
        return None

    if status == "completed" and progress < 100:
        return "K1"

    if status == "not_started" and progress > 0:
        return "K2"

    if status == "in_progress" and progress == 100:
        return "K3"

    return None


def oracle(stored_status, stored_progress, event_status, event_progress):
    """
    The expected outcome, derived from the contract text and not from the
    module: refusal reason and condition, or the written fields and the
    regressions.
    """
    condition = oracle_conflict(event_status, event_progress)

    if condition:
        return ("evidence_conflict", condition)

    written_status = (
        event_status if event_status not in (None, "unknown") else None
    )

    if written_status is None and event_progress is None:
        return ("nothing_to_write", None)

    resulting_status = written_status or stored_status
    resulting_progress = (
        event_progress if event_progress is not None else stored_progress
    )
    condition = oracle_conflict(resulting_status, resulting_progress)

    if condition:
        return ("resulting_state_conflict", condition)

    regressions = []

    if (
        event_progress is not None
        and stored_progress is not None
        and event_progress < stored_progress
    ):
        regressions.append("current_progress")

    if (
        written_status is not None
        and stored_status == "completed"
        and written_status != "completed"
    ):
        regressions.append("status")

    written = sorted(
        (["current_progress"] if event_progress is not None else [])
        + (["status"] if written_status else [])
    )

    return ("plan", tuple(sorted(regressions)), tuple(written))


def exact_acknowledgement(regressions, stored_progress, written_status, progress):
    entries = {}

    if "current_progress" in regressions:
        entries["current_progress"] = {
            "type": "progress_decrease",
            "field": "current_progress",
            "previous_value": format(stored_progress, ".2f"),
            "proposed_value": format(progress, ".2f"),
            "reason": "Reviewer checked the source.",
        }

    if "status" in regressions:
        entries["status"] = {
            "type": "completion_withdrawn",
            "field": "status",
            "previous_value": "completed",
            "proposed_value": written_status,
            "reason": "Reviewer checked the source.",
        }

    return entries or None


class TestExhaustiveGridAgainstAnIndependentOracle:
    def test_the_grid_has_the_expected_size(self):
        grid = list(
            itertools.product(
                STATUS_GRID, PROGRESS_GRID, (None, *STATUS_GRID), PROGRESS_GRID
            )
        )

        assert len(grid) == 1512

    def test_every_combination_agrees_with_the_oracle(self):
        mismatches = []

        for stored_status, stored_progress, event_status, event_progress in (
            itertools.product(
                STATUS_GRID, PROGRESS_GRID, (None, *STATUS_GRID), PROGRESS_GRID
            )
        ):
            expected = oracle(
                stored_status, stored_progress, event_status, event_progress
            )
            stored_state = StoredState(stored_status, stored_progress)
            evidence = Evidence(event_status, event_progress, None)
            key = (stored_status, stored_progress, event_status, event_progress)

            if expected[0] != "plan":
                result = evaluate_approval(stored_state, evidence, None, None)
                reason, condition = expected

                if not (
                    isinstance(result, Refusal)
                    and result.reason == reason
                    and result.evidence.get("condition") == condition
                ):
                    mismatches.append((key, expected, result))

                continue

            _, regressions, written = expected
            written_status = (
                event_status if event_status not in (None, "unknown") else None
            )
            ack = exact_acknowledgement(
                regressions, stored_progress, written_status, event_progress
            )
            result = evaluate_approval(stored_state, evidence, ack, None)

            if not (
                isinstance(result, ApprovalPlan)
                and tuple(sorted(result.fields)) == written
                and tuple(sorted(r.field for r in result.regressions))
                == regressions
            ):
                mismatches.append((key, expected, result))
                continue

            without = evaluate_approval(stored_state, evidence, None, None)

            if regressions:
                if not (
                    isinstance(without, Refusal)
                    and without.reason == rules.REGRESSION_NOT_ACKNOWLEDGED
                ):
                    mismatches.append((key, "needs an acknowledgement", without))
            elif not isinstance(without, ApprovalPlan):
                mismatches.append((key, "needs none", without))

            # The audit record built from the plan describes exactly it.
            states = audit_states(result, ack, SELECTION)

            if set(states.before_state) != set(written) or not (
                set(written) <= set(states.after_state)
            ):
                mismatches.append((key, "audit fields", states))

        assert mismatches == []
