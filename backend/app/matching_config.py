"""
Frozen configuration for activity matching.

Weights and thresholds are configuration, not constants scattered through
the matcher. Every configuration ever used is kept here under its own
version, so a stored MatchResult stays interpretable after the defaults
change: routing for a stored result is recomputed from the configuration it
names, never from the current default.

The registry is append-only. Changing a weight or a threshold requires a new
version rather than an edit, and `config_fingerprint` lets a test pin each
historical entry so an edit fails instead of silently rewriting history.
"""

import hashlib
from dataclasses import dataclass, fields
from types import MappingProxyType
from typing import Mapping

from app.locator_lexicon import (
    LOCATOR_REGISTRY_FINGERPRINT,
    LOCATOR_REGISTRY_VERSION,
)


#: Scores are stored as Numeric(6, 5), so they are rounded to five decimal
#: places before ranking. Ranking a value more precise than the one stored
#: would let the stored order disagree with the computed order.
SCORE_DECIMALS = 5

#: The total order candidates are ranked by, applied in sequence. Recorded
#: here so the scorer and the contract cannot drift apart silently.
TIE_BREAK_ORDER = (
    "combined_score desc",
    "tfidf_score desc",
    "fuzzy_score desc",
    "external_id asc",
    "activity_id asc",
)

#: Identifier for the text normalization the matcher applies. Part of the
#: configuration because changing it changes every score.
PREPROCESSING_V1 = "lower-punct-collapse-1"


class UnknownMatcherVersion(KeyError):
    """Raised for a matcher version that is not in the registry."""


@dataclass(frozen=True)
class MatcherConfig:
    """One complete, immutable matching configuration."""

    version: str
    fuzzy_weight: float
    tfidf_weight: float
    candidate_floor: float
    accept_floor: float
    margin: float
    stored_candidates: int
    preprocessing: str
    rapidfuzz_version: str
    scikit_learn_version: str
    #: True while the thresholds await the development selection round.
    provisional: bool

    def __post_init__(self) -> None:
        if not self.version:
            raise ValueError("A matcher configuration needs a version.")

        weight_total = self.fuzzy_weight + self.tfidf_weight

        if abs(weight_total - 1.0) > 1e-9:
            raise ValueError(
                "Component weights must sum to 1, so that the combined "
                f"score stays within 0 and 1; got {weight_total}."
            )

        for name in ("fuzzy_weight", "tfidf_weight"):
            value = getattr(self, name)

            if not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} must be between 0 and 1.")

        for name in ("candidate_floor", "accept_floor", "margin"):
            value = getattr(self, name)

            if not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} must be between 0 and 1.")

        if self.candidate_floor > self.accept_floor:
            raise ValueError(
                "The candidate floor must not exceed the accept floor; "
                "otherwise a candidate could clear the accept floor and "
                "still be pruned from review."
            )

        # The contract relies on this: a sole candidate's margin equals its
        # combined score, so it can only be reported as ambiguous if the
        # accept floor were below the margin.
        if self.accept_floor < self.margin:
            raise ValueError(
                "The accept floor must be at or above the margin, so that a "
                "sole candidate is never reported as ambiguous."
            )

        if self.stored_candidates < 1:
            raise ValueError("At least one candidate must be stored.")

        if not self.preprocessing:
            raise ValueError("A configuration needs a preprocessing id.")


