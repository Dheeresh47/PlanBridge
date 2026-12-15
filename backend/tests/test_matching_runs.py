"""
Database-backed tests for the matching-run lifecycle (contract 3.8 and 5).

A run and its result rows commit together, so a run is complete if and only
if its row exists. These tests prove the lifecycle (append only where the
situation differs, settle once candidates are stored, never rescore a
settled event), that every run satisfies the database constraints the
service is meant to agree with, and that no failure leaves a partial run.

The concurrency tests use real connections and threads. Each has a twin
that removes the lock and shows the database constraint stopping the
duplicate instead, so both layers are shown to work.
"""

import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, event as sa_event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app import matching_service
from app.matching_config import MATCHER_VERSION_4, current_matcher_config
from app.matching_routing import (
    AMBIGUOUS,
    IDENTIFIER_CONFLICT,
    IDENTIFIER_NOT_FOUND,
    INSUFFICIENT_TEXT,
    LOW_CONFIDENCE,
    NO_CANDIDATES,
    SINGLE_STRONG_CANDIDATE,
    RoutingDecision,
    RoutingError,
)
from app.matching_service import (
    InconsistentRun,
    RunValues,
    _check_run_values,
    _same_run,
    match_event,
)
from app.models import (
    MATCHING_RUN_OUTCOMES,
    MatchingRun,
    MatchResult,
    PlannedActivity,
    ProgressEvent,
    ProgressReport,
    Project,
)
from tests.test_matching_service import count, seed

pytestmark = pytest.mark.integration

D = Decimal
UNSCORED = (NO_CANDIDATES, INSUFFICIENT_TEXT)
TEXTLESS = "..."


def runs_of(session, event_id, version=MATCHER_VERSION_4):
    session.expire_all()

    return tuple(
        session.scalars(
            select(MatchingRun)
            .where(
                MatchingRun.event_id == event_id,
                MatchingRun.matcher_version == version,
            )
            .order_by(MatchingRun.sequence)
        )
    )


def rows_of(session, event_id):
    session.expire_all()

    return tuple(
        session.scalars(
            select(MatchResult)
            .where(MatchResult.event_id == event_id)
            .order_by(MatchResult.rank)
        )
    )


def snapshot(run):
    return (
        run.id, run.sequence, run.outcome, tuple(run.reasons), run.top_score,
        run.margin, run.eligible_count, run.stored_count,
    )


def add_activity(session, project, external_id="A-110",
                 name="Install roof membrane"):
    activity = PlannedActivity(
        project_id=project.id, external_id=external_id, name=name
    )
    session.add(activity)
    session.flush()

    return activity


# ------------------------------------------------------------- lifecycle


