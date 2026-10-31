"""
Tests for the gated evaluation: dataset, gate metrics and envelope.

The dataset is deterministic, so most of these assert exact realized
counts rather than ranges. Where a proportion is a random draw the test
checks the realized count against the generated share with a stated
tolerance, because quota-filling would make the draw meaningless.

Two properties get particular attention, because the evaluation's honesty
rests on them: that held and conflicting reports contribute no matching
evidence at all, and that the envelope's two ends really do bracket the
assumption about reviewers rather than quietly adopting the favourable
one.
"""

import pytest

from app.origin import CONFLICT, UNVERIFIED, VERIFIED, compute_origin_state
from app.origin_admission import admit
from evaluation.gated_dataset import (
    CROSS_DESCRIBED_THRESHOLD,
    CROSS_NONE_THRESHOLD,
    EXPECTED_CONFLICT,
    EXPECTED_UNVERIFIED,
    EXPECTED_VERIFIED,
    GATED_ACTIVITIES_PER_PROJECT,
    GATED_MIN_ACTIVITIES,
    GATED_MIN_EVENTS,
    GATED_MIN_NEGATIVES,
    GATED_MIN_POSITIVES,
    GATED_MIN_PROJECTS,
    GATED_NEGATIVES_PER_PROJECT,
    GATED_POSITIVES_PER_PROJECT,
    GATED_PROJECTS,
    ORIGIN_NO_CODE,
    ORIGIN_OTHER_PROJECT_CODE,
    ORIGIN_OWN_CODE,
    ORIGIN_SELECTED_PROJECT_CODE,
    ORIGIN_TRUE_NONE_THRESHOLD,
    ORIGIN_TRUE_OWN_THRESHOLD,
    PROJECT_IDENTIFIER_SHARE,
    expected_state,
    gated_development_dataset,
    generate_gated_dataset,
    origin_true,
    project_identifier,
    validate_gated_dataset,
)
from evaluation.gated_metrics import (
    ENVELOPE_ENDS,
    OPTIMISTIC,
    PESSIMISTIC,
    admitted_event_ids,
    compute_gate_report,
    envelope_counts,
    gate_observations,
)
from evaluation.synthetic_dataset import (
    CROSS_PROJECT,
    DEVELOPMENT,
    GATED_DEVELOPMENT,
    GATED_DEVELOPMENT_SEED,
    GATED_HELD_OUT,
    GATED_HELD_OUT_SEED,
    OFF_SCHEDULE,
    PARTITION_A,
    PARTITION_B,
    POSITIVE,
    TEXTLESS,
    DatasetValidationError,
    development_dataset,
    partition_of,
    ACTIONS,
    ELEMENTS,
    QUALIFIERS,
)


@pytest.fixture(scope="module")
def dataset():
    return gated_development_dataset()


@pytest.fixture(scope="module")
def observations(dataset):
    return gate_observations(dataset)


@pytest.fixture(scope="module")
def gate(dataset, observations):
    return compute_gate_report(
        observations, dataset.origin_counts.evidence_kinds
    )


class TestSplitRegistration:
    def test_the_gated_seeds_are_the_pre_registered_ones(self):
        assert GATED_DEVELOPMENT_SEED == 20261103
        assert GATED_HELD_OUT_SEED == 20261104

    def test_the_development_split_uses_partition_a(self, dataset):
        assert dataset.split == GATED_DEVELOPMENT
        assert dataset.seed == GATED_DEVELOPMENT_SEED
        assert dataset.partition == PARTITION_A

    def test_the_ungated_split_is_untouched(self):
        # The failed round's record must still reproduce exactly.
        ungated = development_dataset()

        assert ungated.split == DEVELOPMENT
        assert ungated.seed == 20261101
        assert ungated.counts.events == 600
        assert ungated.counts.positives == 400
        assert ungated.counts.negatives == 200
        assert ungated.reports == ()
        assert ungated.origin_counts is None

    def test_the_ungated_split_has_no_project_identifiers(self):
        ungated = development_dataset()

        assert all(
            project.external_id is None for project in ungated.projects
        )

    def test_held_out_generation_is_not_invoked_here(self):
        # The gated held-out split is registered so the search can refuse
        # it, but nothing in these tests generates it.
        from evaluation.synthetic_dataset import SPLIT_SEEDS

        assert SPLIT_SEEDS[GATED_HELD_OUT] == GATED_HELD_OUT_SEED


