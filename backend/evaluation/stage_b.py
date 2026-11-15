"""
Stage B structural acceptance, applied at Phase C step 7.

These are **mandatory acceptance gates, not optional checks**: the
held-out run does not proceed until they pass, and a failure after the
step 6 freeze is a **halt**, not a retry. No replacement seed, no redraw,
no silent modification of the lexicon, the generator or any assertion, and
no reinterpretation of a failed assertion as a warning.

Stage B exists because two of the contract's structural assertions cannot
be evaluated at draw time. One compares the two splits, so it needs the
held-out split to exist, and held-out generation may not happen before the
freeze. Deferring them means a selected candidate pair is **not** fully
structurally validated when it is selected, which the contract states
plainly rather than papering over.

**What this module is permitted to read**, and nothing beyond it: locator
vocabulary, locator kinds and values, and the counts needed to evaluate
the assertions. It must not inspect matcher scores, any metric, outcome
distributions or matching performance. That boundary is what keeps a Stage
B failure from becoming a held-out *result*: reading which locator values
a split contains says nothing about how well the matcher performs on it,
so a quarantined split carries no performance information a later decision
could be tuned against.

Nothing here reads a score, a routing outcome, a truth field or a metric.
The imports are the deliberate evidence of that.
"""

from dataclasses import dataclass
from typing import Mapping, Sequence

from app.locator import extract_locators
from app.locator_lexicon import LocatorRegistry, locator_registry
from evaluation.held_out import CriterionResult, leakage_checks, locator_pairs
from evaluation.synthetic_dataset import SyntheticDataset


class StageBError(RuntimeError):
    """Raised where Stage B cannot be evaluated as specified."""


@dataclass(frozen=True)
class LocatorCoverage:
    """
    How much of a split's locator vocabulary the frozen lexicon can read.

    Computed from the locators that **actually occur in the split's
    activity names**, through `locator_pairs`, rather than from the
    vocabulary that produced them. The contract is explicit that these
    assertions are "checked by explicit assertion at generation, and the
    assertions are reported, **not assumed from the vocabulary
    partition**", so validating the declaration would not satisfy it.
    """

    split: str
    partition: str
    registry_version: str
    #: Locators the registry reads as both a kind and a value.
    in_lexicon: tuple[tuple[str, str], ...]
    #: Locators it cannot: the out-of-lexicon schemes the rule is measured
    #: against.
    out_of_lexicon: tuple[tuple[str, str], ...]
    #: Out-of-lexicon locators whose kind **and** value are both unknown.
    #: A strictly stronger condition, reported as a diagnostic because
    #: `vocabulary-v1` satisfies the requirement without satisfying this.
    unknown_in_both: tuple[tuple[str, str], ...]

    @property
    def locators(self) -> int:
        return len(self.in_lexicon) + len(self.out_of_lexicon)

    @property
    def has_out_of_lexicon_schemes(self) -> bool:
        return bool(self.out_of_lexicon)


def locator_coverage(
    dataset: SyntheticDataset,
    registry: LocatorRegistry | None = None,
) -> LocatorCoverage:
    """
    Partition a split's occurring locators by what the registry can read.

    A locator counts as **in lexicon** only where the registry yields both
    a kind and a value from it — the same `locator_bearing` condition the
    rule itself applies to a side. A locator carrying a kind the lexicon
    knows but a value it does not, or the reverse, is a partial extraction
    that establishes nothing, so it is **out of lexicon** here for exactly
    the reason the rule abstains on it.

    That definition is what makes the check meaningful for both
    vocabularies. Under `vocabulary-v1` partition A, `level one` carries a
    kind the lexicon does not know but an ordinal value it does; it is out
    of lexicon, and it is reported as *not* unknown in both dimensions,
    which is precisely the respect in which `vocabulary-v2`'s chainage,
    room and drawing schemes are a stronger test.
    """
    registry = registry or locator_registry()
    pairs = sorted(locator_pairs(dataset))

    if not pairs:
        raise StageBError(
            f"No locator occurs in {dataset.split!r}'s activity names, so "
            "its locator coverage cannot be assessed. A split whose names "
            "carry no locator is not a split this rule can be measured on."
        )

    inside: list[tuple[str, str]] = []
    outside: list[tuple[str, str]] = []
    both_unknown: list[tuple[str, str]] = []

    for kind, value in pairs:
        locator = f"{kind} {value}".strip()
        found = extract_locators(locator, registry)

        if found.locator_bearing:
            inside.append((kind, value))
            continue

        outside.append((kind, value))

        if not found.kinds and not found.values:
            both_unknown.append((kind, value))

    return LocatorCoverage(
        split=dataset.split,
        partition=dataset.partition,
        registry_version=registry.version,
        in_lexicon=tuple(inside),
        out_of_lexicon=tuple(outside),
        unknown_in_both=tuple(both_unknown),
    )