class TestNoCandidateRuns:
    def test_a_run_is_persisted_even_with_no_candidate_rows(self, db_session):
        _, _, (event,) = seed(db_session, activities=())

        outcome = match_event(db_session, event.id)
        (run,) = runs_of(db_session, event.id)

        assert outcome.run_written and not outcome.created
        assert outcome.results == ()
        assert (run.sequence, run.outcome) == (1, NO_CANDIDATES)
        assert run.top_score is None and run.margin is None
        assert (run.eligible_count, run.stored_count) == (0, 0)
        assert rows_of(db_session, event.id) == ()

    def test_an_unchanged_situation_writes_nothing_and_returns_the_latest(
        self, db_session
    ):
        _, _, (event,) = seed(db_session, activities=())
        first = match_event(db_session, event.id)

        for _ in range(3):
            again = match_event(db_session, event.id)

            assert not again.run_written
            assert again.run.id == first.run.id

        assert len(runs_of(db_session, event.id)) == 1

    def test_a_changed_schedule_appends_the_next_run_and_keeps_the_first(
        self, db_session
    ):
        project, _, (event,) = seed(db_session, activities=())
        first = match_event(db_session, event.id)
        before = snapshot(first.run)

        add_activity(db_session, project)
        second = match_event(db_session, event.id)
        runs = runs_of(db_session, event.id)

        assert second.run_written and second.created
        assert [run.sequence for run in runs] == [1, 2]
        assert snapshot(runs[0]) == before
        assert runs[1].outcome == SINGLE_STRONG_CANDIDATE

    def test_only_the_latest_run_is_compared_not_every_earlier_one(
        self, db_session
    ):
        """no_candidates, then insufficient_text, then no_candidates again."""
        project, _, (event,) = seed(db_session, statement=TEXTLESS,
                                    activities=())
        match_event(db_session, event.id)
        activity = add_activity(db_session, project)
        match_event(db_session, event.id)

        db_session.delete(activity)
        db_session.flush()
        third = match_event(db_session, event.id)
        runs = runs_of(db_session, event.id)

        assert third.run_written
        assert [(r.sequence, r.outcome) for r in runs] == [
            (1, NO_CANDIDATES),
            (2, INSUFFICIENT_TEXT),
            (3, NO_CANDIDATES),
        ]
        assert all(run.stored_count == 0 for run in runs)

    def test_no_candidates_and_insufficient_text_stay_distinct(
        self, db_session
    ):
        _, _, (empty,) = seed(db_session, statement=TEXTLESS, activities=())
        _, _, (populated,) = seed(db_session, statement=TEXTLESS)

        assert match_event(db_session, empty.id).run.outcome == NO_CANDIDATES
        textless = match_event(db_session, populated.id)

        assert textless.run.outcome == INSUFFICIENT_TEXT
        assert textless.run.top_score is None and textless.run.margin is None
        assert textless.run.stored_count == 0
        assert textless.results == ()

    def test_sequences_are_per_event_and_per_matcher_version(self, db_session):
        project, _, (first, second) = seed(db_session, activities=(),
                                           events=2)
        db_session.add(
            MatchingRun(
                event_id=first.id, matcher_version="another-version",
                sequence=1, outcome=NO_CANDIDATES, reasons=[NO_CANDIDATES],
                eligible_count=0, stored_count=0,
            )
        )
        db_session.flush()

        match_event(db_session, first.id)
        match_event(db_session, second.id)

        assert [r.sequence for r in runs_of(db_session, first.id)] == [1]
        assert [r.sequence for r in runs_of(db_session, second.id)] == [1]


class TestSettledEvents:
    def test_a_run_that_stores_candidates_settles_the_event(self, db_session):
        project, _, (event,) = seed(db_session)
        first = match_event(db_session, event.id)

        assert first.run.stored_count == len(first.results) > 0

        add_activity(db_session, project, "A-130",
                     "Install roof membrane flashing")
        second = match_event(db_session, event.id)

        assert not second.run_written and not second.created
        assert second.run.id == first.run.id
        assert second.run.outcome == first.run.outcome
        assert [r.id for r in second.results] == [r.id for r in first.results]
        assert len(runs_of(db_session, event.id)) == 1

    def test_a_settled_event_is_never_rescored_or_rerouted(
        self, db_session, monkeypatch
    ):
        project, _, (event,) = seed(db_session)
        first = match_event(db_session, event.id)
        add_activity(db_session, project, "A-130", "Install roof flashing")

        def forbidden(*args, **kwargs):
            raise AssertionError("a settled event must not be rescored")

        monkeypatch.setattr(matching_service, "score_candidates", forbidden)
        monkeypatch.setattr(matching_service, "route", forbidden)

        again = match_event(db_session, event.id)

        assert again.run.id == first.run.id

    def test_an_identifier_only_row_settles_with_null_scores(
        self, db_session
    ):
        """insufficient_text may still retain one identifier-only row."""
        _, _, (event,) = seed(db_session, statement=TEXTLESS)
        event.reported_activity_id = "A-110"
        db_session.flush()

        outcome = match_event(db_session, event.id)
        (run,) = runs_of(db_session, event.id)
        (row,) = outcome.results

        assert run.outcome == INSUFFICIENT_TEXT
        assert run.top_score is None and run.margin is None
        assert run.stored_count == 1 and run.eligible_count == 3
        assert (row.rank, row.combined_score) == (1, D("0"))
        assert row.activity.external_id == "A-110"

    def test_that_run_settles_the_event_and_is_not_rescored(
        self, db_session, monkeypatch
    ):
        project, _, (event,) = seed(db_session, statement=TEXTLESS)
        event.reported_activity_id = "A-110"
        db_session.flush()
        first = match_event(db_session, event.id)
        add_activity(db_session, project, "A-999", "Something else")

        monkeypatch.setattr(
            matching_service, "score_candidates",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("rescored")),
        )
        again = match_event(db_session, event.id)

        assert not again.run_written
        assert again.run.id == first.run.id
        assert again.run.top_score is None
        assert len(runs_of(db_session, event.id)) == 1

    def test_a_settled_run_must_agree_with_its_stored_rows(self, db_session):
        _, _, (event,) = seed(db_session)
        match_event(db_session, event.id)
        db_session.execute(
            delete(MatchResult).where(MatchResult.event_id == event.id)
        )

        with pytest.raises(InconsistentRun):
            match_event(db_session, event.id)


