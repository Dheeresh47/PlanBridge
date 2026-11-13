"""
The frozen locator registry: its documents, its validation and its
fingerprint.

Pure and offline. This module reads two JSON documents from
`backend/config/locator`, validates them strictly, and exposes them as
immutable lookup tables. It touches no database, computes no score and
performs no matching.

**Parsing is strict.** A duplicate object key at any nesting level is
refused rather than resolved to the last occurrence, and the non-standard
constants `NaN`, `Infinity` and `-Infinity` are refused outright. Both
defaults of `json.loads` are silent, and silence in frozen configuration
is how a discarded field or a nonsensical number becomes invisible. The
strictness applies on the file-reading path; `build_registry` takes
documents a caller has already parsed and so cannot re-check how they were
parsed.

What it deliberately does **not** do, because those belong to the locator
rule itself rather than to its vocabulary: tokenize text, match by prefix,
match by edit distance, compare a statement against a candidate, or decide
any routing outcome. The tables here answer only "is this normalized token
a canonical locator kind or value, or an alias of one".

**`expected_pairings` is diagnostic data.** Its entries are validated to
name a kind and a family that exist, and are exposed for documentation and
for lexicon-defect reporting. Nothing in this module consults them when
resolving a token, and no function takes a kind and returns the families it
may pair with. Kinds and value families are independent dimensions, which
the contract fixes and a lexicon may not narrow.

**The registry is append-only.** A changed value, a new kind, a new alias
or a removed term is a new version with its own documents and its own
fingerprint, never an edit to a frozen one, on the same terms as the
matcher configuration registry. `LOCATOR_REGISTRY_FINGERPRINT` pins the
frozen content so that an edit fails a test instead of silently rewriting
what a recorded result was measured under.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping


#: Resolved from this file's location, so the loader behaves the same
#: whichever directory a command runs from. The same reasoning as
#: `app.config.BACKEND_DIR`.
BACKEND_DIR = Path(__file__).resolve().parents[1]
LOCATOR_CONFIG_DIR = BACKEND_DIR / "config" / "locator"

LEXICON_FILENAME = "lexicon-v1.json"
ALIASES_FILENAME = "aliases-v1.json"

#: The version both documents must declare, and the one the frozen
#: fingerprint belongs to.
LOCATOR_REGISTRY_VERSION = "locator-lexicon-v1"

#: Schema versions this loader understands. A document declaring anything
#: else is refused rather than read on a best-effort basis: a schema this
#: code has not seen may mean a field it would silently ignore.
SUPPORTED_SCHEMA_VERSIONS = (1,)

#: Identifies the fingerprint construction below. Changing how the
#: fingerprint is built changes this label, so two fingerprints are never
#: compared across incompatible constructions.
FINGERPRINT_FORMAT = "locator-registry-fingerprint-v1"

ALIAS_TARGET_KIND = "kind"
ALIAS_TARGET_VALUE = "value"
ALIAS_TARGET_TYPES = (ALIAS_TARGET_KIND, ALIAS_TARGET_VALUE)

_LEXICON_KEYS = frozenset(
    {"schema_version", "registry_version", "kinds", "value_families",
     "expected_pairings"}
)
_ALIASES_KEYS = frozenset({"schema_version", "registry_version", "aliases"})
_KIND_KEYS = frozenset({"id", "canonical", "description"})
_FAMILY_KEYS = frozenset({"id", "values"})
_VALUE_KEYS = frozenset({"id", "canonical"})
_ALIAS_KEYS = frozenset({"alias", "target_type", "target", "source"})
_PAIRING_KEYS = frozenset({"kind", "family"})

_PUNCTUATION = re.compile(r"[^\w\s]", flags=re.UNICODE)
_WHITESPACE = re.compile(r"\s+")


class LocatorRegistryError(ValueError):
    """Raised for a registry document that cannot be read as specified."""


class _StrictJsonError(ValueError):
    """Raised by the parsing hooks below, and never escapes this module."""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict:
    """
    Build an object, refusing a key that appears twice.

    `json.loads` otherwise keeps the last of two identical keys and says
    nothing, so a document could declare `"kinds"` twice and have one of
    them silently discarded. This hook runs for **every** object, at every
    nesting level, because that is how `object_pairs_hook` is invoked.
    """
    seen: set[str] = set()

    for key, _ in pairs:
        if key in seen:
            raise _StrictJsonError(
                f"the object key {key!r} appears more than once"
            )
        seen.add(key)

    return dict(pairs)


def _reject_non_standard_constant(name: str) -> None:
    """
    Refuse `NaN`, `Infinity` and `-Infinity`.

    Python accepts all three by default. None is valid JSON, none has a
    meaning in this schema, and a float that is not a number has no place
    in frozen configuration. `null`, `true` and `false` do not reach this
    hook.
    """
    raise _StrictJsonError(f"the non-standard JSON constant {name} is refused")


def normalize_locator_token(text: str) -> str:
    """
    The contract's locator normalization, and only it.

    Lowercase, hyphens and underscores to single spaces, other punctuation
    stripped, whitespace runs collapsed.

    The matcher's `matching_text` normalization is deliberately not reused.
    The contract states the reason: that normalization may change under its
    own matcher version, and this rule must not move with it. Underscores
    are replaced before punctuation is stripped, because `\\w` would
    otherwise keep them.
    """
    lowered = text.lower().replace("-", " ").replace("_", " ")
    stripped = _PUNCTUATION.sub("", lowered)
    return _WHITESPACE.sub(" ", stripped).strip()


@dataclass(frozen=True)
class LocatorKind:
    """One canonical locator kind."""

    id: str
    canonical: str
    description: str


@dataclass(frozen=True)
class LocatorValue:
    """One canonical locator value, and the family that owns it."""

    id: str
    canonical: str
    family: str


@dataclass(frozen=True)
class LocatorValueFamily:
    """One named family of locator values."""

    id: str
    values: tuple[LocatorValue, ...]


@dataclass(frozen=True)
class LocatorAlias:
    """One alias, resolving to exactly one canonical kind or value."""

    alias: str
    target_type: str
    target: str
    source: str


@dataclass(frozen=True)
class ExpectedPairing:
    """
    A pairing a deployment expects, recorded for documentation only.

    Never consulted when resolving a token. It exists so a lexicon can
    describe its own intent and so a defect report can say that an
    unexpected pairing appeared, not so that extraction can reject one.
    """

    kind: str
    family: str


@dataclass(frozen=True)
class LocatorRegistry:
    """
    The validated registry: vocabulary, aliases and fingerprint.

    `kind_tokens` and `value_tokens` are the lookup tables, keyed by
    normalized token. They already include every alias, because an alias
    resolves to its target before comparison.
    """

    version: str
    schema_version: int
    kinds: Mapping[str, LocatorKind]
    families: Mapping[str, LocatorValueFamily]
    aliases: tuple[LocatorAlias, ...]
    expected_pairings: tuple[ExpectedPairing, ...]
    #: normalized token -> kind id
    kind_tokens: Mapping[str, str]
    #: normalized token -> (family id, value id)
    value_tokens: Mapping[str, tuple[str, str]]
    fingerprint: str

    @property
    def values(self) -> tuple[LocatorValue, ...]:
        """Every canonical value, in family then declaration order."""
        return tuple(
            value
            for family in self.families.values()
            for value in family.values
        )


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise LocatorRegistryError(message)


def _read_document(path: Path, keys: frozenset[str], label: str) -> dict:
    """Read one document, rejecting anything the schema does not describe."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise LocatorRegistryError(
            f"The {label} document could not be read at {path}: {error}"
        ) from error

    try:
        document = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_standard_constant,
        )
    except json.JSONDecodeError as error:
        raise LocatorRegistryError(
            f"The {label} document at {path} is not valid JSON: {error}"
        ) from error
    except _StrictJsonError as error:
        raise LocatorRegistryError(
            f"The {label} document at {path} is not strict JSON: {error}."
        ) from error

    _require(
        isinstance(document, dict),
        f"The {label} document must be a JSON object, not "
        f"{type(document).__name__}.",
    )

    present = set(document)
    missing = sorted(keys - present)
    unexpected = sorted(present - keys)

    _require(not missing, f"The {label} document is missing {missing}.")

    # An unknown key is refused rather than ignored. A misspelled field in
    # frozen configuration would otherwise be invisible.
    _require(
        not unexpected,
        f"The {label} document carries unknown keys {unexpected}.",
    )

    schema_version = document["schema_version"]
    _require(
        isinstance(schema_version, int) and not isinstance(schema_version, bool),
        f"The {label} schema_version must be an integer.",
    )
    _require(
        schema_version in SUPPORTED_SCHEMA_VERSIONS,
        f"The {label} document declares schema_version {schema_version}, "
        f"which this loader does not support; expected one of "
        f"{list(SUPPORTED_SCHEMA_VERSIONS)}.",
    )

    registry_version = document["registry_version"]
    _require(
        isinstance(registry_version, str) and registry_version.strip() != "",
        f"The {label} registry_version must be a non-empty string.",
    )

    return document


