# Locator lexicon audit — `locator-lexicon-v1`

**Status: the evidence record behind a completed freeze.** This is the
audit that preceded the freeze, kept as the provenance record a
fingerprint cannot carry: it says *why* each canonical term was included,
what was excluded and on what grounds, and why the one evidenced alias was
refused. Its reasoning, evidence verdicts, vocabulary decisions and
limitations are **unchanged** from when they were approved. Only the
status table below and section 9 were added, as each later decision
landed.

| Stage | Outcome |
|---|---|
Audit prepared | at commit `da0edc1`, the Phase C step 1 amendment |
Alias decision amended | 2026-11-13, to an **empty alias table**; see section 6 |
Vocabulary approved and frozen | 2026-11-13, as `locator-lexicon-v1` |
Registry artifacts | `backend/config/locator/lexicon-v1.json` and `aliases-v1.json`, with a `README.md` |
Loader and tests | `backend/app/locator_lexicon.py`, `backend/tests/test_locator_lexicon.py` |
Combined fingerprint | `015998a5a7ed9e0ceeea5180aaa2490e655f3ee9ef6d136669cab461003cd3a7` |

The freeze happened **before** step 3 implements the rule and before any
dataset for the round exists, which is what makes the vocabulary
unfittable to a split.

---

## 1. The limitation, stated first

**No independent deployment evidence for this vocabulary exists in this
project.** Every canonical term selected below originates in the synthetic
generator's `QUALIFIERS` list. Nothing here is independently verified
deployment terminology, and this document must not be read as claiming
otherwise.

The record is explicit about it because the alternative is worse. The
project has no production corpus — stated in all three design
investigations, and in the contract's own acknowledgement that coverage on
real text "will be lower and alias handling is the known weak point". A
lexicon presented as audited against deployment evidence, when its every
entry traces back to the generator, would be the unfalsifiable result the
contract's freezing requirement exists to prevent.

What the selection *does* achieve is narrower and real:

| Claim | Status |
|---|---|
The vocabulary is independently evidenced deployment terminology | **No. Not claimed.** |
The vocabulary is a reproduction of the generator's list | **No.** 3 of 7 kinds and 2 of 6 families are deliberately excluded |
The lexicon was written before any split for this round existed | **Yes**, and committed before step 3 |
The lexicon was fitted to an inspected split | **No.** Neither `20261103` nor `20261104` was used to add, remove or tune any term |
Both splits contain schemes the lexicon cannot read | **By construction** — see section 5 |
Real-world prevalence of these terms is established | **No.** Selection rests on construction-domain knowledge supplied by the project owner |

**Vocabulary selection and evidence of real-world prevalence are
different things, and this document keeps them apart.** The terms were
chosen because a construction schedule plausibly uses them, which is a
judgement; it is not a measurement, and no measurement is available.

---

## 2. Evidence sources recovered

Stage A inspected the generator, the existing matcher and evaluation code,
the committed contract, all three investigation documents and the test
suite.

| # | Source | Independent of the generator? |
|---|---|---|
1 | `backend/evaluation/synthetic_dataset.py:127`, `QUALIFIERS` — 7 kinds, 24 values | **No.** This is the generator's own vocabulary |
2 | `docs/matcher-design-review.md:174` — the only enumeration of seven kinds and six families | **No.** Restates source 1 |
3 | `docs/matcher-design-resolution.md:227` — the same enumeration; §3.4 admits the lexicon "coincides with the generator's own qualifier vocabulary" | **No.** Restates source 1, and says so |
4 | `docs/project-contract.md`, Locator agreement subsection: "`grid A` against `grid alpha` must resolve through the alias table or abstain, never conflict" | **Partly.** Committed, authoritative, and the only alias requirement in the repository |
5 | `docs/project-contract.md`, same subsection: chainage, room numbering and drawing references named as out-of-lexicon examples | **Yes, as exclusions** |
6 | `docs/project-contract.md`: "a bay and a level are different places"; `block one`, `bay red` | **No.** Illustrative of the rules, not of vocabulary |
7 | `backend/tests/test_evidence_cache.py:422` — "install roof membrane bay one" | **No.** Fixture copied from source 1 |
8 | A production corpus | **Does not exist** |

