"""
Tests for the matching-run and review-safeguard migration.

Two kinds of test, for the reason `test_origin_migration.py` gives: test
setup may not create, drop, truncate or migrate a database, so a test cannot
run `alembic upgrade` or `downgrade` itself.

* Static tests prove what source inspection can: the revision chain, that
  every upgrade operation has a matching downgrade, that nothing is
  backfilled, and that the migration and the models agree.
* Integration tests run against the real planbridge_test schema, which the
  conftest prerequisite check requires to be at head. Each runs inside a
  transaction that is rolled back, and each violation inside a SAVEPOINT, so
  the real constraints are exercised and no row survives.

The upgrade, downgrade and re-upgrade were run against planbridge_test by
hand, with the schema snapshotted before and after, and are reported with
the commit.
"""

import ast
import importlib.util
import json
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.database import Base
from app.models import (
    MATCHING_RUN_OUTCOMES,
    MatchingRun,
    PlannedActivity,
    ProgressEvent,
    ProgressReport,
    ReviewDecision,
    regression_acknowledgement_check_sql,
)


REVISION = "a7c3e91d4b26"
PARENT = "268e19f0b518"

BACKEND_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_DIR.parent / "alembic.ini"
MIGRATION = (
    BACKEND_DIR
    / "migrations"
    / "versions"
    / f"{REVISION}_add_matching_runs_and_review_safeguards.py"
)


def script_directory() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))


