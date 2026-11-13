"""
Tests for the frozen locator registry, its validation and its fingerprint.

These are registry tests, not matcher tests. Nothing here scores, ranks,
routes or reads a dataset, and no test needs a database.

Negative cases are built from documents constructed in the test, never by
editing a frozen file and never by registering an alias the audit refused.
The frozen `locator-lexicon-v1` ships an empty alias table, so the alias
validation paths can only be exercised this way.
"""

import json

import pytest

from app.locator_lexicon import (
    ALIAS_TARGET_KIND,
    ALIAS_TARGET_VALUE,
    ALIASES_FILENAME,
    LEXICON_FILENAME,
    LOCATOR_CONFIG_DIR,
    LOCATOR_REGISTRY_FINGERPRINT,
    LOCATOR_REGISTRY_VERSION,
    SUPPORTED_SCHEMA_VERSIONS,
    ExpectedPairing,
    LocatorRegistryError,
    build_registry,
    canonical_document_bytes,
    combined_fingerprint,
    load_locator_registry,
    locator_registry,
    normalize_locator_token,
)


# --------------------------------------------------------------------------
# Documents built for the negative cases.
# --------------------------------------------------------------------------


def lexicon_document(**overrides) -> dict:
    """A minimal valid lexicon, so each test changes exactly one thing."""
    document = {
        "schema_version": 1,
        "registry_version": LOCATOR_REGISTRY_VERSION,
        "kinds": [
            {"id": "bay", "canonical": "bay", "description": "A bay."},
            {"id": "zone", "canonical": "zone", "description": "A zone."},
        ],
        "value_families": [
            {
                "id": "ordinal",
                "values": [
                    {"id": "one", "canonical": "one"},
                    {"id": "two", "canonical": "two"},
                ],
            },
            {
                "id": "colour",
                "values": [
                    {"id": "red", "canonical": "red"},
                    {"id": "blue", "canonical": "blue"},
                ],
            },
        ],
        "expected_pairings": [],
    }
    document.update(overrides)
    return document


def aliases_document(**overrides) -> dict:
    document = {
        "schema_version": 1,
        "registry_version": LOCATOR_REGISTRY_VERSION,
        "aliases": [],
    }
    document.update(overrides)
    return document


def alias_entry(**overrides) -> dict:
    entry = {
        "alias": "bays",
        "target_type": ALIAS_TARGET_KIND,
        "target": "bay",
        "source": "constructed in a test",
    }
    entry.update(overrides)
    return entry


def build(lexicon=None, aliases=None, **kwargs):
    return build_registry(
        lexicon if lexicon is not None else lexicon_document(),
        aliases if aliases is not None else aliases_document(),
        **kwargs,
    )


# --------------------------------------------------------------------------
# Valid loading, and the frozen vocabulary.
# --------------------------------------------------------------------------


def test_the_frozen_documents_load():
    registry = load_locator_registry()

    assert registry.version == LOCATOR_REGISTRY_VERSION
    assert registry.schema_version in SUPPORTED_SCHEMA_VERSIONS


def test_the_frozen_lexicon_holds_the_approved_four_kinds():
    registry = load_locator_registry()

    assert list(registry.kinds) == ["bay", "grid", "zone", "block"]


def test_the_frozen_lexicon_holds_the_approved_sixteen_values():
    registry = load_locator_registry()

    families = {
        family_id: [value.id for value in family.values]
        for family_id, family in registry.families.items()
    }

    assert families == {
        "ordinal": ["one", "two", "three", "four"],
        "nato": ["alpha", "bravo", "charlie", "delta"],
        "compass": ["north", "south", "east", "west"],
        "colour": ["red", "blue", "green", "amber"],
    }
    assert len(registry.values) == 16


def test_the_excluded_vocabulary_is_absent():
    # The audit reserved these for out-of-lexicon coverage. A later edit
    # that quietly admitted one would change what the rule measures.
    registry = load_locator_registry()

    assert not {"level", "wing", "core"} & set(registry.kinds)
    assert not {"elevation", "function"} & set(registry.families)
    assert not {"upper", "lower", "central", "service"} & {
        value.id for value in registry.values
    }