def _text_field(entry: Any, field: str, where: str) -> str:
    _require(
        isinstance(entry, dict),
        f"{where} must be a JSON object, not {type(entry).__name__}.",
    )
    value = entry.get(field)
    _require(
        isinstance(value, str) and value.strip() != "",
        f"{where} needs a non-empty string {field!r}.",
    )
    return value


def _exact_keys(entry: dict, keys: frozenset[str], where: str) -> None:
    present = set(entry)
    missing = sorted(keys - present)
    unexpected = sorted(present - keys)
    _require(not missing, f"{where} is missing {missing}.")
    _require(not unexpected, f"{where} carries unknown keys {unexpected}.")


def _build_kinds(
    document: dict,
) -> tuple[dict[str, LocatorKind], dict[str, str]]:
    raw = document["kinds"]
    _require(isinstance(raw, list), "kinds must be a JSON array.")
    _require(raw != [], "The lexicon must declare at least one kind.")

    kinds: dict[str, LocatorKind] = {}
    tokens: dict[str, str] = {}

    for index, entry in enumerate(raw):
        where = f"kinds[{index}]"
        _require(
            isinstance(entry, dict),
            f"{where} must be a JSON object, not {type(entry).__name__}.",
        )
        _exact_keys(entry, _KIND_KEYS, where)

        kind_id = _text_field(entry, "id", where)
        canonical = _text_field(entry, "canonical", where)
        description = entry["description"]
        _require(
            isinstance(description, str),
            f"{where} needs a string 'description'.",
        )

        _require(
            kind_id not in kinds,
            f"{where} repeats the kind id {kind_id!r}.",
        )

        token = normalize_locator_token(canonical)
        _require(
            token != "",
            f"{where} canonical {canonical!r} normalizes to nothing.",
        )
        _require(
            token not in tokens,
            f"{where} canonical {canonical!r} collides with kind "
            f"{tokens.get(token)!r} after normalization.",
        )

        kinds[kind_id] = LocatorKind(
            id=kind_id, canonical=canonical, description=description
        )
        tokens[token] = kind_id

    return kinds, tokens


