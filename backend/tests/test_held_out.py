"""
Tests for the held-out evaluation runner.

Deliberately, **nothing here re-runs the held-out evaluation.** The
contract says a repeated run against the same held-out data is not a
held-out result, and a test that recomputed it on every suite run would
make "it ran once" untrue in spirit. The recorded result lives in
docs/current-progress.md.

What is checked instead:

- the runner's machinery, exercised against the development split, where
  it must reproduce the figures the development search recorded for the
  selected configuration;
- the criteria evaluation, on hand-built metrics, including the boundary
  at exactly 0.05;
- the held-out **dataset** hash, by regenerating the data without
  evaluating it, so reproducibility is verifiable without another run.
"""

import pytest

from app.matching_config import (
    MATCHER_VERSION_1,
    get_matcher_config,
    selected_matcher_config,
)
from evaluation.gated_dataset import generate_gated_dataset
from evaluation.gated_metrics import OPTIMISTIC, PESSIMISTIC
from evaluation.held_out import (
    CriterionResult,
    HeldOutError,
    dataset_hash,
    format_held_out_report,
    leakage_checks,
    run_held_out_evaluation,
)
from evaluation.synthetic_dataset import (
    GATED_DEVELOPMENT,
    GATED_HELD_OUT,
    development_dataset,
)


#: The held-out dataset's hash, recorded when it was generated for the one
#: authorized run. Pinned so the data's reproducibility can be checked
#: without evaluating it again.
HELD_OUT_DATASET_HASH = (
    "fa600e4dc57eba4a1c0dce4e22fb052bf3be561616e3dc3c5974d9c56521baa5"
)

#: The development dataset's hash, for the same reason.
DEVELOPMENT_DATASET_HASH = (
    "f17dc78f83191893f6b75d29db5c577a60ea6d123fc3f66b2f71c286491507c4"
)


class TestDatasetHash:
    def test_the_development_hash_is_stable(self):
        assert dataset_hash(
            generate_gated_dataset(GATED_DEVELOPMENT)
        ) == DEVELOPMENT_DATASET_HASH

    def test_the_held_out_data_reproduces(self):
        """
        The held-out split regenerates to the same data it was run on.

        Generation only: no evaluation, no metric and no criterion is
        computed here. This is what makes the single run's data
        verifiable without repeating the run.
        """
        assert dataset_hash(
            generate_gated_dataset(GATED_HELD_OUT)
        ) == HELD_OUT_DATASET_HASH

    def test_the_two_splits_hash_differently(self):
        assert HELD_OUT_DATASET_HASH != DEVELOPMENT_DATASET_HASH

    def test_the_hash_is_sensitive_to_the_data(self):
        import dataclasses

        dataset = generate_gated_dataset(GATED_DEVELOPMENT)
        altered = dataclasses.replace(
            dataset,
            reports=(
                dataclasses.replace(
                    dataset.reports[0], reported_project_id="A-P999"
                ),
                *dataset.reports[1:],
            ),
        )

        assert dataset_hash(altered) != dataset_hash(dataset)


class TestRunnerGuards:
    def test_a_provisional_configuration_is_refused(self):
        # A held-out run evaluates a configuration a development
        # selection froze, not the provisional default.
        with pytest.raises(HeldOutError):
            run_held_out_evaluation(
                split=GATED_DEVELOPMENT,
                config=get_matcher_config(MATCHER_VERSION_1),
            )

    def test_it_defaults_to_the_frozen_configuration(self):
        # Checked without running: the default comes from the registry's
        # selected version rather than the current matcher default.
        assert selected_matcher_config().provisional is False
        assert selected_matcher_config().version == "planbridge-matcher-2"


@pytest.fixture(scope="module")
def report():
    """One rehearsal run against the development split, shared."""
    return run_held_out_evaluation(split=GATED_DEVELOPMENT)