def test_the_frozen_alias_table_is_empty():
    # Deliberate. The one evidenced candidate, a single `a` resolving to
    # alpha, was refused because it would resolve on the English article
    # and could manufacture a conflict.
    registry = load_locator_registry()

    assert registry.aliases == ()
    assert "a" not in registry.value_tokens
    assert "a" not in registry.kind_tokens


def test_an_empty_alias_table_is_valid_configuration():
    registry = build(aliases=aliases_document(aliases=[]))

    assert registry.aliases == ()


def test_the_lookup_tables_cover_every_canonical_token():
    registry = load_locator_registry()

    assert dict(registry.kind_tokens) == {
        "bay": "bay",
        "grid": "grid",
        "zone": "zone",
        "block": "block",
    }
    assert registry.value_tokens["alpha"] == ("nato", "alpha")
    assert registry.value_tokens["amber"] == ("colour", "amber")
    assert len(registry.value_tokens) == 16


def test_the_cached_accessor_returns_the_frozen_registry():
    registry = locator_registry()

    assert registry.version == LOCATOR_REGISTRY_VERSION
    assert registry.fingerprint == LOCATOR_REGISTRY_FINGERPRINT
    # Cached, so the second call is the same object rather than a re-read.
    assert locator_registry() is registry


# --------------------------------------------------------------------------
# Normalization. The contract's locator rule, not the matcher's.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Bay", "bay"),
        ("  bay  ", "bay"),
        ("bay-one", "bay one"),
        ("bay_one", "bay one"),
        ("bay   one", "bay one"),
        ("Bay/One!", "bayone"),
        ("GRID-Alpha", "grid alpha"),
    ],
)
def test_normalization_follows_the_contract_rule(text, expected):
    assert normalize_locator_token(text) == expected


def test_normalization_equivalent_spellings_resolve_to_one_token():
    registry = build(
        lexicon=lexicon_document(
            kinds=[
                {
                    "id": "bay",
                    "canonical": "  BAY  ",
                    "description": "Spelled unusually on purpose.",
                },
            ]
        )
    )

    assert registry.kind_tokens == {"bay": "bay"}


# --------------------------------------------------------------------------
# Schema validation.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "missing",
    ["schema_version", "registry_version", "kinds", "value_families",
     "expected_pairings"],
)
def test_a_missing_lexicon_field_is_rejected(tmp_path, missing):
    document = lexicon_document()
    del document[missing]

    with pytest.raises(LocatorRegistryError, match="missing"):
        load_from(tmp_path, document, aliases_document())


@pytest.mark.parametrize("missing", ["schema_version", "registry_version",
                                     "aliases"])
def test_a_missing_alias_field_is_rejected(tmp_path, missing):
    document = aliases_document()
    del document[missing]

    with pytest.raises(LocatorRegistryError, match="missing"):
        load_from(tmp_path, lexicon_document(), document)


def test_an_unknown_key_is_rejected(tmp_path):
    # Refused rather than ignored: a misspelled field in frozen
    # configuration would otherwise be invisible.
    document = lexicon_document(unexpected_field=True)

    with pytest.raises(LocatorRegistryError, match="unknown keys"):
        load_from(tmp_path, document, aliases_document())


@pytest.mark.parametrize("version", [0, 2, 99])
def test_an_unsupported_schema_version_is_rejected(tmp_path, version):
    with pytest.raises(LocatorRegistryError, match="does not support"):
        load_from(
            tmp_path,
            lexicon_document(schema_version=version),
            aliases_document(schema_version=version),
        )


@pytest.mark.parametrize("value", ["1", 1.0, None, True, []])
def test_a_non_integer_schema_version_is_rejected(tmp_path, value):
    with pytest.raises(LocatorRegistryError):
        load_from(
            tmp_path,
            lexicon_document(schema_version=value),
            aliases_document(),
        )


def test_malformed_json_is_rejected(tmp_path):
    lexicon_path = tmp_path / "lexicon.json"
    aliases_path = tmp_path / "aliases.json"
    lexicon_path.write_text("{not json", encoding="utf-8")
    aliases_path.write_text(
        json.dumps(aliases_document()), encoding="utf-8"
    )

    with pytest.raises(LocatorRegistryError, match="not valid JSON"):
        load_locator_registry(lexicon_path, aliases_path)