@pytest.fixture(scope="module")
def migration_source() -> str:
    return MIGRATION.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def migration_module():
    spec = importlib.util.spec_from_file_location(
        "matching_run_migration", MIGRATION
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def functions(migration_source):
    lines = migration_source.splitlines()
    bodies = {}

    for node in ast.parse(migration_source).body:
        if isinstance(node, ast.FunctionDef):
            bodies[node.name] = "\n".join(
                lines[node.lineno - 1 : node.end_lineno]
            )

    return bodies


# ---------------------------------------------------------------- static


class TestRevisionChain:
    def test_the_migration_exists(self):
        assert MIGRATION.is_file()

    def test_it_is_chained_to_the_previous_head(self, migration_source):
        assert f"revision: str = '{REVISION}'" in migration_source
        assert f"= '{PARENT}'" in migration_source

    def test_it_is_the_only_head(self):
        assert script_directory().get_heads() == [REVISION]

    def test_the_history_is_linear(self):
        revisions = [
            revision.revision
            for revision in script_directory().walk_revisions()
        ]

        assert revisions == [
            REVISION,
            PARENT,
            "0e8b1dbb8b0e",
            "47f8534a1543",
        ]


class TestUpgradeContents:
    @pytest.mark.parametrize(
        "fragment",
        [
            '"review_decisions"',
            '"regression_acknowledgements"',
            "none_as_null=True",
            "ck_review_regression_acknowledgements",
            "uq_review_one_approval_per_event",
            "decision = 'approved'",
            '"matching_runs"',
            "ck_run_sequence_positive",
            "ck_run_outcome",
            "ck_run_counts_non_negative",
            "ck_run_stored_within_eligible",
            "ck_run_reasons_strings",
            "ck_run_score_range",
            "ck_run_scores_exactly_when_scored",
            "fk_run_event",
            "uq_run_event_version_sequence",
            "uq_run_one_settled_per_event_version",
            "stored_count > 0",
        ],
    )
    def test_upgrade_names_every_specified_object(
        self, functions, fragment
    ):
        assert fragment in functions["upgrade"]

    def test_the_new_column_is_nullable(self, functions):
        upgrade = functions["upgrade"]
        index = upgrade.index('"regression_acknowledgements"')

        assert "nullable=True" in upgrade[index : index + 200]

    def test_the_foreign_key_restricts_deletion(self, functions):
        assert 'ondelete="RESTRICT"' in functions["upgrade"]

    def test_the_upgrade_backfills_nothing(self, functions):
        """
        No run record and no acknowledgement is invented for existing rows.
        """
        upgrade = functions["upgrade"]

        for forbidden in (
            "op.execute",
            "bulk_insert",
            "UPDATE",
            "INSERT",
        ):
            assert forbidden not in upgrade, forbidden


class TestReversibility:
    def test_downgrade_reverses_every_upgrade_operation(self, functions):
        downgrade = functions["downgrade"]

        for fragment in (
            'op.drop_table("matching_runs")',
            "uq_run_one_settled_per_event_version",
            "uq_review_one_approval_per_event",
            "ck_review_regression_acknowledgements",
            'op.drop_column("review_decisions", "regression_acknowledgements")',
        ):
            assert fragment in downgrade, fragment

    def test_downgrade_drops_in_dependency_order(self, functions):
        downgrade = functions["downgrade"]

        # The settled-run index goes before its table, and the CHECK before
        # the column it reads.
        assert downgrade.index("uq_run_one_settled_per_event_version") < (
            downgrade.index('op.drop_table("matching_runs")')
        )
        assert downgrade.index("ck_review_regression_acknowledgements") < (
            downgrade.index("op.drop_column")
        )

    def test_neither_direction_is_a_stub(self, functions):
        for name in ("upgrade", "downgrade"):
            assert "op." in functions[name]
            assert "pass" not in functions[name].split("\n")[-1].strip()

    def test_the_operation_counts_balance(self, functions):
        upgrade = functions["upgrade"]
        downgrade = functions["downgrade"]

        assert upgrade.count("op.add_column") == downgrade.count(
            "op.drop_column"
        )
        assert upgrade.count("op.create_table") == downgrade.count(
            "op.drop_table"
        )
        assert upgrade.count("op.create_index") == downgrade.count(
            "op.drop_index"
        )
        assert upgrade.count("op.create_check_constraint") == (
            downgrade.count("op.drop_constraint")
        )


class TestModelAgreement:
    def test_the_migration_check_equals_the_models(self, migration_module):
        assert (
            migration_module.REGRESSION_ACKNOWLEDGEMENT_CHECK
            == regression_acknowledgement_check_sql()
        )

    def test_model_constraint_names_appear_in_the_migration(
        self, functions
    ):
        names = {
            constraint.name
            for constraint in (
                *MatchingRun.__table__.constraints,
                *ReviewDecision.__table__.constraints,
            )
            if constraint.name
            and constraint.name.startswith(("uq_", "ck_", "fk_"))
        }
        upgrade = functions["upgrade"]

        # ck_review_decision predates this revision.
        for name in names - {"ck_review_decision"}:
            assert name in upgrade, name

    def test_the_outcome_vocabulary_is_the_seven_routing_outcomes(self):
        from app import matching_routing

        assert set(MATCHING_RUN_OUTCOMES) == set(
            matching_routing.OUTCOME_PRECEDENCE
        )
        assert len(MATCHING_RUN_OUTCOMES) == 7

    def test_the_acknowledgement_column_maps_python_none_to_sql_null(self):
        column = ReviewDecision.__table__.c.regression_acknowledgements

        assert column.type.none_as_null is True
        assert column.nullable is True


# ---------------------------------------------------------- integration


def refused(session, constraint_name, work):
    """Run `work` in a SAVEPOINT and require that `constraint_name` refuses."""
    with pytest.raises(IntegrityError) as caught:
        with session.begin_nested():
            work()
            session.flush()

    assert constraint_name in str(caught.value.orig)


def accepted(session, work):
    with session.begin_nested():
        work()
        session.flush()


@pytest.fixture
def world(db_session, project):
    """One project with two activities and three events."""
    report = ProgressReport(
        project_id=project.id,
        original_text="Install roof membrane",
        source_filename="runs.csv",
        source_format="csv",
    )
    db_session.add(report)
    db_session.flush()

    events = [
        ProgressEvent(report_id=report.id, event_text="Install roof")
        for _ in range(3)
    ]
    activities = [
        PlannedActivity(
            project_id=project.id,
            external_id=f"A-{number}",
            name=f"Activity {number}",
        )
        for number in (1, 2)
    ]
    db_session.add_all([*events, *activities])
    db_session.flush()

    class World:
        pass

    result = World()
    result.events = events
    result.activities = activities
    return result


def decision(world, *, decision="approved", event=0, activity=0, ack=None):
    return ReviewDecision(
        event_id=world.events[event].id,
        selected_activity_id=(
            None if activity is None else world.activities[activity].id
        ),
        decision=decision,
        reviewer="tester",
        regression_acknowledgements=ack,
    )


class TestApprovedDecisionUniqueness:
    def test_a_valid_approved_decision_is_accepted(self, db_session, world):
        accepted(db_session, lambda: db_session.add(decision(world)))

    def test_a_second_approved_decision_for_one_event_is_refused(
        self, db_session, world
    ):
        accepted(db_session, lambda: db_session.add(decision(world)))

        refused(
            db_session,
            "uq_review_one_approval_per_event",
            lambda: db_session.add(decision(world, activity=1)),
        )

    def test_the_refusal_leaves_the_first_decision_intact(
        self, db_session, world
    ):
        accepted(db_session, lambda: db_session.add(decision(world)))
        refused(
            db_session,
            "uq_review_one_approval_per_event",
            lambda: db_session.add(decision(world)),
        )

        count = db_session.scalar(
            text(
                "SELECT count(*) FROM review_decisions "
                "WHERE event_id = :event_id"
            ),
            {"event_id": world.events[0].id},
        )

        assert count == 1

    def test_approvals_of_different_events_are_accepted(
        self, db_session, world
    ):
        accepted(
            db_session,
            lambda: db_session.add_all(
                [decision(world, event=0), decision(world, event=1)]
            ),
        )

    @pytest.mark.parametrize("earlier", ["rejected", "needs_clarification"])
    def test_an_earlier_non_approval_does_not_block_an_approval(
        self, db_session, world, earlier
    ):
        accepted(
            db_session,
            lambda: db_session.add(
                decision(world, decision=earlier, activity=None)
            ),
        )
        accepted(db_session, lambda: db_session.add(decision(world)))

    def test_repeated_non_approvals_are_not_restricted(
        self, db_session, world
    ):
        accepted(
            db_session,
            lambda: db_session.add_all(
                [
                    decision(world, decision="rejected", activity=None),
                    decision(world, decision="rejected", activity=None),
                    decision(
                        world, decision="needs_clarification", activity=None
                    ),
                ]
            ),
        )

    def test_the_index_is_partial_and_unique(self, db_connection):
        row = db_connection.execute(
            text(
                "SELECT indexdef FROM pg_indexes WHERE schemaname='public' "
                "AND indexname = 'uq_review_one_approval_per_event'"
            )
        ).scalar_one()

        assert "UNIQUE" in row
        assert "(event_id)" in row
        assert "decision" in row and "approved" in row.split("WHERE")[1]


PROGRESS = {
    "type": "progress_decrease",
    "field": "current_progress",
    "previous_value": "100.00",
    "proposed_value": "40.00",
    "reason": "Re-inspection found the second bay not poured.",
}
STATUS = {
    "type": "completion_withdrawn",
    "field": "status",
    "previous_value": "completed",
    "proposed_value": "in_progress",
    "reason": "Activity reopened following the same re-inspection.",
}


def with_entry(base, **changes):
    entry = dict(base)

    for key, value in changes.items():
        if value is ...:
            entry.pop(key)
        else:
            entry[key] = value

    return entry


class TestRegressionAcknowledgementCheck:
    CHECK = "ck_review_regression_acknowledgements"

    @pytest.mark.parametrize(
        "ack",
        [
            {"current_progress": PROGRESS},
            {"status": STATUS},
            {"current_progress": PROGRESS, "status": STATUS},
            {
                "current_progress": with_entry(
                    PROGRESS, previous_value="0.01", proposed_value="0.00"
                )
            },
            {
                "current_progress": with_entry(
                    PROGRESS, previous_value="99.99", proposed_value="5.50"
                )
            },
            {"status": with_entry(STATUS, proposed_value="not_started")},
            {"status": with_entry(STATUS, proposed_value="blocked")},
            {"status": with_entry(STATUS, proposed_value="on_hold")},
        ],
    )
    def test_a_well_formed_acknowledgement_is_accepted(
        self, db_session, world, ack
    ):
        accepted(
            db_session, lambda: db_session.add(decision(world, ack=ack))
        )

    @pytest.mark.parametrize(
        "kind", ["approved", "rejected", "needs_clarification"]
    )
    def test_no_acknowledgement_is_always_accepted(
        self, db_session, world, kind
    ):
        accepted(
            db_session,
            lambda: db_session.add(
                decision(
                    world,
                    decision=kind,
                    activity=0 if kind == "approved" else None,
                )
            ),
        )

    def test_python_none_is_stored_as_sql_null(self, db_session, world):
        row = decision(world)
        accepted(db_session, lambda: db_session.add(row))

        stored = db_session.execute(
            text(
                "SELECT regression_acknowledgements IS NULL, "
                "jsonb_typeof(regression_acknowledgements) "
                "FROM review_decisions WHERE id = :id"
            ),
            {"id": row.id},
        ).one()

        assert stored[0] is True
        assert stored[1] is None

    @pytest.mark.parametrize("kind", ["rejected", "needs_clarification"])
    def test_only_an_approved_decision_may_carry_one(
        self, db_session, world, kind
    ):
        refused(
            db_session,
            self.CHECK,
            lambda: db_session.add(
                decision(
                    world,
                    decision=kind,
                    activity=0,
                    ack={"current_progress": PROGRESS},
                )
            ),
        )

    def test_an_approval_without_an_activity_may_not_carry_one(
        self, db_session, world
    ):
        refused(
            db_session,
            self.CHECK,
            lambda: db_session.add(
                decision(
                    world,
                    activity=None,
                    ack={"current_progress": PROGRESS},
                )
            ),
        )

    @pytest.mark.parametrize(
        "ack",
        [
            pytest.param({}, id="empty object"),
            pytest.param([], id="empty array"),
            pytest.param([PROGRESS], id="array of entries"),
            pytest.param("current_progress", id="top-level string"),
            pytest.param(5, id="top-level number"),
            pytest.param(True, id="top-level boolean"),
            pytest.param(
                {"current_progress": PROGRESS, "other": PROGRESS},
                id="extra top-level key",
            ),
            pytest.param({"other": PROGRESS}, id="unknown top-level key"),
            pytest.param({"progress": PROGRESS}, id="misspelled key"),
            pytest.param({"current_progress": None}, id="null entry"),
            pytest.param({"current_progress": []}, id="array entry"),
            pytest.param({"current_progress": "x"}, id="string entry"),
            pytest.param({"current_progress": {}}, id="empty entry"),
            pytest.param({"status": None}, id="null status entry"),
            pytest.param(
                {"current_progress": {**PROGRESS, "extra": "x"}},
                id="extra entry key",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, reason=...)},
                id="missing reason",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, type=...)},
                id="missing type",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, field=...)},
                id="missing field",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, previous_value=...)},
                id="missing previous_value",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, proposed_value=...)},
                id="missing proposed_value",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, previous_value=100)},
                id="previous_value a JSON number",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, proposed_value=40.0)},
                id="proposed_value a JSON number",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, reason=None)},
                id="reason null",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, reason=7)},
                id="reason a number",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, type=None)},
                id="type null",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, type="completion_withdrawn")},
                id="type for the other field",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, type="made_up")},
                id="unknown type",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, field="status")},
                id="field disagrees with key",
            ),
            pytest.param(
                {"status": with_entry(STATUS, type="progress_decrease")},
                id="status entry with progress type",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, reason="")},
                id="empty reason",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, reason="   ")},
                id="blank reason",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, reason="\n\t")},
                id="whitespace-only reason",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, previous_value="100")},
                id="no decimals",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, previous_value="100.0")},
                id="one decimal",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, previous_value="100.000")},
                id="three decimals",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, previous_value="100.01")},
                id="above 100",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, proposed_value="-1.00")},
                id="negative",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, proposed_value="05.00")},
                id="leading zero",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, proposed_value="abc")},
                id="not a number",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, proposed_value="40.00 ")},
                id="trailing space",
            ),
            pytest.param(
                {"current_progress": with_entry(PROGRESS, proposed_value="1e1.00")},
                id="exponent",
            ),
            pytest.param(
                {
                    "current_progress": with_entry(
                        PROGRESS, previous_value="40.00", proposed_value="40.00"
                    )
                },
                id="equal values are not a decrease",
            ),
            pytest.param(
                {
                    "current_progress": with_entry(
                        PROGRESS, previous_value="40.00", proposed_value="100.00"
                    )
                },
                id="an increase is not a regression",
            ),
            pytest.param(
                {"status": with_entry(STATUS, previous_value="in_progress")},
                id="status previous value not completed",
            ),
            pytest.param(
                {"status": with_entry(STATUS, proposed_value="completed")},
                id="status unchanged",
            ),
            pytest.param(
                {"status": with_entry(STATUS, proposed_value="unknown")},
                id="unknown is never written",
            ),
            pytest.param(
                {"status": with_entry(STATUS, proposed_value="made_up")},
                id="status outside the vocabulary",
            ),
            pytest.param(
                {"status": with_entry(STATUS, previous_value="Completed")},
                id="status wrong case",
            ),
            pytest.param(
                {"current_progress": PROGRESS, "status": {**STATUS, "extra": 1}},
                id="valid progress, malformed status",
            ),
            pytest.param(
                {"current_progress": {**PROGRESS, "reason": " "}, "status": STATUS},
                id="malformed progress, valid status",
            ),
        ],
    )
    def test_a_malformed_acknowledgement_is_refused(
        self, db_session, world, ack
    ):
        refused(
            db_session,
            self.CHECK,
            lambda: db_session.add(decision(world, ack=ack)),
        )

    def test_a_json_null_value_is_refused(self, db_session, world):
        """The ORM never writes it, so reach it with SQL."""
        row = decision(world)
        accepted(db_session, lambda: db_session.add(row))

        refused(
            db_session,
            self.CHECK,
            lambda: db_session.execute(
                text(
                    "UPDATE review_decisions SET "
                    "regression_acknowledgements = 'null'::jsonb "
                    "WHERE id = :id"
                ),
                {"id": row.id},
            ),
        )

    def test_a_malformed_value_is_refused_not_an_error(
        self, db_session, world
    ):
        """
        A non-numeric value must hit the CHECK, not a cast error.

        PostgreSQL evaluates AND operands in no fixed order, so an unguarded
        numeric cast would raise a DataError here instead.
        """
        refused(
            db_session,
            self.CHECK,
            lambda: db_session.add(
                decision(
                    world,
                    ack={
                        "current_progress": with_entry(
                            PROGRESS, previous_value="not a number"
                        )
                    },
                )
            ),
        )


