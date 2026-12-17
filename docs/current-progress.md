# PlanBridge — current progress and handoff

Verified against the repository at commit **`f7e7f53`** on branch `main`,
on 2026-12-13, by inspecting every file and running every test suite.
**Test numbers below are actual run output from that verification**, not
estimates and not carried over from an earlier session.

**Phase C is complete, and the held-out run PASSED.**
`planbridge-matcher-4` met every gate at both ends of the envelope under
**H = `611310571`**, which is now **spent**. It is the first held-out run
in this project to pass. The pessimistic bound was **0.0464 against the
0.05 limit** — a real pass on the stricter criterion, and a thin one. The
figures are in the contract under "Recorded held-out result, 2026-12-13"
and in `docs/phase-c-step7-held-out-report.txt`.

**Since that verification (2026-12-14):** the permitted-update policy was
frozen and committed (`5584133`); `planbridge-matcher-4` was promoted to the
default; and a matching service exists in `backend/app/matching_service.py`.
See "The exact next step" in section 6.

**Update 2026-12-16 (B2, match review and approval).** The B2 milestone
of this section is implemented in six local commits, none pushed:
`705d244` (contract), `d405d8e` (schema), `21db61c` and `4eadf06` (the pure
approval rules and their audit-input hardening), `09e0eb1` (matching runs),
and the commit that carries this update, which adds
`backend/app/review_service.py`. The service records review decisions and
applies an approved update in one transaction, under the contract's lock
order and refusal vocabulary. It supersedes the statements below that no
approval workflow exists and that `revalidate_origin_for_approval` is
uncalled: the service recomputes origin through `report_origin_state` and
`admit` after taking the report in share mode, and does not call that
guard, which locks the report more strongly than the contract's lock
table allows. Approval uniqueness (`uq_review_one_approval_per_event`) is
verified only in `planbridge_test`; the development database `planbridge`
has not been migrated and was never touched. No HTTP endpoint exists.

The working tree is clean apart from the untracked investigation and review
documents, which are deliberately not tracked.

`docs/project-contract.md` remains the authoritative specification. This
document describes state; it never overrides the contract.

---

## 1. Project overview

**PlanBridge v1.0** (inspired by SIH26122) captures progress statements from
project reports, identifies the planned activities they may describe,
explains its matching results, and routes uncertain matches to human review.
It is an eight-week solo MVP.

The central safety rule, from contract section 2: *an imported statement is
not an approved schedule update, and a high matching score alone never
authorizes a database mutation.*

### MVP scope

Import planned activities and progress reports from CSV/XLSX, preserve
original report text, extract structured progress events, rank candidate
activities with explainable scores, require human review for uncertain
cases, apply approved changes transactionally with an audit trail, and show
project progress summaries. Matching quality is evaluated on a held-out
synthetic test set.

Version 1.0 excludes OCR, speech recognition, live enterprise integrations,
autonomous schedule changes, complex predictive ML, multi-agent AI and
microservices.

### Technology stack (frozen)

| Layer | Choice |
|---|---|
Backend | Python 3.12.10, FastAPI 0.162.0, Uvicorn 0.54.0 |
Database | PostgreSQL via SQLAlchemy 2.1.6, Alembic 1.20.1, psycopg 3.3.6 |
Ingestion | pandas 3.1.0, openpyxl 3.1.5 |
Matching | RapidFuzz 3.14.6, scikit-learn 1.9.1, scipy 1.18.1, numpy 2.5.4 |
Testing | pytest 9.1.1, HTTPX 0.28.1 |
Frontend | React + Vite + TypeScript — **not started** |

### Architecture

A monolithic backend. Layers are deliberately separated so each is testable
alone:

```
readers        parse CSV/XLSX into rows keyed by logical field
validation     validate values, no database access
import         persist, with transaction and conflict handling
extraction     turn report text into progress events
origin         computed project-origin state: pure, no matcher
origin gate    admission decision, then review and correction services
matching       pure scoring: no database, no routing
routing        outcome and reason classification from a scoring result
explanations   human-readable evidence, no decisions
evaluation     synthetic datasets and cached evidence (not application code)
```

---

## 2. Completed implementation

Contract workflow steps 1, 2 and 3 are complete and database-tested. Step 4
(matching) has its pure layers complete and has been evaluated twice; the
second evaluation's held-out run failed, and the response is specified but
not implemented.

### 2.0 Verified file map

Every file below was confirmed present with the line count shown, on
2026-11-10 at commit `e1be0b4`. **`backend/app/` is application code;
`backend/evaluation/` is not** — nothing in the application imports it.

| `backend/app/` | Lines | Responsibility | State |
|---|---:|---|---|
`models.py` | 453 | all 8 ORM models, the immutability guard | complete |
`database.py` | 45 | lazy engine and `get_session()` | complete, `get_session` unused |
`config.py` | 33 | `.env` resolution from the package location | complete |
`main.py` | 11 | FastAPI app, `GET /health` only | minimal |
`tabular_source.py` | 67 | CSV/XLSX reading | complete |
`value_parsing.py` | 124 | dates, percentages, statuses | complete |
`planned_activity_reader.py` | 146 | schedule file reading | complete |
`import_validation.py` | 206 | activity row validation | complete |
`planned_activity_import.py` | 120 | activity persistence, conflict handling | complete |
`progress_report_reader.py` | 248 | `ColumnMapping`, three-state optional fields | complete |
`progress_report_validation.py` | 203 | report validation, duplicate detection | complete |
`progress_report_import.py` | 217 | report persistence and provenance | complete |
`progress_report_segmentation.py` | 102 | deterministic line/marker splitting | complete |
`progress_event_extraction.py` | 306 | event creation, observation attachment, row lock | complete |
`matching.py` | 426 | normalization, RapidFuzz + TF-IDF, `assemble_result` | complete, pure |
`matching_config.py` | 222 | `MatcherConfig`, append-only registry, fingerprints | complete |
`matching_routing.py` | 150 | the 7-outcome precedence and reasons | complete, pure |
`matching_explanations.py` | 213 | evidence prose | complete, pure |
`origin.py` | 222 | the 5-step computed origin state | complete, pure |
`origin_admission.py` | 102 | the gate's admission decision | complete, pure |
`origin_service.py` | 666 | state from rows, admission, review, correction, approval guard | complete; the approval guard is not called (see the 2026-12-16 update) |
`matching_service.py` | | one-transaction matching with run records | complete (2026-12-15) |
`approval_rules.py` | | the permitted-update policy as pure functions | complete (2026-12-15) |
`review_service.py` | | `approve_event`, `reject_event`, `request_clarification` | complete (2026-12-16) |

| `backend/evaluation/` | Lines | Responsibility |
|---|---:|---|
`synthetic_dataset.py` | 805 | ungated + gated split registry, generator, validation |
`gated_dataset.py` | 418 | report layer, origin evidence, project identifiers |
`evidence.py` | 423 | cached component scores, one assembly path |
`metrics.py` | 479 | denominators, Wilson interval, claim guard |
`gated_metrics.py` | 246 | gate metrics and the envelope |
`development_search.py` | 753 | the ungated 420-cell search |
`gated_search.py` | 602 | the gated search across both envelope ends |
`held_out.py` | 610 | one configuration, one split, one run |

**Writers per table**, verified by searching application code only:

| Table | Written by |
|---|---|
`projects` | **nothing** — no project-creation code exists |
`planned_activities` | `planned_activity_import.py` |
`progress_reports` | `progress_report_import.py` |
`progress_events` | `progress_event_extraction.py` |
`origin_assertions` | `origin_service.py` |
`audit_records` | `origin_service.py`, `review_service.py` |
`match_results` | `matching_service.py` |
`matching_runs` | `matching_service.py` |
`review_decisions` | `review_service.py` |

**Not implemented anywhere**, as of 2026-12-16: any HTTP endpoint beyond
`/health`. (When this document was written the locator rule, matching
persistence and the approval workflow were also missing; the first has
since been written, and the other two are the matching and review
services above.) `revalidate_origin_for_approval` is referenced only by
tests.

### 2.1 Planned-activity import — complete

| File | Responsibility |
|---|---|
`backend/app/planned_activity_reader.py` | read CSV/XLSX, validate headers, preserve source row numbers |
`backend/app/import_validation.py` | required values, dates, progress range, duplicate external IDs |
`backend/app/planned_activity_import.py` | insert valid rows, report conflicts, never overwrite |

Behaviour: existing activities are never silently overwritten; every row in
an uploaded duplicate-ID conflict is flagged; `source_metadata` records
filename, format and source row.

### 2.2 Progress-report ingestion — complete

| File | Responsibility |
|---|---|
`backend/app/progress_report_reader.py` | caller-supplied `ColumnMapping`, three-state optional fields (`AUTO` / `None` / explicit) |
`backend/app/progress_report_validation.py` | required text, status aliases, progress, dates, duplicate detection |
`backend/app/progress_report_import.py` | persist text and provenance, flag duplicates within the upload and against stored reports |

`original_text` is stored byte-for-byte. Duplicates are advisory diagnostics
that never block an import. Cross-upload duplicate detection is scoped to
the project and compares the validator's own normalization.

### 2.3 Progress-event extraction — complete

| File | Responsibility |
|---|---|
`backend/app/progress_report_segmentation.py` | deterministic split on lines, bullet and numeric markers only |
`backend/app/progress_event_extraction.py` | create events, attach or withhold report observations, refuse re-extraction |

Key rule: report-level observations are attached only when the report yields
exactly one event. For a multi-statement report every event's reported
fields stay unknown and the values are recorded under one metadata key with
state `applied`, `withheld` or `not_supplied`. Re-extraction of a report
that already has events is refused. The report row is locked
(`with_for_update=True`) before the existing-event check, so two concurrent
extractions cannot both insert.

### 2.4 Matching — pure layers complete

| File | Responsibility |
|---|---|
`backend/app/matching_config.py` | frozen `MatcherConfig`, append-only version registry, `config_fingerprint` |
`backend/app/matching.py` | normalization, RapidFuzz and TF-IDF components, `assemble_result` |
`backend/app/matching_routing.py` | primary-outcome precedence and reasons |
`backend/app/matching_explanations.py` | evidence prose, no probability language |

- `score_candidates` computes component scores and delegates to
  `assemble_result`, which owns ranking, rounding, tie-breaks, margin,
  pruning and identifier retention. Evaluation reuses `assemble_result`, so
  there is one assembly path.
- `resolve_named_activity` is shared by scoring and evaluation.
- Current matcher version `planbridge-matcher-1`, **provisional**: weights
  0.50/0.50, candidate floor 0.15, accept floor 0.55, margin 0.10, five
  stored candidates. Fingerprint pinned at
  `7870b9c57574056f04af267ddc2f3df82084eac37cbb6e53765bafe373b75760`.

### 2.5 Evaluation framework — steps 1 to 5 complete, selection failed

| File | Status |
|---|---|
`backend/evaluation/synthetic_dataset.py` | **complete** — deterministic generator and validation |
`backend/evaluation/evidence.py` | **complete** — cached component scores |
`backend/evaluation/metrics.py` | **complete** — denominators, Wilson interval, claim guard |
`backend/evaluation/development_search.py` | **complete** — the 420-cell grid and the selection rule |
`backend/evaluation/benchmark.py` | **not written** |

The development split generates 20 projects, 400 activities, 600 events,
400 positives, 200 negatives and 4 textless negatives. Two separate
processes produce an identical dataset. Evidence precomputation takes
0.571 s for 11,920 pairs with a 2,363 KiB cache, against a measured naive
grid cost of 366.5 s.

`metrics.py` is pure accounting over results the production assembly and
routing path produced. Every metric carries its own numerator and
denominator, and an empty denominator makes a rate unavailable rather than
zero. Top-1 accuracy reads the full scored set, so pruning cannot change
which candidate led; stored-candidate recall inspects the stored list
independently, identifier rows included. The 95 per cent Wilson interval
uses a hard-coded quantile, so it is deterministic and adds no dependency;
its expected bounds were verified against a 40-digit decimal computation
rather than against the module's own output.

### 2.5.1 The development selection round — ran, and failed

**No configuration was selected.** All 420 configurations in the frozen
grid were evaluated; all 420 were rejected. The binding constraint was the
false-strong-match rate in every single cell.

| Metric, best cell | Value | Constraint |
|---|---|---|
False-strong-match rate | **0.0754** (23/305), 95% Wilson [0.0508, 0.1106] | ≤ 0.05 — **failed** |
Strong claims | 305 | ≥ 100 — met, 300 target also met |
Stored-candidate recall | 1.0000 (400/400) | ≥ 0.90 — met |
Escalation over positives | 0.2950 (118/400) | ≤ 0.40 — met |
Top-1 accuracy | 0.9650 (386/400) | not a constraint |

Best cell: fuzzy 0.30, accept floor 0.70, margin 0.20, candidate floor
0.10. Across the grid the rate ranged 0.0754 to 0.2237. The interval's
lower bound sits above the limit, so this is a clear failure, not a
borderline pass.

**Why it failed.** Every false strong claim was a negative event, and all
of them were cross-project negatives: 23 of the split's 96. No positive
presented as a strong candidate had an incorrect leader, and all 100
off-schedule and all 4 textless negatives escalated correctly. Retrieval
is strong; rejecting negatives is what fails. Matching weighs text against
the current project's candidates and does not establish whether the report
describes work in that project, so a similar activity in another project
can rank as a strong match. No grid threshold separates those cases
because the similarity is genuine and only the project of origin is wrong.

**Decision taken: accept and document the limitation for v1.0.** The
acceptance criteria were not weakened, cross-project negatives were not
removed, no rule was added to suppress the 23 cases, and the best-scoring
configuration was not selected or approved. `planbridge-matcher-1` stays
**provisional** and must not be called evaluation-approved. The full
recorded result and its interpretation are in the contract, section 5,
"Recorded development selection result".

**The held-out split has not been generated, read or inspected.** Seed
`20261102` and partition B remain untouched, as the contract requires when
no configuration qualifies.

Runtime for the full search: generation 0.011 s, precompute 0.589 s
(11,920 pairs), evaluation 55.104 s for 420 configurations at 0.131 s
each, total 55.704 s. The report is regenerable and is not committed:

```bash
cd backend && .venv/Scripts/python.exe -m evaluation.development_search
```

### 2.6 Database tables, models and migrations

All eight tables exist in both databases and match `backend/app/models.py`:
`projects`, `planned_activities`, `progress_reports`, `progress_events`,
`match_results`, `review_decisions`, `audit_records`, `origin_assertions`,
plus `alembic_version`.

Three migrations, all applied to both databases; head is `268e19f0b518`:

```
<base> -> 47f8534a1543  create initial database schema
47f8534a1543 -> 0e8b1dbb8b0e  align activity statuses with project contract
0e8b1dbb8b0e -> 268e19f0b518  add project origin evidence
```

**No migration has been needed since.** `match_results` already stores both
component scores, the combined score, explanation, rank and matcher version,
and routing is recomputed rather than persisted.

The project-origin gate changed that. `268e19f0b518` adds
`projects.external_id`, `projects.external_id_normalized`,
`progress_reports.reported_project_id` and the `origin_assertions` table.
Every addition is nullable or new, nothing is backfilled, and both
databases were empty before and after it, so no existing row changed
meaning. Upgrade and downgrade were both exercised against
`planbridge_test` and the database restored to head; see section 2.9.

### 2.7 API endpoints

**One endpoint exists.** `GET /health` in `backend/app/main.py` returns
`{"status": "ok"}`. No import, extraction, matching, review or summary
endpoint has been written. `get_session()` exists in
`backend/app/database.py` ready to serve as a FastAPI dependency, and is not
yet used by any route.

### 2.8 Frontend

**Not started.** `frontend/` is an empty directory with no tracked files, no
`package.json`, no Vite configuration.

### 2.9 Project-origin evidence — step 1 complete

The gate's first implementation step: the schema, the models, the migration
and the computed state. **Nothing that consumes the state is implemented.**

| File | Responsibility |
|---|---|
`backend/app/origin.py` | the five-step precedence, normalization, effective-assertion selection — pure |
`backend/app/models.py` | `Project.external_id` / `external_id_normalized`, `ProgressReport.reported_project_id`, `OriginAssertion`, the immutability guard |
`backend/migrations/versions/268e19f0b518_add_project_origin_evidence.py` | the schema change, reversible |

- **`origin.py` imports nothing from `app.matching`**, not even its
  normalization helper. The gate exists because similarity cannot
  establish origin, so a dependency on the matcher would defeat it. The
  normalization is therefore a deliberate copy, and a test pins the two to
  the same behaviour so the duplication cannot drift. A second test parses
  the module's imports and fails on any `app.` dependency.