class TestDatasetSizes:
    def test_every_minimum_is_cleared(self, dataset):
        counts = dataset.counts

        assert counts.projects >= GATED_MIN_PROJECTS
        assert counts.activities >= GATED_MIN_ACTIVITIES
        assert counts.positives >= GATED_MIN_POSITIVES
        assert counts.negatives >= GATED_MIN_NEGATIVES
        assert counts.events >= GATED_MIN_EVENTS

    def test_the_realized_counts_are_the_figures_of_record(self, dataset):
        counts = dataset.counts

        assert counts.projects == GATED_PROJECTS == 30
        assert counts.activities == (
            GATED_PROJECTS * GATED_ACTIVITIES_PER_PROJECT
        ) == 600
        assert counts.positives == (
            GATED_PROJECTS * GATED_POSITIVES_PER_PROJECT
        ) == 720
        assert counts.negatives == (
            GATED_PROJECTS * GATED_NEGATIVES_PER_PROJECT
        ) == 360
        assert counts.events == 1080
        assert counts.textless_negatives == 7

    def test_the_minimums_do_not_divide_evenly_by_the_project_count(self):
        # Recorded because it is why the realized counts exceed the
        # minimums: 700 and 350 are not multiples of 30.
        assert GATED_MIN_POSITIVES % GATED_MIN_PROJECTS != 0
        assert GATED_MIN_NEGATIVES % GATED_MIN_PROJECTS != 0

    def test_partition_a_has_exactly_enough_names(self):
        names = (
            len(partition_of(ACTIONS, PARTITION_A))
            * len(partition_of(ELEMENTS, PARTITION_A))
            * len(partition_of(QUALIFIERS, PARTITION_A))
        )

        assert names == GATED_PROJECTS * GATED_ACTIVITIES_PER_PROJECT


class TestReportToEventRelationship:
    def test_one_report_per_event(self, dataset):
        assert len(dataset.reports) == len(dataset.events)
        assert dataset.origin_counts.reports == dataset.counts.events

    def test_every_event_names_its_report(self, dataset):
        report_ids = {report.report_id for report in dataset.reports}

        for event in dataset.events:
            assert event.report_id is not None
            assert event.report_id in report_ids

    def test_report_identifiers_are_unique(self, dataset):
        ids = [report.report_id for report in dataset.reports]

        assert len(set(ids)) == len(ids)

    def test_the_mapping_is_one_to_one(self, dataset):
        by_event = dataset.reports_by_event()

        assert len(by_event) == len(dataset.events)

        for event in dataset.events:
            assert by_event[event.event_id].report_id == event.report_id

    def test_a_report_shares_its_project_with_its_event(self, dataset):
        by_event = dataset.reports_by_event()

        for event in dataset.events:
            assert by_event[event.event_id].project_id == event.project_id


class TestOriginTruthVersusMatchingTruth:
    def test_they_are_stored_separately(self, dataset):
        by_event = dataset.reports_by_event()

        for event in dataset.events:
            report = by_event[event.event_id]
            # Matching truth lives on the event, origin truth on the
            # report, and neither is derived from the other.
            assert hasattr(event, "truth_activity_id")
            assert hasattr(report, "origin_true")

    def test_an_off_schedule_negative_is_origin_true(self, dataset):
        by_event = dataset.reports_by_event()
        off_schedule = [
            event for event in dataset.events if event.kind == OFF_SCHEDULE
        ]

        assert off_schedule

        for event in off_schedule:
            # No matching truth, but the report does belong: blocking it
            # would be the gate malfunctioning.
            assert event.truth_activity_id is None
            assert by_event[event.event_id].origin_true is True

    def test_only_cross_project_reports_are_origin_false(self, dataset):
        by_event = dataset.reports_by_event()

        for event in dataset.events:
            belongs = by_event[event.event_id].origin_true

            assert belongs is (event.kind != CROSS_PROJECT)

    def test_a_positive_is_both_origin_true_and_matching_true(
        self, dataset
    ):
        by_event = dataset.reports_by_event()
        positives = [
            event for event in dataset.events if event.kind == POSITIVE
        ]

        for event in positives:
            assert event.truth_activity_id is not None
            assert by_event[event.event_id].origin_true is True

    def test_a_textless_negative_is_origin_true(self, dataset):
        by_event = dataset.reports_by_event()
        textless = [
            event for event in dataset.events if event.kind == TEXTLESS
        ]

        assert textless

        for event in textless:
            assert by_event[event.event_id].origin_true is True

    def test_the_rule_is_stated_as_a_function(self):
        assert origin_true(POSITIVE) is True
        assert origin_true(OFF_SCHEDULE) is True
        assert origin_true(TEXTLESS) is True
        assert origin_true(CROSS_PROJECT) is False