def _build_families(
    document: dict,
) -> tuple[dict[str, LocatorValueFamily], dict[str, tuple[str, str]]]:
    raw = document["value_families"]
    _require(isinstance(raw, list), "value_families must be a JSON array.")
    _require(raw != [], "The lexicon must declare at least one family.")

    families: dict[str, LocatorValueFamily] = {}
    tokens: dict[str, tuple[str, str]] = {}
    owner_of_value: dict[str, str] = {}

    for index, entry in enumerate(raw):
        where = f"value_families[{index}]"
        _require(
            isinstance(entry, dict),
            f"{where} must be a JSON object, not {type(entry).__name__}.",
        )
        _exact_keys(entry, _FAMILY_KEYS, where)

        family_id = _text_field(entry, "id", where)
        _require(
            family_id not in families,
            f"{where} repeats the family id {family_id!r}.",
        )

        raw_values = entry["values"]
        _require(
            isinstance(raw_values, list),
            f"{where} values must be a JSON array.",
        )
        _require(
            raw_values != [],
            f"{where} declares no value; an empty family cannot be "
            "compared and would only ever abstain.",
        )

        values: list[LocatorValue] = []

        for value_index, raw_value in enumerate(raw_values):
            value_where = f"{where}.values[{value_index}]"
            _require(
                isinstance(raw_value, dict),
                f"{value_where} must be a JSON object, not "
                f"{type(raw_value).__name__}.",
            )
            _exact_keys(raw_value, _VALUE_KEYS, value_where)

            value_id = _text_field(raw_value, "id", value_where)
            canonical = _text_field(raw_value, "canonical", value_where)

            # A value id belongs to exactly one family. The conflict test
            # compares families independently, so a value in two of them
            # would make one token two different comparisons.
            _require(
                value_id not in owner_of_value,
                f"{value_where} assigns value {value_id!r} to family "
                f"{family_id!r}, but it already belongs to "
                f"{owner_of_value.get(value_id)!r}.",
            )

            token = normalize_locator_token(canonical)
            _require(
                token != "",
                f"{value_where} canonical {canonical!r} normalizes to "
                "nothing.",
            )
            _require(
                token not in tokens,
                f"{value_where} canonical {canonical!r} collides with "
                f"{tokens.get(token)} after normalization.",
            )

            owner_of_value[value_id] = family_id
            tokens[token] = (family_id, value_id)
            values.append(
                LocatorValue(
                    id=value_id, canonical=canonical, family=family_id
                )
            )

        families[family_id] = LocatorValueFamily(
            id=family_id, values=tuple(values)
        )

    return families, tokens


