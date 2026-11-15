"""
Tests for Stage B structural acceptance.

Stage B is the gate at Phase C step 7, and the assertion it was missing
is the one this module exists for: that each split **contains locator
schemes outside the frozen lexicon**, checked against the locators that
occur in a generated split's activity names rather than against the
vocabulary that produced them.

Both gated splits are regenerated in memory here. The contract sanctions
that for regression and reproducibility use — both retired splits "remain
generated-on-demand and reproducible" — and these tests read **only** what
Stage B is permitted to read: locator vocabulary, kinds, values and
counts. No score, no metric, no outcome distribution and no truth field is
touched, which is what keeps a Stage B failure from being a held-out
result.

The pair is built once per module, because generating both splits is the
expensive part.
"""

from dataclasses import replace

import pytest

from app.locator_lexicon import locator_registry
from evaluation.gated_dataset import (
    gated_development_dataset,
    generate_gated_dataset,
)
from evaluation.stage_b import (
    LocatorCoverage,
    StageBError,
    assert_stage_b,
    coverage_summary,
    format_stage_b,
    locator_coverage,
    out_of_lexicon_check,
    stage_b_checks,
    stage_b_passed,
)
from evaluation.synthetic_dataset import (
    GATED_DEVELOPMENT,
    GATED_HELD_OUT,
    PARTITION_A,
    PARTITION_B,
)


@pytest.fixture(scope="module")
def registry():
    return locator_registry()


@pytest.fixture(scope="module")
def development():
    return gated_development_dataset()


@pytest.fixture(scope="module")
def held_out():
    return generate_gated_dataset(GATED_HELD_OUT)


class TestLocatorCoverage:
    def test_it_partitions_every_occurring_locator(
        self, development, registry
    ):
        coverage = locator_coverage(development, registry)

        assert coverage.locators == len(coverage.in_lexicon) + len(
            coverage.out_of_lexicon
        )
        assert coverage.locators == 12
        assert not set(coverage.in_lexicon) & set(coverage.out_of_lexicon)

    def test_both_splits_carry_the_eight_four_balance(
        self, development, held_out, registry
    ):
        """
        The balance the lexicon audit records, measured on generated data
        rather than read from the vocabulary declaration.
        """
        for dataset in (development, held_out):
            coverage = locator_coverage(dataset, registry)

            assert len(coverage.in_lexicon) == 8
            assert len(coverage.out_of_lexicon) == 4

    def test_it_reads_the_split_s_own_partition(
        self, development, held_out, registry
    ):
        assert locator_coverage(development, registry).partition == PARTITION_A
        assert locator_coverage(held_out, registry).partition == PARTITION_B

    def test_a_partial_extraction_counts_as_out_of_lexicon(
        self, development, registry
    ):
        """
        The definition that makes this check meaningful for both
        vocabularies.

        Under `vocabulary-v1` partition A the out-of-lexicon locators are
        `level one` to `level four`: a kind the lexicon does not know
        carrying an ordinal value it does. They are out of lexicon,
        because the registry cannot yield both a kind and a value from
        them, which is the same condition the rule applies to a side.
        """
        coverage = locator_coverage(development, registry)
        kinds = {kind for kind, _ in coverage.out_of_lexicon}

        assert kinds == {"level"}
        # Known in value, unknown in kind, so not unknown in both.
        assert coverage.unknown_in_both == ()

    def test_the_two_partitions_are_out_of_lexicon_in_different_ways(
        self, development, held_out, registry
    ):
        """
        Measured, and narrower than the contract's summary of it.

        The contract says that under `vocabulary-v1` the out-of-lexicon
        locators "of **partition A**" carried a kind the lexicon does not
        know but values it does, so an unrecognized *value* token was
        never exercised **there**. That is a statement about partition A
        and not about the vocabulary as a whole: partition B's `wing
        upper`, `wing lower`, `core central` and `core service` are
        unknown in **both** dimensions already, because the frozen lexicon
        keeps `zone` with compass points and `block` with colours for B
        and knows neither those kinds nor those values.

        Recorded as a test because the distinction bears on how much
        stronger `vocabulary-v2` actually is: the gain is real for the
        development partition and smaller for the held-out one.
        """
        a = locator_coverage(development, registry)
        b = locator_coverage(held_out, registry)

        assert a.out_of_lexicon and b.out_of_lexicon
        # Partition A: unknown in kind only.
        assert a.unknown_in_both == ()
        # Partition B: unknown in both, already under v1.
        assert len(b.unknown_in_both) == 4
        assert {kind for kind, _ in b.unknown_in_both} == {"wing", "core"}

    def test_the_summary_reports_every_count(self, development, registry):
        summary = coverage_summary(locator_coverage(development, registry))

        assert summary["split"] == GATED_DEVELOPMENT
        assert summary["occurring_locators"] == 12
        assert summary["in_lexicon"] == 8
        assert summary["out_of_lexicon"] == 4
        assert summary["unknown_in_both_kind_and_value"] == 0
        assert summary["registry_version"] == "locator-lexicon-v1"

    def test_a_split_with_no_locators_is_refused(self, development):
        """
        Not silently passed, and not silently failed either: a split whose
        names carry no locator is not one this rule can be measured on.
        """
        empty = replace(development, projects=())

        with pytest.raises(StageBError, match="No locator occurs"):
            locator_coverage(empty)