- **No `origin_state` column**, asserted by test. The state is computed
  from the reported identifier, the project's identifier and the effective
  assertion — the highest `sequence` — exactly as routing is recomputed.
- **`OriginAssertion` is append-only by constraint:** unique
  `(report_id, sequence)`, unique `supersedes_id`, and a check that
  sequence 1 supersedes nothing while any later sequence must name what it
  replaces.
- **Immutability is domain protection, not enforcement.** A SQLAlchemy
  `@validates` guard on `Project.external_id` raises
  `ImmutableProjectIdentifier` on any change to a value already set, and
  rejects a blank. Raw SQL could still change the column; see known issue
  11.
- **No read-then-conditional-write was introduced**, because assertion
  creation and correction are later milestones, so this step adds no
  locking. The one concurrent path it does add is project creation, where
  the contract states the unique constraint is the mechanism rather than a
  backstop: there is no parent row to lock. A two-connection test asserts
  that the constraint serializes two competing claims to one identifier.

Migration `268e19f0b518`, parent `0e8b1dbb8b0e`. Verified by hand against
`planbridge_test`: upgrade, schema inspection, `downgrade -1` back to
`0e8b1dbb8b0e` with the table and all three columns gone, then upgrade to
head again. Then applied to `planbridge` too. Both databases held zero rows
before and after.

Automated migration tests are **static**, by rule: the contract forbids
test setup from creating, dropping, truncating or migrating a database, so
a test may not run `alembic upgrade` itself. They assert the revision
chain, that every added column is nullable, that upgrade and downgrade
operation counts balance, that the model constraint names appear in the
migration, and — the one worth having — that the **upgrade backfills
nothing**, since an upgrade that wrote rows could silently verify reports
nobody confirmed.

### 2.10 Project-origin gate — admission, review and correction

The gate's second implementation step.

| File | Responsibility |
|---|---|
`backend/app/origin_admission.py` | the admission decision: pure, three outcomes, no matcher import |
`backend/app/origin_service.py` | reading the stored state, admission for a stored report, confirm / reject / decline, correction, and the approval revalidation guard |

**Admission.** `verified` admits; `unverified` is held for origin review;
`conflict` is blocked. The three gate outcomes are disjoint from the seven
routing outcomes and appear nowhere in `OUTCOME_PRECEDENCE`, which a test
asserts against a pinned copy of that tuple. `candidates_permitted` is
true only when admitted, and `admit_report_for_matching` writes nothing,
so a held or blocked report leaves no candidate rows, scores or
suggestions behind.

**Review.** `confirm_origin` requires an identified reviewer and is
refused where source metadata already conflicts; `reject_origin` also
requires a comment, because a rejection blocks the report permanently in
v1.0; `decline_origin_review` writes nothing at all. A second confirm or
reject is refused with `AlreadyAsserted`, carrying the existing
assertion's id, reviewer and timestamp. Confirmation makes a report
eligible for matching and does **not** extract events or run matching.

**Correction.** `correct_origin_assertion` appends at the next sequence
with `supersedes_id` set, leaving the superseded row exactly as recorded.
It requires a reviewer and a reason for either basis, and refuses a
correction naming an assertion that is no longer effective with
`StaleCorrection`, which names the current one. A correction may itself be
corrected. There is no return-to-unverified operation: withdrawing a
confirmation appends a rejection.

**Audit.** One record per operation, with the contract's own actions —
`origin_confirmed`, `origin_rejected`, `origin_assertion_corrected` — the
reviewer as actor, and the computed states either side as before/after. It
carries no `event_id` and no `decision_id`: an origin statement is about a
report, not an event and its proposed match, so it is never stored as a
`ReviewDecision`. The assertion and its audit record commit together.

**Locking.** The report row is locked before the effective assertion is
read, and the sequence is allocated while the lock is held. The lock is
**`FOR NO KEY UPDATE`, not `FOR UPDATE`**, and that is load-bearing:
inserting an assertion takes `FOR KEY SHARE` on the parent report through
the foreign key, which `FOR UPDATE` would block on its own, so a test
could not tell whether the service locked anything. This is the pitfall
recorded in section 7; the lock mode is chosen so that what a test
observes blocking is the service's own lock.

**Mutation evidence.** `REPORT_LOCK` is a module-level constant so a test
can remove it. Three tests form the proof: with the lock, a second writer
blocks and hits its `lock_timeout`; with `REPORT_LOCK` set to `None` the
same scenario proceeds without waiting, which also shows the
serialization is not coming from the foreign key; and with the lock
removed two writers both read an empty history and the second gets a raw
`IntegrityError` instead of the specified `AlreadyAsserted` refusal,
showing the uniqueness constraints are backstops rather than the
mechanism.

**Correction impact.** The outcome and the audit record report the event
count, the stored match-result count, that applied updates were not
reversed, and `applied_updates` as **`None` rather than 0** — no approval
workflow records an applied update yet, so the count is not determinable,
and 0 would assert that nothing rests on the withdrawn evidence. A
planned activity is never mutated, asserted by test.

**A test-design trap worth recording.** The services roll back their own
transaction on failure, as the extraction service already does. In the
savepoint-based `db_session` that rollback returns to the last commit, so
setup made only with `flush()` disappears with it — and an assertion
afterwards that "nothing was written" then passes because the *report*
had gone. The affected tests now commit their setup through a
`committed_report` helper and additionally assert the report still
exists, so the emptiness they check is a real observation.

### 2.11 Gated evaluation — run, and a configuration qualified

| File | Responsibility |
|---|---|
`backend/evaluation/gated_dataset.py` | the report layer, origin evidence, project identifiers, gated validation |
`backend/evaluation/gated_metrics.py` | gate metrics and the human-confirmation envelope |
`backend/evaluation/gated_search.py` | the 420-cell search across both envelope ends |

Added **alongside** the ungated framework, not replacing it. The ungated
splits keep their seeds, sizes and rows exactly as the failed round
produced them — a test pins 600 events, 400 positives, 200 negatives and
no report layer — because that result is the record of the ungated
system. Origin evidence is drawn from its own random stream, so
activities, text and reported activity identifiers are untouched.

**Dataset, realized counts.** Seed `20261103`, partition A. The
pre-registered minimums do not divide evenly by 30 projects and a minimum
is a floor, so: **30 projects, 600 activities, 1080 events, 720
positives, 360 negatives, 7 textless**. One report per event, 1080
reports. 24 of 30 projects carry an identifier (the 80 per cent share);
902 reports are origin-true and 178 origin-false.

Evidence kinds as generated: 500 own code, 422 none, 52 another
project's code, 61 the described project's code, 30 a nonexistent code,
15 the selected project's own code.

**Origin truth and matching truth are independent.** An off-schedule
negative is origin-**true** — the report belongs, the work simply is not
planned — so only cross-project reports are origin-false. The contract
does not place a textless negative either way; it is treated as
origin-true and the reading is recorded in code, not assumed silently.

**Gate results.** Classification exactness **1.0 (1080/1080)**, the one
gate criterion, computed by comparing the production
`compute_origin_state` against a derivation the generator makes
independently. Characterization, not criteria: false-verified **0.0370
(15/405)**, wrongly-blocked **0.0499 (45/902)**, held **0.5111
(552/1080)**, not-comparable **0.0365 (20/548)**.

**The blind spot is real and measured.** All 15 cross-project reports
that name the project they were imported into were verified. The gate
cannot detect them, and every false-verified report is one of them. No
synthetic threshold changes that; it is the gate's ceiling.

**Envelope.** 405 events admitted where no held report is ever confirmed,
872 where every held report is confirmed correctly. Criteria are checked
at both ends; a configuration qualifies only across the whole envelope.
Reviewer behaviour is not simulated anywhere.

**Search result: 168 of 420 configurations qualified.** All 252
rejections were the false-strong-match rate, at one end or both.
Selected, by the unchanged rule reading the pessimistic end: **fuzzy
0.60 / TF-IDF 0.40, accept floor 0.65, margin 0.05, candidate floor
0.10**, frozen as `planbridge-matcher-2`, fingerprint
`3531abb9325096c53ecb28212167e16ffda93ca6474cba96d1a74f58e4d27806`. An
independent recomputation of the tie-break agrees with the selection.

| | Pessimistic | Optimistic |
|---|---|---|
Admitted events | 405 | 872 |
Top-1 accuracy | 0.9621 (305/317) | 0.9592 (659/687) |
Stored-candidate recall | 1.0000 (317/317) | 1.0000 (687/687) |
False-strong-match rate | **0.0401 (11/274)** | 0.0200 (12/599) |
95% Wilson interval | **[0.0226, 0.0704]** | [0.0115, 0.0347] |
Strong claims | 274 (target 300 **unmet**) | 599 (target met) |
Escalation over positives | 0.1703 (54/317) | 0.1456 (100/687) |

**Two qualifications, recorded rather than left to be discovered.** The
pessimistic interval's upper bound, 0.0704, is **above the 0.05 limit**,
so that end is a borderline pass on the point estimate rather than a
clean one — which is exactly why the contract requires the interval to be
reported. And the **300-claim target is unmet** at that end with 274
claims, though the 100-claim hard minimum is comfortably met. Neither
blocks qualification under the criteria as pre-registered, and neither
was relaxed.

The gate did move the number it was adopted for: the ungated round's best
false-strong-match rate was 0.0754 and every one of 420 cells failed;
here 168 qualify. **That is not by itself evidence that matching
improved**, as the contract warns — the gate removes foreign reports
before they reach the matcher, and top-1 accuracy is essentially
unchanged at 0.96.

Runtime: 135.8 s for 420 configurations across both ends. The report is
regenerable and not committed:

```bash
cd backend && .venv/Scripts/python.exe -m evaluation.gated_search
```

**The held-out split was not generated, read or inspected** at this
point. Seed `20261102` remains untouched; `20261104` was generated later,
once, for the authorized held-out run recorded in section 2.12.

### 2.12 Held-out evaluation — ran once, and **FAILED**

| File | Responsibility |
|---|---|
`backend/evaluation/held_out.py` | one configuration, one split, one run: no search, no selection, no tuning |

Authorized and run **exactly once** on 2026-11-09, against
`planbridge-matcher-2`, fingerprint `3531abb9…`, named explicitly rather
than taken from the current default.

**Pre-flight, all five checks passed:** clean working tree at `2e752c2`;
frozen version is `planbridge-matcher-2`; its fingerprint matched exactly;
the criteria were re-read from the contract before running; and seed
`20261104` had never been generated — every call site passed
`GATED_DEVELOPMENT`, the constant appeared only in the registry and in
tests asserting its value, and no dataset artifact was ever committed.

**The runner was proved on development data first.** It is
split-agnostic for exactly that reason: run against `20261103` it
reproduced the development search's figures for the selected
configuration to the digit — 0.0401 (11/274), interval [0.0226, 0.0704],
top-1 0.9621 (305/317). Only then was it pointed at held-out data, so the
single run was not also a debugging session.

**Dataset.** Seed `20261104`, partition B. Hash
`fa600e4dc57eba4a1c0dce4e22fb052bf3be561616e3dc3c5974d9c56521baa5`. 30
projects, 600 activities, 1080 events, 720 positives, 360 negatives, 7
textless, 1080 reports, 24 projects with an identifier. 903 origin-true,
177 origin-false. **21 blind-spot reports** (development had 15).

**Gate.** Classification exactness **1.0 (1080/1080)** — passed.
Characterization: false-verified **0.0511 (21/411)**, wrongly-blocked
**0.0432 (39/903)**, held **0.5139 (555/1080)**, not-comparable **0.0523
(29/554)**. All 21 blind-spot reports were verified, again the whole of
the false-verified numerator.

**Envelope.** 411 events admitted pessimistically, 885 optimistically.

| | Pessimistic | Optimistic |
|---|---|---|
Admitted events | 411 | 885 |
Positives / negatives | 313 / 98 | 689 / 196 |
Top-1 accuracy | 0.9617 (301/313) | 0.9637 (664/689) |
Stored-candidate recall | 1.0000 (313/313) | 1.0000 (689/689) |
False-strong-match rate | **0.0605 (17/281)** | 0.0364 (22/605) |
95% Wilson interval | **[0.0381, 0.0947]** | [0.0241, 0.0544] |
Strong claims | 281 — target 300 unmet | 605 — target met |
Escalation over positives | 0.1565 (49/313) | 0.1538 (106/689) |
Escalation over events | 0.3163 (130/411) | 0.3164 (280/885) |
Scored recall @5 / @3 | 1.0000 / 0.9968 | 1.0000 / 0.9956 |
Pruning loss | 0.0000 (0/313) | 0.0000 (0/689) |
Negative strong-claim rate | 0.1735 (17/98) | 0.1122 (22/196) |
Textless subgroup | 4 events, 4 escalated, 0 claims | 7 events, 7 escalated, 0 claims |

**Criteria: 8 of 9 passed. One failed.**

| Criterion | Pessimistic | Optimistic |
|---|---|---|
Gate classification exactness = 1.0 | **PASS** (1080/1080) | — |
FSMR ≤ 0.05 | **FAIL** — 0.0605 | PASS — 0.0364 |
Strong claims ≥ 100 | PASS — 281 | PASS — 605 |
Stored-candidate recall ≥ 0.90 | PASS — 1.0000 | PASS — 1.0000 |
Escalation ≤ 0.40 | PASS — 0.1565 | PASS — 0.1538 |

Criterion 5 requires each of criteria 2 to 4 to hold **across the whole
envelope**, so one end failing is a failed run. All three leakage checks
passed: no shared project, no shared normalized activity name, no shared
project identifier.

**RESULT: FAIL.** The run is not repeated against this data, no threshold
was relaxed, nothing was retuned on these results, and
`planbridge-matcher-2` **must not be described as held-out validated**.
It also was not promoted to the default.

**Comparison with development.**

| | Development | Held-out |
|---|---|---|
FSMR, pessimistic | 0.0401 (11/274) | **0.0605 (17/281)** |
95% interval | [0.0226, 0.0704] | [0.0381, 0.0947] |
FSMR, optimistic | 0.0200 (12/599) | 0.0364 (22/605) |
Top-1, pessimistic | 0.9621 | 0.9617 |
Blind-spot reports | 15 | 21 |
False-verified | 0.0370 (15/405) | 0.0511 (21/411) |

**The development interval predicted this.** Its upper bound was 0.0704
and the held-out rate came in at 0.0605 — inside it. The development
point estimate of 0.0401 was the optimistic reading of a borderline
result, which is why the contract requires the interval to be reported
and why that qualification was recorded with the frozen configuration
rather than left implicit. Retrieval is unchanged between the splits
(top-1 0.9617 against 0.9621, recall 1.0 in both); what moved is the
number of blind-spot reports, 21 against 15, and every false strong match
in both runs is a negative.

**The contract's permitted responses**, neither of which is taken here
because it is not this session's call: accept and document the
limitation, or change the design and evaluate against a **new** held-out
split from a **new** seed, with criteria pre-registered before that run.
A rerun against `20261104` is not a held-out result and will not be
reported as one.

Runtime 3.1 s. The report is regenerable, and the **data** is verifiable
without another evaluation: a test regenerates the held-out split and
pins its hash, deliberately without computing any metric.

### 2.13 The 2026-11-09 amendment — drafted, nothing implemented

Three design reviews followed the failed held-out run and are kept as
untracked working documents: `docs/origin-blind-spot-investigation.md`,
`docs/matcher-design-review.md` and `docs/matcher-design-resolution.md`.
Their conclusions are now in the contract, section 5. **No code, test,
dataset, seed or configuration has changed, and no evaluation has been
run.**

**The diagnosis.** The failure was not an origin-evidence weakness. For a
cross-project report carrying the destination project's own identifier,
every available signal says it belongs to that project; what is false is
the claim that its statement matches a particular activity *in* that
project. On development data **10 of 11 false strong claims** were such
reports. The gate behaved as specified, and **no origin-state defect was
found**.

**What the amendment changes**, all in contract section 5:

| Change | Nature |
|---|---|
G3: the **95% upper confidence bound** ≤ 0.05, replacing the point estimate | **stricter** |
P4: accept-floor tie-break reversed to prefer the **higher** floor | bias-correcting |
Grid re-centred: accept floors to 0.85, 420 → **600** configurations | wider search, nothing removed |
Gates G1–G5 as a filter; preferences P1–P6 ordering only the eligible set | makes existing intent unrepresentable to violate |
Locator agreement as a strong-claim precondition | new matcher behaviour, new matcher version |
300 claims aspirational, 100 hard | clarification, with unreachability stated |
Mechanism split for reporting; **15% remains the sole baseline for pass/fail**, with 5/10/20% as sensitivity analysis only | composition only, magnitude unchanged |
Locator-value leakage check | new assertion |
`20261103` and `20261104` retired from selection | integrity |
Eight-step revised protocol with the freeze at step 6 | ordering |