def _build_pairings(
    document: dict,
    kinds: Mapping[str, LocatorKind],
    families: Mapping[str, LocatorValueFamily],
) -> tuple[ExpectedPairing, ...]:
    """
    Validate the diagnostic pairings. They never filter anything.

    References are checked so that a pairing naming a term the lexicon does
    not hold is reported as a defect rather than silently kept.
    """
    raw = document["expected_pairings"]
    _require(
        isinstance(raw, list), "expected_pairings must be a JSON array."
    )

    pairings: list[ExpectedPairing] = []

    for index, entry in enumerate(raw):
        where = f"expected_pairings[{index}]"
        _require(
            isinstance(entry, dict),
            f"{where} must be a JSON object, not {type(entry).__name__}.",
        )
        _exact_keys(entry, _PAIRING_KEYS, where)

        kind_id = _text_field(entry, "kind", where)
        family_id = _text_field(entry, "family", where)

        _require(
            kind_id in kinds,
            f"{where} names kind {kind_id!r}, which the lexicon does not "
            "declare.",
        )
        _require(
            family_id in families,
            f"{where} names family {family_id!r}, which the lexicon does "
            "not declare.",
        )

        pairings.append(ExpectedPairing(kind=kind_id, family=family_id))

    return tuple(pairings)


def _build_aliases(
    document: dict,
    kinds: Mapping[str, LocatorKind],
    families: Mapping[str, LocatorValueFamily],
    kind_tokens: dict[str, str],
    value_tokens: dict[str, tuple[str, str]],
) -> tuple[LocatorAlias, ...]:
    """
    Validate the alias table and fold it into the lookup tables.

    An empty table is valid configuration, not a defect:
    `locator-lexicon-v1` ships one deliberately. The validation below
    therefore has to be exercised by documents built for the purpose.
    """
    raw = document["aliases"]
    _require(isinstance(raw, list), "aliases must be a JSON array.")

    value_ids = {
        value.id: family.id
        for family in families.values()
        for value in family.values
    }

    aliases: list[LocatorAlias] = []
    seen: dict[str, str] = {}

    for index, entry in enumerate(raw):
        where = f"aliases[{index}]"
        _require(
            isinstance(entry, dict),
            f"{where} must be a JSON object, not {type(entry).__name__}.",
        )
        _exact_keys(entry, _ALIAS_KEYS, where)

        alias = _text_field(entry, "alias", where)
        target_type = _text_field(entry, "target_type", where)
        target = _text_field(entry, "target", where)
        source = _text_field(entry, "source", where)

        _require(
            target_type in ALIAS_TARGET_TYPES,
            f"{where} target_type {target_type!r} is not one of "
            f"{list(ALIAS_TARGET_TYPES)}.",
        )

        token = normalize_locator_token(alias)
        _require(
            token != "",
            f"{where} alias {alias!r} normalizes to nothing.",
        )

        # Two aliases on one token, even to the same target, are a
        # collision: the contract requires an alias resolve to exactly one
        # canonical term, and abstains where it cannot.
        _require(
            token not in seen,
            f"{where} alias {alias!r} collides with the alias of "
            f"{seen.get(token)!r} after normalization.",
        )

        # An alias must not shadow a canonical term, which would give one
        # token two readings depending on the resolution step reached.
        _require(
            token not in kind_tokens,
            f"{where} alias {alias!r} is already the canonical token of "
            f"kind {kind_tokens.get(token)!r}.",
        )
        _require(
            token not in value_tokens,
            f"{where} alias {alias!r} is already the canonical token of "
            f"value {value_tokens.get(token)}.",
        )

        if target_type == ALIAS_TARGET_KIND:
            _require(
                target in kinds,
                f"{where} targets kind {target!r}, which the lexicon does "
                "not declare.",
            )
            kind_tokens[token] = target
        else:
            _require(
                target in value_ids,
                f"{where} targets value {target!r}, which the lexicon does "
                "not declare.",
            )
            value_tokens[token] = (value_ids[target], target)

        seen[token] = target
        aliases.append(
            LocatorAlias(
                alias=alias,
                target_type=target_type,
                target=target,
                source=source,
            )
        )

    return tuple(aliases)


def canonical_document_bytes(document: Mapping[str, Any]) -> bytes:
    """
    One document, serialized canonically for hashing.

    Sorted keys and fixed separators, so the fingerprint depends on the
    document's content rather than on how the file happens to be laid out.
    `ensure_ascii` is fixed too, because a later default change must not
    move a frozen hash.
    """
    return json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")