**Count of canonical terms with independent deployment evidence: zero.**
The only non-generator vocabulary facts in committed, authoritative text
are one alias requirement and three designated exclusions.

### The structural discovery that constrains selection

`partition_of` (`synthetic_dataset.py:302`) splits every vocabulary list
at its midpoint, and `QUALIFIERS` is ordered by kind, so the halves fall
on kind boundaries:

| | Development, partition A | Held-out, partition B |
|---|---|---|
Kinds | `bay`, `level`, `grid` | `zone`, `block`, `wing`, `core` |
Families | ordinal `one`–`four`; NATO `alpha`–`delta` | compass `north`–`west`; colour `red`/`blue`/`green`/`amber`; `upper`/`lower`; `central`/`service` |

**The two splits share no locator kind and no locator value.** Verified by
computation over the committed list.

Two consequences, neither of which appears in any investigation document:

- **A one-sided lexicon would invalidate the comparison.** A lexicon of
  only partition A's kinds would leave the held-out split entirely
  out-of-lexicon, so the rule would abstain on every held-out event and
  the held-out run would measure a different mechanism from the
  development run. The contract forbids the mirror case — a held-out split
  wholly inside the lexicon "would measure the rule under easier
  conditions than the development split and would overstate it" — and this
  is the same defect inverted. **Balance across both partitions is
  therefore a requirement, not a preference.**
- **The previously measured power rests on three kinds, not seven.** The
  6-of-11 result recorded in `matcher-design-resolution.md` §3.1 was
  measured on the development split, which contains only `bay`, `level`
  and `grid` with ordinals and NATO. The other four kinds and four
  families of the lexicon it describes were inert on that data. The result
  is not wrong, but its basis is narrower than its description.

---

## 3. The frozen inventory — variant V2

Selected by the project owner on 2026-11-13. Four kinds, four value
families, sixteen canonical values and **no aliases**.

**Evidence source for every canonical term below is the same**:
construction-domain knowledge supplied by the project owner, with the term
itself present in the generator's `QUALIFIERS`. It is recorded once here
rather than repeated in every row, so that no row can be read as claiming
a stronger provenance than it has.

### 3.1 Kinds — included

| Canonical id | Canonical text | Partition | Rationale | Decision |
|---|---|---|---|---|
`bay` | bay | A | A bay is a standard division of a construction frame or slab pour, and the commonest locator in the schedule vocabulary considered | **include** |
`grid` | grid | A | Grid references are the standard structural coordinate system on a drawing set, and the only kind named in a committed contract requirement (source 4) | **include** |
`zone` | zone | B | Zoning is standard in services and fit-out scheduling | **include** |
`block` | block | B | A block is a standard division of a site into separate structures | **include** |

### 3.2 Kinds — excluded

| Canonical id | Partition | Grounds | Decision |
|---|---|---|---|
`level` | A | Deliberate exclusion, to give partition A out-of-lexicon kind coverage. `bay` and `grid` already cover partition A, and `level` is the least distinctive of the three because a level reference is often carried as a storey number elsewhere in a schedule | **exclude** |
`wing` | B | Deliberate exclusion, for partition B out-of-lexicon coverage. Narrower than `zone` or `block`, and building-type specific | **exclude** |
`core` | B | Deliberate exclusion, same grounds. A core is an element as often as a location, so it is ambiguous between the element and locator vocabularies | **exclude** |

### 3.3 Value families — included

| Family id | Values | Partition | Rationale | Decision |
|---|---|---|---|---|
`ordinal` | `one`, `two`, `three`, `four` | A | Ordinal numbering is the default way a bay or a pour sequence is identified | **include** |
`nato` | `alpha`, `bravo`, `charlie`, `delta` | A | The NATO phonetic alphabet is the standard spoken and written rendering of grid letters, which is why source 4's alias requirement exists at all | **include** |
`compass` | `north`, `south`, `east`, `west` | B | Compass quadrants are standard for zoning a site or a floor plate | **include** |
`colour` | `red`, `blue`, `green`, `amber` | B | Colour coding is standard for distinguishing blocks on a site plan | **include** |

### 3.4 Value families — excluded

