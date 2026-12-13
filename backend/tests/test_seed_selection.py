"""
Tests for the pre-registered seed-selection procedure.

**No test draws a real candidate pair.** Every one passes pre-declared
values through `run_selection(pairs=...)`, so the machinery is exercised
without consuming the single draw commit B2 performs. The one property
that cannot be tested without drawing — that the values come from
`secrets.randbelow` — is asserted on the source instead.

The values used below are deliberately **outside** the permitted range
wherever a test only needs Group 1 to fail, so that no test can be
mistaken for a draw of a usable seed.
"""

import inspect
import pathlib

import pytest

from evaluation.gated_dataset import generate_gated_dataset
from evaluation.seed_selection import (
    CANDIDATE_PAIRS,
    EXCLUDED_SEEDS,
    EXPECTED_CODED_PROJECTS,
    MINIMUM_SEPARATION,
    RANGE_HIGH,
    RANGE_LOW,
    RANGE_SPAN,
    SeedSelectionError,
    draw_pair,
    format_record,
    group_one_assertions,
    run_selection,
    validate_candidate,
)
from evaluation.synthetic_dataset import (
    GATED_DEVELOPMENT,
    GATED_HELD_OUT,
    LOCATOR_DEVELOPMENT,
    LOCATOR_HELD_OUT,
    SPLIT_SEEDS,
    VALIDATION_OVERRIDE_SPLIT,
    generate_dataset,
)


#: Two valid, well-separated values inside the range. Used only to drive
#: the machinery; neither is drawn and neither becomes a seed.
VALID_D = 123456789
VALID_H = 987654321


class TestTheRegisteredParameters:
    def test_they_are_what_b1_registered(self):
        assert RANGE_LOW == 100000000
        assert RANGE_HIGH == 999999999
        assert RANGE_SPAN == 900000000
        assert EXCLUDED_SEEDS == (20261103, 20261104)
        assert MINIMUM_SEPARATION == 1000
        assert CANDIDATE_PAIRS == 10

    def test_the_range_excludes_the_date_like_family_structurally(self):
        """
        The reason the range was chosen: the retired dataset seeds and the
        bootstrap parameter are excluded by the range itself, not only by
        a list that could be forgotten.
        """
        for value in (20261101, 20261102, 20261103, 20261104, 20261109):
            assert not RANGE_LOW <= value <= RANGE_HIGH

    def test_the_draw_uses_secrets_and_not_a_seeded_generator(self):
        """
        Asserted on the source, because testing it by drawing would
        consume a draw.

        A seeded pseudo-random generator would merely move the question to
        the choice of its own seed, which is why the contract names
        `secrets.randbelow` specifically.
        """
        source = inspect.getsource(draw_pair)

        assert "secrets.randbelow" in source
        assert f"{RANGE_LOW} + secrets.randbelow({RANGE_SPAN})" in source.replace(
            "RANGE_LOW", str(RANGE_LOW)
        ).replace("RANGE_SPAN", str(RANGE_SPAN))

        module = pathlib.Path("evaluation/seed_selection.py").read_text(
            encoding="utf-8"
        )

        assert "default_rng" not in module
        assert "PCG64" not in module
        assert "random.seed" not in module


class TestGroupOne:
    def test_a_valid_pair_passes_every_group_one_assertion(self):
        results = group_one_assertions(VALID_D, VALID_H)

        assert len(results) == 4
        assert all(item.passed for item in results)
        assert [item.name for item in results] == [
            "range",
            "exclusions",
            "separation",
            "distinctness",
        ]

    def test_an_out_of_range_value_fails_range(self):
        results = {
            item.name: item for item in group_one_assertions(99999999, VALID_H)
        }

        assert not results["range"].passed
        assert "99999999" in results["range"].detail

    def test_an_excluded_value_fails_exclusions(self):
        """
        Belt-and-braces: these lie outside the range too, so both
        assertions fail, which is exactly why the exclusion is retained.
        """
        results = {
            item.name: item
            for item in group_one_assertions(20261103, VALID_H)
        }

        assert not results["exclusions"].passed
        assert not results["range"].passed
        assert "20261103" in results["exclusions"].detail

    def test_a_too_close_pair_fails_separation(self):
        results = {
            item.name: item
            for item in group_one_assertions(VALID_D, VALID_D + 999)
        }

        assert not results["separation"].passed
        assert "999" in results["separation"].detail

    def test_exactly_the_minimum_separation_passes(self):
        results = {
            item.name: item
            for item in group_one_assertions(
                VALID_D, VALID_D + MINIMUM_SEPARATION
            )
        }

        assert results["separation"].passed

    def test_the_offset_collision_the_rule_guards_is_rejected(self):
        """
        H = D + 1 would seed the held-out split's activity stream
        identically to the development split's origin-evidence stream,
        because ORIGIN_STREAM_OFFSET is 1.
        """
        from evaluation.gated_dataset import ORIGIN_STREAM_OFFSET

        assert ORIGIN_STREAM_OFFSET == 1

        results = {
            item.name: item
            for item in group_one_assertions(VALID_D, VALID_D + 1)
        }

        assert not results["separation"].passed

    def test_an_identical_pair_fails_distinctness(self):
        results = {
            item.name: item for item in group_one_assertions(VALID_D, VALID_D)
        }

        assert not results["distinctness"].passed
        assert not results["separation"].passed