def out_of_lexicon_check(
    dataset: SyntheticDataset,
    registry: LocatorRegistry | None = None,
) -> CriterionResult:
    """
    One split's out-of-lexicon assertion, as a reported criterion.

    A split whose locators are wholly inside the lexicon is **not an
    adequate test of the rule**: its abstention behaviour would be assumed
    rather than measured, and a held-out split in that state would measure
    the rule under easier conditions than the development split and
    overstate it.
    """
    coverage = locator_coverage(dataset, registry)

    return CriterionResult(
        name=(
            f"{dataset.split} contains locator schemes outside the frozen "
            "lexicon"
        ),
        passed=coverage.has_out_of_lexicon_schemes,
        detail=(
            f"{len(coverage.out_of_lexicon)} of {coverage.locators} "
            f"occurring locators are out of lexicon under "
            f"{coverage.registry_version}"
            + (
                f", {len(coverage.unknown_in_both)} unknown in both kind "
                "and value"
                if coverage.out_of_lexicon
                else ""
            )
            + (
                f": {sorted(coverage.out_of_lexicon)}"
                if coverage.out_of_lexicon
                else ""
            )
        ),
    )


def stage_b_checks(
    development: SyntheticDataset,
    held_out: SyntheticDataset,
    registry: LocatorRegistry | None = None,
) -> tuple[CriterionResult, ...]:
    """
    Every Stage B assertion, in a fixed order, each reported.

    The contract's Stage B table, implemented: each split contains
    out-of-lexicon locator schemes; no locator value is shared between the
    splits under the same locator kind; and every remaining cross-split
    structural assertion. The last three come from `leakage_checks`, which
    already carries them and which Stage B therefore reuses rather than
    restating.

    Both splits are required. Stage B is a property of the **pair**, which
    is why it cannot be evaluated at draw time, and a caller that has only
    one split has not reached step 7.
    """
    registry = registry or locator_registry()

    if development.split == held_out.split:
        raise StageBError(
            "Stage B compares two different splits; it was given "
            f"{development.split!r} twice. Comparing a split with itself "
            "would make the cross-split assertions trivially fail and "
            "the per-split ones trivially pass."
        )

    return (
        out_of_lexicon_check(development, registry),
        out_of_lexicon_check(held_out, registry),
        *leakage_checks(development, held_out),
    )


def stage_b_passed(checks: Sequence[CriterionResult]) -> bool:
    """Whether every Stage B assertion passed. All of them must."""
    return all(check.passed for check in checks)


def assert_stage_b(
    development: SyntheticDataset,
    held_out: SyntheticDataset,
    registry: LocatorRegistry | None = None,
) -> tuple[CriterionResult, ...]:
    """
    Apply Stage B as a gate, raising on any failure.

    **A failure here is a halt, not a retry.** The permitted response is
    to stop, record the failure evidence and the dataset hash, mark the
    generated held-out split as quarantined, and seek a separately
    documented and explicitly approved protocol amendment. H remains spent
    from the moment its generation began.

    The exception carries every failed assertion with its evidence, so the
    record the custody rule requires can be written from it.
    """
    checks = stage_b_checks(development, held_out, registry)

    if not stage_b_passed(checks):
        failed = [check for check in checks if not check.passed]
        raise StageBError(
            "Stage B structural acceptance failed, which is a halt and not "
            "a retry. Do not draw a replacement seed, do not modify the "
            "lexicon, the generator or any assertion, and do not read this "
            "as a warning. Failed assertions: "
            + "; ".join(f"{check.name} - {check.detail}" for check in failed)
        )

    return checks


def format_stage_b(checks: Sequence[CriterionResult]) -> str:
    """The Stage B result as text, every assertion shown."""
    lines = [
        "STAGE B STRUCTURAL ACCEPTANCE",
        "-" * 78,
        "",
        "Mandatory acceptance gates. The held-out run does not proceed "
        "until",
        "every one of these passes, and a failure after the step 6 freeze "
        "is a",
        "halt rather than a retry.",
        "",
    ]
    lines += [
        f"  [{check.verdict}] {check.name}\n          {check.detail}"
        for check in checks
    ]
    lines += [
        "",
        f"Verdict: {'PASS' if stage_b_passed(checks) else 'HALT'}.",
    ]

    return "\n".join(lines)


def coverage_summary(
    coverage: LocatorCoverage,
) -> Mapping[str, object]:
    """The coverage figures, for a run's report."""
    return {
        "split": coverage.split,
        "partition": coverage.partition,
        "registry_version": coverage.registry_version,
        "occurring_locators": coverage.locators,
        "in_lexicon": len(coverage.in_lexicon),
        "out_of_lexicon": len(coverage.out_of_lexicon),
        "unknown_in_both_kind_and_value": len(coverage.unknown_in_both),
    }