| Family id | Values | Partition | Grounds | Decision |
|---|---|---|---|---|
`elevation` | `upper`, `lower` | B | Deliberate exclusion, for partition B out-of-lexicon value coverage. Two members only, and both are ordinary adjectives that occur in schedule prose unrelated to location | **exclude** |
`function` | `central`, `service` | B | Deliberate exclusion, same grounds. `service` in particular is far commoner as an element or an action than as a locator value | **exclude** |

### 3.5 Aliases — the table is empty

**`locator-lexicon-v1` registers no alias.** `aliases-v1.json` will hold
an empty alias list under the same schema and registry version as the
lexicon, and it contributes to the combined fingerprint exactly as a
populated table would.

| Candidate | Evidence | Decision |
|---|---|---|
`a`, resolving to `nato.alpha` | the only candidate with committed evidence, source 4 | **excluded** — see section 6 |

The one alias this repository has evidence for is deliberately not frozen,
because registering it would create a false-conflict path that the
contract forbids and that no synthetic run could detect. Section 6 records
the decision, the counterexample behind it and its contractual basis.

**An empty table is not an absent mechanism.** The loader still validates
the alias document's schema, still resolves alias targets referentially,
still rejects alias collisions and still folds the file into the combined
fingerprint. Those paths are covered by the negative and structural tests
of step 2, using documents constructed inside the tests. What is withheld
is a frozen alias entry the evidence does not support, not the machinery
that would read one.

### 3.6 Rejected alias and synonym candidates

| Candidate | Category | Grounds for rejection |
|---|---|---|
`bays`, `levels`, `zones`, `blocks`, `grids` | Plural forms | No documented evidence. A plural is linguistically obvious, which is exactly why it must not be registered on that basis alone |
`lvl`, `blk`, `gr`, `bk` | Abbreviations | No documented evidence. The contract already provides prefix matching for abbreviations of four characters or more, so registering these would duplicate a fixed mechanism |
`sector`, `area`, `phase`, `pour`, `elevation`, `storey` | Synonyms | Speculative. Plausible construction terms with no evidence in this repository, and each would need its own canonical kind rather than an alias |
`alph`/`alpha`, `bavo`/`bravo` | Typographic variants | **Not aliases by construction.** The contract handles these by Levenshtein distance of at most 1 for tokens of four characters or more. Registering them would mask whether edit-distance matching works |
`a`, resolving to `alpha` | Single-letter grid reference | **Rejected by the project owner**, 2026-11-13, on the safety grounds in section 6. The contract permits its requirement to be met by abstention |
`b`, `c`, `d`, resolving to `bravo`, `charlie`, `delta` | Single-letter grid references | Rejected. Symmetry with the `a` candidate was an argument from tidiness, not evidence; source 4 names only `grid A`. Each would also carry the section 6 hazard |

---

## 4. Exclusions designated by the contract

Never registered, in any version, and reserved as out-of-lexicon schemes:

| Scheme | Source |
|---|---|
Chainage | `docs/project-contract.md`, Locator agreement subsection |
Room numbering | same |
Drawing references | same |

These are added to **both** vocabulary partitions during the step 3
generator work, not here, and their addition must preserve the contract's
independence requirements: no shared locator value between the splits
under the same kind, and no generator vocabulary inside the matcher.

---

## 5. The 8/4 balance, per partition

In-lexicon means both the kind and the value resolve, so the side is
locator-bearing under the step 1 rule. A locator whose kind resolves but
whose value does not is **not** in-lexicon: it yields a kind with no value
and the rule abstains.

| Partition A, development | In lexicon |
|---|---|
`bay one`, `bay two`, `bay three`, `bay four` | yes — `bay` + `ordinal` |
`grid alpha`, `grid bravo`, `grid charlie`, `grid delta` | yes — `grid` + `nato` |
`level one`, `level two`, `level three`, `level four` | **no** — `level` excluded |

| Partition B, held-out | In lexicon |
|---|---|
`zone north`, `zone south`, `zone east`, `zone west` | yes — `zone` + `compass` |
`block red`, `block blue`, `block green`, `block amber` | yes — `block` + `colour` |
`wing upper`, `wing lower` | **no** — `wing` and `elevation` excluded |
`core central`, `core service` | **no** — `core` and `function` excluded |