class TestStageAForOnePair:
    def test_a_group_one_failure_generates_no_data(self):
        """
        Generating a split under a value the procedure has already
        rejected would be generating data under a rejected seed.
        """
        result = validate_candidate(1, 99999999, VALID_H)

        assert not result.passed
        assert result.data_evaluated is False
        assert result.validation_dataset_hash is None
        assert result.rejection_reason is not None
        assert "Group 1 range" in result.rejection_reason

    def test_the_data_groups_cannot_be_re_evaluated_after_the_draw(self):
        """
        Stage A ran once, before any seed existed, and its results are
        recorded in `docs/phase-b2-seed-draw.md`.

        The validation-only override it needed is spent now that a seed is
        committed, so Groups 2 and 3 are no longer reachable — and must
        not be, because re-running Stage A against a committed seed would
        be validating a decision already taken. Group 1 stays checkable
        from the committed values, which the next test does.
        """
        with pytest.raises(SeedSelectionError, match="Stage A is complete"):
            validate_candidate(1, VALID_D, VALID_H)

    def test_the_group_two_expectation_is_recorded(self):
        """
        Group 2's threshold is deterministic given the fixed parameters,
        which is why the contract lists it as a regression guard rather
        than a selection criterion. The value it asserts is pinned here;
        the draw record carries the realized result.
        """
        assert EXPECTED_CODED_PROJECTS == 24


class TestTheSelectionProcedure:
    def test_a_real_draw_is_refused_now_that_a_seed_is_recorded(self):
        """
        The prohibition is on a second **draw**, and it is scoped to the
        drawing path. `pairs` draws nothing, which is why the registered
        assertions stay exercisable below.
        """
        with pytest.raises(SeedSelectionError, match="second draw"):
            run_selection()

    def test_each_pair_is_evaluated_in_draw_order(self):
        record = run_selection(
            pairs=[
                (99999999, VALID_H),  # out of range
                (VALID_D, VALID_D + 1),  # too close
                (20261103, VALID_H),  # excluded, and out of range
            ]
        )

        assert [item.position for item in record.candidates] == [1, 2, 3]
        assert record.selected is None
        assert record.exhausted is True

    def test_every_pair_is_recorded_not_only_the_rejected_ones(self):
        record = run_selection(
            pairs=[(99999999, VALID_H), (VALID_D, VALID_D + 1)]
        )

        assert len(record.candidates) == 2

        for candidate in record.candidates:
            assert candidate.assertions
            assert candidate.rejection_reason

    def test_an_eleventh_pair_is_refused(self):
        with pytest.raises(SeedSelectionError, match="eleventh"):
            run_selection(pairs=[(VALID_D, VALID_H)] * 11)

    def test_exhaustion_is_an_outcome_and_not_a_further_draw(self):
        record = run_selection(pairs=[(99999999, 99999998)] * 10)

        assert record.exhausted is True
        assert record.selected is None
        assert record.development_seed is None
        assert record.held_out_seed is None
        assert len(record.candidates) == 10

        text = format_record(record)

        assert "all ten candidate pairs failed" in text
        assert "procedure STOPS" in text
        assert "no eleventh pair" in text

    def test_the_record_carries_everything_b2_must_contain(self):
        record = run_selection(pairs=[(99999999, VALID_H)])
        text = format_record(record)

        assert "Phase B1 pre-registration" in record.method_identifier
        assert record.timestamp
        assert "secrets.randbelow" in text
        assert "Stage A candidate-pair eligibility" in text
        assert "NOT every structural assertion" in text
        assert f"{RANGE_LOW}-{RANGE_HIGH}" in text



