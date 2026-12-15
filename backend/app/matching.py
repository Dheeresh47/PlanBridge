"""
Scoring planned activities against a progress event.

This module is pure: it takes the event text, the project's eligible
activities and the reported identifier, and returns scores and an ordering.
It touches no database, decides no routing outcome and writes no explanation
prose; those belong to the layers above it.

RapidFuzz and TF-IDF are complementary rather than two readings of the same
thing. RapidFuzz compares surface forms and weights every token equally, so
it tolerates typos and reordering. TF-IDF weights terms by how
discriminative they are within this project's own schedule vocabulary, so a
statement made of common words scores near zero against everything. Adding a
third lexical signal would double-count.
"""

import re
from dataclasses import dataclass
from uuid import UUID

from rapidfuzz import fuzz
from sklearn.feature_extraction.text import TfidfVectorizer

from app.locator import LocatorVerdict, locator_verdict
from app.locator_lexicon import LocatorRegistry, locator_registry
from app.matching_config import (
    MATCHER_CONFIGS,
    MATCHER_LOCATOR_REGISTRIES,
    SCORE_DECIMALS,
    MatcherConfig,
    current_matcher_config,
)


IDENTIFIER_ABSENT = "identifier_absent"
IDENTIFIER_AGREES = "identifier_agrees"
IDENTIFIER_CONFLICT = "identifier_conflict"
IDENTIFIER_NOT_FOUND = "identifier_not_found"
#: The report names an eligible activity but the event has no usable text,
#: so there is no ranking for the identifier to agree or conflict with.
IDENTIFIER_MATCHED_WITHOUT_TEXT = "identifier_matched_without_text"

_NON_WORD = re.compile(r"[^0-9a-z]+")


@dataclass(frozen=True)
class CandidateActivity:
    """An eligible planned activity, as the scorer sees it."""

    activity_id: UUID
    external_id: str
    name: str
    description: str | None = None


@dataclass(frozen=True)
class ScoredCandidate:
    activity: CandidateActivity
    fuzzy_score: float
    tfidf_score: float
    combined_score: float
    #: 1-based position in the full scored set, or None when the candidate
    #: was never scored because the event had no usable text.
    scored_position: int | None
    #: True when the report's identifier names this activity.
    identifier_match: bool


@dataclass(frozen=True)
class ScoringResult:
    """Scores and ordering for one event, before routing."""

    #: Every eligible candidate, in the configured total order. Empty when
    #: the event has no usable text or the project has no activities.
    scored: tuple[ScoredCandidate, ...]
    #: The order-preserving subsequence of `scored` to persist.
    stored: tuple[ScoredCandidate, ...]
    #: None means unavailable, which is not the same as zero.
    top_score: float | None
    margin: float | None
    identifier_state: str
    #: False when the normalized matching text has no usable token.
    text_usable: bool
    #: The normalized text the scores were computed from.
    matching_text: str
    #: Eligible activities offered for scoring. Routing needs this to tell a
    #: textless event in an empty project from one in a populated project:
    #: both leave `scored` empty, and only the former is `no_candidates`.
    eligible_count: int
    #: The locator verdict for the **leading** candidate, where the rule was
    #: consulted. `None` means it was not consulted, which is a different
    #: thing from an abstention: there was no leader to compare, or no
    #: registry was supplied. Routing reads it; nothing here acts on it.
    locator: LocatorVerdict | None = None


def matching_text(text: str | None) -> str:
    """
    Normalize text for matching: lowercase, punctuation to spaces, collapse.

    Idempotent over the duplicate-detection normalization, so applying it to
    a stored `normalized_text` is safe. Kept separate from the retained
    statement, which is never rewritten.
    """
    if not text:
        return ""

    return " ".join(_NON_WORD.sub(" ", text.lower()).split())