**Why the interval change matters.** The superseded criterion tested a
point estimate: 0.0401 over 274 claims, whose own 95 per cent interval
reached **0.0704**. The evidence that the configuration was not safely
under 0.05 was available on development data, and the criterion could not
read it. Under G3 that configuration would have **failed on development**,
before any held-out run.

**Two corrections to earlier advice, recorded because they reversed.**

- A **cluster-aware interval is not adopted as the criterion.** False
  claims fell in 11 distinct projects, one each — dispersion rather than
  clustering — and a project-level bootstrap produced a **narrower**
  interval than Wilson at every floor, so adopting it as the criterion
  would have *loosened* the gate.

  **The ICC and design-effect numbers quoted during those reviews — an
  ICC of at most 0.0031 and a design effect of 1.00–1.03 — are historical
  estimates computed under a superseded calculation**, which used a
  simplified within-cluster term and a plain mean cluster size. They are
  **not** results under the estimator the amendment adopts, which uses the
  per-cluster within sum and the unequal-size corrected cluster size *m₀*
  defined in the contract. The qualitative finding does not depend on the
  estimator; the numbers do, and they are to be recomputed in the next
  run. No design-effect formula is restated here: the contract's
  definition is the only one. The safeguard is therefore
  three distinct rules: **Wilson is the default interval** and G3 is read
  from it in every run; **the cluster bootstrap is computed every run as a
  diagnostic** and reported alongside Wilson whatever the design effect
  turns out to be, so the decision to compute it can never depend on a
  result; and **where the design effect exceeds 1.5 the larger of the two
  upper bounds governs G3** — never whichever one passes, and below that
  threshold a narrower bootstrap bound never displaces Wilson. The
  bootstrap is fully specified: project as the resampling unit, the full
  project count per replicate, the ratio estimator, 4000 replicates, the
  percentile method, and the **newly registered bootstrap parameter**
  `20261109` with its generator (NumPy `default_rng`, PCG64, at the pinned
  version). That value is a bootstrap seed, not a dataset seed, and is
  unrelated to the unchosen **D** and **H**.
- **No generator-knowledge-free locator rule works.** Three were measured
  on development data: schedule-derived discriminator groups caught **0 of
  11**; out-of-schedule tokens caught 4 but sacrificed **71 of 263** true
  claims; out-of-schedule bigrams caught 5 and sacrificed 43. Only the
  deployment-lexicon rule performs — 6 of 11 caught, 0 of 263 sacrificed —
  and its lexicon coincided with the generator's own qualifier vocabulary,
  so that result is partly an artifact. The contract therefore requires
  the lexicon to be **frozen and versioned before the split is
  generated**, the split to contain **out-of-lexicon locator schemes**,
  and abstention, conflict rate and true-claim sacrifice to be **reported
  separately**.

**The grid comparison, verified rather than asserted.** The old
accept-floor set is a subset of the new one and the other three
dimensions are untouched, so the old grid is a strict subset of the new:
5 × 7 × 4 × 3 = 420 becomes 5 × 10 × 4 × 3 = 600, with **0 configurations
removed** and exactly **180 added**, all of them at accept floor 0.75,
0.80 or 0.85. Eligibility is unaffected, because G1–G5 judge each
configuration against fixed thresholds and nothing else, and P4 orders
only the set the gates have already produced.

**Phase ordering, revised 2026-11-10.** Phase A approves and commits the
documentation, choosing no seed. Phase A puts the corrected **matcher
evaluation** criteria and configuration selection rule (gates G1 to G5 and
the P1 to P6 preference order — nothing to do with seeds), the custody
rules, the seed-authority clarification and this phase order **into
force**; it carries the seed-selection method only
as **approved draft wording**, which the later B1 commit turns into the
pre-registration. **Phase C steps 1 to 3** then complete
the prerequisites — confirmations, the lexicon freeze, and the generator
and evaluation work — generating no dataset. **Phase B** follows, recording
the seed-selection *method* (commit B1) and then the drawn *values*
(commit B2). **Phase C steps 4 to 8** resume the evaluation.

The reason Phase B sits after step 3 is mechanical: the generator draws
from one sequential random stream, so adding the locator work inserts
draws and **changes the dataset any given seed produces**. Validating a
candidate pair before step 3 would validate a different dataset from the
one step 4 generates. It follows that any later change to the generator
invalidates the Stage A record and requires **re-validation of the same
pre-declared pairs**, never a re-draw.

**The seed-selection method is pre-registered**, by commit **B1**,
`44c0444`, on 2026-11-15. Its wording sits in the contract, section 5,
under "Phase B1 pre-registration" → "Seed selection method". It is now
fixed: a change to the method, the range, the exclusions, the candidate
count or any structural assertion is an amendment to a pre-registration,
governed by the failure policy rather than by ordinary editing. The
content: the nine-digit range `100000000–999999999`,
structurally disjoint from the date-like seed family; the retained
exclusions of `20261103` and `20261104`; a minimum separation of
`abs(D − H) >= 1000`, which guards against a real collision — with
`ORIGIN_STREAM_OFFSET = 1`, a held-out seed of `D + 1` would seed its
activity stream identically to the development split's origin-evidence
stream; selection by `secrets.randbelow`, not a seeded generator; exactly
ten ordered candidate pairs with the first structurally valid pair taken
and every rejection recorded; and a stop, not an eleventh draw, if all ten
fail.

**No seed has been drawn.** Commit B1 contains the method and no value.

**Validation is staged, because the assertions do not all become
evaluable at once.** **Stage A** judges candidate pairs before selection
on the range, exclusions, separation and distinctness; the deterministic
generator assertions as regression guards; and `blind_spot_reports > 0`,
using a **validation-only development generation** that is documented as
such, computes no metric, records its artifact hashes and is labelled so
it cannot be mistaken for the evaluation dataset. **No validation-only
held-out generation is permitted, at any stage.** **Stage B** applies the
cross-split assertions — out-of-lexicon locator coverage, and no shared
locator value under the same kind — at step 7, after the step 6 freeze,
as **mandatory acceptance gates**.

**A selected pair has passed Stage A, not every structural assertion.**
Group 4 cannot be evaluated before the held-out split exists, and the
contract forbids claiming otherwise. Collapsing the two stages would mean
either generating held-out data during Phase B, destroying its isolation,
or dropping the only check that the splits do not share locator
vocabulary.

**Failure policy.** A Stage A failure records its reason and advances to
the next pre-declared pair; all ten failing stops the procedure. A **Stage
B failure is a halt** — stop the evaluation, draw no replacement seeds,
modify neither lexicon nor generator nor any assertion, and require a
separately approved amendment. It arrives after the freeze, when a
favourable seed *is* identifiable, so treating it as grounds to redraw
would invert the pre-registration.

**Custody of H and its data.** **H is spent the moment held-out generation
begins.** A Stage B failure **quarantines** the generated split, keeping
its hash and the failure evidence and marking it so it cannot pass as a
usable split or a validation-only artifact; H joins the retired splits.
Stage B reads **only** what its assertions require — locator vocabulary,
kinds, values and their counts — and **never** a score, a metric, an
outcome distribution or any performance figure, which is what keeps a
failure from being a held-out result. Reuse is **not automatic**: it needs
a separately approved amendment addressing the prior structural exposure
and deciding whether reuse is permissible at all.

**Seed authority.** The user **authorizes** B2's execution; the
pre-registered `secrets.randbelow` procedure **selects** the values.
Nobody hand-picks D or H — doing so would void the pre-registration.

**The routing question is resolved: a locator conflict routes to
`low_confidence`.** The problem was real — withholding
`single_strong_candidate` left **no applicable routing outcome**, verified
against the current router, because `single_strong_candidate` is the only
precedence member present for an otherwise-strong leader and the
identifier case only works since `identifier_conflict` is itself in the
precedence. Of the three options, overloading `low_confidence` was chosen:
`ambiguous` is semantically wrong, since ambiguity concerns the margin
between candidates, and a new outcome is forbidden in v1.0.

`low_confidence` here means **no defensible strong claim can be made, not
that the score is low** — blocked candidates scored up to 0.915 on
development data. The two situations the outcome now carries are
distinguished by a **`locator_conflict` reason**, which is a reason and
never an outcome. The candidate keeps its score, rank, list position and
availability to the reviewer, and the existing escalation path applies
unchanged.

**Two code changes are required before the rule is implementable**, both
documented in the contract and neither implemented:

1. **`locator_conflict` cannot currently be recorded.** Reasons are built
   as `tuple(name for name in REASON_ORDER if name in applicable)`, and
   `REASON_ORDER` is the outcome precedence plus the informational
   reasons — so a reason in neither is **silently dropped**. Verified:
   `'locator_conflict' in REASON_ORDER` is `False`. It must not simply
   join `INFORMATIONAL_REASONS`, which is identifier-specific and used as
   a membership test on the identifier state. A locator conflict is the
   first **blocking reason that is not itself an outcome**, so the reason
   vocabulary needs a third category.
2. **The locator verdict cannot reach the router.** `route` takes a
   scoring result and a configuration, and neither carries locator
   information; the verdict must be computed on the assembly path and
   carried to the router.

**G3 and G5 account for these events explicitly.** A blocked positive
escalates, so it counts in G5's numerator and stays in its denominator. It
leaves G3's strong-claim denominator because it is no longer a claim — and
that shrinkage **widens** the Wilson interval, so the rule can make G3
harder to pass in interval terms even while lowering the point estimate.
The locator conflict rate reports how many events left, so the movement is
visible rather than silent. Top-1 accuracy and stored-candidate recall are
outcome-independent and unaffected, and no metric definition changes.

---

### 2.14 Phase C step 1 — four conflicts resolved, amendment drafted

A read-only assessment of Phase C steps 1 to 3, made at `727be14`, found
four unresolved contract conflicts. The user approved a resolution for
each on 2026-11-13, and the drafted amendment is **uncommitted**; see
section 5.

**What the four do and do not do, stated precisely, because the
distinction matters to a later audit.** **No existing approved
methodology was changed**: no threshold, gate, preference, interval rule,
phase order or custody rule differs from `727be14`. What the amendment
does is **formally specify what was previously unspecified** — the
sensitivity methodology, the scope of the design-effect safeguard over
it, the locator extraction boundary and the kind-to-family pairing policy
— and **remove a contradiction** between two passages of the contract.
Three of the four resolutions settle an ambiguity; conflict 1 removes the
contradiction.

The sensitivity and safeguard-scope wording is therefore **new
contractual specification**, binding on any future run, even though it
leaves the existing interval methodology untouched. It should not be
described as a no-op.

**Conflict 1 — two competing statements of the grid and the selection
rule.** `### Matching configuration and evaluation policy` still stated
the ungated round's 7-floor, 420-cell grid, its point-estimate
constraints and a tie-break ending in *lower* accept floor, while
"The re-centred grid" states 600 cells and "Second revision of the
criteria and selection rule" states G1 to G5 and P1 to P6 with P4
reversed. The 2026-11-09 subsections carry adoption banners; the policy
subsection carried none, so a reader going top to bottom met the stale
text last.

> **Resolved** by the treatment already used on "Revised pre-registered
> criteria": a scope banner on the policy subsection, and a
> `**Superseded**` prefix on each of its three stale bullets naming the
> provision that governs. The historical text is **retained**, not
> deleted. Sole-authority sentences were added under "The re-centred grid"
> and "Second revision". The subsection's other provisions stay in force,
> and several are load-bearing — `Evaluation metrics and their
> denominators` is what "The interval method" cites for the Wilson
> definition.

**Conflict 2 — the sensitivity method was unspecified.** The contract
requires the false-strong-match rate and its interval at blind-spot shares
of 5, 10 and 20 per cent, without saying how they are obtained.

> **Resolved** as an **exact re-cut** of the same generated split, which
> is neither of the two options originally considered — reweighting, or
> regenerating three datasets — and is better than both.
>
> The generator consumes one uniform draw per report **unconditionally**
> (`gated_dataset.py:226`), and the two bands the share moves between,
> naming nothing and naming the destination project, **consume no further
> randomness** (`gated_dataset.py:258` and `:261`). Moving the cut
> therefore perturbs no part of the stream: every report keeps its draw,
> its activity, its text and its transformation. A scenario is the dataset
> the generator would itself produce at that share under the same seed.
>
> Consequences: the 20 per cent scenario **extrapolates nothing**, because
> the reports it admits are already in the baseline split and merely held,
> and their scores already exist — `build_evidence_cache`
> (`evidence.py:232`) covers every event, not only the admitted ones. One
> dataset and one hash are preserved, the ordinary Wilson interval applies
> to each scenario unchanged, and no new estimator or pre-registered
> parameter is introduced. Eligibility is still read at the 15 per cent
> baseline alone.
>
> The recorded assumption is that freed probability mass goes to the
> adjacent "names nothing" band. It is **immaterial to every criterion**:
> a report in either candidate band is not admitted, so the claim
> denominator and the rate are identical either way.

**The safeguard's scope was a second question, settled separately on
2026-11-13.** The committed contract did **not** establish whether the
design-effect safeguard reaches a sensitivity scenario: its rules 1 and 3
are scoped to G3, which is read at the baseline alone, while rule 2 is
scoped to the run. The resolution recorded in the contract limits the
safeguard to **baseline G3 eligibility**:

- the baseline is unchanged in every respect — bootstrap, resampling unit,
  seed `20261109`, the 1.5 threshold and the larger-bound rule all stand;
- each scenario reports an **ordinary Wilson interval** and nothing more,
  with no scenario bootstrap, no scenario design effect and no scenario
  application of the threshold;
- the four-share table must label the baseline's figure the
  safeguard-governed eligibility bound and the scenario figures ordinary
  Wilson bounds, so no reader takes all four rows to be adjusted alike.

Two alternatives were rejected. Applying the safeguard **per scenario**
would need a seed or stream rule for several bootstraps in one run, which
the single registered seed does not provide. Using the **baseline
diagnostic as a flag** on the scenario bounds was rejected because a
design effect estimated on the baseline's claim set does not characterize
any scenario's different claim set. The contract states the prohibitions
that keep this from drifting, and records that the resolution is a
decision taken there rather than something the contract already said.

**Conflict 3 — "a kind with no accompanying value" was undefined.** The
extraction rules forbid using position or adjacency, which leaves
"accompanying" with no meaning. The case is not hypothetical: the
`PARTIAL` transformation (`synthetic_dataset.py:393`) truncates text, and
`update for the week commission balustrade grid` against
`commission balustrade bay four` is among the inspected split's eleven
false strong claims.

> **Resolved** at the level of the **side**, not the fragment: a side
> participates only where it yields at least one canonical kind **and** at
> least one canonical value, and the rule **abstains** if either side does
> not. A fragment-level rule is unimplementable, because deciding which
> fragment is unpaired needs exactly the adjacency the rules forbid.
>
> The cost is recorded in the contract: a bare-kind statement abstains
> where a more aggressive reading would find a conflict, so measured power
> is lower by at least that one claim. The stricter reading was
> **refused** because the only evidence for it sits in a split retired
> from selection as inspected, and because a partial extraction is an
> uncertainty, which this rule abstains on everywhere else.

**Conflict 4 — no kind-to-value-family mapping was specified.**

> **Resolved** as **unrestricted pairing**: kinds and value families are
> independent dimensions, any kind may co-occur with any family, and no
> mapping acts as an extraction filter. A lexicon may record expected
> pairings as documentation and as a defect diagnostic, never as a filter,
> and the policy adds no abstention case.
>
> The conflict test already compares kind sets and value families
> independently, so a matrix has no role in it; a matrix is a second thing
> to extend per scheme, and a half-added scheme would abstain silently
> rather than fail visibly; and on generated data the two readings are
> equivalent, because `QUALIFIERS` (`synthetic_dataset.py:127`) emits only
> coherent pairs. The residual risk — an incidental ordinal or colour word
> inside locator-bearing text — is suppressed by conflict 3's rule, which
> admits values only from a side that also yields a kind, and measured by
> the true-claim-sacrifice figure.

**Dependency worth remembering:** conflict 3's resolution is what makes
conflict 4's safe. If the locator-bearing requirement were ever relaxed,
unrestricted pairing would admit bare value tokens into comparisons and
the pairing question would have to be reopened.

---

### 2.15 Phase C step 2 — locator lexicon frozen, loader and tests done