class TestLegacyResults:
    def test_results_with_no_run_report_the_outcome_unavailable(
        self, db_session
    ):
        project, _, (event,) = seed(db_session)
        activity = db_session.scalar(
            select(PlannedActivity).where(
                PlannedActivity.project_id == project.id,
                PlannedActivity.external_id == "A-110",
            )
        )
        db_session.add(
            MatchResult(
                event_id=event.id, activity_id=activity.id,
                fuzzy_score=D("1"), tfidf_score=D("1"),
                combined_score=D("1"), explanation="stored earlier",
                rank=1, matcher_version=MATCHER_VERSION_4,
            )
        )
        db_session.flush()

        outcome = match_event(db_session, event.id)

        assert outcome.run is None
        assert not outcome.run_written and not outcome.created
        assert [r.explanation for r in outcome.results] == ["stored earlier"]
        assert runs_of(db_session, event.id) == ()


# ---------------------------------------------------------- score integrity


def scenario(name, db_session):
    """Return the event for one named situation."""
    if name == "no_candidates":
        _, _, (event,) = seed(db_session, activities=())
    elif name == "insufficient_text":
        _, _, (event,) = seed(db_session, statement=TEXTLESS)
    elif name == "insufficient_text_identifier":
        _, _, (event,) = seed(db_session, statement=TEXTLESS)
        event.reported_activity_id = "A-110"
    elif name == "identifier_not_found":
        _, _, (event,) = seed(db_session)
        event.reported_activity_id = "ZZ-9"
    elif name == "identifier_conflict":
        _, _, (event,) = seed(db_session)
        event.reported_activity_id = "A-101"
    elif name == "single_strong_candidate":
        _, _, (event,) = seed(db_session)
    elif name == "low_confidence":
        _, _, (event,) = seed(db_session, statement="Quantum chromatography")
    elif name == "ambiguous":
        _, _, (event,) = seed(
            db_session,
            activities=(("A-1", "Install roof membrane"),
                        ("A-2", "Install roof membrane")),
        )
    else:  # pragma: no cover
        raise AssertionError(name)

    db_session.flush()

    return event


SCENARIOS = [
    ("no_candidates", NO_CANDIDATES),
    ("insufficient_text", INSUFFICIENT_TEXT),
    ("insufficient_text_identifier", INSUFFICIENT_TEXT),
    ("identifier_not_found", IDENTIFIER_NOT_FOUND),
    ("identifier_conflict", IDENTIFIER_CONFLICT),
    ("single_strong_candidate", SINGLE_STRONG_CANDIDATE),
    ("low_confidence", LOW_CONFIDENCE),
    ("ambiguous", AMBIGUOUS),
]