def candidate_document(activity: CandidateActivity) -> str:
    """The text a candidate is matched on: its name and description."""
    parts = [activity.name or ""]

    if activity.description:
        parts.append(activity.description)

    return matching_text(" ".join(parts))


def _round(value: float) -> float:
    return round(value, SCORE_DECIMALS)


def _fuzzy_score(event: str, document: str) -> float:
    if not event or not document:
        return 0.0

    # token_set_ratio tolerates word order and partial overlap, which is
    # what distinguishes it from the TF-IDF signal.
    return _round(fuzz.token_set_ratio(event, document) / 100.0)


def _tfidf_scores(event: str, documents: list[str]) -> list[float]:
    """
    Cosine similarity of the event against each candidate document.

    The vectorizer is fitted on this project's documents only, so the
    inverse document frequencies reflect the project's own vocabulary.
    """
    if not event or not any(documents):
        return [0.0] * len(documents)

    vectorizer = TfidfVectorizer()

    try:
        matrix = vectorizer.fit_transform(documents)
    except ValueError:
        # Every document normalized away to stop-token-only content.
        return [0.0] * len(documents)

    event_vector = vectorizer.transform([event])

    # Both sides are L2-normalized by default, so the dot product is the
    # cosine similarity.
    similarities = (matrix @ event_vector.T).toarray().ravel()

    return [_round(max(0.0, min(1.0, float(value)))) for value in similarities]


def _normalized_identifier(value: str | None) -> str:
    return (value or "").strip().lower()


def _input_order_key(activity: CandidateActivity):
    """The order activities must arrive in, so cached scores line up."""
    return (activity.external_id, str(activity.activity_id))


def _sort_key(candidate: ScoredCandidate):
    """The configured total order, as a sort key."""
    return (
        -candidate.combined_score,
        -candidate.tfidf_score,
        -candidate.fuzzy_score,
        candidate.activity.external_id,
        str(candidate.activity.activity_id),
    )


def resolve_named_activity(
    activities: list[CandidateActivity],
    reported_activity_id: str | None,
) -> tuple[CandidateActivity | None, bool]:
    """
    Find the activity a reported identifier names, if any.

    Returns the activity and whether an identifier was supplied at all;
    those are different facts, because an identifier can be supplied and
    name nothing. Comparison ignores case and surrounding whitespace.

    Shared with evaluation, so the two paths cannot disagree about which
    activity a report named.
    """
    reported = _normalized_identifier(reported_activity_id)

    named = next(
        (
            activity
            for activity in activities
            if _normalized_identifier(activity.external_id) == reported
        ),
        None,
    )

    return named, bool(reported)


def score_candidates(
    event_text: str | None,
    candidates: list[CandidateActivity],
    reported_activity_id: str | None = None,
    config: MatcherConfig | None = None,
) -> ScoringResult:
    """
    Score and order a project's activities against one event.

    `candidates` must already be restricted to the event's own project; this
    function does not know about projects and performs no eligibility check.

    Where the configuration declares a locator registry, the frozen one is
    loaded and `event_text`, as written, is read against it.
    """
    config = config or current_matcher_config()

    event = matching_text(event_text)

    # Sorted before anything is computed so the TF-IDF vocabulary order and
    # every tie-break are independent of the order candidates arrived in.
    ordered_input = sorted(candidates, key=_input_order_key)

    named_activity, identifier_supplied = resolve_named_activity(
        ordered_input, reported_activity_id
    )

    if not event:
        fuzzy_values: list[float] = []
        tfidf_values: list[float] = []
    else:
        documents = [
            candidate_document(activity) for activity in ordered_input
        ]
        tfidf_values = _tfidf_scores(event, documents)
        fuzzy_values = [
            _fuzzy_score(event, document) for document in documents
        ]

    return assemble_result(
        event,
        ordered_input,
        fuzzy_values,
        tfidf_values,
        named_activity=named_activity,
        identifier_supplied=identifier_supplied,
        config=config,
        **_locator_arguments(event_text, config),
    )