class TestTheOutOfLexiconAssertion:
    def test_it_passes_for_both_generated_splits(
        self, development, held_out, registry
    ):
        for dataset in (development, held_out):
            check = out_of_lexicon_check(dataset, registry)

            assert check.passed
            assert check.verdict == "PASS"
            assert "4 of 12 occurring locators" in check.detail

    def test_it_names_the_split_and_the_registry(
        self, development, registry
    ):
        check = out_of_lexicon_check(development, registry)

        assert GATED_DEVELOPMENT in check.name
        assert "locator-lexicon-v1" in check.detail

    def test_it_fails_where_every_locator_is_in_lexicon(
        self, development, registry
    ):
        """
        A check that cannot fail is not a check.

        Built by keeping only the activities whose locator the lexicon can
        read, which is the state the contract calls not an adequate test
        of the rule: a split wholly inside the lexicon would have its
        abstention behaviour assumed rather than measured.
        """
        inside = {
            f"{kind} {value}".strip()
            for kind, value in locator_coverage(
                development, registry
            ).in_lexicon
        }
        trimmed = tuple(
            replace(
                project,
                activities=tuple(
                    activity
                    for activity in project.activities
                    if any(
                        activity.name.endswith(locator)
                        for locator in inside
                    )
                ),
            )
            for project in development.projects
        )
        narrowed = replace(development, projects=trimmed)
        coverage = locator_coverage(narrowed, registry)
        check = out_of_lexicon_check(narrowed, registry)

        assert coverage.out_of_lexicon == ()
        assert not check.passed
        assert check.verdict == "FAIL"


class TestStageBAsAGate:
    def test_it_carries_the_per_split_and_cross_split_assertions(
        self, development, held_out, registry
    ):
        checks = stage_b_checks(development, held_out, registry)

        assert len(checks) == 6
        assert stage_b_passed(checks)

        names = [check.name for check in checks]

        assert "contains locator schemes outside the frozen lexicon" in (
            names[0]
        )
        assert "contains locator schemes outside the frozen lexicon" in (
            names[1]
        )
        assert names[2:] == [
            "no project appears in both splits",
            "no normalized activity name occurs in both splits",
            "no normalized project identifier occurs in both splits",
            "no locator value is shared between the splits under the same "
            "locator kind",
        ]

    def test_it_refuses_one_split_compared_with_itself(self, development):
        """
        Which would make the cross-split assertions trivially fail and the
        per-split ones trivially pass — a verdict that means nothing.
        """
        with pytest.raises(StageBError, match="two different splits"):
            stage_b_checks(development, development)

    def test_the_gate_passes_for_the_real_pair(
        self, development, held_out, registry
    ):
        checks = assert_stage_b(development, held_out, registry)

        assert stage_b_passed(checks)

    def test_the_gate_halts_on_a_failed_assertion(
        self, development, held_out, registry, monkeypatch
    ):
        """
        A failure is a halt, and the message says so in the terms the
        custody rule uses, so the record it requires can be written from
        the exception.
        """
        import evaluation.stage_b as stage_b

        def no_out_of_lexicon(dataset, registry=None):
            return LocatorCoverage(
                split=dataset.split,
                partition=dataset.partition,
                registry_version="locator-lexicon-v1",
                in_lexicon=(("bay", "one"),),
                out_of_lexicon=(),
                unknown_in_both=(),
            )

        monkeypatch.setattr(stage_b, "locator_coverage", no_out_of_lexicon)

        with pytest.raises(StageBError) as failure:
            stage_b.assert_stage_b(development, held_out, registry)

        message = str(failure.value)

        assert "halt and not a retry" in message
        assert "Do not draw a replacement seed" in message
        assert "do not read this as a warning" in message

    def test_the_formatted_result_shows_every_assertion(
        self, development, held_out, registry
    ):
        text = format_stage_b(stage_b_checks(development, held_out, registry))

        assert text.count("[PASS]") == 6
        assert "Verdict: PASS." in text
        assert "halt rather than a retry" in text

    def test_the_formatted_result_says_halt_on_failure(self):
        from evaluation.held_out import CriterionResult

        text = format_stage_b(
            (
                CriterionResult(name="a", passed=True, detail="x"),
                CriterionResult(name="b", passed=False, detail="y"),
            )
        )

        assert "Verdict: HALT." in text


class TestStageBReadsNothingItMayNotRead:
    def test_the_module_imports_no_scoring_or_metric_code(self):
        """
        The boundary that keeps a Stage B failure from being a held-out
        result, enforced on the import list rather than trusted.

        `evaluation.held_out` is imported for `CriterionResult`,
        `leakage_checks` and `locator_pairs`, none of which reads a score.
        What must not appear is the matcher, the router or the metrics.
        """
        import pathlib

        source = pathlib.Path(
            "evaluation/stage_b.py"
        ).read_text(encoding="utf-8")
        imports = [
            line
            for line in source.splitlines()
            if line.startswith(("import ", "from "))
        ]
        joined = "\n".join(imports)

        for forbidden in (
            "app.matching_routing",
            "app.matching_config",
            "evaluation.metrics",
            "evaluation.revised_search",
            "evaluation.gated_metrics",
            "evaluation.evidence",
        ):
            assert forbidden not in joined

        assert "from app.locator import extract_locators" in joined
        assert "from evaluation.held_out import" in joined

    def test_from_app_matching_is_not_imported_at_all(self):
        import pathlib

        source = pathlib.Path(
            "evaluation/stage_b.py"
        ).read_text(encoding="utf-8")

        assert "from app.matching import" not in source
        assert "assemble_result" not in source