def run(world, **values):
    base = {
        "event_id": world.events[0].id,
        "matcher_version": "planbridge-matcher-4",
        "sequence": 1,
        "outcome": "single_strong_candidate",
        "reasons": ["single_strong_candidate"],
        "top_score": Decimal("0.90000"),
        "margin": Decimal("0.40000"),
        "eligible_count": 2,
        "stored_count": 1,
    }
    base.update(values)
    return MatchingRun(**base)


SCORED = [name for name in MATCHING_RUN_OUTCOMES if name not in (
    "no_candidates", "insufficient_text"
)]


class TestMatchingRunConstraints:
    @pytest.mark.parametrize("outcome", SCORED)
    def test_a_scored_outcome_with_scores_is_accepted(
        self, db_session, world, outcome
    ):
        accepted(
            db_session,
            lambda: db_session.add(run(world, outcome=outcome)),
        )

    @pytest.mark.parametrize("outcome", ["no_candidates", "insufficient_text"])
    def test_an_unscored_outcome_with_no_scores_is_accepted(
        self, db_session, world, outcome
    ):
        accepted(
            db_session,
            lambda: db_session.add(
                run(
                    world,
                    outcome=outcome,
                    top_score=None,
                    margin=None,
                    stored_count=0,
                    reasons=[outcome],
                )
            ),
        )

    def test_a_zero_score_is_a_real_score_for_a_scored_outcome(
        self, db_session, world
    ):
        accepted(
            db_session,
            lambda: db_session.add(
                run(
                    world,
                    outcome="low_confidence",
                    top_score=Decimal("0"),
                    margin=Decimal("0"),
                )
            ),
        )

    @pytest.mark.parametrize("outcome", ["no_candidates", "insufficient_text"])
    def test_an_unscored_outcome_never_stores_zero(
        self, db_session, world, outcome
    ):
        refused(
            db_session,
            "ck_run_scores_exactly_when_scored",
            lambda: db_session.add(
                run(
                    world,
                    outcome=outcome,
                    top_score=Decimal("0"),
                    margin=Decimal("0"),
                    stored_count=0,
                )
            ),
        )

    @pytest.mark.parametrize("missing", ["top_score", "margin"])
    def test_a_scored_outcome_needs_both_scores(
        self, db_session, world, missing
    ):
        refused(
            db_session,
            "ck_run_scores_exactly_when_scored",
            lambda: db_session.add(run(world, **{missing: None})),
        )

    @pytest.mark.parametrize("missing", ["top_score", "margin"])
    def test_an_unscored_outcome_may_not_carry_one_score(
        self, db_session, world, missing
    ):
        values = {"top_score": None, "margin": None}
        values[missing] = Decimal("0.5")

        refused(
            db_session,
            "ck_run_scores_exactly_when_scored",
            lambda: db_session.add(
                run(
                    world,
                    outcome="no_candidates",
                    stored_count=0,
                    **values,
                )
            ),
        )

    def test_an_unknown_outcome_is_refused(self, db_session, world):
        refused(
            db_session,
            "ck_run_outcome",
            lambda: db_session.add(run(world, outcome="made_up")),
        )

    def test_a_locator_conflict_is_a_reason_never_an_outcome(
        self, db_session, world
    ):
        refused(
            db_session,
            "ck_run_outcome",
            lambda: db_session.add(run(world, outcome="locator_conflict")),
        )

    @pytest.mark.parametrize("sequence", [0, -1])
    def test_sequence_starts_at_one(self, db_session, world, sequence):
        refused(
            db_session,
            "ck_run_sequence_positive",
            lambda: db_session.add(run(world, sequence=sequence)),
        )

    @pytest.mark.parametrize(
        "values",
        [
            {"eligible_count": -1, "stored_count": 0},
            {"stored_count": -1},
        ],
    )
    def test_counts_are_not_negative(self, db_session, world, values):
        refused(
            db_session,
            "ck_run_counts_non_negative",
            lambda: db_session.add(run(world, **values)),
        )

    def test_stored_never_exceeds_eligible(self, db_session, world):
        refused(
            db_session,
            "ck_run_stored_within_eligible",
            lambda: db_session.add(
                run(world, eligible_count=1, stored_count=2)
            ),
        )

    @pytest.mark.parametrize("reasons", [[], ["a", "b"]])
    def test_reasons_may_be_empty_or_strings(
        self, db_session, world, reasons
    ):
        accepted(
            db_session,
            lambda: db_session.add(run(world, reasons=reasons)),
        )

    @pytest.mark.parametrize(
        "reasons",
        [{}, "single", 5, None, ["ok", 1], ["ok", None], [["nested"]], [{}]],
        ids=str,
    )
    def test_reasons_must_be_a_list_of_strings(
        self, db_session, world, reasons
    ):
        with pytest.raises(IntegrityError) as caught:
            with db_session.begin_nested():
                db_session.execute(
                    text(
                        "INSERT INTO matching_runs (id, event_id, "
                        "matcher_version, sequence, outcome, reasons, "
                        "top_score, margin, eligible_count, stored_count) "
                        "VALUES (:id, :event, 'v', 1, "
                        "'single_strong_candidate', "
                        "CAST(:reasons AS jsonb), 0.9, 0.4, 2, 1)"
                    ),
                    {
                        "id": uuid4(),
                        "event": world.events[0].id,
                        "reasons": json.dumps(reasons),
                    },
                )

        assert "ck_run_reasons_strings" in str(caught.value.orig)

    @pytest.mark.parametrize(
        "values",
        [
            {"top_score": Decimal("1.00001")},
            {"margin": Decimal("-0.00001")},
        ],
    )
    def test_scores_stay_within_zero_and_one(
        self, db_session, world, values
    ):
        refused(
            db_session,
            "ck_run_score_range",
            lambda: db_session.add(run(world, **values)),
        )

    def test_a_run_needs_a_real_event(self, db_session, world):
        refused(
            db_session,
            "fk_run_event",
            lambda: db_session.add(run(world, event_id=uuid4())),
        )

    def test_an_event_with_a_run_cannot_be_deleted(self, db_session, world):
        accepted(db_session, lambda: db_session.add(run(world)))

        refused(
            db_session,
            "fk_run_event",
            lambda: db_session.execute(
                text("DELETE FROM progress_events WHERE id = :id"),
                {"id": world.events[0].id},
            ),
        )