def _locator_arguments(event_text: str | None, config: MatcherConfig) -> dict:
    """The statement and registry, where this version reads one."""
    if config.version not in MATCHER_LOCATOR_REGISTRIES:
        return {}

    return {"statement": event_text or "", "registry": locator_registry()}


def assemble_result(
    event: str,
    activities: list[CandidateActivity],
    fuzzy_values: list[float],
    tfidf_values: list[float],
    named_activity: CandidateActivity | None,
    identifier_supplied: bool,
    config: MatcherConfig | None = None,
    statement: str | None = None,
    registry: LocatorRegistry | None = None,
) -> ScoringResult:
    """
    Build a scoring result from already-computed component scores.

    This is the single assembly path: ranking, rounding of the combined
    score, tie-breaking, the full-set top score and margin, candidate-floor
    pruning, identifier retention and the textless and no-candidate cases
    all live here. Evaluation reuses it with cached component scores so that
    no second implementation can drift from this one.

    `event` is already normalized, `activities` already sorted by
    `(external_id, activity_id)`, and `fuzzy_values` and `tfidf_values` are
    positionally aligned with `activities`. An empty `event` means no usable
    text, and the component lists are then ignored.

    `statement` is the event's text **as written**, and `registry` the
    frozen locator registry. Supplied together, they produce a locator
    verdict for the leading candidate, computed here because this is the
    only place where the ranking and both texts are available at once.
    They are deliberately separate from `event`: the locator rule applies
    its own normalization, and `event` has already been through the
    matcher's, which may change under its own matcher version.

    The verdict is evidence carried on the result. It changes no score, no
    rank and no stored position; only routing acts on it.
    """
    config = config or current_matcher_config()

    if (statement is None) != (registry is None):
        raise ValueError(
            "A locator verdict needs both the statement text and the "
            "registry. Supplying one without the other would silently "
            "skip the rule."
        )

    # The locator rule is a property of the matcher version, not of the
    # caller's mood. A version that declares a registry must be given that
    # exact registry, and a registered version that declares none must not
    # be given one: either slip would make a stored ranking unexplainable
    # under the version it names. Grid candidates are unregistered versions
    # and may be handed a registry freely, which is how the search
    # evaluates the rule before any configuration is frozen.
    declared = MATCHER_LOCATOR_REGISTRIES.get(config.version)

    if declared is not None:
        if registry is None:
            raise ValueError(
                f"Matcher version {config.version!r} reads locator registry "
                f"{declared[0]!r}, so assembly needs that registry. Running "
                "it without one would silently skip the locator rule."
            )

        if (registry.version, registry.fingerprint) != declared:
            raise ValueError(
                f"Matcher version {config.version!r} was defined against "
                f"locator registry {declared[0]!r} with fingerprint "
                f"{declared[1]}; got {registry.version!r} with "
                f"{registry.fingerprint}."
            )
    elif registry is not None and config.version in MATCHER_CONFIGS:
        raise ValueError(
            f"Matcher version {config.version!r} declares no locator "
            "registry, so it must not be given one. Applying the rule "
            "under a version that does not record it would make its "
            "stored rankings unexplainable."
        )

    identifier_found = named_activity is not None

    if not event:
        # No usable text, so nothing is scored. The top score and the margin
        # are unavailable rather than zero.
        stored: tuple[ScoredCandidate, ...] = ()
        state = IDENTIFIER_ABSENT

        if identifier_supplied:
            state = (
                IDENTIFIER_MATCHED_WITHOUT_TEXT
                if identifier_found
                else IDENTIFIER_NOT_FOUND
            )

        if named_activity is not None:
            # Stored for transparency only. The zero scores mean that no
            # similarity was computed, not that it was computed as zero.
            stored = (
                ScoredCandidate(
                    activity=named_activity,
                    fuzzy_score=0.0,
                    tfidf_score=0.0,
                    combined_score=0.0,
                    scored_position=None,
                    identifier_match=True,
                ),
            )

        return ScoringResult(
            scored=(),
            stored=stored,
            top_score=None,
            margin=None,
            identifier_state=state,
            text_usable=False,
            matching_text=event,
            eligible_count=len(activities),
        )

    if len(fuzzy_values) != len(activities) or len(tfidf_values) != len(
        activities
    ):
        raise ValueError(
            "Component scores must be positionally aligned with the "
            "activities they describe."
        )

    # Equal lengths cannot prove correspondence, so the required input
    # order is checked too. A cache that pairs scores with the wrong
    # activity usually does so by passing them unsorted.
    if list(activities) != sorted(activities, key=_input_order_key):
        raise ValueError(
            "Activities must be sorted by external_id then activity_id "
            "before assembly, so that cached component scores correspond "
            "to the activities they were computed for."
        )

    unordered: list[ScoredCandidate] = []

    for activity, fuzzy, tfidf in zip(
        activities, fuzzy_values, tfidf_values
    ):
        combined = _round(
            config.fuzzy_weight * fuzzy + config.tfidf_weight * tfidf
        )

        unordered.append(
            ScoredCandidate(
                activity=activity,
                fuzzy_score=fuzzy,
                tfidf_score=tfidf,
                combined_score=combined,
                scored_position=None,
                identifier_match=activity is named_activity,
            )
        )

    ranked = sorted(unordered, key=_sort_key)

    scored = tuple(
        ScoredCandidate(
            activity=candidate.activity,
            fuzzy_score=candidate.fuzzy_score,
            tfidf_score=candidate.tfidf_score,
            combined_score=candidate.combined_score,
            scored_position=position,
            identifier_match=candidate.identifier_match,
        )
        for position, candidate in enumerate(ranked, start=1)
    )

    if not scored:
        return ScoringResult(
            scored=(),
            stored=(),
            top_score=None,
            margin=None,
            identifier_state=(
                IDENTIFIER_NOT_FOUND
                if identifier_supplied
                else IDENTIFIER_ABSENT
            ),
            text_usable=True,
            matching_text=event,
            eligible_count=len(activities),
        )

    top_score = scored[0].combined_score

    # With no next candidate there is nothing to be ambiguous against, so
    # the margin is the sole candidate's own score.
    margin = (
        top_score
        if len(scored) == 1
        else _round(top_score - scored[1].combined_score)
    )

    # Selected by index, then emitted in scored order, so the stored list is
    # always an order-preserving subsequence of the scored set.
    selected = {0}

    for index in range(1, min(config.stored_candidates, len(scored))):
        if scored[index].combined_score >= config.candidate_floor:
            selected.add(index)

    if named_activity is not None:
        # The named candidate is never pruned and never limited away.
        selected.update(
            index
            for index, candidate in enumerate(scored)
            if candidate.identifier_match
        )

    stored = tuple(scored[index] for index in sorted(selected))

    if not identifier_supplied:
        state = IDENTIFIER_ABSENT
    elif not identifier_found:
        state = IDENTIFIER_NOT_FOUND
    elif scored[0].identifier_match:
        state = IDENTIFIER_AGREES
    else:
        state = IDENTIFIER_CONFLICT

    # Consulted for the leading candidate whenever one exists, not only
    # where the event would otherwise be a strong claim. Routing keeps the
    # reason even when a higher-precedence outcome outranks it, which it
    # could not do if the verdict were computed only for would-be strong
    # events. The evaluation reports its three figures over the narrower
    # population.
    verdict = (
        locator_verdict(statement, scored[0].activity.name, registry)
        if registry is not None
        else None
    )

    return ScoringResult(
        scored=scored,
        stored=stored,
        top_score=top_score,
        margin=margin,
        identifier_state=state,
        text_usable=True,
        matching_text=event,
        eligible_count=len(activities),
        locator=verdict,
    )
