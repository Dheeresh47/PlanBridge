# Locator registry — `locator-lexicon-v1`

Frozen deployment configuration for the locator-agreement rule. Two
separately versioned documents, read together:

| File | Holds |
|---|---|
`lexicon-v1.json` | canonical locator kinds and value families |
`aliases-v1.json` | the alias table, which is **empty** in this version |

Frozen 2026-11-13, before the development split for this round exists and
before the rule is implemented. That ordering is the point: a lexicon
written after seeing a split, or fitted to one, would make any result
unfalsifiable.

## What this vocabulary is, and is not

**It is not independently validated deployment terminology.** Every
canonical term here also appears in the synthetic generator's vocabulary,
and this project has no production corpus against which prevalence could
be checked. Selection rests on construction-domain knowledge supplied by
the project owner, which is a judgement and not a measurement.

The evidence record, the per-term rationale, the exclusions and the
reasoning behind the empty alias table are in `docs/locator-lexicon-audit.md`.
A fingerprint can prove these files have not changed; only the audit can
say why they say what they say.

## Contents

Four kinds: `bay`, `grid`, `zone`, `block`.

Four value families, sixteen values:

| Family | Values |
|---|---|
`ordinal` | one, two, three, four |
`nato` | alpha, bravo, charlie, delta |
`compass` | north, south, east, west |
`colour` | red, blue, green, amber |

**Kinds and value families are independent dimensions.** Any kind may
co-occur with any family. `expected_pairings` is empty, and even when
populated it is documentation and a lexicon-defect diagnostic only: a
recorded pairing is never consulted during extraction and never discards a
token. That rule is contract, not configuration, and a later version of
these files may not reintroduce a pairing filter.

**The alias table is empty, deliberately.** The one alias this repository
has evidence for — a single `a` resolving to `nato.alpha`, from the
contract's `grid A` against `grid alpha` requirement — is **not
registered**. As a single character it would resolve wherever the English
indefinite article appears, with no way to require a kind token beside it,
and could therefore manufacture a locator conflict and withhold a
defensible strong claim. The contract permits that requirement to be met
by abstention instead, and abstention is the safe branch. Section 6 of the
audit carries the worked counterexample.

An empty table is not an absent mechanism: the loader still validates this
document, resolves alias targets, rejects collisions and folds the file
into the combined fingerprint.

## Reserved exclusions

Never registered in this version. Kinds `level`, `wing`, `core`; value
families `elevation` (upper, lower) and `function` (central, service); and
the schemes **chainage**, **room numbering** and **drawing references**,
which the contract names as out-of-lexicon examples.

The exclusions are not an oversight. The rule's abstention behaviour has
to be measured rather than assumed, which requires locator schemes the
frozen lexicon cannot read to be present in the data.

## The loader, and the fingerprint

`app/locator_lexicon.py` reads these two documents, validates them and
exposes them as immutable lookup tables. `tests/test_locator_lexicon.py`
covers it.

The combined SHA-256 over both documents, pinned in the loader as
`LOCATOR_REGISTRY_FINGERPRINT`:

```
015998a5a7ed9e0ceeea5180aaa2490e655f3ee9ef6d136669cab461003cd3a7
```

It hashes a format label, the registry version, and then each document's
canonical serialization under its own label and byte length, so content of
one can never be mistaken for content of the other. A test asserts the
loaded registry still matches the pinned value, and that test must never
regenerate it: a self-updating expectation records a change instead of
detecting one.

Two properties worth knowing before editing anything here. The hash is
computed over the **parsed** documents serialized canonically, so
reformatting whitespace or reordering an object's keys does not change it,
while any change to content does — including reordering the `kinds` list,
which is ordered content. And **parsing is strict**: a duplicate object key
at any nesting level is refused rather than resolved to the last
occurrence, and `NaN`, `Infinity` and `-Infinity` are refused outright.

## Changing these files

Do not edit a frozen document. The registry is append-only in the same way
the matcher configuration registry is: a changed value, a new kind, a new
alias or a removed term is a **new version**, with its own files, its own
fingerprint and its own audit entry recording what changed and why. The
version a matcher configuration names is the version that configuration
was measured under, so editing one in place would make an existing result
unexplainable.