def test_a_missing_file_is_rejected(tmp_path):
    with pytest.raises(LocatorRegistryError, match="could not be read"):
        load_locator_registry(
            tmp_path / "absent.json", tmp_path / "also-absent.json"
        )


# --------------------------------------------------------------------------
# Strict parsing. `json.loads` is permissive by default in two ways that
# matter for frozen configuration, and both are refused.
# --------------------------------------------------------------------------


def load_raw(tmp_path, lexicon_text: str, aliases_text: str):
    """Load from exact file text, so parsing itself can be tested."""
    lexicon_path = tmp_path / "lexicon.json"
    aliases_path = tmp_path / "aliases.json"
    lexicon_path.write_text(lexicon_text, encoding="utf-8")
    aliases_path.write_text(aliases_text, encoding="utf-8")

    return load_locator_registry(lexicon_path, aliases_path)


def test_a_duplicate_top_level_key_is_rejected(tmp_path):
    # Python keeps the last of two identical keys and says nothing, so a
    # document could declare a field twice and have one silently dropped.
    text = json.dumps(lexicon_document())
    doubled = text.replace(
        '"registry_version"', '"registry_version": "ignored", '
        '"registry_version"', 1
    )

    with pytest.raises(LocatorRegistryError, match="not strict JSON"):
        load_raw(tmp_path, doubled, json.dumps(aliases_document()))


def test_a_duplicate_nested_key_is_rejected(tmp_path):
    # Every object is checked, at every nesting level, not only the root.
    text = (
        '{"schema_version": 1, '
        f'"registry_version": "{LOCATOR_REGISTRY_VERSION}", '
        '"kinds": [{"id": "bay", "id": "berth", "canonical": "bay", '
        '"description": ""}], '
        '"value_families": [{"id": "ordinal", '
        '"values": [{"id": "one", "canonical": "one"}]}], '
        '"expected_pairings": []}'
    )

    with pytest.raises(LocatorRegistryError, match="not strict JSON"):
        load_raw(tmp_path, text, json.dumps(aliases_document()))


def test_a_duplicate_key_deep_inside_a_list_is_rejected(tmp_path):
    text = (
        '{"schema_version": 1, '
        f'"registry_version": "{LOCATOR_REGISTRY_VERSION}", '
        '"kinds": [{"id": "bay", "canonical": "bay", "description": ""}], '
        '"value_families": [{"id": "ordinal", "values": '
        '[{"id": "one", "canonical": "one", "canonical": "uno"}]}], '
        '"expected_pairings": []}'
    )

    with pytest.raises(LocatorRegistryError, match="not strict JSON"):
        load_raw(tmp_path, text, json.dumps(aliases_document()))


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_non_standard_json_constant_is_rejected(tmp_path, constant):
    # All three are accepted by Python and none is valid JSON. A float
    # that is not a number has no meaning in frozen configuration.
    text = (
        '{"schema_version": 1, '
        f'"registry_version": "{LOCATOR_REGISTRY_VERSION}", '
        '"kinds": [{"id": "bay", "canonical": "bay", '
        f'"description": {constant}}}], '
        '"value_families": [{"id": "ordinal", '
        '"values": [{"id": "one", "canonical": "one"}]}], '
        '"expected_pairings": []}'
    )

    with pytest.raises(LocatorRegistryError, match="not strict JSON"):
        load_raw(tmp_path, text, json.dumps(aliases_document()))


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_non_standard_constant_in_the_alias_document_is_rejected(
    tmp_path, constant
):
    text = (
        '{"schema_version": 1, '
        f'"registry_version": "{LOCATOR_REGISTRY_VERSION}", '
        f'"aliases": {constant}}}'
    )

    with pytest.raises(LocatorRegistryError, match="not strict JSON"):
        load_raw(tmp_path, json.dumps(lexicon_document()), text)


def test_the_standard_json_literals_are_still_accepted(tmp_path):
    # `null`, `true` and `false` are valid JSON and must not be caught by
    # the constant hook. They fail later, on type, which is the correct
    # layer to refuse them.
    text = (
        '{"schema_version": null, '
        f'"registry_version": "{LOCATOR_REGISTRY_VERSION}", '
        '"kinds": [], "value_families": [], "expected_pairings": []}'
    )

    with pytest.raises(LocatorRegistryError) as caught:
        load_raw(tmp_path, text, json.dumps(aliases_document()))

    assert "not strict JSON" not in str(caught.value)
    assert "schema_version must be an integer" in str(caught.value)