class TestEveryOutcomeSatisfiesTheConstraints:
    def test_the_scenarios_cover_all_seven_outcomes(self):
        assert {outcome for _, outcome in SCENARIOS} == set(
            MATCHING_RUN_OUTCOMES
        )

    @pytest.mark.parametrize("name, expected", SCENARIOS)
    def test_the_stored_run_agrees_with_the_constraints(
        self, db_session, name, expected
    ):
        event = scenario(name, db_session)

        outcome = match_event(db_session, event.id)
        (run,) = runs_of(db_session, event.id)
        rows = rows_of(db_session, event.id)

        assert run.outcome == expected
        assert (run.top_score is None) == (expected in UNSCORED)
        assert (run.margin is None) == (expected in UNSCORED)
        assert run.stored_count == len(rows) <= run.eligible_count
        assert run.sequence == 1
        assert all(isinstance(reason, str) for reason in run.reasons)
        assert outcome.run.id == run.id

        if run.top_score is not None:
            assert D(0) <= run.top_score <= D(1)
            assert D(0) <= run.margin <= D(1)
            # The run's top score is the leading candidate's own score.
            assert run.top_score == rows[0].combined_score

    @pytest.mark.parametrize("name, expected", SCENARIOS)
    def test_the_database_itself_accepts_exactly_that_run(
        self, db_session, name, expected
    ):
        """The same row, checked in SQL, is the constraint's own verdict."""
        event = scenario(name, db_session)
        match_event(db_session, event.id)

        verdict = db_session.execute(
            text(
                "SELECT (outcome IN ('no_candidates', 'insufficient_text')) "
                "= (top_score IS NULL) AND "
                "(outcome IN ('no_candidates', 'insufficient_text')) "
                "= (margin IS NULL) FROM matching_runs "
                "WHERE event_id = :event_id"
            ),
            {"event_id": event.id},
        ).scalar_one()

        assert verdict is True

    def test_a_genuine_zero_score_is_stored_as_zero_not_null(self):
        _check_run_values(RunValues(LOW_CONFIDENCE, (), D("0"), D("0"), 3, 1))

    @pytest.mark.parametrize(
        "values",
        [
            pytest.param(RunValues(NO_CANDIDATES, (), D("0"), D("0"), 0, 0),
                         id="zero for no_candidates"),
            pytest.param(RunValues(INSUFFICIENT_TEXT, (), D("0.5"), None, 1, 0),
                         id="one score for insufficient_text"),
            pytest.param(RunValues(SINGLE_STRONG_CANDIDATE, (), None, None, 3, 1),
                         id="scored outcome without scores"),
            pytest.param(RunValues(LOW_CONFIDENCE, (), D("0.5"), None, 3, 1),
                         id="scored outcome without a margin"),
            pytest.param(RunValues(LOW_CONFIDENCE, (), D("1.00001"), D("0.1"), 3, 1),
                         id="score above 1"),
            pytest.param(RunValues(LOW_CONFIDENCE, (), D("0.5"), D("-0.1"), 3, 1),
                         id="negative margin"),
            pytest.param(RunValues("made_up", (), D("0.5"), D("0.1"), 3, 1),
                         id="unknown outcome"),
            pytest.param(RunValues("locator_conflict", (), D("0.5"), D("0.1"), 3, 1),
                         id="a reason used as an outcome"),
            pytest.param(RunValues(LOW_CONFIDENCE, (), D("0.5"), D("0.1"), -1, 0),
                         id="negative eligible count"),
            pytest.param(RunValues(LOW_CONFIDENCE, (), D("0.5"), D("0.1"), 3, -1),
                         id="negative stored count"),
            pytest.param(RunValues(LOW_CONFIDENCE, (), D("0.5"), D("0.1"), 3, True),
                         id="boolean count"),
            pytest.param(RunValues(LOW_CONFIDENCE, (), D("0.5"), D("0.1"), 1, 2),
                         id="stored above eligible"),
            pytest.param(RunValues(LOW_CONFIDENCE, ("ok", 7), D("0.5"), D("0.1"), 3, 1),
                         id="a reason that is not a string"),
        ],
    )
    def test_an_inconsistent_run_is_refused_before_any_write(self, values):
        with pytest.raises(InconsistentRun):
            _check_run_values(values)

    def test_a_scorer_fault_writes_nothing(self, db_session, monkeypatch):
        _, _, (event,) = seed(db_session)
        real = matching_service.route

        def faulty(result, config):
            good = real(result, config)

            return RoutingDecision(
                outcome=LOW_CONFIDENCE, reasons=good.reasons, escalated=True,
                top_score=None, margin=None, matcher_version=config.version,
            )

        monkeypatch.setattr(matching_service, "route", faulty)

        with pytest.raises(InconsistentRun, match="top_score"):
            match_event(db_session, event.id)

        assert runs_of(db_session, event.id) == ()
        assert rows_of(db_session, event.id) == ()

    @pytest.mark.parametrize(
        "outcome, eligible, stored, top, margin, constraint",
        [
            ("no_candidates", 0, 0, "0.0", "0.0",
             "ck_run_scores_exactly_when_scored"),
            ("low_confidence", 3, 1, "NULL", "NULL",
             "ck_run_scores_exactly_when_scored"),
            ("insufficient_text", 3, 0, "0.5", "NULL",
             "ck_run_scores_exactly_when_scored"),
            ("low_confidence", 3, 1, "1.5", "0.1", "ck_run_score_range"),
            ("low_confidence", 1, 2, "0.5", "0.1",
             "ck_run_stored_within_eligible"),
            ("made_up", 3, 1, "0.5", "0.1", "ck_run_outcome"),
        ],
    )
    def test_the_database_still_refuses_what_the_service_refuses(
        self, db_session, outcome, eligible, stored, top, margin, constraint
    ):
        _, _, (event,) = seed(db_session)

        with pytest.raises(IntegrityError) as caught:
            with db_session.begin_nested():
                db_session.execute(
                    text(
                        "INSERT INTO matching_runs (id, event_id, "
                        "matcher_version, sequence, outcome, reasons, "
                        "eligible_count, stored_count, top_score, margin) "
                        "VALUES (:id, :event, 'v', 1, :outcome, '[]', "
                        f"{eligible}, {stored}, {top}, {margin})"
                    ),
                    {"id": uuid4(), "event": event.id, "outcome": outcome},
                )

        assert constraint in str(caught.value.orig)