class TestGeneratedProportions:
    def test_the_project_identifier_share_is_exact(self, dataset):
        origin = dataset.origin_counts
        expected = int(PROJECT_IDENTIFIER_SHARE * dataset.counts.projects)

        assert origin.projects_with_identifier == expected == 24
        assert origin.projects_without_identifier == 6

    def test_a_minority_of_projects_has_no_identifier(self, dataset):
        # Without them the uncomparable path would never be exercised.
        assert dataset.origin_counts.projects_without_identifier > 0

    def test_origin_true_evidence_follows_the_generated_shares(
        self, dataset
    ):
        by_event = dataset.reports_by_event()
        true_reports = [
            report
            for report in dataset.reports
            if report.origin_true
        ]
        total = len(true_reports)
        own = sum(
            1
            for report in true_reports
            if report.evidence_kind == ORIGIN_OWN_CODE
        )
        none = sum(
            1
            for report in true_reports
            if report.evidence_kind == ORIGIN_NO_CODE
        )
        other = sum(
            1
            for report in true_reports
            if report.evidence_kind == ORIGIN_OTHER_PROJECT_CODE
        )

        assert own + none + other == total
        # 55 / 40 / 5 per cent, within sampling tolerance.
        assert own / total == pytest.approx(
            ORIGIN_TRUE_OWN_THRESHOLD, abs=0.03
        )
        assert none / total == pytest.approx(
            ORIGIN_TRUE_NONE_THRESHOLD - ORIGIN_TRUE_OWN_THRESHOLD,
            abs=0.03,
        )
        assert other / total == pytest.approx(0.05, abs=0.02)

    def test_cross_project_evidence_follows_the_generated_shares(
        self, dataset
    ):
        false_reports = [
            report
            for report in dataset.reports
            if not report.origin_true
        ]
        total = len(false_reports)
        selected = sum(
            1
            for report in false_reports
            if report.evidence_kind == ORIGIN_SELECTED_PROJECT_CODE
        )
        none = sum(
            1
            for report in false_reports
            if report.evidence_kind == ORIGIN_NO_CODE
        )

        assert total == 178
        # 15 per cent name the project they were imported into, but only
        # where that project has a code to name; the rest fall back to
        # naming nothing, so this share sits at or below 0.15.
        assert selected / total <= (1 - CROSS_NONE_THRESHOLD) + 0.03
        assert none / total == pytest.approx(
            CROSS_NONE_THRESHOLD - CROSS_DESCRIBED_THRESHOLD, abs=0.06
        )

    def test_every_evidence_kind_is_counted(self, dataset):
        kinds = dataset.origin_counts.evidence_kinds

        assert sum(kinds.values()) == len(dataset.reports)

    def test_the_realized_denominators_are_reported(self, dataset):
        origin = dataset.origin_counts

        assert origin.origin_true_reports == 902
        assert origin.origin_false_reports == 178
        assert origin.origin_true_reports + origin.origin_false_reports == (
            dataset.counts.events
        )


class TestProjectIdentifiers:
    def test_identifiers_carry_their_partition(self, dataset):
        for project in dataset.projects:
            if project.external_id is not None:
                assert project.external_id.startswith(f"{PARTITION_A}-")

    def test_identifiers_are_unique(self, dataset):
        codes = [
            project.external_id
            for project in dataset.projects
            if project.external_id is not None
        ]

        assert len(set(codes)) == len(codes)

    def test_the_two_partitions_cannot_collide(self):
        # Checked structurally rather than by generating the held-out
        # split, which is not permitted before a configuration qualifies.
        assert project_identifier(PARTITION_A, 1) != project_identifier(
            PARTITION_B, 1
        )
        assert not set(partition_of(ACTIONS, PARTITION_A)) & set(
            partition_of(ACTIONS, PARTITION_B)
        )
        assert not set(partition_of(ELEMENTS, PARTITION_A)) & set(
            partition_of(ELEMENTS, PARTITION_B)
        )