class TestMatchingRunHistory:
    def test_a_sequence_is_unique_per_event_and_version(
        self, db_session, world
    ):
        accepted(db_session, lambda: db_session.add(run(world)))

        refused(
            db_session,
            "uq_run_event_version_sequence",
            lambda: db_session.add(run(world, stored_count=0)),
        )

    def test_unsettled_runs_accumulate_in_sequence(self, db_session, world):
        accepted(
            db_session,
            lambda: db_session.add_all(
                [
                    run(
                        world,
                        sequence=sequence,
                        outcome="no_candidates",
                        top_score=None,
                        margin=None,
                        eligible_count=0,
                        stored_count=0,
                        reasons=["no_candidates"],
                    )
                    for sequence in (1, 2, 3)
                ]
            ),
        )

    def test_a_run_that_stores_candidates_settles_the_pair(
        self, db_session, world
    ):
        accepted(
            db_session,
            lambda: db_session.add(
                run(
                    world,
                    outcome="no_candidates",
                    top_score=None,
                    margin=None,
                    eligible_count=0,
                    stored_count=0,
                )
            ),
        )
        accepted(
            db_session,
            lambda: db_session.add(run(world, sequence=2, stored_count=1)),
        )

        refused(
            db_session,
            "uq_run_one_settled_per_event_version",
            lambda: db_session.add(run(world, sequence=3, stored_count=2)),
        )

    def test_the_settled_rule_is_per_event(self, db_session, world):
        accepted(
            db_session,
            lambda: db_session.add_all(
                [run(world, event_id=world.events[number].id) for number in (0, 1)]
            ),
        )

    def test_the_settled_rule_is_per_matcher_version(
        self, db_session, world
    ):
        accepted(
            db_session,
            lambda: db_session.add_all(
                [
                    run(world, matcher_version="planbridge-matcher-3"),
                    run(world, matcher_version="planbridge-matcher-4"),
                ]
            ),
        )

    def test_the_settled_index_is_partial_and_unique(self, db_connection):
        row = db_connection.execute(
            text(
                "SELECT indexdef FROM pg_indexes WHERE schemaname='public' "
                "AND indexname = 'uq_run_one_settled_per_event_version'"
            )
        ).scalar_one()

        assert "UNIQUE" in row
        assert "(event_id, matcher_version)" in row
        assert "stored_count > 0" in row.split("WHERE")[1]