**Committed** as `b0988f7`, on top of the step 1 amendment `da0edc1`. The
vocabulary was approved and frozen on 2026-11-13, and the loader, the
combined fingerprint and the registry tests were implemented against it.
The locator-agreement rule itself is **not** implemented: that is step 3
and needs its own approval.

**Artifacts.**

| Path | Holds |
|---|---|
`backend/config/locator/lexicon-v1.json` | four kinds, four value families, sixteen canonical values |
`backend/config/locator/aliases-v1.json` | the alias table, **empty** |
`backend/config/locator/README.md` | provenance, the fingerprint, the append-only rule |
`backend/app/locator_lexicon.py` | loader, strict validation, combined fingerprint |
`backend/tests/test_locator_lexicon.py` | 104 registry tests |
`docs/locator-lexicon-audit.md` | the evidence record behind the freeze |

**Registry version** `locator-lexicon-v1`. **Combined fingerprint:**

```
015998a5a7ed9e0ceeea5180aaa2490e655f3ee9ef6d136669cab461003cd3a7
```

**The frozen vocabulary.** Kinds `bay`, `grid`, `zone`, `block`. Families
`ordinal` (one, two, three, four), `nato` (alpha, bravo, charlie, delta),
`compass` (north, south, east, west), `colour` (red, blue, green, amber).
Reserved exclusions: kinds `level`, `wing`, `core`; families `elevation`
and `function`; and the schemes chainage, room numbering and drawing
references, which step 3 adds to both partitions as out-of-lexicon
coverage.

**Why the vocabulary is smaller than the generator's.** `partition_of`
(`synthetic_dataset.py:302`) splits `QUALIFIERS` at its midpoint, and the
list is ordered by kind, so **the two splits share no locator kind and no
locator value**: development sees only `bay`, `level`, `grid` with
ordinals and NATO, held-out only `zone`, `block`, `wing`, `core` with
compass, colour, upper/lower and central/service. A lexicon drawn from one
half alone would leave the other split entirely out-of-lexicon, so the
rule would abstain on every event there and the held-out run would measure
a different mechanism from the development run. The frozen selection is
therefore **balanced**: eight in-lexicon and four out-of-lexicon locators
in each partition.

That also narrows a previously recorded figure. The 6-of-11 catch rate in
`matcher-design-resolution.md` section 3.1 was measured on the development
split, so it rests on three kinds and two families, not seven and six. The
result is not wrong; its basis is narrower than its description.

**No alias is registered, deliberately.** The one candidate with committed
evidence — a single `a` resolving to `nato.alpha`, from the contract's
`grid A` against `grid alpha` requirement — was **excluded** on safety
grounds. As a single character it resolves wherever the English indefinite
article appears, with no way to require a kind token beside it, so
`erect a parapet grid` against `erect parapet grid delta` would yield a
NATO comparison of `{alpha}` against `{delta}`, disjoint, and withhold a
defensible strong claim on an article. The contract permits the
requirement to be met by abstention instead. The hazard is **provably
inert on synthetic data** — no generator pool contains any one-character
token, and no transformation can produce one — which means the evaluation
can never test it, so **no future run may be cited as evidence about
single-character aliases** in either direction.

**Provenance limitation, which the freeze does not lift.** Every canonical
term also appears in the generator's `QUALIFIERS`, and this project has no
production corpus. The vocabulary is **not** independently validated
deployment terminology: selection rests on construction-domain knowledge
supplied by the project owner, which is a judgement and not a measurement.
`docs/locator-lexicon-audit.md` carries the per-term rationale, the
exclusions and the evidence verdicts.

**What the loader does, and deliberately does not.** It reads both
documents, validates them strictly and exposes immutable lookup tables
keyed by normalized token, using the contract's locator normalization and
not the matcher's `matching_text`. Parsing is strict: a duplicate object
key at any nesting level is refused rather than resolved to the last
occurrence, and `NaN`, `Infinity` and `-Infinity` are refused outright —
`json.loads` accepts all of them silently. Validation covers exact key
sets at every level, supported schema versions, registry-version agreement
across both documents, duplicate ids, normalization collisions among
kinds, among values and across the two, a value claimed by two families, a
token that is both a kind and a value, alias target existence, alias
collisions, and an alias shadowing a canonical token. An empty alias table
is valid configuration.

It performs **no** tokenization, prefix matching, edit-distance matching or
comparison between a statement and a candidate. Those are the rule, not
the vocabulary.

`expected_pairings` is validated for reference integrity and exposed as
diagnostic data. Nothing consults it when resolving a token, and the
registry exposes **no** accessor that takes a kind and returns permitted
families, so a filtering reading is unrepresentable rather than merely
unused. `block one` and `bay red` both resolve, which is the contract's
unrestricted-pairing rule.

**Fingerprint properties.** It hashes a format label, the registry
version, then each document's canonical serialization under its own label
and byte length, so content of one cannot be mistaken for content of the
other. It depends on no path, timestamp or machine state. Because it is
computed over the **parsed** documents, whitespace reformatting,
object-key reordering and **line-ending conversion** do not change it,
while any content change does — including reordering the `kinds` list,
which is ordered content.

> **Use the fingerprint, not the file hashes, as the tamper check.** Git
> normalizes line endings, so the two JSON files' own SHA-256 values are
> checkout-dependent: `lexicon-v1.json` hashes `b0c26a67f61a2c9e...` with
> LF and `86c1f606512a0e1f...` with CRLF. The combined fingerprint is
> `015998a5...` either way, verified by loading CRLF copies.

**Test results** at `b0988f7`:

| Suite | Result |
|---|---|
`test_locator_lexicon.py` | 104 passed |
`-m "not slow"` | 816 passed, 5 deselected |
`-m integration` | 128 passed, 693 deselected |
`-m slow` | 5 passed, 816 deselected |

The suite was 717 before this work; 717 + 104 = 821, which is how the
deselect counts reconcile.

**The registry is append-only.** A changed value, a new kind, a new alias
or a removed term is a new version with its own documents and its own
fingerprint, never an edit to a frozen one, on the same terms as the
matcher configuration registry. `LOCATOR_REGISTRY_FINGERPRINT` is pinned
in the loader and asserted by a test that must never regenerate it.

---

### 2.16 Phase C step 3 — the locator rule, in sub-steps

Step 3 is **complete**. Sub-steps **3a to 3f** are all committed, ending
at `130950e`.

The rule is now switched on in the revised round, and **only** there:
`gated_search` and `development_search` still call `result_for` without a
registry, so the recorded ungated and first-gated rounds reproduce
unchanged. The revised round passes the frozen registry at its own call
site, which is what makes its figures measure the locator-bearing
matcher — and that round cannot run at all until commit B2 records
seed **D**.

**Five design decisions were settled before any of it was written.**

| | Decision |
|---|---|
1 | The verdict is computed inside `assemble_result` and carried on `ScoringResult`, as a four-state value |
2 | It is computed whenever a scored leader exists; the three locator figures are reported over the narrower evaluated population |
3 | The gated round gets its own grid, gates and selection key; the ungated constants stay frozen |
4 | Locator vocabulary is declared per partition, not split at a midpoint index |
5 | ~~Accept the balance becoming 8 in-lexicon / 8 out~~ — **reversed by measurement**; see 3c |

#### 3a — extraction and the conflict test

**Committed `bd7b965`**, with its contract amendment at **`1671719`**.

`backend/app/locator.py` is pure: it reads a statement, a candidate name
and the frozen registry, and returns a verdict. Four states, because
agreement, abstention and conflict must partition the evaluated
population for the three figures to sum to it, and a caller that never
consulted the rule records no verdict at all. It performs no tokenization
of the matcher's kind, no ranking and no routing.

**A defect was found by measuring, and the contract was amended for it.**
Under a symmetric edit distance, two of the generator's ten actions
resolved to frozen values: `pour` to the ordinal `four` and `test` to the
compass `west`, all four characters. Roughly a fifth of generated text
therefore carried a spurious locator value, which made comparisons
intersect that should have been disjoint:

| Statement | Candidate | Symmetric | Asymmetric |
|---|---|---|---|
`pour handrail bay one` | `install handrail bay four` | agreement | **conflict** |

The amendment makes the edit-distance step **asymmetric**: a near-miss
resolves only where the canonical term is strictly longer than the token.
It only removes resolutions, so it can turn a missed conflict into a
caught one but never the reverse. Its cost is that an equal-length
substitution typo now abstains; the generator's typo transformation
deletes a character and its abbreviation truncates, so every variant
either produces is shorter and still resolves. A stop list, a longer
minimum token, and a kind-to-family restriction were all refused as
prohibited or destructive.

**One correction to the first draft**, recorded because it was mine: it
abstained where the kind sets intersect but the sides name values from no
common family, which invented an abstention case the contract's tables do
not list. The contract's test is conflict if and only if some comparison
both sides make is disjoint, so that case is agreement.

A test reads the generator's vocabulary directly and asserts no
non-locator token resolves, so adding a word there cannot reintroduce the
collision unnoticed.

#### 3b — the verdict reaches routing

**Committed `82ef2bb`.** No contract change: the routing resolution and
the new-matcher-version requirement were already recorded.

`locator_conflict` is the first **blocking reason that is not itself an
outcome**, in a third category beside the outcome precedence and the
informational reasons. It is **not** appended to `INFORMATIONAL_REASONS`:
that tuple is documented as identifier evidence and the router tests
membership in it against the identifier state.

Where the leader has cleared the accept floor and the margin and carries
no identifier blocker, a conflict withholds `single_strong_candidate` and
makes the existing `low_confidence` outcome applicable. Read there,
`low_confidence` means **no defensible strong claim can be made, not that
the score is low** — a blocked event may score 1.0 — and the reason is
what distinguishes the two situations the overloaded outcome now carries.
The reason is recorded whenever the rule conflicts, so it survives where
an identifier outcome outranks it; only the would-be-strong branch adds
`low_confidence`, so an ambiguous event keeps its outcome.

**A hazard that shaped the design.** The lexicon a matcher version reads
is recorded in `MATCHER_LOCATOR_REGISTRIES`, **beside** `MatcherConfig`
rather than inside it. `config_fingerprint` digests every field, so a new
field would have changed every historical fingerprint — including
`3531abb9…`, which three test modules pin and which names the
configuration the recorded held-out failure ran under. Verified after the
change: matcher-1 and matcher-2 fingerprints are unmoved.

`planbridge-matcher-3` registers the rule's behaviour with provisional
thresholds; the re-centred search re-derives the searched dimensions. A
guard makes the rule a property of the version rather than the caller: a
version declaring a registry refuses to assemble without it or with a
different one, and a registered version declaring none refuses to be given
one, so versions 1 and 2 can never apply the rule.

#### 3c — the generator vocabulary is versioned

**Contract committed `788e8bb`.** The code is described in section 5 if it
is still uncommitted.

**Why versioning, rather than simply adding the schemes.** Activity names
are `action element locator`, so changing the locator vocabulary changes
every name and every event text — and with them the held-out dataset hash
`fa600e4d…` from the one authorized run, the development hash
`f17dc78f…`, and the recorded figures of 405 admitted events, top-1
305/317, false-strong-match rate 11/274 with interval [0.0226, 0.0704]
and escalation 0.1703. Retiring a split from *selection* was never
permission to make it unreproducible, and this contract requires both
retired splits to stay reproducible.

So `vocabulary-v1` is frozen and never edited, `vocabulary-v2` carries the
schemes, and a split's identity names its vocabulary beside its seed and
its partition. Version 1's locators are written out as data and a test
pins them to the old midpoint split, so the vocabulary cannot move even if
`partition_of` changes.

**Replacement, not addition — which reversed decision 5.** Each partition
must supply exactly the names the dataset needs, and the arithmetic is
tight: 5 actions × 10 elements × 12 locators = 600 = 30 projects × 20
activities. Four more per partition would make 800. So the out-of-lexicon
schemes replace the locators whose kinds the lexicon already excludes:

| Partition | In lexicon, 8 | Out of lexicon, 4 | Replaced |
|---|---|---|---|
A, development | `bay` with ordinals, `grid` with NATO | **chainage** | `level one` to `level four` |
B, held-out | `zone` with compass, `block` with colours | **room**, **drawing** | `wing`, `core` |

The **8/4 balance is therefore unchanged**, so the figure in the lexicon
audit stands and needed no amendment. The replacement is also a stronger
test than what it replaces: partition A's version 1 out-of-lexicon
locators carried a kind the lexicon does not know but an ordinal value it
does, so an unrecognized *value* token was never exercised.

**The new splits exist but cannot be generated.** `locator_development`
and `locator_held_out` are declared with their partitions and
`vocabulary-v2`, and are deliberately **absent from `SPLIT_SEEDS`**:
their seeds are **D** and **H**, which commit B2 draws. Generation
refuses them with an error naming B2 rather than defaulting a seed, and
that refusal is what keeps step 3's code from being able to generate
anything. An unknown split still reports as unknown, so the two cases
cannot be confused.

**The fourth leakage check** is implemented: no locator value shared
between the splits under the same locator kind. It reads the locators that
actually occur in the activity names rather than trusting the vocabulary
that produced them, and a test proves it can fail by comparing a split
with itself.

**A validation of mine was removed as wrong.** A first draft refused a
vocabulary whose partitions shared both kinds and values. That check was
unreachable where it would have been right — a (kind, value) pair
determines the locator string, so sharing a pair means sharing the string,
which the stricter check above already refuses — and wrong where it was
reachable: `bay one` against `zone one` shares a value under *different*
kinds, which the contract permits and which leaks nothing the rule reads.
Comparing the locator strings is exactly the requirement.

#### 3d — the ICC and design-effect estimator

**Committed `1b51a3a`.** No contract change: the contract already states
both formulas, the degenerate cases and the 1.5 trigger.

`backend/evaluation/clustering.py` is the single authoritative estimator —
MSB, MSW, the m₀ unequal-size correction, the correlation truncated at
zero, and the design effect. The design effect is deliberately **not**
computed from a plain mean cluster size, which overstates the effective
size when claim counts per project differ, as they do from 6 to 18 here.
`EventObservation` gains a required `project_id`, so no claim can land in
no cluster, and `strong_claim_clusters` in `metrics.py` bridges
observations to per-project tallies.

**Unavailable is never zero.** Four degenerate states — fewer than two
clusters with claims, one claim per cluster, no claims at all, and no
variation of either kind — each report their own reason with no estimate,
and `exceeds_trigger` returns `None` rather than `False`. The contract is
exact that the trigger's inability to fire must be reported explicitly
rather than read as "below 1.5", and a caller confusing the two would
silently skip the safeguard.

**A trap it caught.** The bootstrap resamples the split's **full project
count**, but the observations reveal only 24 of the 30: a project whose
every report the gate held contributes no observation at all, which is the
six projects with no external identifier. `strong_claim_clusters`
therefore accepts the split's project list, and tests pin both that it
widens the universe from 24 to 30 and that it leaves the estimate
untouched.

**Validated against recorded facts, not its own output.** Over the gated
development split: 274 claims with 11 false, matching the recorded
`11/274`; claims per project 6 to 18, matching the contract; 24 clusters
among 30 projects, matching the design review. m₀ is 11.3904, the
correlation zero after truncation, the design effect exactly 1.0000. That
is the recomputation the contract called for when it recorded that the
previously quoted 0.0031 and 1.00–1.03 used a simplified within-cluster
term; the qualitative finding, dispersion rather than clustering, is
unchanged. The parametrized tests derive their expectations independently
in exact `Fraction` arithmetic, so module and tests are two derivations.

#### 3e — the project-level cluster bootstrap

**Committed `c22817a`.** No contract change and **no modified file**:
every parameter was already registered, so this sub-step only added.

`backend/evaluation/bootstrap.py` implements the registered parameters
exactly: the project as resampling unit drawn with replacement, the
split's full project count per replicate including claim-free projects,
the **ratio estimator** rather than a mean of per-project rates, 4000
replicates, percentiles at 2.5 and 97.5 by `method="linear"`, seed
`20261109`, `numpy.random.default_rng` with PCG64, the NumPy version
recorded against the pin, and degenerate replicates discarded with the
redraw count reported.

**It is a diagnostic, not the criterion.** It is computed every run so the
decision to compute it can never depend on a result, and it binds only
where the design effect exceeds 1.5 — a composition this module
deliberately does not perform, because whether the safeguard binds belongs
to the eligibility logic in 3f.

**Validated against the design review's recorded table** at four accept
floors: every point estimate, every Wilson interval and every claim count
matches **exactly**, and the bootstrap bounds agree to within 0.0007, the
residual being that the review predates the registered seed and percentile
estimator. The qualitative finding is reproduced exactly — the bootstrap
is **narrower** than Wilson at every floor, which is why Wilson remains
the criterion.