def combined_fingerprint(
    lexicon: Mapping[str, Any],
    aliases: Mapping[str, Any],
) -> str:
    """
    One SHA-256 over both documents together.

    Each document contributes its canonical bytes under a label and an
    explicit byte length, so no content of one can be mistaken for content
    of the other and no concatenation is ambiguous. The registry version is
    hashed as well, so the same vocabulary under a different version is a
    different fingerprint.

    It depends on nothing outside the two documents: no path, no
    timestamp, no machine state, no iteration order.
    """
    version = lexicon["registry_version"]

    parts = [
        FINGERPRINT_FORMAT.encode("utf-8"),
        b"\nregistry_version=",
        str(version).encode("utf-8"),
        b"\n",
    ]

    for label, document in (("lexicon", lexicon), ("aliases", aliases)):
        payload = canonical_document_bytes(document)
        parts.append(label.encode("utf-8"))
        parts.append(b":")
        parts.append(str(len(payload)).encode("utf-8"))
        parts.append(b":")
        parts.append(payload)
        parts.append(b"\n")

    return hashlib.sha256(b"".join(parts)).hexdigest()


def build_registry(
    lexicon: Mapping[str, Any],
    aliases: Mapping[str, Any],
    expected_version: str | None = LOCATOR_REGISTRY_VERSION,
) -> LocatorRegistry:
    """
    Validate two already-parsed documents and assemble the registry.

    Separated from file reading so the negative cases can be exercised
    with documents built in a test rather than with files on disk.
    """
    lexicon_version = lexicon["registry_version"]
    aliases_version = aliases["registry_version"]

    _require(
        lexicon_version == aliases_version,
        "The two registry documents declare different registry versions: "
        f"lexicon {lexicon_version!r}, aliases {aliases_version!r}.",
    )
    _require(
        lexicon["schema_version"] == aliases["schema_version"],
        "The two registry documents declare different schema versions: "
        f"lexicon {lexicon['schema_version']!r}, aliases "
        f"{aliases['schema_version']!r}.",
    )

    if expected_version is not None:
        _require(
            lexicon_version == expected_version,
            f"The registry declares version {lexicon_version!r}; this "
            f"loader expects {expected_version!r}.",
        )

    kinds, kind_tokens = _build_kinds(lexicon)
    families, value_tokens = _build_families(lexicon)

    # One token cannot be both a kind and a value: the conflict test reads
    # the kind set and the value families separately, so an ambiguous token
    # would enter both sides of a comparison.
    overlap = sorted(set(kind_tokens) & set(value_tokens))
    _require(
        not overlap,
        f"These tokens are both a canonical kind and a canonical value: "
        f"{overlap}.",
    )

    pairings = _build_pairings(lexicon, kinds, families)
    alias_entries = _build_aliases(
        aliases, kinds, families, kind_tokens, value_tokens
    )

    return LocatorRegistry(
        version=lexicon_version,
        schema_version=lexicon["schema_version"],
        kinds=MappingProxyType(dict(kinds)),
        families=MappingProxyType(dict(families)),
        aliases=alias_entries,
        expected_pairings=pairings,
        kind_tokens=MappingProxyType(dict(kind_tokens)),
        value_tokens=MappingProxyType(dict(value_tokens)),
        fingerprint=combined_fingerprint(lexicon, aliases),
    )


def load_locator_registry(
    lexicon_path: Path | None = None,
    aliases_path: Path | None = None,
    expected_version: str | None = LOCATOR_REGISTRY_VERSION,
) -> LocatorRegistry:
    """Read, validate and assemble the registry from its two documents."""
    lexicon_path = lexicon_path or LOCATOR_CONFIG_DIR / LEXICON_FILENAME
    aliases_path = aliases_path or LOCATOR_CONFIG_DIR / ALIASES_FILENAME

    lexicon = _read_document(lexicon_path, _LEXICON_KEYS, "lexicon")
    alias_document = _read_document(aliases_path, _ALIASES_KEYS, "aliases")

    return build_registry(lexicon, alias_document, expected_version)


@lru_cache(maxsize=1)
def locator_registry() -> LocatorRegistry:
    """
    The frozen registry, read once.

    Resolved on first use rather than at import time, so importing this
    module never requires the files to be readable.
    """
    return load_locator_registry()


#: The fingerprint of the frozen `locator-lexicon-v1` documents, computed
#: once and pinned here. A test asserts the loaded registry still matches
#: it, and that test must never regenerate this constant: a self-updating
#: expectation would record a change rather than detect one.
LOCATOR_REGISTRY_FINGERPRINT = (
    "015998a5a7ed9e0ceeea5180aaa2490e655f3ee9ef6d136669cab461003cd3a7"
)