**Eight in-lexicon and four out-of-lexicon locators in each partition.**
The balance is symmetric, so the rule's coverage does not differ
systematically between the development and held-out runs, and each split
exercises abstention on four of its twelve locators before the step 3
schemes are added.

---

## 6. Resolved by exclusion — the single-character alias hazard

**Decided by the project owner on 2026-11-13: the alias `a` is not
registered, and `locator-lexicon-v1` ships an empty alias table.** It is a
deliberate safety decision, not a rejection of the contract's
requirement — the contract itself permits that requirement to be met by
abstention.

The reasoning is preserved in full below, because a later reader must be
able to see why an evidenced candidate was nevertheless excluded.

The candidate alias, resolving `a` to `nato.alpha`, is a single
character. The contract fixes that tokens are "split on whitespace, after
normalization" and "compared
individually, never by position or adjacency". An alias therefore resolves
wherever its token appears, with no way to require that a kind token
accompany it.

In English prose `a` is the indefinite article. A worked counterexample,
using only included vocabulary:

| Side | Text | Kinds | Values, by family |
|---|---|---|---|
Statement | `erect a parapet grid` | `{grid}` | nato `{alpha}` — from the article |
Candidate | `erect parapet grid delta` | `{grid}` | nato `{delta}` |

Both sides mention the `nato` family and their value sets are disjoint, so
the conflict test returns **conflict**, and a defensible strong claim is
withheld on the strength of an English article. That is an invented
conflict, which the contract names as "the one failure mode this rule may
not have".

Four responses were considered. Three are unavailable, and the fourth was
chosen:

| Response | Verdict |
|---|---|
Register the alias as the phrase `grid a` | **Unavailable.** Requires positional or adjacency matching, which the contract's extraction rules forbid |
Exempt `a` by a stop-word or minimum-length rule | **Unavailable.** A new extraction mechanism, with no contract support, and a new parameter. Explicitly not to be introduced |
Register it and accept the hazard | **Rejected.** The potential harm contradicts the rule's strongest safeguard, that an invented conflict is the one failure mode it may not have |
**Do not register it; let the token abstain** | **Adopted.** The contract's own wording permits it: a `grid A` reference "must resolve through the alias table **or abstain**, never conflict." Abstention is a sanctioned outcome, and it is the safe one |

**What the contract requires is therefore satisfied.** Source 4 offers two
compliant behaviours and forbids only the third. With no alias registered,
`grid a` in real text yields a kind with no resolvable value, the side is
not locator-bearing under the step 1 rule, and the rule abstains. It never
conflicts. The requirement is met by the branch the contract permits, not
waived.

Nothing else in the extraction rules is weakened by the exclusion. The
abbreviated form `alph` still resolves to `alpha` by edit distance, and
`brav`, `char` and `delt` by prefix match, because those mechanisms are
fixed in the contract and are independent of the alias table.

### The hazard cannot fire on synthetic data

Measured, not assumed. No generator pool contains a standalone `a`, and
**no generator pool contains a one-character token at all**: `ACTIONS`,
`ELEMENTS`, `QUALIFIERS`, `OFF_SCHEDULE_PHRASES` and `FILLER_PHRASES` were
each checked token by token. Nor can any transformation produce one:
`_apply_typo` acts only on words of four characters or more and removes a
single character, so its shortest output is three characters;
`_apply_abbreviate` truncates to four characters and only for words longer
than four; `_apply_reorder` and `_apply_partial` move or drop whole words;
`_apply_filler` prepends a phrase containing no one-character token.

So the alias **would have been provably inert on every generated split,
in both partitions, under every transformation**. It could neither have
helped nor harmed the measured result, and the hazard it carries is
strictly a production-side one.

**That inertness is what settled the decision.** Registering the alias
would have cost nothing measurable in this evaluation — and bought nothing
measurable either, because the data can never exercise it. The evaluation
could not have told us whether the alias is safe. So the only honest
reading of a clean synthetic result would have been that the hazard was
untested, while a real deployment would have carried it in full. Excluding
the alias removes a production risk at no cost to the measurement.

Two consequences a later reader must not lose:

- **No future run can be cited as evidence about single-character
  aliases**, in either direction. The vocabulary never exercises one.