Two checks worth keeping: `default_rng(seed)` and `Generator(PCG64(seed))`
produce identical streams in NumPy 2.5.4, since both route the integer
through a `SeedSequence`, so the contract naming the former creates no
divergence from the generator's own seeding; and `method="linear"` equals
the current default, which is exactly why the contract pins it. A test
asserts the module's `PINNED_NUMPY_VERSION` equals the pin in
`requirements.txt`, so the two cannot drift while the contract
disqualifies runs on any other version.

**Two documented limitations are pinned by tests** rather than left to be
rediscovered: the lower bound reaches exactly zero at low error counts,
and below roughly thirty clusters the percentiles stop responding to the
data at all — which is the mechanism behind the contract's warning about
this regime, and this project has 24 clusters.

#### 3f — the revised round's grid, gates, figures and re-cut

**Committed `130950e`**, with its contract correction at **`7825060`**.
Step 3 is now complete.

**It is new modules, not a mutated `gated_search`.** Two structural
reasons, and the first was nearly missed: `test_gated_evaluation.py` has
two `slow` tests that pin the first gated round's outcome through
`run_gated_development_search`, so editing that module in place would
have destroyed the record of a round that ran. The second reason is
decisive on its own — they are **different splits**. `gated_search` runs
seed `20261103` under `vocabulary-v1`; this round runs
`locator_development` under `vocabulary-v2` and seed **D**, which is
absent from `SPLIT_SEEDS`. One module cannot be both.

| Module | What it owns |
|---|---|
`revised_eligibility.py` | the 600-cell grid, G1 to G5, P1 to P6, the governing bound, the NumPy disqualification |
`locator_figures.py` | the evaluated population and the three figures |
`sensitivity.py` | the blind-spot re-cut and the share roles |
`revised_search.py` | orchestration, mechanism decomposition, scenarios, the report |

**The grid's dimensions are written out, not imported.** Copying the
ungated tuples by reference would mean an edit there silently moved this
grid. A test asserts the amendment's claims as facts over whole
configurations rather than over the accept-floor tuple: all 420 old cells
retained, 0 removed, 180 added, each added cell differing only in its
accept floor.

**The evaluated population is derived by re-routing with the verdict
suppressed** — `route(replace(result, locator=None), config)` — rather
than by re-deriving the router's floor, margin and identifier conditions.
That is the one-assembly-path discipline applied to a counterfactual, and
it matters for a case a reason-list reading gets wrong: an event carrying
**both** an identifier blocker and a locator conflict records
`locator_conflict` as a reason, because the router keeps the reason where
a higher-precedence outcome outranks it, but it is **outside** the
population. A test pins exactly that event.

**The safeguard is composed here and nowhere else.** `bootstrap.py`
deliberately does not decide whether it binds and `clustering.py`
deliberately reports an unavailable design effect rather than a default,
so 3f is where the three meet. The rule is `max`, never "whichever
passes", and a test proves the loophole is closed: where Wilson passes at
0.05 and the cluster bound does not, the configuration **fails**.

**The re-cut needed one generator field.** `SyntheticReport` gains
`origin_draw`, the single uniform draw each report already consumed. It
adds no randomness and moves no row, and it is **absent from
`dataset_hash`**, which enumerates its fields explicitly — a test pins
that the recorded development hash `f17dc78f…` is unmoved. The strongest
evidence that the re-cut is exact is that a re-cut at the baseline share
is the **identity**: zero reports move.

**Validation over the retired split, which is a regression check and not
a selection.** Driven at matcher-2's searched values with the rule on,
seed `20261103`:

| | Recorded, no rule | Measured, rule on |
|---|---|---|
Claims | 274 | **270** |
False claims | 11 | **7** |
Wilson interval | [0.0226, 0.0704] | [0.0126, 0.0525] |
Top-1 | 0.9621 | 0.9621, unmoved |
Escalation | 0.1703 | 0.1703, unmoved |

The evaluated population is 274, which equals the recorded claim count
exactly; the two had to agree. The partition holds: 108 abstentions, 4
conflicts, 162 agreements. True-claim sacrifice 0 of 263.

**This diverges from the design review, and the divergence is explained
rather than tuned away.** The review's prototype caught 6 of 11 and left
268 claims with 5 false. The cause is **lexicon coverage**: that
prototype's vocabulary coincided with the generator's full qualifier set,
which its own §3.4 admits, while `lexicon-v1` deliberately knows only 8
of partition A's 12 locators — so partition A's `level …` locators
abstain, which is most of the 108. The 2026-11-14 asymmetry amendment
pushes the other way and is the smaller effect. The lexicon audit's 8/4
balance predicts this.

**The formatter would otherwise never have run.** The round's own split
cannot be generated until B2, so `build_report` takes a dataset rather
than generating one, and a `slow` test renders the whole report over the
retired split. Without it the first real run would have been the first
time the report was rendered. That test asserts the plumbing, never a
verdict.

**Two paths are covered by construction, not by data.** 3d measured the
design effect at exactly 1.0000, so the safeguard's binding path is
unreachable on current data; and a correctly pinned environment cannot
produce the NumPy disqualification at all. Both are the same situation as
the single-character alias and are recorded the same way.

#### The contract correction 3f required

**Committed `7825060`**, before the code, as this project's practice
requires.

The Phase A phase table under "Revised protocol" described that commit as
putting "the **P1 to P4** preference order" into force, while "Second
revision of the criteria and selection rule" — which declares itself the
sole authoritative statement of the selection rule — tabulates **six**
preferences, as does the superseded-bullet table. Nothing anywhere states
four. It was a drafting slip in a summary rather than a second rule,
corrected to P1 to P6 with the slip recorded in the authoritative
subsection, because a reader of the committed history will find the
earlier wording. **No preference, direction or threshold changed.**

---

## 3. Environment and configuration

### Setup

```bash
cd backend
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
```

The virtual environment lives at `backend/.venv` (not `backend/venv`).
`requirements.txt` is a complete freeze: 82 exact pins, and every installed
package is declared.

### Database configuration

Two local PostgreSQL databases, both at migration head:

| Database | Purpose | Config file |
|---|---|---|
`planbridge` | development | `backend/.env` |
`planbridge_test` | integration tests | `backend/.env.test` |

Both files define exactly one variable, `DATABASE_URL`. Both are untracked
and ignored by `.gitignore` (`.env`, `.env.*`); neither has ever been
committed. **Never print their values.**

`app/config.py` resolves `.env` from the package location, not the working
directory, so commands work from either `.` or `backend/`. Settings and the
engine are created lazily, so importing the application requires no
configured environment.

### Commands

```bash
# default test suite (excludes the slow grid matrix)
backend/.venv/Scripts/python.exe -m pytest -q -m "not slow"

# the slow tests: the 420-cell equivalence matrix and the full-grid
# development search, which runs twice to prove determinism
backend/.venv/Scripts/python.exe -m pytest -q -m slow

# PostgreSQL integration tests; --require-db turns a skip into a failure
backend/.venv/Scripts/python.exe -m pytest --require-db -m integration -q

# the ungated development search report, ~56 s (run from backend/)
cd backend && .venv/Scripts/python.exe -m evaluation.development_search

# the GATED development search report, ~136 s (run from backend/)
cd backend && .venv/Scripts/python.exe -m evaluation.gated_search

# the held-out evaluation. DO NOT RUN: seed 20261104 is spent and its
# single authorized run already happened and failed. Listed only so the
# entry point is known.
# cd backend && .venv/Scripts/python.exe -m evaluation.held_out

# everything
backend/.venv/Scripts/python.exe -m pytest -q

# migration state (run from backend/)
cd backend && .venv/Scripts/python.exe -m alembic -c ../alembic.ini current

# API server
cd backend && .venv/Scripts/python.exe -m uvicorn app.main:app --reload
```

Frontend commands do not exist yet: `frontend/` is an empty directory
with no tracked files.

**Note on the `slow` marker.** `pytest.ini` still describes it as
"exhaustive equivalence over the 420-cell configuration grid". That is now
incomplete — the selection also contains the ungated full-grid search and
the gated full-grid search, each run twice for determinism, which is why
it takes about ten minutes. The marker's *description* is stale; its
behaviour is correct. Left unchanged because this handoff is
documentation-only.

To point Alembic at the test database, set `DATABASE_URL` in the
environment; it takes precedence over the `.env` file. Never migrate,
truncate or reset the development database as part of a test.

---

## 4. Testing

1155 tests across 38 files.

Collected at `f7e7f53` on 2026-12-13. Earlier versions of this
section recorded 435, then 717, then 1102 tests, each stale when
read. **Collect them again rather than quoting this table.**

| File | Tests |
|---|---|
`test_locator_lexicon.py` | 104 |
`test_revised_evaluation.py` | 87 |
`test_gated_evaluation.py` | 71 |
`test_locator.py` | 64 |
`test_origin_review_integration.py` | 56 |
`test_metrics.py` | 52 |
`test_matching.py` | 48 |
`test_development_search.py` | 44 |
`test_origin.py` | 42 |
`test_vocabulary.py` | 41 |
`test_synthetic_dataset.py` | 40 |
`test_matching_routing.py` | 35 |
`test_locator_routing.py` | 35 |
`test_origin_persistence_integration.py` | 33 |
`test_clustering.py` | 32 |
`test_evidence_cache.py` | 30 |
`test_seed_selection.py` | 30 |
`test_origin_migration.py` | 27 |
`test_matching_explanations.py` | 25 |
`test_db_prerequisites.py` | 23 |
`test_bootstrap.py` | 23 |
`test_progress_event_extraction.py` | 21 |
`test_origin_admission.py` | 21 |
`test_progress_report_validation.py` | 19 |
`test_progress_report_reader.py` | 19 |
`test_held_out.py` | 19 |
`test_stage_b.py` | 18 |
`test_progress_report_import.py` | 18 |
`test_progress_report_segmentation.py` | 17 |
`test_matching_config.py` | 16 |
`test_project_identifier.py` | 13 |
`test_import_validation.py` | 11 |
`test_planned_activity_reader.py` | 10 |
`test_planned_activity_import.py` | 7 |
`test_planned_activity_import_integration.py` | 4 |
`test_configuration.py` | 3 |
`test_health.py` | 1 |

### Actual results, run at commit `f7e7f53` on 2026-12-13

```
pytest -q -m "not slow"                  1142 passed, 13 deselected in 149.60s
pytest --require-db -m integration -q     128 passed, 1027 deselected in 35.67s
pytest -q -m slow                          13 passed, 1142 deselected in 646.43s
```

1155 collected: 1142 in the default selection plus the 13 `slow` tests.
Zero failures, zero skips, zero errors. The three runs were executed
across the B2 work; the full `pytest -q` selection was last run at
`130950e` and is not re-reported here, because claiming a figure that was
not produced at this commit is exactly what this section has twice got
wrong.

**Treat the timings as this machine on this day, not as benchmarks.** The
`slow` selection has measured 167.14 s, 550.49 s and 593.50 s on the same
machine for the same tests. The counts are the result and they are
stable; the wall clock is not.

The integration tests run inside the default selection too, when the test
database is reachable; `--require-db` turns a missing or outdated database
into a failure instead of a skip. The `slow` selection runs the 420-cell
equivalence matrix, the ungated full-grid search twice, the gated
full-grid search twice, and the revised round's validation over the
retired split, which is why it dominates the wall clock.

Earlier versions of this section carried results from `b4644e0` (435
tests) and then from `e1be0b4` (717 tests). Both were stale when read;
the figures above were produced on 2026-11-15. The pattern is worth
noting rather than repeating: **this document's own counts go stale, so
re-run them rather than quoting them.**

### Test design worth preserving

- **Integration fixtures build their own engine** from `.env.test` and
  refuse any database other than `planbridge_test`, unconditionally. They
  never use `app.database.get_engine()`.
- **Nothing is committed by most integration tests.** Each runs in a
  transaction that is rolled back, with the session joined via
  `join_transaction_mode="create_savepoint"` so the code under test can
  really commit and roll back.
- The one exception is `concurrent_extraction`, which must commit so a
  second connection can see the report. It deletes exactly the rows it
  created.
- **`--require-db`** turns a missing or outdated test database into a
  failure rather than a silent skip. Without it, unit tests still run with
  no PostgreSQL.
- Test setup never creates, drops, truncates or migrates a database.
- Both databases were empty before and after the runs above.

### Known issues and limitations

1. **`identifier_matched_without_text` has no evaluation evidence.**
   Negatives receive only non-existent identifiers and every textless event
   is a negative, so no generated event is both textless and names an
   eligible activity. Unit tests cover the routing condition; evaluation
   does not measure it.
2. **The slow matrix samples 20 of 600 events** against all 420
   configurations, chosen deterministically (`events[::30][:20]`). All 600
   would cost roughly 366 s.
3. **The candidate floor is inert across the whole grid — now measured.**
   Every cell's metrics are identical at floors 0.10, 0.15 and 0.20, so the
   floor pruned nothing at any grid value and pruning loss was 0. This
   confirms the earlier prediction: unrelated text scores fuzzy ~0.30–0.36,
   so combined ~0.15–0.18 at equal weights, inside the scoring noise.
   Recorded, not acted on.
4. **`import_progress_reports` has an unlocked read-then-write** in its
   cross-upload duplicate query. Benign by design — duplicate flags never
   gate an insert, so the worst case is a lost diagnostic, not corrupt data.
   Not hardened; worth a deliberate decision.
5. **`--require-db` is opt-in** and nothing in the repository enforces it.
   There is no CI configuration at all.
6. **The prerequisite skip/fail policy is tested at the function boundary**,
   not by a subprocess run against a genuinely broken database.
7. **No configuration qualified in development selection, so the matcher is
   unvalidated.** `planbridge-matcher-1` is provisional and is not
   evaluation-approved. All 420 cells failed the false-strong-match rate;
   the best was 0.0754 against a limit of 0.05. See section 2.5.1.
8. **Matching cannot tell whether a report describes work in the current
   project.** Every false strong claim came from a cross-project negative.
   This is the accepted v1.0 limitation, not a defect to be patched: a
   strong match is a recommendation for review, never authorization. The
   response is decided — a separate project-origin gate, recorded in the
   contract and in section 7 — but **not implemented**, so the limitation
   stands in the code as it is today.
9. **The held-out evaluation cannot run** until a configuration qualifies
   and is frozen under a new matcher version. Seed `20261102` and partition
   B are untouched. The MVP's held-out criterion is therefore unmet.
10. **`Project.external_id` immutability is enforced in the ORM only.** The
    `@validates` guard raises on any change through a mapped attribute, but
    raw SQL, a Core `update()` or a bulk update bypasses it. A database
    trigger would close that, and the contract asks for domain protection
    rather than a trigger, so this is the specified behaviour and not a
    defect — but it is not a guarantee, and it should not be described as
    one.
11. **No API endpoints and no HTTP surface for origin review.** Only
    `GET /health` exists. The contract states that defining the review
    interaction "does not imply any particular interface", and the project
    has no router, schema or error-handling conventions to follow yet, so
    step 2 delivered the service layer and invented no API. Exposing these
    operations over HTTP is separate work.
12. **(Superseded 2026-12-16: the review service now exists and does
    revalidate origin, without calling this guard.) No approval workflow
    exists, so origin revalidation is an uncalled guard.** `revalidate_origin_for_approval` takes the report lock and
    recomputes the state, and tests prove it blocks after a correction —
    but nothing calls it, because no approval service exists to call it
    from. The contract's requirement that approval revalidate origin
    inside its transaction is satisfiable only once that workflow is
    written.
13. **`applied_updates` in a correction's impact is `None`, not 0.**
    Nothing records an applied schedule update, so the count is not
    determinable. Reporting 0 would claim that no applied update rests on
    the withdrawn evidence, which this system cannot yet know.
14. **`planbridge-matcher-2` is frozen but is not the default.**
    `CURRENT_MATCHER_VERSION` is still version 1, the provisional one.
    Freezing records a selected configuration; promoting it changes what
    every future match is scored with, and the matching tests encode the
    provisional weights. Promotion is a separate, explicit decision.
15. **The gated qualification was borderline at the pessimistic end, and
    the held-out run then failed there.** Development: point estimate
    0.0401 against a 0.05 limit with a 95 per cent interval reaching
    0.0704. Held-out: **0.0605, a failure**, inside that interval. The
    interval was the honest reading all along. See section 2.12.
16. **The gate's improvement is not a matching improvement.** 168 of 420
    cells now qualify where none did before, but the gate achieves that by
    keeping foreign reports away from the matcher; top-1 accuracy is
    essentially unchanged at 0.96. The contract warns against reading the
    one as the other.