class TestTheValidationOnlyOverride:
    def test_it_is_permitted_only_for_the_development_split(self):
        assert VALIDATION_OVERRIDE_SPLIT == LOCATOR_DEVELOPMENT

    def test_no_held_out_split_may_be_generated_under_it(self):
        """
        "No validation-only held-out generation is permitted, at any
        stage, for any purpose." Enforced, not trusted to a caller.
        """
        for split in (LOCATOR_HELD_OUT, GATED_HELD_OUT):
            with pytest.raises(ValueError, match="validation-only"):
                generate_dataset(split, validation_seed=VALID_D)

            with pytest.raises(ValueError, match="validation-only"):
                generate_gated_dataset(split, validation_seed=VALID_D)

    def test_it_cannot_displace_an_already_recorded_seed(self):
        """
        Two guards stand in front of that, and the split guard is reached
        first.

        For every split but `locator_development` the override is refused
        on the split alone, which is the stricter of the two refusals. The
        recorded-seed guard is what remains once B2 records a seed for
        `locator_development`: from that moment an override for it is
        refused too, so a committed seed can never be silently displaced.
        """
        with pytest.raises(ValueError, match="may generate only"):
            generate_dataset(GATED_DEVELOPMENT, validation_seed=VALID_D)

        if LOCATOR_DEVELOPMENT in SPLIT_SEEDS:
            with pytest.raises(
                ValueError, match="already has a recorded seed"
            ):
                generate_dataset(
                    LOCATOR_DEVELOPMENT, validation_seed=VALID_D
                )

    def test_the_override_is_spent_once_b2_has_recorded_a_seed(self):
        """
        The override exists for Stage A, and Stage A is over.

        Its behaviour — the validation-only label, the evaluation's
        refusal to measure such a split, and producing the same data the
        recorded seed produces — was verified before the draw and is
        recorded in the B2 commit. What remains testable, and what
        matters now, is that it can no longer displace the committed
        seed.
        """
        with pytest.raises(ValueError, match="already has a recorded seed"):
            generate_gated_dataset(
                LOCATOR_DEVELOPMENT, validation_seed=VALID_D
            )

    @pytest.mark.slow
    def test_the_evaluation_refuses_a_validation_only_split(self):
        """
        The fourth condition, enforced at the point it matters: a
        validation-only artifact "does not constitute an evaluation".

        Built by setting the label directly, now that the generator will
        no longer produce one for a split whose seed is recorded.
        """
        from dataclasses import replace

        from evaluation.gated_dataset import locator_development_dataset
        from evaluation.revised_search import RevisedSearchError, build_report

        labelled = replace(
            locator_development_dataset(), validation_only=True
        )

        with pytest.raises(RevisedSearchError, match="validation-only"):
            build_report(labelled)

    @pytest.mark.slow
    def test_the_recorded_seed_reproduces_the_stage_a_hash(self):
        """
        Step 4's check, as a test: regenerating the development split from
        the committed seed must reproduce the hash Stage A recorded under
        the validation-only override. A mismatch means the generator
        changed after Phase B, which halts the round.
        """
        from evaluation.gated_dataset import locator_development_dataset
        from evaluation.held_out import dataset_hash
        from evaluation.synthetic_dataset import STAGE_A_DEVELOPMENT_HASH

        dataset = locator_development_dataset()

        assert dataset.validation_only is False
        assert dataset_hash(dataset) == STAGE_A_DEVELOPMENT_HASH

    def test_the_recorded_seeds_satisfy_group_one(self):
        """
        The drawn pair, re-checked against the registered constraints from
        the committed values rather than from the draw's own report.
        """
        from evaluation.synthetic_dataset import (
            LOCATOR_DEVELOPMENT_SEED,
            LOCATOR_HELD_OUT_SEED,
        )

        results = group_one_assertions(
            LOCATOR_DEVELOPMENT_SEED, LOCATOR_HELD_OUT_SEED
        )

        assert all(item.passed for item in results)
        assert abs(
            LOCATOR_DEVELOPMENT_SEED - LOCATOR_HELD_OUT_SEED
        ) >= MINIMUM_SEPARATION

    def test_the_held_out_split_generates_only_by_the_authorized_path(self):
        """
        Updated when step 7 was authorized and the path was built.

        Until then nothing could generate this split at all, and a test
        asserted exactly that. The invariant that survives is narrower and
        is the one that matters: generation requires the recorded seed,
        named explicitly by the caller, and nothing supplies it from a
        mapping that other code can read.
        """
        from evaluation.synthetic_dataset import LOCATOR_HELD_OUT_SEED

        assert LOCATOR_HELD_OUT_SEED == 611310571
        # Still absent, so no ordinary call reaches it.
        assert LOCATOR_HELD_OUT not in SPLIT_SEEDS

        with pytest.raises(ValueError, match="spends H irreversibly"):
            generate_gated_dataset(LOCATOR_HELD_OUT)

    def test_a_seed_nobody_drew_cannot_generate_the_held_out_split(self):
        """
        The authorized path takes a seed, so it must refuse any value but
        the one commit B2 recorded. Otherwise it would be a way to
        generate held-out data under a hand-picked seed, which is the
        thing the whole pre-registration exists to prevent.
        """
        with pytest.raises(ValueError, match="seed nobody drew"):
            generate_gated_dataset(
                LOCATOR_HELD_OUT, held_out_seed=VALID_D
            )

    def test_the_authorized_seed_is_refused_for_every_other_split(self):
        from evaluation.synthetic_dataset import (
            GATED_HELD_OUT,
            LOCATOR_DEVELOPMENT,
            LOCATOR_HELD_OUT_SEED,
        )

        for split in (LOCATOR_DEVELOPMENT, GATED_HELD_OUT):
            with pytest.raises(ValueError, match="may generate only"):
                generate_gated_dataset(
                    split, held_out_seed=LOCATOR_HELD_OUT_SEED
                )

    def test_the_two_overrides_are_mutually_exclusive(self):
        """
        No validation-only held-out generation, at any stage, for any
        purpose — including by combining the two parameters.
        """
        from evaluation.synthetic_dataset import LOCATOR_HELD_OUT_SEED

        with pytest.raises(ValueError, match="mutually exclusive"):
            generate_gated_dataset(
                LOCATOR_HELD_OUT,
                validation_seed=VALID_D,
                held_out_seed=LOCATOR_HELD_OUT_SEED,
            )