def test_the_frozen_documents_pass_strict_parsing():
    # The guarantee that matters: strictness refuses bad documents without
    # refusing the frozen ones.
    assert load_locator_registry().fingerprint == LOCATOR_REGISTRY_FINGERPRINT


@pytest.mark.parametrize(
    "document",
    [
        lexicon_document(kinds="bay"),
        lexicon_document(kinds=[]),
        lexicon_document(kinds=["bay"]),
        lexicon_document(kinds=[{"id": "bay", "canonical": "bay"}]),
        lexicon_document(kinds=[{"id": "", "canonical": "bay",
                                 "description": ""}]),
        lexicon_document(value_families=[]),
        lexicon_document(value_families=[{"id": "ordinal", "values": []}]),
        lexicon_document(value_families=[{"id": "ordinal",
                                          "values": [{"id": "one"}]}]),
        lexicon_document(expected_pairings={}),
    ],
)
def test_a_structurally_invalid_lexicon_is_rejected(document):
    with pytest.raises(LocatorRegistryError):
        build(lexicon=document)


# --------------------------------------------------------------------------
# Versioning.
# --------------------------------------------------------------------------


def test_mismatched_registry_versions_are_rejected():
    with pytest.raises(LocatorRegistryError, match="different registry"):
        build(aliases=aliases_document(registry_version="locator-other-v9"))


def test_mismatched_schema_versions_are_rejected():
    # Both are individually supported, so only the comparison catches it.
    document = lexicon_document()
    document["schema_version"] = 1
    other = aliases_document()
    other["schema_version"] = 1
    # Force a disagreement the loader must notice even when both values
    # are supported, by going through build_registry directly.
    other["schema_version"] = 2

    with pytest.raises(LocatorRegistryError, match="different schema"):
        build_registry(document, other, expected_version=None)


def test_an_unexpected_registry_version_is_rejected():
    with pytest.raises(LocatorRegistryError, match="this \\s*loader expects"):
        build(
            lexicon=lexicon_document(registry_version="locator-other-v9"),
            aliases=aliases_document(registry_version="locator-other-v9"),
        )


def test_another_version_loads_when_the_caller_asks_for_it():
    registry = build(
        lexicon=lexicon_document(registry_version="locator-other-v9"),
        aliases=aliases_document(registry_version="locator-other-v9"),
        expected_version=None,
    )

    assert registry.version == "locator-other-v9"


@pytest.mark.parametrize("version", ["", "   ", 7, None])
def test_an_unusable_registry_version_is_rejected(tmp_path, version):
    with pytest.raises(LocatorRegistryError):
        load_from(
            tmp_path,
            lexicon_document(registry_version=version),
            aliases_document(registry_version=version),
        )


# --------------------------------------------------------------------------
# Duplicates and collisions.
# --------------------------------------------------------------------------


def test_a_duplicate_kind_id_is_rejected():
    with pytest.raises(LocatorRegistryError, match="repeats the kind id"):
        build(
            lexicon=lexicon_document(
                kinds=[
                    {"id": "bay", "canonical": "bay", "description": ""},
                    {"id": "bay", "canonical": "berth", "description": ""},
                ]
            )
        )


def test_a_duplicate_family_id_is_rejected():
    with pytest.raises(LocatorRegistryError, match="repeats the family id"):
        build(
            lexicon=lexicon_document(
                value_families=[
                    {"id": "ordinal",
                     "values": [{"id": "one", "canonical": "one"}]},
                    {"id": "ordinal",
                     "values": [{"id": "two", "canonical": "two"}]},
                ]
            )
        )


def test_a_value_in_two_families_is_rejected():
    with pytest.raises(LocatorRegistryError, match="already belongs to"):
        build(
            lexicon=lexicon_document(
                value_families=[
                    {"id": "ordinal",
                     "values": [{"id": "one", "canonical": "one"}]},
                    {"id": "colour",
                     "values": [{"id": "one", "canonical": "uno"}]},
                ]
            )
        )