17. **Nothing persists match results, so admission has no persistence path
    to gate.** `MatchResult` is still written by no service. Admission is
    the guard a future matching service must call; the rule that a held
    report leaves no candidate rows is enforced by admission writing
    nothing, not by a matching service consulting it.
18. **`planbridge-matcher-2` is frozen but is NOT held-out validated.**
    Its one held-out run failed a criterion. It must not be described as
    evaluation-approved end to end, and the open promotion question is
    now a question about a configuration with a failed held-out result.
19. **Seed `20261104` is spent.** It has been generated and evaluated
    once. A rerun against it is not a held-out result; a revised design
    needs a new seed with criteria pre-registered before that run.
20. **The gate's blind spot drives the failure.** All 21 held-out
    blind-spot reports were verified, and every false strong match in
    both runs is a negative. The limit is structural: the gate cannot
    detect a foreign report carrying the selected project's own code.
21. ~~Open question: what a Stage B failure means for seed H.~~
    **Resolved 2026-11-10** in the contract, "Custody of the held-out seed
    and its data": **H is spent the moment held-out generation begins**,
    not when a run completes. On a Stage B failure the generated split is
    **quarantined** — hash and failure evidence preserved, marked so it
    cannot pass as usable or as a validation-only artifact — and H joins
    the retired splits. Stage B may read **only** what its pre-registered
    assertions require (locator vocabulary, kinds, values and the counts
    behind them) and **never** scores, metrics, outcome distributions or
    matching performance; that boundary is what keeps a Stage B failure
    from being a held-out *result*. Reuse of a quarantined dataset is
    **not automatic** and requires a separately approved amendment that
    addresses the prior structural exposure and decides whether reuse is
    permissible. No replacement seed, no redraw, and no silent change to
    the lexicon, generator or assertions.
22. ~~Ambiguity: "a kind with no accompanying value" and the
    kind-to-family pairing policy.~~ **Both resolved 2026-11-13** and
    drafted into the contract; see section 2.14, conflicts 3 and 4. The
    rule is side-level locator-bearing, and pairing is unrestricted with
    no mapping acting as a filter.
23. ~~Contradiction: two statements of the search grid and the selection
    rule.~~ **Resolved 2026-11-13** by superseded banners that retain the
    ungated round's text; see section 2.14, conflict 1. One authoritative
    grid (600 cells) and one authoritative selection rule (G1 to G5,
    P1 to P6) now remain.
24. ~~Open: how the 5, 10 and 20 per cent sensitivity scenarios are
    computed.~~ **Resolved 2026-11-13** as an exact re-cut of the one
    generated split; see section 2.14, conflict 2.
25. ~~Step 3 owes only 3f.~~ **Step 3 is complete**, `130950e`; see
    section 2.16. What replaces this item is narrower and worth carrying:
    the revised round is implemented but **has never been run on its own
    data and cannot be**, because `locator_development` has no seed until
    commit B2. Everything it reports is therefore verified by constructed
    tests plus a regression run over the retired split `20261103`, and
    **two paths have no dataset evidence at all**: the design-effect
    safeguard's binding branch, since the measured design effect is
    exactly 1.0000, and the NumPy-version disqualification, which a
    correctly pinned environment cannot produce. Both are covered by
    construction, which is the same situation as the single-character
    alias.
26. ~~The locator rule needs two code changes before it is
    implementable.~~ **Both done in 3b**, `82ef2bb`: `locator_conflict`
    sits in a third reason category so it can be recorded, and the verdict
    reaches `route` on the scoring result. `'locator_conflict' in
    REASON_ORDER` is now `True`.
27. **The locator lexicon is frozen but its vocabulary is not
    independently evidenced.** Every canonical term also appears in the
    generator's `QUALIFIERS`, and this project has no production corpus,
    so selection rests on construction-domain knowledge supplied by the
    project owner. The 8/4 partition balance keeps the development and
    held-out runs comparable, but coverage on real text will be lower and
    the alias table is empty, so `grid a` abstains rather than resolving.
    **Do not describe the vocabulary as validated deployment
    terminology.** See section 2.15 and `docs/locator-lexicon-audit.md`.
28. **The frozen registry's file-level hashes are checkout-dependent.**
    Git normalizes line endings, so the SHA-256 of `lexicon-v1.json`
    differs between an LF and a CRLF working tree. The **combined
    fingerprint** `015998a5...` is computed over the parsed documents and
    is line-ending independent, so it is the tamper check to use. A test
    asserts it and must never regenerate it.
29. **The revised round's measured figures diverge from the design
    review's prototype, and the divergence is explained rather than
    reconciled.** Over the retired split the frozen rule catches 4 of 11
    false claims where the review's prototype caught 6, leaving 270 claims
    with 7 false against its 268 with 5. The cause is lexicon coverage:
    the prototype's vocabulary coincided with the generator's full
    qualifier set, which its own §3.4 admits, while `lexicon-v1` knows
    only 8 of partition A's 12 locators, so 108 of 274 evaluated
    candidates abstain. **Do not treat the review's figures as a target
    the implementation should reach.** They were measured under a lexicon
    fitted to the data, which is exactly what freezing the lexicon exists
    to prevent, and the frozen rule abstaining more is the intended
    behaviour rather than a regression.
30. **`evaluation/benchmark.py` is still not written.** It is the last
    item of the six-step evaluation plan and nothing depends on it.
31. **The locator rule caught nothing in the round it was adopted for.**
    Over the step 5 split its conflict rate is **0.0000** at both ends,
    with abstention 0.3877 and 0.4261 and true-claim sacrifice zero.
    Under `vocabulary-v2` partition A carries chainage, which the frozen
    lexicon can read no part of, so comparisons abstain where they would
    otherwise conflict. `planbridge-matcher-4`'s margin over the 0.05
    limit therefore rests on the **re-centred accept floor and G3 alone**.
    Item 29 recorded the rule catching 4 of 11 on the *retired* split;
    this supersedes that as the figure for the round that counts. **Do
    not describe the locator rule as the fix for the earlier held-out
    failure** — on this evidence it withheld nothing.
32. **The wider grid changed what was considered, not what was chosen.**
    All 180 configurations at the added floors 0.75, 0.80 and 0.85 were
    eligible, and the preferences chose none of them: P2, lower
    escalation, decided before P4 could prefer a higher floor, so 0.70 —
    the top of the old ungated range — was selected. The amendment
    predicted P4 would frequently be the deciding key; on this split it
    never was.
33. ~~`planbridge-matcher-4` is frozen and is NOT held-out validated.~~
    **It passed its held-out run on 2026-12-13**, `f7e7f53`, under
    H = `611310571`. What survives of this item: it is **still not the
    default**. `CURRENT_MATCHER_VERSION` is `planbridge-matcher-1`, the
    provisional one, so every future match is scored with provisional
    weights; the matching tests encode those values, so promotion is a
    deliberate change with test work attached.
    `SELECTED_MATCHER_VERSION` stays at matcher-2 to preserve the record
    of the failed round.
34. **The held-out pass is thin, and the reasons for it are not the ones
    the amendment predicted.** 0.0464 against 0.05 on 277 claims. The
    safeguard did not bind on the held-out split (design effect 1.0000),
    the locator rule caught one claim at each end, and the wider grid
    chose a floor the old range already contained. **The pass rests on
    G3's upper-bound test** — one of the three changes made after the
    earlier failure, not all three. Do not describe the locator rule or
    the re-centred grid as what fixed it.
35. **Nothing has been evaluated against real reports.** Every figure in
    this project comes from a synthetic generator whose activity names
    are `action element locator` triples drawn from one partition. The
    held-out pass means the configuration met pre-registered criteria on
    unseen synthetic data. It supports no claim about real schedules, and
    the contract records that limit alongside the result.

---

## 5. Git status

- **Branch:** `main`. **Latest commit:** `f7e7f53`
  — *feat: run the held-out evaluation once; it PASSED*, Phase C step 7.
- **Working tree: clean** apart from the three untracked investigation
  documents, and this file if this record is itself uncommitted. See
  "Uncommitted work" immediately below.
- **`origin/main` is at `196ec81`; `main` is 44 commits ahead and
  unpushed.** The remote is `https://github.com/Dheeresh47/PlanBridge.git`.
  Nothing has ever been pushed from this run of work, by choice.
- The counts here were read from `git` on 2026-12-13. Earlier versions of
  this section said 30 commits ahead and then 19 unpushed, both stale
  when read. **Re-read them from `git`, never from this file.**
- These figures were verified at the time of writing. A session that needs
  them current should re-read them from `git`, not from this file.

### Uncommitted work — read this before coding

**Phase C steps 1, 2 and 3 are all committed**, sub-steps 3a to 3f
included; see sections 2.14 to 2.16. The working tree is clean apart from
this file, if this record is itself uncommitted, and the three untracked
investigations.

```
 M docs/current-progress.md     (this file, if uncommitted)
?? docs/matcher-design-resolution.md
?? docs/matcher-design-review.md
?? docs/origin-blind-spot-investigation.md
```

- **Step 3 is finished, and the next action is Phase B**, which needs its
  own explicit authorization. The locator rule is switched on in the
  revised round only: `gated_search` and `development_search` still call
  `result_for` without a registry, which is why the recorded ungated and
  first-gated rounds keep reproducing.
- **The revised round cannot run.** `locator_development` has no seed
  until commit **B2**, so generation refuses with an error naming B2. That
  refusal is deliberate and must not be worked around by defaulting a
  seed.
- **The frozen lexicon must not be edited.** The registry is append-only;
  a change of any kind is a new version with its own fingerprint. See
  section 2.15 and `backend/config/locator/README.md`.
- **`vocabulary-v1` must not be edited either**, for the same reason: the
  recorded dataset hashes and development figures reproduce only under it.
  See section 2.16.
- **Phase B is committed.** B1 at `44c0444` pre-registered the method and
  every structural assertion, containing no value; B2 at `c0ce858` drew
  and recorded **D** and **H**. The draw happened once, and
  `run_selection` refuses a second one now that a seed exists.
- **No evaluation dataset was generated for a run, and no held-out run
  happened.** Stage A generated the development split once under the
  validation-only override, which the contract permits under four
  conditions, and its hash is recorded. The test suite regenerates the
  two *retired* gated splits in memory for hash and leakage checks, which
  the contract sanctions as regression and reproducibility use. One
  incidental generation under **H** occurred through a stale test before
  the guard existed; nothing about that split was observed and the user
  decided H stands. See the note in "The exact next step".
- The **three untracked documents** are the design investigations behind
  the 2026-11-09 amendment. Everything load-bearing from them is already
  in the contract, in this file and in the lexicon audit; they are kept as
  working notes and are intentionally not tracked.

**A new session must not commit, revert or rewrite these without being
asked.** The user reviews a complete diff before each documentation
commit, which is the established practice in this project.

Unpushed commits, newest first, read from `git` on 2026-12-13:

```
e55ca63 docs: record the held-out result and mark the MVP criterion met
f7e7f53 feat: run the held-out evaluation once; it PASSED
b15a1fc docs: record steps 4 to 6 and the frozen configuration
01e95a6 feat: freeze the configuration the revised search selected
83d1cd6 docs: record the step 5 revised development search
15c1edd docs: record Phase B completion and the held-out note
c0ce858 docs: record the drawn seeds D and H (B2)
69a788e docs: record the B1 pre-registration in the handoff
44c0444 docs: pre-register the seed-selection method and its assertions (B1)
85012ef feat: assert out-of-lexicon locator schemes at Stage B
33b546e docs: bring the handoff record up to the end of step 3
130950e feat: add the revised round's grid, gates, figures and re-cut
7825060 docs: correct the Phase A table's preference count to P1 to P6
1021f82 docs: bring the handoff record up to the end of sub-step 3e
c22817a feat: add the project-level cluster bootstrap
1b51a3a feat: add the ICC and design-effect estimator
eccd7e1 feat: version the generator vocabulary and add the locator schemes
788e8bb docs: version the generator vocabulary
82ef2bb feat: route a locator conflict to low_confidence
bd7b965 feat: add locator extraction and the conflict test
1671719 docs: make the locator edit-distance step asymmetric
372895b docs: record the Phase C step 2 freeze in the progress handoff
b0988f7 feat: freeze the locator lexicon and add its loader
da0edc1 docs: resolve Phase C step 1 contract conflicts
727be14 docs: adopt the Phase A amendment and defer the B1 pre-registration
e1be0b4 docs: amend the evaluation contract after the failed held-out run
4742096 feat: run the held-out gated evaluation once; it failed
2e752c2 docs: record the gated evaluation result and the frozen selection
d865f06 feat: freeze the configuration the gated search selected
ba0c9c5 feat: add the gated evaluation and its development search
171b043 feat: add origin review, correction and approval revalidation
99d30c7 feat: add origin-aware matching admission
4693ed5 feat: add project origin evidence and computed state
057e9c9 docs: amend the origin-state precedence so confirmation always works
52f0912 docs: pre-register the gated evaluation design and criteria
211e9a4 docs: specify how a project acquires its external identifier
b53e56b docs: specify origin assertion correction
210da3a docs: specify the origin review interaction
61e69fc docs: specify origin gate behaviour per state
2dd0ee1 docs: specify origin evidence representation and persistence
ed747e0 docs: decide project-origin verification as a separate gate
be010e3 docs: record the failed development selection round
b4644e0 feat: implement development matching evaluation and selection
da90962 feat: implement synthetic evaluation metrics
```

Milestone commits before that: `29723ea` (extraction concurrency lock),
`6e1665c` (event extraction), `6371233` (progress-report import),
`02812ea` (first PostgreSQL integration tests), `c92a354` (planned-activity
import), `179c67b` (initial schema), `b999ee4` (the project contract).

---

## 6. Remaining implementation

### Not yet implemented

| Component | Status |
|---|---|
Project-origin gate | **implemented and evaluated**: schema, models, migration `268e19f0b518`, the computed state, admission, review, correction, the approval-revalidation guard, and the gated evaluation that selected and froze `planbridge-matcher-2`. Still unimplemented: HTTP endpoints, and the approval workflow that must call the guard |
`backend/evaluation/benchmark.py` | not written |
Held-out evaluation, first gated round | **ran once and FAILED**: 0.0605 at the pessimistic end against a 0.05 limit, under `planbridge-matcher-2` and seed `20261104`. Not rerun, nothing retuned. That result stands permanently. See section 2.12 |
Held-out evaluation, revised round | **ran once and PASSED** (`f7e7f53`): `planbridge-matcher-4` met every gate at both envelope ends under seed H, pessimistic bound 0.0464 against the 0.05 limit. H is spent. See the contract's "Recorded held-out result, 2026-12-13" |
Revised round under the 2026-11-09 amendment | **complete**: the locator rule and its routing, the frozen lexicon, the versioned vocabulary, the clustering estimator, the cluster bootstrap, the 600-cell grid, G1 to G5, P1 to P6, the three locator figures, the mechanism decomposition, the sensitivity re-cut, both seeds, the development search and the held-out run are all committed. See sections 2.13 to 2.16 |
Matcher promotion | **done 2026-12-14**: `CURRENT_MATCHER_VERSION` is `planbridge-matcher-4`; the first-round searches now name matcher-1 explicitly. Contract: "Matcher promotion and the matching service" |
Matching service | **done 2026-12-14**: `match_event` gates on origin, locks report then event, stores ranked results once per matcher version. The routing outcome is not stored |
Human review workflow | not started |
Approved updates and audit history | not started |
Progress summaries | not started |
FastAPI endpoints beyond `/health` | not started |
React + Vite + TypeScript frontend | not started |
End-to-end testing | not started |

The six-step evaluation plan, with steps 1-5 done:

1. ~~Extract `assemble_result()`~~ — done, `f18ab70`
2. ~~`synthetic_dataset.py`~~ — done, `eab03ab`
3. ~~`evidence.py`~~ — done, `b80ae64`
4. ~~`metrics.py`~~ — done, `da90962`
5. ~~`development_search.py`~~ — done, `b4644e0`. **Ran; no configuration
   qualified.** See section 2.5.1.
6. `benchmark.py` — runtime and memory. Not written.

### The exact next step