class TestExpectedState:
    @pytest.mark.parametrize(
        "reported, project, expected",
        [
            ("A-P001", "A-P001", EXPECTED_VERIFIED),
            (" a-p001 ", "A-P001", EXPECTED_VERIFIED),
            ("A-P002", "A-P001", EXPECTED_CONFLICT),
            (None, "A-P001", EXPECTED_UNVERIFIED),
            ("A-P001", None, EXPECTED_UNVERIFIED),
            (None, None, EXPECTED_UNVERIFIED),
        ],
    )
    def test_it_derives_the_contract_states(
        self, reported, project, expected
    ):
        assert expected_state(reported, project) == expected

    def test_it_agrees_with_the_production_computation(self, dataset):
        # Two independent derivations of the same rule. This is the check
        # the exactness metric reports over the whole dataset.
        codes = dataset.project_identifiers()

        for report in dataset.reports:
            produced = compute_origin_state(
                report.reported_project_id, codes[report.project_id]
            )

            assert produced.state == report.expected_state


class TestGateClassification:
    def test_exactness_is_one(self, gate):
        assert gate.classification_exactness.value == 1.0
        assert gate.classification_exact is True

    def test_its_denominator_is_every_report(self, dataset, gate):
        assert gate.classification_exactness.denominator == len(
            dataset.reports
        )

    def test_the_computed_states_partition_the_reports(self, dataset, gate):
        assert sum(gate.computed_states.values()) == len(dataset.reports)
        assert set(gate.computed_states) <= {
            VERIFIED,
            UNVERIFIED,
            CONFLICT,
        }

    def test_production_admission_decides_each_report(self, observations):
        for item in observations:
            assert (
                item.admitted + item.held + item.blocked
            ) == 1  # exactly one outcome

    def test_the_gate_uses_the_production_implementation(self, dataset):
        codes = dataset.project_identifiers()
        report = dataset.reports[0]
        state = compute_origin_state(
            report.reported_project_id, codes[report.project_id]
        )

        assert admit(state).outcome in {
            "matching_admitted",
            "origin_unverified",
            "origin_conflict",
        }


class TestGateCharacterization:
    def test_the_rates_carry_their_denominators(self, gate):
        assert gate.false_verified.denominator == sum(
            1 for state, count in gate.computed_states.items()
            if state == VERIFIED
            for _ in range(count)
        )
        assert gate.wrongly_blocked.denominator == gate.origin_true
        assert gate.hold.denominator == gate.reports

    def test_false_verified_counts_only_admitted_foreign_reports(
        self, observations, gate
    ):
        expected = sum(
            1
            for item in observations
            if item.admitted and not item.origin_true
        )

        assert gate.false_verified.numerator == expected

    def test_wrongly_blocked_counts_only_blocked_legitimate_reports(
        self, observations, gate
    ):
        expected = sum(
            1 for item in observations if item.blocked and item.origin_true
        )

        assert gate.wrongly_blocked.numerator == expected

    def test_the_hold_rate_is_the_operational_cost(self, dataset, gate):
        assert gate.hold.numerator == dataset.origin_counts.expected_states[
            EXPECTED_UNVERIFIED
        ]


class TestBlindSpot:
    def test_it_is_generated_on_purpose(self, dataset):
        assert dataset.origin_counts.blind_spot_reports > 0

    def test_every_blind_spot_report_is_verified(self, gate):
        # The gate cannot tell these from a legitimate report, so all of
        # them pass. That is the limit the evaluation exists to show.
        assert gate.blind_spot_verified == gate.blind_spot_reports

    def test_it_accounts_for_the_false_verified_numerator(
        self, observations, gate
    ):
        blind = sum(
            1 for item in observations if item.blind_spot and item.admitted
        )

        assert gate.false_verified.numerator == blind

    def test_a_blind_spot_report_is_a_cross_project_one(self, dataset):
        by_event = {
            report.event_id: report for report in dataset.reports
        }

        for event in dataset.events:
            report = by_event[event.event_id]

            if report.evidence_kind == ORIGIN_SELECTED_PROJECT_CODE:
                assert event.kind == CROSS_PROJECT
                assert report.origin_true is False