- **If a later version registers `a` or any other single-character
  alias**, this section is the record of why `v1` did not, and that
  version must say what changed — a positional mechanism, a stop-word
  rule, or an accepted production risk. None of the three is in
  `locator-lexicon-v1`.

---

## 7. Structural checks completed

Run over the full 31-token candidate set — all 7 kinds and all 24 values,
not only the included 20 — under the contract's **locator** normalization
rule: lowercase, hyphens and underscores to single spaces, other
punctuation stripped, whitespace runs collapsed. The matcher's
`matching_text` normalization is deliberately **not** used, because the
contract states it "may change under its own version and this rule must
not move with it".

| Check | Result |
|---|---|
Exact normalization collisions | none |
Levenshtein distance of at most 1 between tokens of four characters or more | none |
Prefix collisions, shorter token four characters or more | none |
Any token belonging to two value families | none |
Any canonical value also a canonical kind | none |

No candidate term is structurally disqualified, so the selection in
section 3 rests on evidence and balance alone.

### Short tokens degrade to abstention, which is the safe direction

A consequence of the contract's rules worth recording, because it was
verified rather than assumed. The maximum edit distance of 1 applies only
to tokens of four characters or more, and prefix matching requires four
characters, so a damaged short token simply fails to resolve:

- `grid` and `zone` are four characters, so `_apply_typo` can act on
  them, producing three-character fragments such as `gid` or `zne`. These
  match nothing, the kind is lost, the side ceases to be locator-bearing,
  and the rule **abstains**.
- `bay` is three characters, so neither the typo nor the abbreviation
  transformation can touch it.
- The abbreviated NATO and longer values resolve correctly:
  `alph`→`alpha` by edit distance, and `brav`, `char`, `delt`, `thre`,
  `nort`, `sout`, `gree`, `ambe`, `bloc` by prefix match.

A damaged locator therefore produces an abstention rather than a conflict,
which is the asymmetry the rule requires.

---

## 8. The limits of this audit, which the freeze does not lift

These hold as firmly after the freeze as before it. Freezing a vocabulary
records a decision; it does not manufacture evidence for it.

- It does **not** establish real-world prevalence for any term. Selection
  rests on construction-domain knowledge supplied by the project owner.
- It did **not** use the retired development split `20261103` or the spent
  held-out split `20261104` to add, remove or tune any entry. Neither was
  read during this audit, and the frozen vocabulary was not tuned against
  either afterwards.
- It registers **no alias**. Section 6 records the project owner's final
  decision to exclude the only evidenced candidate, and the reasoning that
  produced it.
- It introduces **no** stop-word mechanism, minimum-length exception or
  adjacency matching. None of the three is part of the approved design,
  and the exclusion in section 6 exists precisely so that none is needed.

## 9. What followed this audit

Recorded so that this document and the repository do not contradict each
other. None of it revises anything above.

- **The vocabulary was approved and frozen** on 2026-11-13 as
  `locator-lexicon-v1`, exactly as section 3 sets it out: four kinds, four
  value families, sixteen canonical values, an empty alias table, and the
  reserved exclusions of section 4.
- **The registry artifacts were written**:
  `backend/config/locator/lexicon-v1.json`,
  `backend/config/locator/aliases-v1.json` and a `README.md` recording
  provenance and pointing here. They carry no partition information, no
  seed and no generator list, because the contract forbids generator
  knowledge entering deployment configuration; the 8/4 balance of section
  5 is a property of this audit, not a registry field.
- **A loader, a combined fingerprint and tests were implemented**:
  `backend/app/locator_lexicon.py` and
  `backend/tests/test_locator_lexicon.py`. The fingerprint is
  `015998a5a7ed9e0ceeea5180aaa2490e655f3ee9ef6d136669cab461003cd3a7`,
  pinned in the loader and asserted by a test that may never regenerate
  it. Parsing is strict: a duplicate object key at any nesting level and
  the constants `NaN`, `Infinity` and `-Infinity` are all refused.
- **The locator-agreement rule is still not implemented.** It is Phase C
  step 3 and needs its own approval. The loader deliberately performs no
  tokenization, no prefix matching, no edit-distance matching and no
  comparison between a statement and a candidate.