> **Update, 2026-12-14.** Batch B1 (policy, matcher promotion, matching
> service) is written. **Next is B2:** match review plus transactional
> approval and audit, under contract section 7, "Permitted update fields".
> B2 starts with the `review_decisions.regression_acknowledgements`
> migration. Two things to settle there: the proposed CHECK constraint does
> not enforce an exact five-key entry or JSON scalar types, so the service
> must validate them with tests and the constraint should be reassessed; and
> the routing outcome is not stored, so review must either rescore or add
> storage for it. The "open decision" and "still unbuilt" policy points
> quoted below are closed.
>
> **PHASE C IS COMPLETE. THE HELD-OUT RUN PASSED.** There is no
> pre-registered step left to authorize. What remains are decisions and
> unbuilt application work, listed under "Not yet implemented" above.
>
> **Step 7 result**, `f7e7f53`. `planbridge-matcher-4` was evaluated once
> against `locator_held_out` under **H = `611310571`**, dataset hash
> `5ae9ca9e407fb1edf791a455a9fb55ea0b3eaab934e9506aeec91e4c41bde0c8`.
> Stage B's six assertions passed first, as a gate. Gate classification
> exactness 1.0000 (1080/1080). Pessimistic end: 417 admitted events,
> top-1 0.9599 (311/324), recall 1.0000, FSMR 0.0217 (6/277), governing
> bound **0.0464**, escalation 0.1636. Optimistic end: 887 events, top-1
> 0.9554, recall 1.0000, FSMR 0.0186 (11/590), bound **0.0331**,
> escalation 0.1640. **Every gate held at both ends.** Full report:
> `docs/phase-c-step7-held-out-report.txt`; contract record: "Recorded
> held-out result, 2026-12-13".
>
> **H is spent** and joins the retired splits. It is never rerun, never
> tuned against, and never reported as a held-out result again. A rerun
> against that data is not a held-out result.
>
> **Four qualifications travel with the pass, and a later reader must not
> drop them.** The margin is thin: 0.0464 against 0.05 is 0.0036 of room
> on 277 claims, and the 300-claim target is unmet at that end. The
> design-effect safeguard did **not** bind here, at 1.0000, though it
> bound at the development optimistic end at 1.5909. The locator rule
> caught **one** claim at each end, so the pass rests on the upper-bound
> criterion and the re-centred accept floor, not on the rule. And the
> blind spot is unchanged and undetectable: 19 reports, all 19 verified,
> both blind-spot claims false at each end.
>
> **What it does not establish.** The configuration met its
> pre-registered criteria on data it had never seen. That is all. This
> project has never evaluated against real reports, and no figure here
> supports a claim about them.
>
> **The open decision is promotion.** `CURRENT_MATCHER_VERSION` is still
> `planbridge-matcher-1`, the provisional one, so every future match is
> still scored with provisional weights. Promoting matcher-4 changes
> that, and the matching tests encode the provisional values, so it is a
> deliberate change with test work attached — not a formality.
> `SELECTED_MATCHER_VERSION` stays at matcher-2 to preserve the record of
> the failed round.
>
> **Still unbuilt, and each needs a decision before code:** the permitted
> update fields and conflict-resolution behaviour, which the contract
> requires defined *before* the approval service; the approval workflow
> itself, which must call `revalidate_origin_for_approval`; matching
> persistence, since nothing writes `MatchResult`; the HTTP surface
> beyond `/health`; progress summaries; the React frontend, which is an
> empty directory; and `evaluation/benchmark.py`.
>
> **One incidental generation under H occurred on 2026-11-15**, before
> the guard existed, inside a stale test that still asserted the pre-B2
> refusal. Nothing about the split was computed, read, reported or
> committed, and **the user decided H stands**. Recorded in the contract
> under "An incidental generation under H, and the decision taken on it".
> It is not a precedent.
>
> **Do not**: rerun H or report a rerun as a held-out result; promote a
> matcher version without being asked; edit the frozen lexicon,
> `vocabulary-v1`, or any registered matcher configuration; mutate the
> ungated grid constants or `selection_key`; or describe matcher-4 as
> validated against real data.

**Why the ordering is what it is.** The gate's design is complete, and
the **matcher evaluation criteria** it will be judged by — gates G1 to G5
and the P1 to P6 selection preferences, revised by the 2026-11-09
amendment and **committed in `e1be0b4`** — are pre-registered. That is the
only thing "pre-registered" refers to in this sentence. It does **not**
refer to the **seed-selection method or its structural assertions**,
which were approved draft wording until commit **B1**, `44c0444`,
registered them on 2026-11-15. What remains is implementation in the
order the contract's protocol fixes. Nothing below may be reordered to get a
result sooner:

1. ~~The migration and the computed state~~ — **done**; see section 2.9.
2. ~~Admission, review and correction~~ — **done**; see section 2.10.
   What this left for later, because no workflow exists to host it: HTTP
   endpoints, the approval service that must call
   `revalidate_origin_for_approval`, and a matching service that consults
   admission before it stores anything.
3. ~~The gated evaluation and the development search~~ — **done**; a
   configuration qualified and is frozen. See section 2.11.
4. ~~Generate the development split under seed `20261103` and run the
   search~~ — **done**: 168 of 420 configurations qualified.
5. ~~Freeze the selected configuration~~ — **done**: `planbridge-matcher-2`,
   fingerprint `3531abb9…`, committed before any held-out run.
6. ~~Generate the held-out split under seed `20261104` and run it once~~
   — **done, and it failed**: FSMR 0.0605 at the pessimistic end against
   the 0.05 limit. See section 2.12. Seed `20261104` is now spent.
7. **The 2026-11-09 amendment** — **committed** as `e1be0b4`. New
   criteria, the interval safeguard, the locator rule, the re-centred
   600-cell grid, the retired splits and the revised protocol are all in
   the contract. See section 2.13.
8. **The 2026-11-10 Phase A amendment** — **committed** as `727be14`. It
   carries the custody rules, the seed-authority clarification and the
   revised phase order as binding, and the seed-selection method as
   approved draft wording only. **The pre-registration is the later B1
   commit**, `44c0444`.
9. **The 2026-11-13 Phase C step 1 amendment** — **committed** as
   `da0edc1`. Four approved conflict resolutions. They change **no
   existing approved methodology**, and they **formally specify** the
   sensitivity methodology, the safeguard's scope over it, the locator
   extraction boundary and the pairing policy, which the contract had
   left unspecified. See section 2.14.
10. **Phase C step 2** — **committed** as `b0988f7`: the locator lexicon
    and alias table are frozen and versioned, with the combined
    fingerprint `015998a5…`. See section 2.15.
11. **The two amendments step 3 required** — **committed** as `1671719`,
    the asymmetric edit-distance step, after two generated actions were
    measured resolving to frozen values; and `788e8bb`, the versioned
    generator vocabulary. Each preceded the code depending on it.
12. **Phase C step 3** — **committed**, sub-steps 3a to 3f, ending at
    `130950e`. The locator rule, its routing, the versioned generator
    vocabulary, the ICC and design-effect estimator, the cluster bootstrap
    and the revised round's grid, gates, figures and re-cut. See section
    2.16.
13. **Phase B** — **complete**. B1 at `44c0444` pre-registered the
    method and every structural assertion, containing no value; B2 at
    `c0ce858` drew **D = `173816561`** and **H = `611310571`** as
    candidate pair 1 of 10 and recorded the verbatim output in
    `docs/phase-b2-seed-draw.md`.
14. **Phase C steps 4 to 6** — **complete**. Step 4 confirmed the hash
    `cd5a7c48…` under D; step 5 found 255 of 600 configurations eligible
    and is recorded in `docs/phase-c-step5-development-report.txt`
    (`83d1cd6`); step 6 froze `planbridge-matcher-4`, fingerprint
    `2d0b3734…` (`01e95a6`).
15. **Phase C steps 7 and 8** — **complete, and the run PASSED**
    (`f7e7f53`). Stage B's six assertions passed as a gate; the held-out
    split was generated under H, hash `5ae9ca9e…`; `planbridge-matcher-4`
    met every gate at both ends. **H is spent** and joins the retired
    splits. Report: `docs/phase-c-step7-held-out-report.txt`.

A failing held-out run is reported as a failure with its error cases, never
rerun against the same data.

The decision behind all of it is recorded in the contract, in section 5,
"Project-origin verification policy":

> PlanBridge v1.0 retains the existing matcher as a provisional
> activity-ranking component. Project-origin verification is a separate
> prerequisite for actionable matching. Reports without a verified origin
> are held for human confirmation; an explicit origin conflict is flagged
> and blocked from strong matching.

Three states, with the behaviour each permits: `verified` allows candidate
matching, `unverified` holds for human confirmation, `conflict` blocks
strong matching and flags for review. Origin evidence in v1.0 comes from an
explicit project identifier in the imported report, or from a reviewer's
explicit confirmation — never from similarity, activity names or the
best-scoring candidate.

**Evidence and persistence are now specified** in the contract, section 5,
"Origin evidence representation and persistence" — design only, with no
code and no migration written. In short:

- **`Project` gains `external_id`**, optional and unique when present.
  Without it there is nothing to compare a report's identifier against: a
  project currently has only `id`, `name`, `description` and `created_at`.
  Where it is absent the state is `unverified` with a recorded reason,
  never `verified` and never `conflict`.
- **`ProgressReport` gains `reported_project_id`**, stored exactly as read,
  imported through the existing three-state mapping under the default
  column name `project_id`. An observation, not an instruction.
- **A new `origin_assertions` table** holds a reviewer's confirmation or
  rejection: one per report, append-only, with reviewer and timestamp. A
  mistaken assertion is corrected through a separately defined workflow,
  never overwritten — the same refusal policy as re-extraction.
- **The state is computed, not stored**, from the observation, the
  project's identifier and the effective assertion, by a five-step ordered
  rule. No `origin_state` column exists, for the same reason routing is
  recomputed: a stored copy could drift from its evidence.
- **The rule was amended on 2026-10-31**, before any code was written. Its
  first draft consumed every identifier-supplied case before reaching the
  assertion, so a human confirmation was ineffective whenever the project
  had no `external_id` — contradicting three other passages and stranding
  roughly 11% of the planned dataset in a state no reviewer could clear.
  The assertion is now evaluated once comparable source evidence is absent.
  Comparable source evidence still precedes it, and a source conflict is
  still not overridable.
- **Source evidence outranks human confirmation, and a conflict is not
  overridable in v1.0.** A confirmation recorded against conflicting source
  metadata is reported as such rather than resolving it.
- **One migration**, the first since `0e8b1dbb8b0e`. Every addition is
  nullable or new, so every already-imported report reads as `unverified`
  and nothing becomes silently verified.

**Per-state behaviour is also specified**, in the contract, section 5,
"Origin gate behaviour" — again design only:

- **The gate is a stage, not a routing reason.** Origin state is not an
  input to `route`, which stays a pure function of a scoring result and a
  configuration with its seven-outcome precedence untouched. No stored
  match result changes meaning.
- **Matching runs only for `verified`.** An `unverified` or `conflict`
  report is not matched and stores no candidates; it gets a gate outcome
  (`origin_unverified` / `origin_conflict`) and goes to origin review
  rather than activity review.
- **Candidates are withheld before the origin is known**, because showing
  a reviewer a ranked list of the selected project's activities while
  asking whether the report belongs to that project invites them to answer
  from the top candidate's similarity. That is the inference the policy
  forbids, made by a human instead of the matcher, and it would then be
  recorded as independent confirmation. This is stricter than blocking the
  strong outcome alone, deliberately.
- **`Project.external_id` is immutable once set**, because changing it
  would silently flip the computed origin state of existing reports and
  invalidate their stored match results.
- **Approval revalidates origin inside the transaction**, so an origin that
  is no longer verified blocks the approval.
- **The expected improvement must be measured, not assumed.** A gated
  evaluation in which negatives never reach the matcher is not evidence
  that matching improved, and the gate's own error modes — a legitimate
  report held as unverified, and worse, a foreign report reaching verified
  — become the things to measure.

**The review interaction is specified too**, in the contract, section 5,
"Origin review interaction" — design only:

- **Two reviews with different subjects.** Origin review decides a
  *report*; activity review decides an *event*. Origin comes first, and an
  origin assertion is **not** a `ReviewDecision` and must not be stored as
  one — that would make an origin statement look like a match approval in
  the audit trail.
- **A verified source identifier needs no reviewer.** No assertion is
  written to restate what the source already said.
- **The reviewer sees** the preserved text, provenance, the reported
  identifier as read, the project's name and `external_id`, the computed
  state and its reason, and for a conflict both identifiers side by side.
- **The reviewer sees no activity-derived evidence** — no ranking, no
  scores, no suggestions, not even the project's activity list as evidence.
  The restriction binds the interface, because the matcher cannot be
  stopped from inferring origin if the interface does it on its behalf.
- **Three responses:** confirm, reject, or **decline to decide, which
  writes nothing.** Declining is first-class: a reviewer who cannot tell
  must be able to leave the report alone rather than record a judgement.
- **Confirm requires an identified reviewer; reject requires a comment**,
  because a rejection blocks the report permanently in v1.0.
- **Confirm is refused at the boundary** where the source already
  conflicts, not silently ignored.
- **Confirmation does not run matching**, it makes the report eligible,
  on the same terms as importing a report not extracting its events.
- **No bulk confirmation in v1.0** — it invites rubber-stamping, which
  would make the assertion record worthless exactly where it matters.

**The correction workflow is specified**, in the contract, section 5,
"Origin assertion correction" — design only:

- **A correction supersedes; it never rewrites.** It appends an assertion
  naming the one it replaces, and only the effective assertion — the
  highest `sequence` — is read when the state is computed. The superseded
  row stays exactly as recorded.
- **This revised the persistence spec.** Uniqueness moved from `report_id`
  alone to `(report_id, sequence)`, and `OriginAssertion` gained `sequence`
  and `supersedes_id`. The contract says so explicitly where the old
  constraint was named, so the two sections do not disagree. One
  *effective* assertion per report is unchanged.
- **A correction requires a mandatory reason** and must name the assertion
  it supersedes; one naming a superseded assertion is **refused as stale**,
  naming the current effective one. Two reviewers correcting at once cannot
  silently overwrite each other's reasoning.
- **It cannot override source metadata**, because the state evaluates the
  source identifier before any assertion. A wrong project code in the
  report is fixed by correcting the report, not its assertion — and that
  path is still undefined.
- **Pending work is blocked for free.** Because the state is computed and
  approval revalidates origin in-transaction, the moment a correction
  commits nothing pending can be approved. This is the clearest payoff of
  the computed-not-stored decision.
- **An already-applied update is never reversed automatically** — that
  would be an autonomous schedule change. The correction records that those
  updates rest on withdrawn origin evidence, surfaces them, and reports
  exactly what it affected: events, stored match results, applied updates,
  and that they were not reversed.
- **Returning to `unverified` is not possible in v1.0.** An assertion once
  made stays on the record; withdrawing a confirmation is a correction to
  `human_rejection`.

**How a project acquires its identifier is specified**, in the contract,
section 5, "Project external identifier" — design only:

- **Set at creation by an explicit caller, or never.** It is **never
  inferred from a file's contents**, because reading project identity out
  of the same unverified source material the gate exists to check would
  defeat the gate.
- **A project created without one can never acquire one in v1.0**, since
  the value is immutable and setting it later would change the computed
  origin state of reports already imported.
- **The operational consequence, stated plainly:** a project with no
  identifier can never have a report verified by source metadata. Every
  reported identifier is uncomparable, so every report is `unverified` and
  reaches `verified` only by human confirmation. A project expected to
  receive reports with project codes should be created with its identifier.
- **Uniqueness is enforced on a stored normalized copy**,
  `external_id_normalized`, computed by the same Python normalization used
  for comparison — a unique index over SQL `lower()` would reintroduce the
  locale dependence already rejected for duplicate detection and could
  disagree with the comparison that decides origin states.
- **Here the unique constraint is the mechanism, not a backstop.** There is
  no parent row to lock when creating a project, so a competing creation is
  serialized by the constraint and reported as a conflict — deliberately
  unlike an origin assertion, where a report row exists to be locked.
- **The planned-activity importer may verify, never adopt.** An optional
  `project_id` column, mapped on the same three-state terms, is compared
  against the target project: a disagreement refuses the **whole file**
  (every row carries the same code, so it is a property of the file and
  almost always means the wrong file went into the wrong project); rows
  disagreeing with each other refuse too; agreement is corroboration, not
  authorization; and where the target project has no identifier the file's
  value is reported but **not adopted**.

**The gate's evaluation is specified and its criteria pre-registered**, in
the contract, section 5, "Evaluating the origin gate" — written before the
generator changes and before any dataset exists, so the criteria cannot be
fitted to a result:

- **The gate adds no configuration, so there is nothing new to select.**
  It is deterministic logic over source metadata: given the evidence,
  exactly one state follows. The development search keeps the same 420-cell
  matching grid and simply evaluates it over the events the gate admits.
  The gate's correctness is a matter of exhaustive unit tests, not a
  measured rate.