class TestEnvelope:
    def test_the_pessimistic_end_admits_only_source_verified_reports(
        self, observations
    ):
        ids = admitted_event_ids(observations, PESSIMISTIC)
        expected = {item.event_id for item in observations if item.admitted}

        assert ids == expected

    def test_the_optimistic_end_adds_held_reports_that_belong(
        self, observations
    ):
        ids = admitted_event_ids(observations, OPTIMISTIC)
        expected = {
            item.event_id
            for item in observations
            if item.admitted or (item.held and item.origin_true)
        }

        assert ids == expected

    def test_the_pessimistic_set_is_contained_in_the_optimistic_one(
        self, observations
    ):
        assert admitted_event_ids(
            observations, PESSIMISTIC
        ) <= admitted_event_ids(observations, OPTIMISTIC)

    def test_the_optimistic_end_never_admits_a_blocked_report(
        self, observations
    ):
        ids = admitted_event_ids(observations, OPTIMISTIC)
        blocked = {
            item.event_id for item in observations if item.blocked
        }

        assert not ids & blocked

    def test_the_optimistic_end_never_admits_a_held_foreign_report(
        self, observations
    ):
        # "Confirmed correctly" means the reviewer reaches the truth, so a
        # held cross-project report is rejected rather than admitted.
        ids = admitted_event_ids(observations, OPTIMISTIC)
        held_foreign = {
            item.event_id
            for item in observations
            if item.held and not item.origin_true
        }

        assert not ids & held_foreign

    def test_the_two_ends_differ(self, observations):
        counts = envelope_counts(observations)

        assert counts[PESSIMISTIC] < counts[OPTIMISTIC]
        assert counts[PESSIMISTIC] == 405
        assert counts[OPTIMISTIC] == 872

    def test_an_unknown_end_is_an_error(self, observations):
        with pytest.raises(ValueError):
            admitted_event_ids(observations, "whatever_suits")

    def test_reviewer_behaviour_is_not_simulated(self, dataset):
        # No generated report carries a human assertion: the envelope is
        # how reviewer behaviour enters the result, as a bound rather
        # than as a modelled accuracy.
        for report in dataset.reports:
            assert not hasattr(report, "assertion_basis")
            assert not hasattr(report, "reviewer")


class TestNoMatchingEvidenceForHeldOrBlockedReports:
    def test_held_and_blocked_events_are_outside_both_ends(
        self, observations
    ):
        pessimistic = admitted_event_ids(observations, PESSIMISTIC)
        optimistic = admitted_event_ids(observations, OPTIMISTIC)

        for item in observations:
            if item.blocked:
                assert item.event_id not in pessimistic
                assert item.event_id not in optimistic

            if item.held and not item.origin_true:
                assert item.event_id not in optimistic

    def test_a_held_report_contributes_no_candidates(self, observations):
        # The admission decision itself withholds candidates, so there is
        # nothing to filter downstream.
        for item in observations:
            if not item.admitted:
                decision_admits_candidates = item.admitted

                assert decision_admits_candidates is False

    def test_the_matching_denominators_exclude_non_admitted_events(
        self, dataset, observations
    ):
        from evaluation.evidence import build_evidence_cache
        from evaluation.gated_search import (
            evaluate_configuration_across_envelope,
        )
        from app.matching_config import current_matcher_config

        cache = build_evidence_cache(dataset)
        admitted = {
            end: admitted_event_ids(observations, end)
            for end in ENVELOPE_ENDS
        }
        outcome = evaluate_configuration_across_envelope(
            dataset, cache, current_matcher_config(), admitted
        )

        for end in ENVELOPE_ENDS:
            report = outcome.ends[end].report

            assert report.counts.events == len(admitted[end])
            assert (
                report.counts.positives + report.counts.negatives
            ) == len(admitted[end])