class TestWhatCountsAsUnchanged:
    BASE = dict(
        outcome=LOW_CONFIDENCE, reasons=("low_confidence",),
        top_score=D("0.40000"), margin=D("0.10000"), eligible_count=3,
        stored_count=1,
    )

    def latest(self):
        return MatchingRun(
            event_id=uuid4(), matcher_version="v", sequence=1,
            outcome=self.BASE["outcome"], reasons=list(self.BASE["reasons"]),
            top_score=self.BASE["top_score"], margin=self.BASE["margin"],
            eligible_count=self.BASE["eligible_count"],
            stored_count=self.BASE["stored_count"],
        )

    def test_identical_values_are_the_same_run(self):
        assert _same_run(self.latest(), RunValues(**self.BASE))

    @pytest.mark.parametrize(
        "change",
        [
            {"outcome": AMBIGUOUS},
            {"reasons": ("low_confidence", "identifier_absent")},
            {"reasons": ()},
            {"reasons": ("identifier_absent", "low_confidence")},
            {"top_score": D("0.40001")},
            {"top_score": None},
            {"margin": D("0.10001")},
            {"margin": None},
            {"eligible_count": 4},
            {"stored_count": 2},
        ],
        ids=str,
    )
    def test_any_one_difference_makes_it_a_new_run(self, change):
        values = RunValues(**{**self.BASE, **change})

        assert not _same_run(self.latest(), values)

    def test_a_score_of_the_same_value_at_another_scale_is_unchanged(self):
        values = RunValues(**{**self.BASE, "top_score": D("0.4")})

        assert _same_run(self.latest(), values)


# -------------------------------------------------- failures and isolation


# ------------------------------------------ real connections and threads


@pytest.fixture
def rig(test_engine, test_database_url):
    """Committed setups, plus sessions on separate real connections."""
    created = []
    sessions = []
    impatient = create_engine(
        test_database_url,
        poolclass=NullPool,
        connect_args={"options": "-c lock_timeout=5000"},
    )

    def create(**kwargs):
        setup = Session(bind=test_engine)

        try:
            project, report, events = seed(setup, **kwargs)
            ids = (project.id, report.id, [e.id for e in events])
            setup.commit()
        finally:
            setup.close()

        created.append(ids)

        return ids

    def session(*, patient=False):
        new = Session(bind=impatient if not patient else test_engine)
        sessions.append(new)

        return new

    try:
        yield SimpleNamespace(create=create, session=session)
    finally:
        for opened in sessions:
            opened.rollback()
            opened.close()

        cleanup = Session(bind=test_engine)

        try:
            for project_id, report_id, event_ids in created:
                for model in (MatchResult, MatchingRun):
                    cleanup.execute(
                        delete(model).where(model.event_id.in_(event_ids))
                    )

                cleanup.execute(
                    delete(ProgressEvent).where(
                        ProgressEvent.id.in_(event_ids)
                    )
                )
                cleanup.execute(
                    delete(ProgressReport).where(
                        ProgressReport.id == report_id
                    )
                )
                cleanup.execute(
                    delete(PlannedActivity).where(
                        PlannedActivity.project_id == project_id
                    )
                )
                cleanup.execute(
                    delete(Project).where(Project.id == project_id)
                )

            cleanup.commit()
        finally:
            cleanup.close()
            impatient.dispose()