def config_fingerprint(config: MatcherConfig) -> str:
    """
    A stable digest of a configuration's every field.

    Pinning this per registry entry makes the registry append-only in
    practice: editing a historical configuration changes its fingerprint and
    fails the test that pins it.
    """
    parts = [
        f"{field.name}={getattr(config, field.name)!r}"
        for field in fields(config)
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


MATCHER_VERSION_1 = "planbridge-matcher-1"

_MATCHER_CONFIG_1 = MatcherConfig(
    version=MATCHER_VERSION_1,
    # Provisional, pre-registered values. The development selection round
    # replaces them under a new version; it does not edit this one.
    fuzzy_weight=0.50,
    tfidf_weight=0.50,
    candidate_floor=0.15,
    accept_floor=0.55,
    margin=0.10,
    stored_candidates=5,
    preprocessing=PREPROCESSING_V1,
    rapidfuzz_version="3.14.6",
    scikit_learn_version="1.9.1",
    provisional=True,
)


MATCHER_VERSION_2 = "planbridge-matcher-2"

_MATCHER_CONFIG_2 = MatcherConfig(
    version=MATCHER_VERSION_2,
    # Selected by the gated development search over the frozen 420-cell
    # grid, under seed 20261103, and frozen here before any held-out run.
    # It satisfied every pre-registered constraint at both ends of the
    # human-confirmation envelope. Not provisional: it was selected by a
    # run whose criteria were pre-registered.
    #
    # Its development figures, for the record. Pessimistic end, where no
    # held report is ever confirmed: top-1 0.9621, stored-candidate recall
    # 1.0000, false-strong-match rate 0.0401 (11/274) with a 95 per cent
    # Wilson interval of [0.0226, 0.0704], escalation 0.1703. Optimistic
    # end, where every held report is confirmed correctly: top-1 0.9592,
    # recall 1.0000, rate 0.0200 (12/599) with interval [0.0115, 0.0347],
    # escalation 0.1456.
    #
    # Two qualifications travel with it. The pessimistic interval's upper
    # bound is above the 0.05 limit, so that end is a borderline pass on
    # the point estimate rather than a clean one, and the 300-claim target
    # is unmet there at 274 claims, though the 100-claim hard minimum is
    # comfortably met.
    fuzzy_weight=0.60,
    tfidf_weight=0.40,
    candidate_floor=0.10,
    accept_floor=0.65,
    margin=0.05,
    stored_candidates=5,
    preprocessing=PREPROCESSING_V1,
    rapidfuzz_version="3.14.6",
    scikit_learn_version="1.9.1",
    provisional=False,
)


MATCHER_VERSION_3 = "planbridge-matcher-3"

_MATCHER_CONFIG_3 = MatcherConfig(
    version=MATCHER_VERSION_3,
    # The locator-agreement rule, under the frozen locator registry
    # `locator-lexicon-v1`. See MATCHER_LOCATOR_REGISTRIES below.
    #
    # Its thresholds are **provisional**, deliberately the same as version
    # 1's: the rule is a behavioural change, not a parameter choice, and
    # the re-centred gated search re-derives the four searched dimensions.
    # A configuration that search selects is frozen as its own later
    # version; this one is not a candidate and must not be described as
    # selected.
    #
    # What differs from version 1 is what the matcher may *claim*: a
    # statement that conflicts with the leading candidate on a locator no
    # longer yields `single_strong_candidate`. No score, rank, stored
    # position or threshold changes.
    fuzzy_weight=0.50,
    tfidf_weight=0.50,
    candidate_floor=0.15,
    accept_floor=0.55,
    margin=0.10,
    stored_candidates=5,
    preprocessing=PREPROCESSING_V1,
    rapidfuzz_version="3.14.6",
    scikit_learn_version="1.9.1",
    provisional=True,
)


MATCHER_VERSION_4 = "planbridge-matcher-4"

_MATCHER_CONFIG_4 = MatcherConfig(
    version=MATCHER_VERSION_4,
    # Selected by the revised development search over the re-centred
    # 600-cell grid, under seed D on the `locator_development` split
    # (dataset hash cd5a7c48...), and frozen here at Phase C step 6 before
    # any held-out run. It satisfied gates G1 to G5 at **both** ends of the
    # human-confirmation envelope. Not provisional: the criteria it was
    # judged by were pre-registered before the round.
    #
    # It reads the frozen locator registry, so the locator-agreement rule
    # applies. See MATCHER_LOCATOR_REGISTRIES below.
    #
    # Its development figures, for the record. Pessimistic end, where no
    # held report is ever confirmed: top-1 0.9747 (308/316),
    # stored-candidate recall 1.0000 (316/316), false-strong-match rate
    # 0.0181 (5/276) with a governing upper bound of 0.0417 read from
    # Wilson, escalation 0.1424 (45/316), 276 claims. Optimistic end, where
    # every held report is confirmed correctly: top-1 0.9723 (668/687),
    # recall 1.0000 (687/687), rate 0.0204 (12/589) with a governing bound
    # of 0.0365, escalation 0.1601 (110/687), 589 claims.
    #
    # Three qualifications travel with it, and none of them is cosmetic.
    #
    # The optimistic bound is the **safeguard's** bound, not Wilson's: the
    # estimated design effect there is 1.5909, above the 1.5 trigger, so
    # the project-level cluster bootstrap's 0.0365 governs in place of
    # Wilson's 0.0353. This is the first run in which the safeguard bound.
    #
    # The locator rule contributed **nothing** to this selection. Its
    # conflict rate is 0.0000 at both ends; abstention is 0.3877 and
    # 0.4261 and true-claim sacrifice is zero. Under `vocabulary-v2`
    # partition A carries chainage, which the frozen lexicon can read no
    # part of, so comparisons abstain where they would otherwise conflict.
    # This configuration's margin over the limit rests on the re-centred
    # accept floor and G3, not on the rule.
    #
    # The 300-claim target is unmet at the pessimistic end, at 276 claims,
    # though the 100-claim hard minimum is comfortably met. The target is
    # aspirational and is not a gate.
    fuzzy_weight=0.30,
    tfidf_weight=0.70,
    candidate_floor=0.10,
    accept_floor=0.70,
    margin=0.05,
    stored_candidates=5,
    preprocessing=PREPROCESSING_V1,
    rapidfuzz_version="3.14.6",
    scikit_learn_version="1.9.1",
    provisional=False,
)


#: Append-only. Never edit an entry; add a new version instead.
MATCHER_CONFIGS: Mapping[str, MatcherConfig] = MappingProxyType(
    {
        MATCHER_VERSION_1: _MATCHER_CONFIG_1,
        MATCHER_VERSION_2: _MATCHER_CONFIG_2,
        MATCHER_VERSION_3: _MATCHER_CONFIG_3,
        MATCHER_VERSION_4: _MATCHER_CONFIG_4,
    }
)

#: The locator registry a matcher version reads, where it reads one, as
#: (registry version, combined fingerprint). Append-only, like the
#: configuration registry itself.
#:
#: Kept **beside** `MatcherConfig` rather than inside it, deliberately.
#: `config_fingerprint` digests every field of the dataclass, so adding one
#: would change the fingerprint of every historical entry — including
#: `planbridge-matcher-2`, whose fingerprint is pinned by three test
#: modules and names the configuration the recorded held-out failure ran
#: under. A version absent from this mapping reads no locator registry and
#: applies no locator rule, which is what keeps versions 1 and 2, and the
#: results recorded under them, exactly as they were.
MATCHER_LOCATOR_REGISTRIES: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        MATCHER_VERSION_3: (
            LOCATOR_REGISTRY_VERSION,
            LOCATOR_REGISTRY_FINGERPRINT,
        ),
        MATCHER_VERSION_4: (
            LOCATOR_REGISTRY_VERSION,
            LOCATOR_REGISTRY_FINGERPRINT,
        ),
    }
)