def test_two_kinds_colliding_after_normalization_are_rejected():
    with pytest.raises(LocatorRegistryError, match="collides with kind"):
        build(
            lexicon=lexicon_document(
                kinds=[
                    {"id": "bay", "canonical": "bay", "description": ""},
                    {"id": "berth", "canonical": "  BAY  ",
                     "description": ""},
                ]
            )
        )


def test_two_values_colliding_after_normalization_are_rejected():
    with pytest.raises(LocatorRegistryError, match="collides with"):
        build(
            lexicon=lexicon_document(
                value_families=[
                    {
                        "id": "ordinal",
                        "values": [
                            {"id": "one", "canonical": "one"},
                            {"id": "uno", "canonical": "ONE"},
                        ],
                    },
                ]
            )
        )


def test_a_token_that_is_both_a_kind_and_a_value_is_rejected():
    with pytest.raises(
        LocatorRegistryError, match="both a canonical kind and"
    ):
        build(
            lexicon=lexicon_document(
                kinds=[{"id": "bay", "canonical": "bay", "description": ""}],
                value_families=[
                    {"id": "ordinal",
                     "values": [{"id": "bay_value", "canonical": "bay"}]},
                ],
            )
        )


def test_a_canonical_that_normalizes_to_nothing_is_rejected():
    with pytest.raises(LocatorRegistryError, match="normalizes to nothing"):
        build(
            lexicon=lexicon_document(
                kinds=[{"id": "bay", "canonical": "!!!", "description": ""}]
            )
        )


# --------------------------------------------------------------------------
# Alias validation. Every case uses a constructed document.
# --------------------------------------------------------------------------


def test_a_kind_alias_resolves_into_the_lookup_table():
    registry = build(
        aliases=aliases_document(aliases=[alias_entry()])
    )

    assert registry.kind_tokens["bays"] == "bay"
    assert len(registry.aliases) == 1


def test_a_value_alias_resolves_into_the_lookup_table():
    registry = build(
        aliases=aliases_document(
            aliases=[
                alias_entry(
                    alias="1", target_type=ALIAS_TARGET_VALUE, target="one"
                )
            ]
        )
    )

    assert registry.value_tokens["1"] == ("ordinal", "one")


def test_an_alias_targeting_a_nonexistent_kind_is_rejected():
    with pytest.raises(LocatorRegistryError, match="targets kind"):
        build(
            aliases=aliases_document(
                aliases=[alias_entry(target="nonexistent")]
            )
        )


def test_an_alias_targeting_a_nonexistent_value_is_rejected():
    with pytest.raises(LocatorRegistryError, match="targets value"):
        build(
            aliases=aliases_document(
                aliases=[
                    alias_entry(
                        alias="9",
                        target_type=ALIAS_TARGET_VALUE,
                        target="nonexistent",
                    )
                ]
            )
        )


def test_two_aliases_on_one_token_are_rejected():
    with pytest.raises(LocatorRegistryError, match="collides with the alias"):
        build(
            aliases=aliases_document(
                aliases=[
                    alias_entry(alias="bays", target="bay"),
                    alias_entry(alias="BAYS", target="zone"),
                ]
            )
        )


def test_two_aliases_on_one_token_are_rejected_even_for_one_target():
    # Still a collision. The contract requires an alias resolve to exactly
    # one canonical term, and a repeated entry is a lexicon defect.
    with pytest.raises(LocatorRegistryError, match="collides with the alias"):
        build(
            aliases=aliases_document(
                aliases=[alias_entry(), alias_entry()]
            )
        )


def test_an_alias_shadowing_a_canonical_kind_is_rejected():
    with pytest.raises(LocatorRegistryError, match="canonical token of kind"):
        build(aliases=aliases_document(aliases=[alias_entry(alias="zone")]))


def test_an_alias_shadowing_a_canonical_value_is_rejected():
    with pytest.raises(LocatorRegistryError, match="canonical token of value"):
        build(aliases=aliases_document(aliases=[alias_entry(alias="red")]))


@pytest.mark.parametrize(
    "entry",
    [
        alias_entry(target_type="family"),
        alias_entry(alias=""),
        alias_entry(alias="!!!"),
        alias_entry(source=""),
        {"alias": "bays", "target_type": ALIAS_TARGET_KIND, "target": "bay"},
    ],
)
def test_a_structurally_invalid_alias_is_rejected(entry):
    with pytest.raises(LocatorRegistryError):
        build(aliases=aliases_document(aliases=[entry]))