class TestFailuresLeaveNothingBehind:
    """
    Real transactions on committed data.

    A rollback inside the savepoint-based `db_session` would also undo the
    test's own setup, so these tests commit their setup and look at the
    result from an independent connection.
    """

    @pytest.fixture
    def setup(self, rig):
        _, _, (event_id,) = rig.create()

        return SimpleNamespace(
            event_id=event_id,
            matcher=rig.session(patient=True),
            observer=rig.session(patient=True),
        )

    def nothing_stored(self, setup):
        setup.observer.expire_all()

        assert count(setup.observer, MatchingRun,
                     MatchingRun.event_id == setup.event_id) == 0
        assert count(setup.observer, MatchResult,
                     MatchResult.event_id == setup.event_id) == 0

    def recovers(self, setup, monkeypatch):
        monkeypatch.undo()
        outcome = match_event(setup.matcher, setup.event_id)

        assert outcome.run_written and outcome.created
        assert outcome.run.sequence == 1

    def test_a_scoring_failure(self, setup, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("scoring failed")

        monkeypatch.setattr(matching_service, "score_candidates", boom)

        with pytest.raises(RuntimeError, match="scoring failed"):
            match_event(setup.matcher, setup.event_id)

        self.nothing_stored(setup)
        self.recovers(setup, monkeypatch)

    def test_a_routing_failure(self, setup, monkeypatch):
        def boom(*args, **kwargs):
            raise RoutingError("no outcome applies")

        monkeypatch.setattr(matching_service, "route", boom)

        with pytest.raises(RoutingError):
            match_event(setup.matcher, setup.event_id)

        self.nothing_stored(setup)
        self.recovers(setup, monkeypatch)

    def test_an_inconsistent_run_is_refused_before_any_write(
        self, setup, monkeypatch
    ):
        real = matching_service.route

        def faulty(result, config):
            good = real(result, config)

            return RoutingDecision(
                outcome=LOW_CONFIDENCE, reasons=good.reasons, escalated=True,
                top_score=None, margin=None, matcher_version=config.version,
            )

        monkeypatch.setattr(matching_service, "route", faulty)

        with pytest.raises(InconsistentRun, match="top_score"):
            match_event(setup.matcher, setup.event_id)

        self.nothing_stored(setup)
        self.recovers(setup, monkeypatch)

    def test_a_failure_inserting_the_run(self, setup, monkeypatch):
        def boom(mapper, connection, target):
            raise RuntimeError("run insert failed")

        sa_event.listen(MatchingRun, "before_insert", boom)

        try:
            with pytest.raises(RuntimeError, match="run insert failed"):
                match_event(setup.matcher, setup.event_id)
        finally:
            sa_event.remove(MatchingRun, "before_insert", boom)

        self.nothing_stored(setup)
        self.recovers(setup, monkeypatch)

    def test_a_failure_after_the_rows_were_inserted_removes_them_too(
        self, setup, monkeypatch
    ):
        inserted = []

        def record_row(mapper, connection, target):
            inserted.append("row")

        def run_fails_last(mapper, connection, target):
            inserted.append("run")
            raise RuntimeError("run insert failed late")

        sa_event.listen(MatchResult, "after_insert", record_row)
        sa_event.listen(MatchingRun, "after_insert", run_fails_last)

        try:
            with pytest.raises(RuntimeError, match="run insert failed late"):
                match_event(setup.matcher, setup.event_id)
        finally:
            sa_event.remove(MatchResult, "after_insert", record_row)
            sa_event.remove(MatchingRun, "after_insert", run_fails_last)

        # The rows were already inserted when the run failed; none survives.
        assert inserted[-1] == "run" and "row" in inserted[:-1]
        self.nothing_stored(setup)
        self.recovers(setup, monkeypatch)

    def test_a_database_refusal_of_a_row_removes_the_run_too(
        self, setup, monkeypatch
    ):
        """A real constraint failure mid-write: a null explanation."""
        monkeypatch.setattr(
            matching_service, "explain_candidate", lambda *a, **k: None
        )

        with pytest.raises(IntegrityError):
            match_event(setup.matcher, setup.event_id)

        self.nothing_stored(setup)
        self.recovers(setup, monkeypatch)

    def test_a_commit_failure_after_everything_was_flushed(
        self, setup, monkeypatch
    ):
        seen = {}

        def failing_commit():
            seen["runs"] = count(
                setup.matcher, MatchingRun,
                MatchingRun.event_id == setup.event_id,
            )
            raise RuntimeError("commit failed")

        monkeypatch.setattr(setup.matcher, "commit", failing_commit)

        with pytest.raises(RuntimeError, match="commit failed"):
            match_event(setup.matcher, setup.event_id)

        assert seen["runs"] == 1
        self.nothing_stored(setup)
        monkeypatch.undo()
        assert match_event(setup.matcher, setup.event_id).run_written

    def test_an_unknown_event_writes_nothing(self, setup):
        with pytest.raises(matching_service.UnknownEvent):
            match_event(setup.matcher, uuid4())

        self.nothing_stored(setup)

    def test_a_held_gate_writes_no_run(self, rig):
        _, _, (event_id,) = rig.create(reported_project_id=None)
        matcher = rig.session(patient=True)

        outcome = match_event(matcher, event_id)

        assert outcome.run is None and not outcome.run_written
        assert count(rig.session(patient=True), MatchingRun,
                     MatchingRun.event_id == event_id) == 0


def start_without_committing(session, event_id):
    """Do a matching run's real work and keep its transaction open."""
    return matching_service._match(
        session, event_id, current_matcher_config()
    )


def in_thread(function, *args):
    executor = ThreadPoolExecutor(max_workers=1)

    return executor, executor.submit(function, *args)


class TestAtomicVisibility:
    def test_an_uncommitted_run_is_invisible_to_another_connection(self, rig):
        _, _, (event_id,) = rig.create()
        holder, observer = rig.session(), rig.session()

        start_without_committing(holder, event_id)

        assert count(observer, MatchingRun,
                     MatchingRun.event_id == event_id) == 0
        assert count(observer, MatchResult,
                     MatchResult.event_id == event_id) == 0

    def test_a_committed_run_is_visible_with_all_its_rows(self, rig):
        _, _, (event_id,) = rig.create()
        holder, observer = rig.session(), rig.session()

        outcome = start_without_committing(holder, event_id)
        holder.commit()
        observer.expire_all()

        assert count(observer, MatchingRun,
                     MatchingRun.event_id == event_id) == 1
        assert count(observer, MatchResult,
                     MatchResult.event_id == event_id) == len(outcome.results)

    def test_a_rolled_back_run_never_appears(self, rig):
        _, _, (event_id,) = rig.create()
        holder, observer = rig.session(), rig.session()

        start_without_committing(holder, event_id)
        holder.rollback()

        assert count(observer, MatchingRun,
                     MatchingRun.event_id == event_id) == 0
        assert count(observer, MatchResult,
                     MatchResult.event_id == event_id) == 0


class TestConcurrentMatching:
    def test_a_second_call_waits_then_returns_the_first_run(self, rig):
        _, _, (event_id,) = rig.create()
        holder, matcher = rig.session(), rig.session()
        start_without_committing(holder, event_id)

        executor, future = in_thread(match_event, matcher, event_id)
        time.sleep(0.6)

        assert not future.done(), "the second call must wait for the lock"

        holder.commit()
        outcome = future.result(timeout=10)
        executor.shutdown()
        observer = rig.session()

        assert not outcome.run_written and not outcome.created
        assert outcome.run.sequence == 1
        assert count(observer, MatchingRun,
                     MatchingRun.event_id == event_id) == 1
        assert count(observer, MatchResult,
                     MatchResult.event_id == event_id) == outcome.run.stored_count

    def test_without_the_event_lock_the_database_stops_the_duplicate(
        self, rig, monkeypatch
    ):
        _, _, (event_id,) = rig.create()
        holder, matcher = rig.session(), rig.session()
        start_without_committing(holder, event_id)
        monkeypatch.setattr(matching_service, "EVENT_LOCK", None)

        executor, future = in_thread(match_event, matcher, event_id)
        time.sleep(0.6)
        holder.commit()

        with pytest.raises(IntegrityError):
            future.result(timeout=10)

        executor.shutdown()
        observer = rig.session()

        assert count(observer, MatchingRun,
                     MatchingRun.event_id == event_id) == 1
        assert count(observer, MatchResult, MatchResult.event_id == event_id) \
            == observer.scalar(
                select(MatchingRun.stored_count).where(
                    MatchingRun.event_id == event_id
                )
            )

    def test_concurrent_no_candidate_calls_leave_one_run(self, rig):
        _, _, (event_id,) = rig.create(activities=())
        holder, matcher = rig.session(), rig.session()
        start_without_committing(holder, event_id)

        executor, future = in_thread(match_event, matcher, event_id)
        time.sleep(0.6)

        assert not future.done()

        holder.commit()
        outcome = future.result(timeout=10)
        executor.shutdown()

        assert not outcome.run_written
        assert outcome.run.sequence == 1
        assert count(rig.session(), MatchingRun,
                     MatchingRun.event_id == event_id) == 1

    def test_without_the_lock_the_sequence_constraint_stops_a_second_run(
        self, rig, monkeypatch
    ):
        _, _, (event_id,) = rig.create(activities=())
        holder, matcher = rig.session(), rig.session()
        start_without_committing(holder, event_id)
        monkeypatch.setattr(matching_service, "EVENT_LOCK", None)

        executor, future = in_thread(match_event, matcher, event_id)
        time.sleep(0.6)
        holder.commit()

        with pytest.raises(IntegrityError) as caught:
            future.result(timeout=10)

        executor.shutdown()

        assert "uq_run_event_version_sequence" in str(caught.value.orig)
        assert count(rig.session(), MatchingRun,
                     MatchingRun.event_id == event_id) == 1

    def test_events_of_one_report_are_matched_independently(self, rig):
        _, _, (first, second) = rig.create(events=2)
        holder, matcher = rig.session(), rig.session()
        start_without_committing(holder, first)

        outcome = match_event(matcher, second)

        assert outcome.run_written and outcome.run.event_id == second
        holder.commit()

    def test_a_correction_holding_the_report_blocks_matching(self, rig):
        _, report_id, (event_id,) = rig.create()
        holder, matcher = rig.session(), rig.session()
        holder.execute(
            text("SELECT id FROM progress_reports WHERE id = :id "
                 "FOR NO KEY UPDATE"),
            {"id": report_id},
        )

        executor, future = in_thread(match_event, matcher, event_id)
        time.sleep(0.6)

        assert not future.done()

        holder.commit()
        assert future.result(timeout=10).run_written
        executor.shutdown()

    def test_locks_are_still_taken_report_before_event(self, rig):
        _, report_id, (event_id,) = rig.create()
        matcher = rig.session(patient=True)
        statements = []

        def capture(conn, cursor, statement, *rest):
            statements.append(" ".join(statement.split()))

        engine = matcher.get_bind()
        sa_event.listen(engine, "before_cursor_execute", capture)

        try:
            match_event(matcher, event_id)
        finally:
            sa_event.remove(engine, "before_cursor_execute", capture)

        report_at = next(
            i for i, s in enumerate(statements)
            if "FROM progress_reports" in s and s.endswith("FOR SHARE")
        )
        event_at = next(
            i for i, s in enumerate(statements)
            if "FROM progress_events" in s and s.endswith("FOR NO KEY UPDATE")
        )
        run_reads = [
            i for i, s in enumerate(statements) if "FROM matching_runs" in s
        ]

        assert report_at < event_at
        # The run history is read only after both locks are held.
        assert run_reads and min(run_reads) > event_at
        assert not any(
            "planned_activities" in s and "FOR " in s for s in statements
        )