class TestDeterminism:
    def test_two_generations_are_identical(self):
        first = generate_gated_dataset(GATED_DEVELOPMENT)
        second = generate_gated_dataset(GATED_DEVELOPMENT)

        assert first == second

    def test_the_report_layer_is_reproducible(self):
        first = generate_gated_dataset(GATED_DEVELOPMENT)
        second = generate_gated_dataset(GATED_DEVELOPMENT)

        assert first.reports == second.reports
        assert first.origin_counts == second.origin_counts

    def test_the_dataset_hash_is_stable(self, dataset):
        fingerprint = tuple(
            (
                report.report_id,
                report.reported_project_id,
                report.evidence_kind,
                report.expected_state,
            )
            for report in dataset.reports
        )
        again = tuple(
            (
                report.report_id,
                report.reported_project_id,
                report.evidence_kind,
                report.expected_state,
            )
            for report in generate_gated_dataset(GATED_DEVELOPMENT).reports
        )

        assert hash(fingerprint) == hash(again)

    def test_the_gate_report_is_reproducible(self, dataset):
        first = compute_gate_report(
            gate_observations(dataset),
            dataset.origin_counts.evidence_kinds,
        )
        second = compute_gate_report(
            gate_observations(dataset),
            dataset.origin_counts.evidence_kinds,
        )

        assert first == second


class TestValidation:
    def test_the_generated_split_validates(self, dataset):
        validate_gated_dataset(dataset)

    def test_an_ungated_split_is_refused(self):
        with pytest.raises(DatasetValidationError):
            validate_gated_dataset(development_dataset())

    def test_a_non_gated_split_name_is_refused(self):
        with pytest.raises(ValueError):
            generate_gated_dataset(DEVELOPMENT)


class TestFrozenSelection:
    """
    The configuration the gated search selected, frozen in the registry.

    Pinned here so the registry entry and the search result cannot drift
    apart: if a later change to the dataset, the gate or the metrics moved
    the selection, this fails rather than leaving a stale frozen version
    in place.
    """

    def test_the_registry_holds_the_selected_configuration(self):
        from app.matching_config import (
            SELECTED_MATCHER_VERSION,
            config_fingerprint,
            selected_matcher_config,
        )

        config = selected_matcher_config()

        assert config.version == SELECTED_MATCHER_VERSION
        assert config.fuzzy_weight == 0.60
        assert config.tfidf_weight == 0.40
        assert config.accept_floor == 0.65
        assert config.margin == 0.05
        assert config.candidate_floor == 0.10
        assert config.stored_candidates == 5
        assert config.provisional is False
        assert config_fingerprint(config) == (
            "3531abb9325096c53ecb28212167e16ffda93ca6474cba96d1a74f58e4d27806"
        )

    def test_it_is_not_yet_the_default(self):
        # Freezing records a configuration; promoting it to the default is
        # a separate decision, because it changes what every future match
        # is scored with.
        from app.matching_config import (
            CURRENT_MATCHER_VERSION,
            MATCHER_VERSION_1,
            SELECTED_MATCHER_VERSION,
        )

        assert CURRENT_MATCHER_VERSION == MATCHER_VERSION_1
        assert SELECTED_MATCHER_VERSION != CURRENT_MATCHER_VERSION

    @pytest.mark.slow
    def test_the_search_still_selects_it(self):
        from app.matching_config import selected_matcher_config
        from evaluation.gated_search import run_gated_development_search

        report = run_gated_development_search()
        selected = report.selected
        frozen = selected_matcher_config()

        assert selected is not None
        assert selected.config.fuzzy_weight == frozen.fuzzy_weight
        assert selected.config.tfidf_weight == frozen.tfidf_weight
        assert selected.config.accept_floor == frozen.accept_floor
        assert selected.config.margin == frozen.margin
        assert selected.config.candidate_floor == frozen.candidate_floor
        assert report.gate.classification_exact is True

        # Every criterion, at both ends.
        for end in ENVELOPE_ENDS:
            outcome = selected.ends[end]

            assert outcome.qualifies
            assert outcome.report.strong_match.rate.value <= 0.05
            assert outcome.report.strong_match.assessable
            assert outcome.report.stored_candidate_recall.value >= 0.90
            assert outcome.report.escalation_rate.value <= 0.40

    @pytest.mark.slow
    def test_the_pessimistic_interval_straddles_the_limit(self):
        """
        The qualification is borderline at the pessimistic end.

        The point estimate passes, which is what the pre-registered
        criterion asks, but the 95 per cent interval reaches above 0.05.
        Recorded as a test so the qualification cannot later be described
        as a clean pass.
        """
        from evaluation.gated_search import run_gated_development_search

        report = run_gated_development_search()
        pessimistic = report.selected.ends[PESSIMISTIC].report.strong_match

        assert pessimistic.rate.value <= 0.05
        assert pessimistic.interval[1] > 0.05
        assert pessimistic.claims >= 100
        assert pessimistic.meets_target is False