@pytest.mark.parametrize("aliases", ["bays", {}, [["bays"]]])
def test_a_non_list_alias_table_is_rejected(aliases):
    with pytest.raises(LocatorRegistryError):
        build(aliases=aliases_document(aliases=aliases))


# --------------------------------------------------------------------------
# Expected pairings: diagnostic only, never a filter.
# --------------------------------------------------------------------------


def test_expected_pairings_are_exposed_as_diagnostic_data():
    registry = build(
        lexicon=lexicon_document(
            expected_pairings=[{"kind": "bay", "family": "ordinal"}]
        )
    )

    assert registry.expected_pairings == (
        ExpectedPairing(kind="bay", family="ordinal"),
    )


def test_a_pairing_naming_an_unknown_kind_is_rejected():
    with pytest.raises(LocatorRegistryError, match="names kind"):
        build(
            lexicon=lexicon_document(
                expected_pairings=[
                    {"kind": "nonexistent", "family": "ordinal"}
                ]
            )
        )


def test_a_pairing_naming_an_unknown_family_is_rejected():
    with pytest.raises(LocatorRegistryError, match="names family"):
        build(
            lexicon=lexicon_document(
                expected_pairings=[{"kind": "bay", "family": "nonexistent"}]
            )
        )


def test_a_pairing_never_removes_a_value_from_the_lookup_table():
    # The decisive test. One pairing is declared, bay with ordinal, which
    # under a filtering reading would exclude every colour. It does not:
    # the value table is unchanged, so `bay red` and `block one` stay
    # resolvable. Kinds and families are independent dimensions.
    narrow = build(
        lexicon=lexicon_document(
            expected_pairings=[{"kind": "bay", "family": "ordinal"}]
        )
    )
    unconstrained = build()

    assert dict(narrow.value_tokens) == dict(unconstrained.value_tokens)
    assert dict(narrow.kind_tokens) == dict(unconstrained.kind_tokens)


def test_an_unexpected_pairing_still_resolves_on_the_frozen_registry():
    # `block one` and `bay red` are the two cases the contract names. The
    # registry resolves each side independently and offers no API that
    # would narrow one by the other.
    registry = load_locator_registry()

    assert registry.kind_tokens["block"] == "block"
    assert registry.value_tokens["one"] == ("ordinal", "one")
    assert registry.kind_tokens["bay"] == "bay"
    assert registry.value_tokens["red"] == ("colour", "red")


def test_the_registry_exposes_no_pairing_lookup():
    # A filter would need a way to ask "which families may this kind
    # pair with". There is deliberately no such accessor, so a filtering
    # reading of the lexicon is unrepresentable rather than merely unused.
    registry = load_locator_registry()

    for forbidden in (
        "families_for_kind",
        "families_for",
        "permitted_families",
        "allowed_values",
        "values_for_kind",
    ):
        assert not hasattr(registry, forbidden)


# --------------------------------------------------------------------------
# The combined fingerprint.
# --------------------------------------------------------------------------


def test_the_frozen_fingerprint_is_unchanged():
    # Pinned deliberately. This assertion must never be made
    # self-updating: an expectation that regenerates itself records a
    # change instead of detecting one.
    registry = load_locator_registry()

    assert registry.fingerprint == LOCATOR_REGISTRY_FINGERPRINT
    assert len(LOCATOR_REGISTRY_FINGERPRINT) == 64
    assert set(LOCATOR_REGISTRY_FINGERPRINT) <= set("0123456789abcdef")


def test_the_fingerprint_is_deterministic():
    assert combined_fingerprint(
        lexicon_document(), aliases_document()
    ) == combined_fingerprint(lexicon_document(), aliases_document())


def test_identical_documents_produce_identical_fingerprints():
    first = combined_fingerprint(lexicon_document(), aliases_document())
    # Same content, different key order and different formatting.
    reordered = dict(reversed(list(lexicon_document().items())))

    assert combined_fingerprint(reordered, aliases_document()) == first