- **Two independent truths per report:** does it belong to the project
  (origin), and does the event correspond to a planned activity (matching).
  An **off-schedule negative is origin-true** — the report does belong, the
  work just isn't planned — so a gate that blocked it would be
  malfunctioning. Only cross-project negatives are origin-false.
- **A report layer, one event per report**, because origin is decided per
  report. The cost is stated: the multi-event withheld-observation path
  stays covered by unit tests alone.
- **Pre-registered proportions.** 80% of projects get an `external_id`, so
  the not-comparable path is exercised. Origin-true reports: 55% name the
  right code, 40% nothing, 5% a wrong existing code (**legitimate work
  wrongly blocked** — a cost the evaluation must show). Cross-project
  negatives: 50% name the project they describe, 35% nothing, and **15%
  name the selected project's code** — the case the gate cannot detect,
  generated on purpose so it is measured rather than assumed away.
- **Human confirmation is not simulated, and must not be.** Any figure for
  reviewer accuracy would be an invention. Held reports are counted and
  excluded from matching metrics, never scored, and where they would change
  a conclusion the result is an **envelope** — computed as if none were
  confirmed and as if all were — with a criterion met only across the whole
  envelope.
- **Criterion versus characterization, which is the heart of it.** Because
  the gate is deterministic, the false-verified, wrongly-blocked and hold
  rates are set by the generated distribution, not by implementation
  quality. A threshold on them would test the generator. They are reported
  as characterization with their proportions stated, and what they
  establish is the gate's **ceiling**: it cannot detect a foreign report
  carrying the selected project's code, and no synthetic threshold changes
  that.
- **Criteria:** gate classification exactness exactly 1.0 (a mismatch is a
  bug and fails the run); FSMR ≤ 0.05 with ≥100 claims and the Wilson
  interval; stored-candidate recall ≥ 0.90; escalation ≤ 0.40 — the last
  three over **verified-origin** events with every denominator restated,
  and each met across the whole envelope. The 0.05 limit is unchanged and
  the selection rule is unchanged.
- **New seeds and raised minimums:** development `20261103` partition A,
  held-out `20261104` partition B; at least 30 projects, 600 activities,
  700 positives, 350 negatives, 1050 events. The increase is forced by the
  gate, because only verified-origin events reach the matcher.
  **`20261102` is retired ungenerated and uninspected.**

  An earlier draft put the matcher-available share at ~55%, which was
  wrong: verification needs both the right code and a project that has an
  identifier, so it is ~44%. The realized run bears that out — 317 of 720
  positives admitted at the pessimistic end, 44.0% — and the 300-claim
  target was indeed missed there, at 274 claims against a 100-claim hard
  minimum. See section 2.11.

Still undefined, and deliberately out of the gate's critical path:

1. Who is authorized to assert, to correct, and to create a project.
2. The reversal workflow for an applied update.
3. The source-correction path for a report whose own metadata is wrong.
4. The workflow for changing or late-setting a project identifier.

Only after that: a new development split, a development selection that
succeeds, and only then a new held-out split under a different seed. The
first two have since happened — see section 2.11 — and the held-out split
awaits separate authorization.

These remain true and are not open to negotiation:

- The held-out set is not generated and not inspected. Seed `20261102` and
  partition B stay untouched; a revised design evaluates against a new
  split from a new seed.
- The false-strong-match requirement stays at 0.05, and no other
  constraint or grid value may be relaxed to obtain a pass.
- `planbridge-matcher-1` stays provisional and is not evaluation-approved,
  and it is still the default. The gate decides whether its
  recommendations may proceed; it does not change its scoring, ranking or
  thresholds. The gated run has since selected and frozen
  `planbridge-matcher-2`, which is not the default; see section 2.11 and
  known issue 14.
- The failed development result must not be reused as evidence that the
  gated design works. It measured a system without a gate.

The rest of the v1.0 work — the review workflow, the approval transaction
and audit trail, the progress summaries, the FastAPI endpoints and the
frontend — is not blocked by the selection result, because every outcome
already requires human approval. Where that work meets the origin gate, the
gate's specification comes first.

---

## 7. Important decisions

### Architectural

- **One assembly path.** `assemble_result` owns ranking, rounding,
  tie-breaking, margin, pruning and identifier retention. Evaluation caches
  only the configuration-independent component scores and reuses that
  function. A second ranking implementation would invalidate the evaluation.
- **Pure layers take values, not ORM objects.** `matching.py` consumes
  `CandidateActivity`, so scoring is testable without a database and
  database behaviour cannot reach matching decisions.
- **Lazy settings and engine.** `get_settings()` and `get_engine()` are
  cached accessors, so importing the package never reads an environment or
  opens a connection.
- **Routing is computed, not stored.** Outcome and reasons are derived from
  stored scores plus the configuration named in the row's `matcher_version`,
  which is why no migration was needed.
- **Append-only matcher registry.** Changing any weight or threshold
  requires a new version; a fingerprint test fails if a historical entry is
  edited.
- **Unavailable is not zero.** A missing top score or margin stays `None`
  and fails every threshold rather than comparing as a measured zero. A
  stored score of zero on an identifier-only row means no similarity was
  computed.

### The selection-round decision, 2026-10-30

**A failed selection round is still a successful evaluation.** It
established a real boundary: text similarity cannot reliably distinguish an
activity in the current project from a semantically similar activity in
another project. That is a finding about the system, not a reason to weaken
the acceptance criteria, and lowering the limit would not fix the
underlying cause — it would only make the matcher more conservative while
still letting these cases through.

The decision is to accept and document the limitation for v1.0 and to leave
the matching design unchanged. What the system still does is unaffected:
ingestion preserves original text and provenance, extraction and ranking
stay deterministic and explainable, human review is required, and only an
explicitly approved change reaches the schedule. The benchmark measures
whether the matcher may make strong claims on its own, not whether the
human-reviewed workflow is useful.

### The project-origin decision, 2026-10-30 — frozen

Two distinct decisions, both recorded in the contract, section 5,
"Project-origin verification policy":

1. **For v1.0:** the existing matcher stays a provisional
   candidate-ranking mechanism. It is not an evaluation-approved matcher.
2. **For safe matching:** project-origin verification is required before a
   recommendation may become a strong, actionable match.

Why a separate gate rather than a better matcher: ranking an activity
within a project and establishing that a report belongs to that project are
different problems. The matcher solves the first; the selection round
showed it does not solve the second. Modifying the similarity algorithm to
cover both would entangle the two decisions and would have been fitted to
the dataset that exposed the gap. A gate also keeps the failed evaluation
honest — it preserves the completed work without pretending the evaluation
passed.

`verified` allows matching, `unverified` holds for human confirmation,
`conflict` blocks strong matching and flags for review. Evidence comes from
an explicit project identifier in the report or from a reviewer's explicit
confirmation, never from similarity or the best-scoring candidate.

**Nothing is implemented.** This is a frozen design decision recorded ahead
of implementation and ahead of any new evaluation dataset, which is the
order this project works in.

Evidence and persistence were specified on the same day, and three of those
choices are worth restating because they follow existing precedent rather
than inventing a pattern: the origin state is **computed, not stored**, as
routing already is; a reviewer's assertion is **one per report and
append-only**, as re-extraction is refused rather than redone; and an
uncomparable identifier yields **`unverified`, not `conflict`**, as an
unavailable score is never read as a measured zero.

Per-state behaviour followed, and its load-bearing choice is that **the
gate is a stage outside routing**, so `route` keeps its purity and its
precedence and no stored result is reinterpreted. Its least obvious choice
is that **candidates are withheld until the origin is settled**: a ranked
list shown while asking a reviewer which project a report belongs to is the
forbidden similarity inference performed by a human, and it would then be
recorded as independent confirmation. Blocking only the strong outcome
would leave that biasing effect in place for no benefit.

The review interaction then made that restriction binding on the interface
rather than only on the matcher, and added two choices worth noting.
**Declining to decide writes nothing** — a reviewer who cannot tell leaves
the report alone, because an absent assertion is an absence of evidence
rather than a judgement. And **bulk confirmation is deferred**, since
confirming many reports in one action invites rubber-stamping and would
hollow out the one record that says a human took responsibility.

The correction workflow completed the gate's design and forced one revision
of the persistence spec: uniqueness moved to `(report_id, sequence)` so a
report can hold an assertion history, with the effective assertion being
the latest. It also showed the computed-state decision paying for itself —
a correction blocks every pending approval the instant it commits, with no
cascade to write and nothing to reconcile. The one thing it deliberately
does **not** do is reverse an applied update, because that would be an
autonomous schedule change; it records and surfaces them instead.

### Rejected approaches, and why

- **Solving project origin inside the similarity algorithm** — rejected; it
  would let the matcher confirm its own precondition, and it would have
  been tuned on the dataset that revealed the problem.
- **A project-origin classifier for v1.0** — rejected as more than the
  problem needs. An explicit identifier comparison plus a reviewer's
  confirmation is simpler and more defensible.
- **Treating an unverified origin as a rejection** — rejected; absent
  evidence is not contrary evidence, so it is held for a human rather than
  decided by the system.
- **Lowering the false-strong-match limit, or any other criterion, to
  obtain a pass** — rejected. The criteria were pre-registered precisely so
  that a failure could not be negotiated away after the fact.
- **Removing cross-project negatives from the evaluation** — rejected; they
  are the cases that exposed the limitation, so deleting them would hide
  the finding rather than address it.
- **A special rule to suppress the 23 failing cases** — rejected; it would
  be fitted to this dataset and would not generalize. Project-origin
  verification, if it is wanted, needs its own stated requirement and its
  own independent evaluation.
- **Selecting the best-scoring configuration and calling it approved** —
  rejected in the ungated round, where no configuration qualified, so none
  was approved. The gated round later produced a genuine qualification
  under the same unrelaxed criteria; see section 2.11.
- **A unique constraint on report text** — rejected; a report may
  legitimately restate a statement, and segmentation gives identical lines
  identical text.
- **SQL-side normalization for cross-upload duplicate detection** —
  rejected; Postgres `lower()` is locale-dependent and `\s` is ASCII-only,
  so it would disagree with the Python normalizer and make the two detection
  scopes inconsistent.
- **Fitting TF-IDF once per project in evaluation** — rejected for now.
  Verified numerically identical on all 11,920 pairs, but it saves only
  0.245 s and requires reimplementing the clamp, rounding and matrix
  product. Reusing `_tfidf_scores` unchanged removes that divergence risk.
- **Attaching report observations to every event of a multi-statement
  report** — rejected; it would assert something the report does not say.
- **Stripping lettered list markers (`A)`, `a.`, `I.`)** — rejected; they
  are indistinguishable from an initial or a reference, and removing them
  destroys evidence.
- **An `evidence` JSONB column on `match_results`** — deferred; nothing
  consumes it and the contract lists no such field.

### Pitfalls

- **A test that passes for the wrong reason.** A contention test whose
  holder takes `FOR UPDATE` on a parent row blocks the child insert through
  the foreign key's own `FOR KEY SHARE` check, so it passes whether or not
  the code locks anything. Use `FOR NO KEY UPDATE`, and **always verify a
  lock test fails when the lock is removed.**
- **`candidates or DEFAULT`** silently swallows an empty list. Use
  `is None`.
- **`round()` is banker's rounding.** `round(0.5)` is `0`. The textless
  share uses `floor(0.02 * n + 0.5)` through one shared helper.
- **`tracemalloc` inflates timings** — it made evidence precomputation read
  4.606 s instead of 0.571 s. Time first, measure memory in a second pass.
- **Relative paths depend on the working directory.** Resolve from
  `__file__`, not from `.`; this already bit `config.py` and a test helper.
- **An exact match makes weighting irrelevant** — fuzzy and TF-IDF are both
  1.0, so every weighting agrees. Test weight sensitivity on a candidate
  whose components differ.
- **Private helpers are imported by evaluation** (`_fuzzy_score`,
  `_tfidf_scores`, `_input_order_key`). Renaming them breaks
  `evaluation/evidence.py`.

### Contract rules that must be preserved

`docs/project-contract.md` is authoritative and must be read in full. Its
load-bearing rules, in brief:

- An imported statement is not an approved update; no score authorizes a
  mutation; only an authorized approval workflow may apply one.
- Candidates must belong to the same project as the event.
- Rankings must be reproducible for the same inputs and configuration.
- Low-confidence or ambiguous matches must be flagged for human review, and
  every outcome still requires human approval.
- A missing or invalid candidate is never a match.
- Scores are ranking evidence, **not calibrated probabilities**.
- Thresholds and weights must be evaluated on a held-out synthetic set that
  is **not** used to tune them. Held-out results must never select a
  configuration or revise criteria, and a failing held-out run is reported
  as a failure.
- Original report text is preserved; missing values stay unknown; the system
  must not invent dates, percentages, completion claims or identifiers.
- Approved updates and their audit record commit in one transaction, or roll
  back together.
- A read followed by a conditional insert must be serialized by the
  database, and a test for such a lock must fail when the lock is removed.
- Policy is documented in the contract **before** it is implemented.

---

## 8. Instructions for the next Claude Code session

1. **Read `docs/project-contract.md` first, in full.** It is the
   authoritative specification and it is long. Do not skim it.
2. **Read this file next** for state.
3. **Inspect the actual repository before writing code.** Check file
   contents, run the tests, query migration state. Do not trust a summary,
   including this one, over the code.
4. **Never recreate completed features.** Steps 1–3 of the contract
   workflow and the pure matching layers are done and tested. Extend them;
   do not rewrite them.
5. **Never change the frozen stack or the project scope without asking.**
   No new dependency, no database change, no architectural change without
   explicit approval. `requirements.txt` is a complete freeze.
6. **Start from "The exact next step" in section 6.** The immediate
   action is **Phase C step 7**, the held-out run, on its own explicit
   authorization. Steps 1 to 6 are complete: the hash confirmed under D,
   255 of 600 configurations eligible, and `planbridge-matcher-4` frozen
   at `01e95a6`. Step 7 applies Stage B as a mandatory gate, generates
   the held-out split under H and runs it **once**. **Generating it
   spends H**, a Stage B failure is a halt rather than a retry, and a
   general instruction to proceed is not authorization for either.
7. **The first gated round ran and its held-out evaluation FAILED.**
   Sections 2.9 to 2.13 record the gate's implementation, the development
   search that selected and froze `planbridge-matcher-2`, the single
   held-out run that failed on the false-strong-match rate at the
   pessimistic end (0.0605 against a 0.05 limit), and the amendment that
   followed. Therefore:
   - **Do not rerun seed `20261104`.** It is spent; a rerun is not a
     held-out result and must never be reported as one.
   - **Do not use seed `20261103` to select a configuration.** It is
     retired as inspected.
   - **Do not relax any criterion**, and do not retune anything on
     held-out numbers.
   - **Do not describe `planbridge-matcher-2` as held-out validated.** It
     is frozen, it is **not** the production default, and its one
     held-out run failed.
   - The approval workflow, matching persistence and the HTTP surface are
     still missing, so the gate is **not wired into anything that runs**.
8. **The seeds are drawn; the held-out one is the thing to be careful
   with.** B1 contained no value and B2 drew D and H by
   `secrets.randbelow`, chosen by no person — neither a session nor the
   user hand-picks a seed, which is the point of pre-registering a CSPRNG
   draw. Both are now recorded, so that authority question is settled.
   What replaces it: **H is spent the moment its split's generation
   begins**, so H is deliberately absent from `SPLIT_SEEDS` and the
   authorized step must name `LOCATOR_HELD_OUT_SEED` explicitly. An
   incidental generation under H already happened once, on 2026-11-15,
   through a stale test; nothing about the split was observed and the user
   decided H stands, which is recorded in the contract and is **not a
   precedent**. **A general instruction to proceed is not authorization
   to generate held-out data or to run step 5.**
9. **Working practices this project expects:**
   - Update the contract **before** implementing a changed policy, in its
     own commit.
   - Propose a design and wait for approval before coding a milestone.
   - Report actual test output; never claim a result you did not run.
   - Distinguish verified facts from assumptions, and say plainly when
     something is unverified.
   - Do not commit without explicit approval, and present a complete
     diff for review first — the user reviews documentation diffs in full
     before approving a commit. Do not push without explicit approval
     either; **33 commits were unpushed by choice on 2026-11-15**, and
     that count is read from `git`, never from this file.
   - Never print the contents of `.env` or `.env.test`.
   - Never migrate, truncate, reset or write to the development database in
     a test.
   - Do not generate or run the held-out evaluation until a development
     configuration qualifies and is frozen under a new matcher version.