class TestRehearsalOnDevelopmentData:
    """
    The runner against the development split.

    This is the rehearsal that proved the runner before it was pointed at
    held-out data: it must reproduce exactly what the development search
    recorded for the selected configuration.
    """

    def test_it_evaluates_the_frozen_configuration(self, report):
        assert report.matcher_version == "planbridge-matcher-2"
        assert report.fingerprint == (
            "3531abb9325096c53ecb28212167e16ffda93ca6474cba96d1a74f58e4d27806"
        )

    def test_it_reproduces_the_recorded_pessimistic_figures(self, report):
        metrics = report.ends[PESSIMISTIC].report
        strong = metrics.strong_match

        assert report.ends[PESSIMISTIC].admitted_events == 405
        assert (metrics.top1_accuracy.numerator,
                metrics.top1_accuracy.denominator) == (305, 317)
        assert metrics.stored_candidate_recall.value == 1.0
        assert (strong.rate.numerator, strong.rate.denominator) == (11, 274)
        assert strong.rate.value == pytest.approx(0.0401, abs=0.0001)
        assert strong.interval[0] == pytest.approx(0.0226, abs=0.0001)
        assert strong.interval[1] == pytest.approx(0.0704, abs=0.0001)
        assert metrics.escalation_rate.value == pytest.approx(
            0.1703, abs=0.0001
        )

    def test_it_reproduces_the_recorded_optimistic_figures(self, report):
        metrics = report.ends[OPTIMISTIC].report
        strong = metrics.strong_match

        assert report.ends[OPTIMISTIC].admitted_events == 872
        assert (strong.rate.numerator, strong.rate.denominator) == (12, 599)
        assert strong.rate.value == pytest.approx(0.0200, abs=0.0001)
        assert metrics.top1_accuracy.value == pytest.approx(
            0.9592, abs=0.0001
        )

    def test_development_passes_every_criterion(self, report):
        # Which is why the configuration was selected in the first place.
        assert report.passed is True
        assert report.failures == ()

    def test_the_run_searches_nothing(self, report):
        # A held-out report carries no grid, no outcomes and no selection.
        assert not hasattr(report, "outcomes")
        assert not hasattr(report, "selected")
        assert not hasattr(report, "grid_size")

    def test_the_formatted_report_states_the_verdict(self, report):
        text = format_held_out_report(report)

        assert "RESULT: PASS" in text
        assert "searches" in text
        assert report.dataset_hash in text


class TestCriteriaEvaluation:
    def test_the_criteria_cover_both_ends(self, report):
        names = [item.name for item in report.criteria]

        for end in (PESSIMISTIC, OPTIMISTIC):
            assert any(f"[{end}]" in name for name in names)

        # One gate criterion plus four per end.
        assert len(report.criteria) == 1 + 2 * 4

    def test_a_criterion_records_its_evidence(self, report):
        for item in report.criteria:
            assert item.detail
            assert item.verdict in {"PASS", "FAIL"}

    def test_one_failure_fails_the_run(self, report):
        from dataclasses import replace

        broken = replace(
            report,
            criteria=(
                *report.criteria[:-1],
                CriterionResult(
                    name="probe", passed=False, detail="forced"
                ),
            ),
        )

        assert broken.passed is False
        assert len(broken.failures) == 1

    def test_a_failing_report_names_its_failures(self, report):
        from dataclasses import replace

        broken = replace(
            report,
            criteria=(
                CriterionResult(
                    name="probe", passed=False, detail="forced"
                ),
            ),
        )
        text = format_held_out_report(broken)

        assert "RESULT: FAIL" in text
        assert "not repeated against this" in text
        assert "probe" in text


class TestLeakageChecks:
    def test_the_gated_splits_share_nothing(self):
        # Reads names and identifiers only, never a metric.
        development = generate_gated_dataset(GATED_DEVELOPMENT)
        held_out = generate_gated_dataset(GATED_HELD_OUT)

        for check in leakage_checks(held_out, development):
            assert check.passed, check.detail

    def test_it_detects_a_shared_split(self):
        development = generate_gated_dataset(GATED_DEVELOPMENT)

        # Compared against itself, everything is shared, so every check
        # must fail. Counted against the number of checks rather than
        # against a literal, so adding a check cannot leave this passing
        # while the new one goes unexercised.
        checks = leakage_checks(development, development)
        failures = [check for check in checks if not check.passed]

        assert checks
        assert len(failures) == len(checks)

    def test_an_ungated_split_shares_no_project_identifier(self):
        # The ungated splits carry none at all.
        development = generate_gated_dataset(GATED_DEVELOPMENT)
        checks = {
            check.name: check
            for check in leakage_checks(development, development_dataset())
        }

        assert checks[
            "no normalized project identifier occurs in both splits"
        ].passed