def test_a_change_to_the_lexicon_changes_the_fingerprint():
    baseline = combined_fingerprint(lexicon_document(), aliases_document())
    changed = lexicon_document()
    changed["kinds"][0]["canonical"] = "berth"

    assert combined_fingerprint(changed, aliases_document()) != baseline


def test_a_change_to_the_alias_table_changes_the_fingerprint():
    baseline = combined_fingerprint(lexicon_document(), aliases_document())
    changed = aliases_document(aliases=[alias_entry()])

    assert combined_fingerprint(lexicon_document(), changed) != baseline


def test_a_removed_term_changes_the_fingerprint():
    baseline = combined_fingerprint(lexicon_document(), aliases_document())
    changed = lexicon_document()
    changed["kinds"] = changed["kinds"][:1]

    assert combined_fingerprint(changed, aliases_document()) != baseline


def test_reordering_kinds_changes_the_fingerprint():
    # Lists are ordered content. Only mapping key order is normalized.
    baseline = combined_fingerprint(lexicon_document(), aliases_document())
    changed = lexicon_document()
    changed["kinds"] = list(reversed(changed["kinds"]))

    assert combined_fingerprint(changed, aliases_document()) != baseline


def test_the_registry_version_is_part_of_the_fingerprint():
    baseline = combined_fingerprint(lexicon_document(), aliases_document())
    changed_lexicon = lexicon_document(registry_version="locator-other-v9")
    changed_aliases = aliases_document(registry_version="locator-other-v9")

    assert (
        combined_fingerprint(changed_lexicon, changed_aliases) != baseline
    )


def test_swapping_content_between_the_documents_changes_the_fingerprint():
    # The length-prefixed labels exist for this: content of one document
    # must never be mistakable for content of the other.
    first = combined_fingerprint(
        lexicon_document(), aliases_document(aliases=[alias_entry()])
    )
    second = combined_fingerprint(
        lexicon_document(expected_pairings=[]), aliases_document()
    )

    assert first != second


def test_the_fingerprint_does_not_depend_on_file_location(tmp_path):
    # No path, no timestamp, no machine state. The same documents written
    # somewhere else fingerprint identically to the frozen pair.
    frozen = load_locator_registry()
    elsewhere = load_from(
        tmp_path,
        json.loads(
            (LOCATOR_CONFIG_DIR / LEXICON_FILENAME).read_text(
                encoding="utf-8"
            )
        ),
        json.loads(
            (LOCATOR_CONFIG_DIR / ALIASES_FILENAME).read_text(
                encoding="utf-8"
            )
        ),
    )

    assert elsewhere.fingerprint == frozen.fingerprint
    assert elsewhere.fingerprint == LOCATOR_REGISTRY_FINGERPRINT


def test_canonical_serialization_is_stable_and_compact():
    payload = canonical_document_bytes({"b": 1, "a": [2, 3]})

    assert payload == b'{"a":[2,3],"b":1}'


def test_whitespace_reformatting_does_not_change_the_fingerprint(tmp_path):
    # A documented property rather than an oversight: the fingerprint is
    # computed over canonical serializations of the parsed documents, as
    # the approved design specifies, so it detects content changes and not
    # layout changes.
    document = lexicon_document()
    indented = tmp_path / "indented.json"
    compact = tmp_path / "compact.json"
    aliases_path = tmp_path / "aliases.json"
    indented.write_text(json.dumps(document, indent=4), encoding="utf-8")
    compact.write_text(json.dumps(document), encoding="utf-8")
    aliases_path.write_text(
        json.dumps(aliases_document()), encoding="utf-8"
    )

    first = load_locator_registry(indented, aliases_path)
    second = load_locator_registry(compact, aliases_path)

    assert first.fingerprint == second.fingerprint


# --------------------------------------------------------------------------
# Helper. Declared last so the document builders above read first.
# --------------------------------------------------------------------------


def load_from(tmp_path, lexicon: dict, aliases: dict):
    """Write two documents to a temporary directory and load them."""
    lexicon_path = tmp_path / "lexicon.json"
    aliases_path = tmp_path / "aliases.json"
    lexicon_path.write_text(json.dumps(lexicon), encoding="utf-8")
    aliases_path.write_text(json.dumps(aliases), encoding="utf-8")

    return load_locator_registry(lexicon_path, aliases_path)