class TestLiveSchemaAgreesWithTheModels:
    def test_the_database_has_no_drift_from_the_models(self, db_connection):
        """
        Alembic's own comparison of the live schema with the models.

        This is the check that the migration, as applied, produced exactly
        what the models describe, including every constraint and index.
        """
        context = MigrationContext.configure(
            db_connection, opts={"compare_type": True}
        )

        assert compare_metadata(context, Base.metadata) == []

    def test_the_new_column_and_table_exist_as_specified(
        self, db_connection
    ):
        inspector = inspect(db_connection)
        decision_columns = {
            column["name"]: column
            for column in inspector.get_columns("review_decisions")
        }
        run_columns = {
            column["name"]: column
            for column in inspector.get_columns("matching_runs")
        }

        assert decision_columns["regression_acknowledgements"]["nullable"]
        assert set(run_columns) == {
            "id",
            "event_id",
            "matcher_version",
            "sequence",
            "outcome",
            "reasons",
            "top_score",
            "margin",
            "eligible_count",
            "stored_count",
            "created_at",
        }
        assert run_columns["top_score"]["nullable"]
        assert run_columns["margin"]["nullable"]

        for name in (
            "event_id",
            "matcher_version",
            "sequence",
            "outcome",
            "reasons",
            "eligible_count",
            "stored_count",
            "created_at",
        ):
            assert not run_columns[name]["nullable"], name

    def test_the_database_is_at_the_new_head(self, db_connection):
        assert db_connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one() == REVISION