def locator_registry_for(version: str) -> tuple[str, str] | None:
    """
    The locator registry a matcher version was defined against, or None.

    None means the version applies no locator rule. An unknown version is
    an error, on the same terms as `get_matcher_config`: silently treating
    it as rule-free would make a stored ranking unexplainable.
    """
    if version not in MATCHER_CONFIGS:
        raise UnknownMatcherVersion(
            f"No matcher configuration is registered for {version!r}."
        )

    return MATCHER_LOCATOR_REGISTRIES.get(version)

#: Still version 1. Freezing a selected configuration records it; making
#: it the default is a separate decision, because it changes what every
#: future match is scored with and the matching tests encode the
#: provisional weights. The held-out run names its configuration
#: explicitly rather than relying on this default.
CURRENT_MATCHER_VERSION = MATCHER_VERSION_1

#: The configuration the **first gated** development search selected and
#: froze. Deliberately left pointing at version 2: that round ran, its
#: held-out evaluation failed at 0.0605, and this constant is the record
#: of what that failure was measured on. Repointing it would erase that.
SELECTED_MATCHER_VERSION = MATCHER_VERSION_2

#: The configuration the **revised** development search selected, frozen
#: at Phase C step 6. The held-out run under seed H evaluates this one.
#:
#: It is not held-out validated: no held-out run has happened under it,
#: and it must not be described as evaluation-approved end to end until
#: one has.
REVISED_SELECTED_MATCHER_VERSION = MATCHER_VERSION_4


def selected_matcher_config() -> MatcherConfig:
    """Return the configuration the first gated search selected."""
    return MATCHER_CONFIGS[SELECTED_MATCHER_VERSION]


def revised_selected_matcher_config() -> MatcherConfig:
    """Return the configuration the revised search selected and froze."""
    return MATCHER_CONFIGS[REVISED_SELECTED_MATCHER_VERSION]


def get_matcher_config(version: str) -> MatcherConfig:
    """
    Return the configuration a stored result names.

    An unknown version is an error rather than a fall back to the current
    default: silently reinterpreting an old ranking under new thresholds
    would make it unexplainable.
    """
    try:
        return MATCHER_CONFIGS[version]
    except KeyError:
        raise UnknownMatcherVersion(
            f"No matcher configuration is registered for {version!r}."
        ) from None


def current_matcher_config() -> MatcherConfig:
    """Return the configuration new matching runs use."""
    return MATCHER_CONFIGS[CURRENT_MATCHER_VERSION]
