# PlanBridge v1.0 — Project and Data Contract

## 1. Purpose

PlanBridge captures progress statements from project reports, identifies
the planned activities they may describe, explains its matching results,
and routes uncertain matches to human review.

This document defines the initial v1.0 contract. Implementation details
may be refined when necessary, but the frozen architecture, MVP scope,
and mandatory safeguards must remain intact.

## 2. Core workflow

1. Import planned activities from a CSV or XLSX file.
2. Import a progress report while preserving its original text and source.
3. Extract one or more structured progress events from the report.
4. Generate and rank candidate planned activities.
5. Record matching scores and human-readable explanations.
6. Require human review when a match is ambiguous or below the acceptance
   criteria.
7. Apply approved progress updates in a database transaction.
8. Record the decision and resulting changes in an audit trail.
9. Display project progress summaries.

An imported statement is not an approved schedule update. A high matching
score alone never authorizes a database mutation.

Project-origin verification is a prerequisite to step 4: a report's origin
must be established before its events may become actionable matches. See
"Project-origin verification policy" in section 5. The step numbers above
are deliberately left unchanged, because completed work and existing
documentation refer to them; the gate is a stage between step 3 and step 4,
not a renumbering of the workflow.

## 3. Core entities

### 3.1 Project

Represents a project whose planned activities and reported progress
are being tracked.

Initial fields:
- id: internal UUID primary key
- name: required project name
- description: optional description
- created_at: creation timestamp

Specified but not implemented: `external_id`, an optional identifier
supplied when the project is created, unique across projects when present
and immutable once set, alongside `external_id_normalized` holding the
normalized copy that carries the unique constraint. It exists so a report's
reported project identifier has something to be compared against. See
"Origin evidence representation and persistence" and "Project external
identifier" in section 5.

### 3.2 PlannedActivity

Represents an activity imported from the project schedule.

Initial fields:
- id: internal UUID primary key
- project_id: owning project
- external_id: identifier from the source schedule
- name: required activity name
- description: optional activity description
- planned_start: optional planned start date
- planned_finish: optional planned finish date
- planned_progress: optional planned progress percentage, if supplied
- current_progress: current approved progress percentage, if available
- status: normalized activity status
- source_metadata: import provenance where needed

The source external_id identifies an activity within its project.
Duplicate external IDs within the same project must be detected during
import rather than silently creating conflicting activities.

Planned dates and planned progress are not overwritten by reported progress.
Only explicitly approved updates may change permitted current-progress
fields. Schedule dates, durations, dependencies, and baselines are not
automatically rescheduled.

### 3.3 ProgressReport

Represents an imported report and its provenance.

Initial fields:
- id: internal UUID primary key
- project_id: owning project
- original_text: original report text, preserved without replacement
- source_filename: original uploaded filename
- source_format: CSV or XLSX
- source_row: source row or record reference when applicable
- imported_at: import timestamp

Specified but not implemented: `reported_project_id`, the project
identifier the report supplied, optional and stored exactly as read. It is
an observation, not an instruction, and the importer never derives an
origin state from it. See "Origin evidence representation and persistence"
in section 5.

The original text is the evidence used to derive progress events.
Normalization and extraction must not destroy or replace that evidence.

### 3.4 ProgressEvent

Represents a structured statement extracted from a progress report.

Initial fields:
- id: internal UUID primary key
- report_id: originating report
- event_text: relevant statement retained from the source
- normalized_text: optional normalized text used for matching
- reported_activity_id: optional activity identifier explicitly present
  in the report
- reported_status: optional extracted status
- reported_progress: optional reported progress percentage
- reported_date: optional date associated with the statement
- extraction_metadata: optional extraction details

Missing values remain unknown. The system must not invent dates,
percentages, completion claims, or activity identifiers.

Reported values are observations, not approved schedule changes.

### 3.5 MatchResult

Represents the explainable ranking of a candidate activity for an event.

Initial fields:
- id: internal UUID primary key
- event_id: evaluated progress event
- activity_id: candidate planned activity
- fuzzy_score: normalized RapidFuzz similarity score, from 0 to 1
- tfidf_score: normalized TF-IDF cosine similarity score, from 0 to 1
- combined_score: configured combined ranking score, from 0 to 1
- explanation: human-readable evidence for the ranking
- rank: candidate's position for the event
- matcher_version: identifier for the matching configuration

Scores are ranking evidence, not calibrated probabilities of correctness.
The initial combination weights and review thresholds must be configurable
and evaluated on a held-out synthetic test set before being finalized.

Candidate results must preserve the distinction between a strong unique
match and multiple competing plausible matches.

Stored candidate ordering:

- Candidates are ordered by `combined_score` descending, then `tfidf_score`
  descending, then `fuzzy_score` descending, then `external_id` ascending,
  then `id` ascending. That order is total, so ranking is deterministic.
- The stored list is an order-preserving subsequence of that fully ordered
  scored set. It is not a contiguous prefix of it: candidates may be absent
  because of the stored-candidate limit or candidate-floor pruning.
- `rank` is the position within the stored list, not the position among all
  scored candidates. Ranks are contiguous from 1. Each explanation states
  the candidate's position among all scored candidates, so a rank cannot be
  mistaken for an overall standing.
- Rank 1 is the highest-scoring eligible candidate whenever any exists. The
  single exception is an insufficient-text event, where no text ranking is
  computed at all.
- Candidate-floor pruning applies to ranks 2 and below only.
- The top score and the margin to the next candidate are computed over the
  full scored set, never over the stored list, so pruning can neither
  conceal nor manufacture ambiguity.
- Where exactly one eligible candidate is scored there is no next candidate,
  so the margin equals that candidate's combined score, and the absence of a
  competitor is stated in its explanation. The margin is not unavailable in
  this case: a sole candidate is unambiguous by definition, rather than
  ambiguous for want of a comparison. A sole candidate therefore cannot be
  reported as ambiguous while the accept floor is at or above the configured
  margin, which holds for every configuration in the development search
  grid.

Identifier evidence:

- An activity whose `external_id` equals the event's reported activity
  identifier is stored when it is not already present. It is stored for
  transparency only: it never reorders candidates and never affects top-1
  selection, the top score, or the margin.
- A stored score of zero in an insufficient-text row means that no
  similarity was computed. It does not mean that similarity was computed and
  found to be zero. In that case the top score and the margin are reported
  as unavailable, never as zero, and routing must not treat those zeros as
  measured similarity. This distinction lives in the row's explanation,
  which a consumer of the stored scores must therefore read.

### 3.6 ReviewDecision

Represents a human decision about a progress event and its proposed match.

Initial fields:
- id: internal UUID primary key
- event_id: reviewed progress event
- selected_activity_id: activity selected by the reviewer, if any
- decision: approved, rejected, or needs_clarification
- reviewer: reviewer identifier
- comment: optional explanation
- decided_at: decision timestamp
- regression_acknowledgements: optional structured authorisation of one
  or more regressions, present only on an approval that needs it; see
  "Regression requires a structured acknowledgement" in section 7.
  Specified 2026-12-14, not implemented

A decision must refer to a valid event and, where applicable, an activity
belonging to the same project. Rejected or unresolved events must not
mutate approved schedule data.

A `ReviewDecision` is about an event and its proposed match. A project
origin assertion is a different record with a different subject and must
not be stored here. See "Origin review interaction" in section 5.

### 3.7 AuditRecord

Records review decisions and changes to approved project data.

Initial fields:
- id: internal UUID primary key
- project_id: affected project
- event_id: related progress event, when applicable
- decision_id: related review decision, when applicable
- action: action performed
- entity_type: affected entity type
- entity_id: affected entity identifier
- before_state: previous values for changed fields, when applicable
- after_state: resulting values for changed fields, when applicable
- actor: responsible reviewer or system operation
- created_at: audit timestamp

The audit record for an approved update and the corresponding database
mutation must commit in the same transaction. If either fails, both must
roll back. Audit history must not be silently rewritten by ordinary
application operations.

### 3.8 MatchingRun

**Specified 2026-12-15, not implemented.** Records what one matching run
decided for one event, so that the outcome of the run survives any later
change to the schedule.

Initial fields:
- id: internal UUID primary key
- event_id: the matched progress event
- matcher_version: the configuration the run used
- sequence: position among the runs for this event and version, from 1
- outcome: one of the seven routing outcomes
- reasons: every applicable routing reason, as a list of strings
- top_score: the leading candidate's combined score, or none
- margin: the margin to the next candidate, or none
- eligible_count: the planned activities offered for scoring
- stored_count: the number of match results the run stored
- created_at: run timestamp

The record is append-only. An unavailable score is stored as none and is
never stored as zero: `top_score` and `margin` are none exactly when the
outcome is `no_candidates` or `insufficient_text`, and `no_candidates` and
`insufficient_text` remain distinct outcomes. At most one run per event and
version has a `stored_count` above zero.

A run that stores match results is the **settled** run for its event and
version: the stored results are that run's candidates. Nothing rewrites a
run when the schedule changes, and routing is never recomputed to stand in
for a stored outcome.

## 4. Initial import contract

### Planned activity CSV/XLSX

Required columns:
- external_id
- name

Optional columns:
- description
- planned_start
- planned_finish
- planned_progress

Specified but not implemented: an optional `project_id` column, used only
to verify that the file matches the target project. The importer never
creates a project and never sets or changes a project's identifier. See
"Project external identifier" in section 5.

Rules:
- Validate required columns, row values, date formats, and percentages.
- Progress percentages must be between 0 and 100, inclusive.
- Detect duplicate external IDs within a project.
- Report invalid rows clearly; do not silently discard them.
- Preserve source filename and row references for traceability.

- Define explicit import/update behavior before implementing imports that
  modify existing activities.

### Planned activity import and update policy

- **No implicit overwrites:** Importing a planned activity must not silently overwrite an existing activity in the same project.
- **Existing activity conflict:** If an uploaded row's `external_id` already exists in the target project, report the row as a conflict and leave the existing database record unchanged.
- **Duplicate IDs within the upload:** Flag all rows involved in a duplicate `external_id` conflict. Do not silently select one row.
- **Valid new activities:** Only validated rows whose `external_id` does not already exist in the target project are eligible for insertion.
- **Invalid or conflicting rows:** Report the source row and a clear reason. Do not silently discard rows or partially modify existing activities.
- **Import summary:** Report inserted, invalid, conflicting, and skipped-empty-row counts.
- **Future updates:** Any update to existing activities requires a separately defined, explicit update workflow. It is not part of the initial import behavior.


### Progress report CSV/XLSX

The importer must support a documented text-column mapping rather than
assuming every report uses the same column names.

Required logical input:
- original report text

Optional columns:
- activity identifier
- reported status
- reported progress
- reported date

Rules:
- Preserve the original report text.
- Validate supplied identifiers, dates, statuses, and percentages.
- Missing optional fields are unknown, not zero or false.
- Retain source filename and row references where applicable.
- Reject unsupported formats and malformed inputs with clear errors.

CSV encoding, XLSX sheet selection, empty rows, duplicate records, and
import error reporting must be handled explicitly during implementation.

### Progress report column mapping and import policy

- **Caller-supplied mapping:** The importer is given a column mapping naming
  the source column for each logical field. It does not infer meaning from
  header names.
- **Required text column:** The mapping must name the report text column and
  that column must exist in the file. A missing one is a read error that
  names the available columns.
- **Optional field states:** Each optional field is in one of three states.
  Left at its default, the documented default column name is used if the file
  contains it, and the field is otherwise unmapped. Set to nothing, the
  caller declares that the file does not supply it and the field is unmapped.
  Named explicitly, the column must exist: a name the file does not contain
  is a read error naming the available columns. An explicitly mapped field is
  therefore never silently imported as missing values. The documented default
  column names are `text`, `activity_id`, `status`, `progress`, `date`.
  Specified but not implemented: `project_id`, carrying the reported project
  identifier, as a sixth optional field under the same three states. See
  "Origin evidence representation and persistence" in section 5.
- **Unmapped source columns:** Columns the mapping does not name are ignored
  rather than rejected, because reports carry fields the system does not use.
- **Unmapped fields:** An unmapped optional field is unknown for every row
  and is reported in the import summary. It is never defaulted.
- **Original text preserved:** The report text is stored exactly as read,
  without trimming or normalization. Duplicate detection compares a
  normalized copy only, and that normalization is applied identically to
  uploaded rows and to stored reports.
- **Blank rows:** Only a wholly blank source row is skipped. A row carrying
  content elsewhere but no report text is an invalid row, reported with its
  source row number.
- **Reported status:** Input statuses are mapped to the contract vocabulary
  through the alias table documented in section 7. An unrecognized status is
  reported rather than silently recorded as unknown.
- **Scope:** Importing a report records its text and provenance only. It does
  not extract progress events, match activities, or modify planned
  activities. Validated optional observations are returned to the caller for
  the extraction step rather than persisted by the importer.

### Progress report duplicate detection

A report may legitimately restate a statement, so repeated text is never
treated as proof of a redundant observation and is never silently discarded.
Duplicates are diagnostics, reported alongside the import rather than as
blocking validation errors.

- **Same upload:** Rows whose normalized report text matches another row in
  the same upload are all flagged, including the first. Each flag names a
  deterministic reference occurrence, the lowest source row number in the
  group, so the same upload always produces the same diagnostics.
- **Rows with other errors:** Duplicate detection considers every row with
  nonblank report text, including rows that failed validation for another
  reason. A row with blank text has no text to compare and is not grouped.
- **Existing reports:** Normalized text is also compared against reports
  already stored in the same project. A match is reported as a potential
  duplicate, not as an identical observation, and names the existing record's
  source filename and row where available.
- **Project isolation:** Comparison against stored reports is scoped to the
  target project. Identical text in another project is never flagged.
- **No uniqueness constraint:** Report text carries no database uniqueness
  constraint. Detection is advisory and never prevents an import.
- **Import outcome stated:** Every duplicate flag records whether the row it
  refers to was imported, so a reviewer can tell a flagged-and-stored row
  from a flagged row rejected for an unrelated validation error.

### Progress report import summary

The summary separates blocking outcomes from diagnostics.

- `skipped_empty_count`: wholly blank source rows.
- `invalid_count`: distinct rows not imported because of a blocking
  validation error.
- `inserted_count`: rows persisted.
- These three partition the file: `inserted_count + invalid_count +
  skipped_empty_count` equals the number of source rows read.
- `duplicate_count`: distinct rows carrying a duplicate flag. This count is a
  diagnostic and is independent of the partition above. A flagged row may
  have been imported or rejected, so it may also be counted in
  `inserted_count` or in `invalid_count`.
- Unmapped optional fields are reported alongside the counts.

### Progress event extraction policy

Extraction turns a stored report's preserved text into one or more
structured events. It derives nothing that the source does not state.

- **Scope:** Extraction reads a stored report and writes progress events. It
  does not match activities, rank candidates, approve anything, or modify
  planned activities. The report's `original_text` is never rewritten.
- **Segmentation:** The report text is split on line boundaries, and a
  leading list marker on a line is treated as formatting rather than
  evidence. Segmentation is deterministic: the same text always yields the
  same events in the same order. A single-line report yields exactly one
  event.
- **Recognized list markers:** Only these are removed, and only at the start
  of a line, followed by whitespace or the end of the line:
  - bullet markers `-`, `*` and `•`
  - numeric list markers in the forms `1.`, `2)` and `(3)`

  A marker is recognized only in those exact forms, so a statement opening
  with a negative number, a decimal or a year keeps its text intact.
- **Lettered markers are not stripped:** Forms such as `A)`, `a.` and `I.`
  are left in place in v1.0. They are indistinguishable from legitimate
  source text such as an initial or a reference, and removing them could
  destroy evidence. Recognizing them requires a separately defined rule.
- **Blank segments:** A line with no content after its list marker and
  surrounding whitespace is removed and counted, not stored as an event.
- **Evidence retained:** Each event stores the statement as it appears in the
  source, and its extraction metadata records the segment index and the
  character range it came from, so the exact original text is always
  recoverable from the report.
- **Normalized text:** Normalized matching text is stored separately from the
  retained statement and never replaces it.
- **No derived values in v1.0:** Reported activity identifiers, statuses,
  progress percentages and dates come only from the explicit columns
  validated at import. Extraction does not parse them out of prose. A field
  with no explicit value remains unknown.
- **Unambiguous attachment only:** Explicit column observations describe the
  report, not a particular statement within it. They are attached to the
  event only when the report yields exactly one event. When a report yields
  several events, attaching them to any one of them would assert something
  the source does not say, so every event's reported fields stay unknown.
  Report-level values are never copied onto several events.
- **Observations recorded either way:** The observations a report supplied
  are recorded in extraction metadata under one key, in the same shape,
  whether or not they were applied. Alongside them, metadata states
  explicitly whether they were applied, withheld or never supplied, and why
  anything was withheld. An event-level value that is unknown because the
  report said nothing is therefore distinguishable from one left unknown
  because a known report-level value could not be assigned safely. Review
  tooling consumes that distinction; defining it here does not imply any
  particular interface.
- **Re-extraction:** A report that already has events is reported as a
  conflict. Its existing events are left unchanged and nothing is inserted,
  because match results and review decisions may already refer to them. Any
  deliberate re-extraction requires a separately defined workflow.
- **Concurrent extraction:** The existing-event check must hold against
  competing extractions of the same report, not only against already
  committed state. Extraction therefore takes a row lock on the report
  before checking, so two concurrent attempts cannot both find no events and
  both insert. The second attempt waits, then observes the committed events
  and reports the ordinary conflict, so the refusal policy is the same
  whether the attempts are sequential or concurrent. Locking is per report
  and must not serialize extraction of other reports.
- **Missing report:** Extracting an unknown report is an error, not an empty
  result.
- **Extraction summary:** Report created-event, skipped-blank-segment and
  conflict counts, whether report-level observations were withheld, and the
  reason for anything not extracted.
- **Observations remain observations:** An extracted event is not an approved
  schedule update, however explicit its reported values.

## 5. Matching and review contract

1. Candidate activities must belong to the same project as the event.
2. RapidFuzz and TF-IDF provide complementary similarity evidence.
3. Candidate rankings must be reproducible for the same inputs and
   matching configuration.
4. The top candidates, scores, and explanations must be available for
   review.
5. Low-confidence or ambiguous matches must be flagged for human review.
6. A missing or invalid candidate must never be treated as a match.
7. Thresholds and score weights must be evaluated using a held-out
   synthetic test set that is not used to tune those settings.
8. Evaluation must report matching quality and relevant error cases,
   including incorrect high-ranked matches and ambiguous cases.
9. A reported activity identifier is evidence, not an instruction. Identifier
    agreement with the leading candidate is recorded and never promotes a
    candidate or relaxes a threshold. An identifier naming an eligible
    activity that is not the leading candidate, and an identifier naming no
    eligible activity in the project, each route the event to human review.
10. Routing yields one primary outcome, chosen by a fixed precedence, and a
    list of every applicable reason. An identifier conflict or a not-found
    identifier remains present in that list even when another outcome takes
    precedence, so identifier evidence can never silently resolve or mask
    conflicting text evidence.
11. Escalation to review is distinct from the requirement for human
    approval. Every applied schedule update requires human approval
    regardless of score, so escalation describes only those events for which
    the system cannot offer a single strong candidate.
12. Observations withheld during extraction are never read when matching.
    Where they were withheld, the event simply supplies no identifier.
13. The exact configuration behind every stored `matcher_version` must
    remain available, so that a stored ranking stays interpretable after the
    defaults change. Configurations are append-only: changing a weight or a
    threshold requires a new version, and routing for a stored result is
    recomputed from the configuration that result names, never from the
    current default.
14. A held-out evaluation that fails its pre-registered criteria is reported
    as a failure with its error cases. It must not be used to adjust weights
    or thresholds, and a repeat run against the same held-out data is not a
    held-out result.
15. Matching establishes which activity within a project a statement
    resembles. It does not establish which project the statement belongs
    to. Those are different problems, and a verified project origin is a
    prerequisite for treating any recommendation as an actionable match.

### Project-origin verification policy

**Decision, recorded 2026-10-30. Design only; not implemented.**

PlanBridge v1.0 retains the existing matcher as a provisional
activity-ranking component. Project-origin verification is a separate
prerequisite for actionable matching. Reports without a verified origin are
held for human confirmation; an explicit origin conflict is flagged and
blocked from strong matching.

This follows the failed development selection round recorded later in this
section, which showed that textual similarity cannot distinguish an
activity in the current project from a semantically similar activity in
another project. The response is a distinct verification stage, not a
change to the similarity algorithm. Ranking within a project and
establishing that a report belongs to that project are different problems;
the matcher solves the first and must not be asked to solve the second.

Origin states and the behaviour each permits:

| State | Meaning | System behaviour |
| --- | --- | --- |
| `verified` | the report is explicitly confirmed to belong to the selected project | candidate matching may proceed |
| `unverified` | no reliable origin evidence is available | held for human confirmation |
| `conflict` | explicit source information identifies another project | strong matching blocked, flagged for review |

Rules:

- **Origin is never inferred from similarity.** It must not be derived from
  textual similarity, activity names, the best-scoring candidate, or any
  other matching output. A matcher that could confirm its own
  preconditions would make the gate meaningless.
- **Two evidence sources in v1.0.** An explicit project identifier carried
  by the imported report, compared against the selected project; and, where
  source metadata supplies none, a reviewer's explicit confirmation that
  the report belongs to the selected project. This is deliberately simpler
  and more defensible than a project-origin classifier, which v1.0 does not
  attempt.
- **Unverified is not a failure.** It is an absence of evidence, handled by
  asking a human, exactly as an unavailable score is never read as a
  measured zero elsewhere in this contract.
- **The gate controls progression, not ranking.** `planbridge-matcher-1` is
  unchanged by this decision: its scoring, ranking and thresholds stay as
  they are, it stays provisional, and its output is not
  evaluation-approved. The gate decides whether its recommendations may
  proceed.
- **Separation of responsibilities.** Origin verification establishes which
  project a report belongs to. Matching establishes which activity within
  that project a statement resembles. Neither stage may absorb the other's
  decision.
- **Human approval is unaffected.** A verified origin is a precondition for
  an actionable match, never an authorization for a schedule update. Every
  applied update still requires human approval.

The sections that follow specify this policy in detail, in the order they
were written: how origin evidence is represented and persisted, what the
system does in each state, and what a reviewer is asked and shown. Each was
specified before any code, under this project's existing practice of
documenting policy first. What remains undefined is listed at the end of
each section.

### Origin evidence representation and persistence

**Specified 2026-10-30. Design only; not implemented, and no migration has
been written.**

This section defines how origin evidence is represented and stored. It
does not define what matching, routing or the review interface do with an
origin state; that behaviour is specified separately.

#### Projects need an external identifier

A report's source names a project by a human-facing code, not by an
internal UUID, so there is currently nothing to compare it against:
`Project` carries `id`, `name`, `description` and `created_at` only.

- `Project` gains `external_id`: an optional identifier from the source
  schedule, matching the role `external_id` already plays on
  `PlannedActivity`.
- When set, it is unique across projects under the normalization below. An
  identifier naming two projects verifies neither.
- It is optional, because a project may be created without a source code.
  Where the selected project has no `external_id`, a reported project
  identifier **cannot be compared**. That evidence is unusable, and the
  origin state is `unverified` with the reason recorded. It is never
  `verified`, and never `conflict`: an absent basis for comparison is not
  evidence of disagreement, exactly as an unavailable score is never read
  as a measured zero.

#### The reported identifier is an observation

- `ProgressReport` gains `reported_project_id`: the project identifier the
  report supplied, optional, stored exactly as read without trimming or
  normalization, like `original_text`. Normalization applies only to a
  compared copy.
- It is imported through the existing three-state column mapping, under the
  default column name `project_id`. Unmapped means unknown for every row,
  reported in the import summary, and never defaulted.
- It is an observation, not an instruction, on the same terms as
  `reported_activity_id`: importing it records what the report said and
  decides nothing. The importer never computes or stores an origin state.
- A report imported before this field exists has no reported identifier, so
  it reads as unknown and its state is `unverified`. Existing rows must
  never become silently verified by a migration.

#### Human confirmation is an append-only record

A reviewer's confirmation is durable evidence about who established the
origin and when, so it is persisted rather than recomputed.

A new entity, `OriginAssertion`:

- `id`: internal UUID primary key
- `report_id`: the report whose origin is asserted
- `project_id`: the project it is asserted to belong to, which must be the
  report's own project
- `basis`: `human_confirmation`, asserting the report belongs to that
  project, or `human_rejection`, asserting it does not
- `reviewer`: reviewer identifier
- `comment`: optional explanation
- `created_at`: assertion timestamp
- `sequence`: the assertion's position in the report's assertion history,
  starting at 1
- `supersedes_id`: the assertion this one replaces, where it is a
  correction, and null for a report's first assertion

Rules:

- **One effective assertion per report.** The effective assertion is the
  one with the highest `sequence`, and only it is read when the origin
  state is computed. Earlier assertions are retained as history.
- **Corrections are appended, never overwritten.** A mistaken assertion is
  superseded by a new row, so no assertion is ever updated or deleted. See
  "Origin assertion correction" below.
- **Uniqueness is on `(report_id, sequence)`,** not on `report_id` alone.
  A reader of an earlier draft of this section will find `report_id` named
  as unique; defining the correction workflow replaced that constraint,
  because a report may now hold an assertion history. The invariant that a
  report has one *effective* assertion is unchanged.
- **A sequence is allocated under the report's row lock,** which the
  persistence rules already require before the existing-assertion check.
  The unique constraint on `(report_id, sequence)` is the backstop: two
  concurrent writers cannot both allocate the same position.
- **`supersedes_id` is unique where present.** Two assertions must not both
  claim to supersede the same one, which would put two rows at the same
  point in the chain. It is nullable, so a report's first assertion, which
  supersedes nothing, is unaffected. Like the sequence constraint this is a
  backstop behind the report row lock, not a replacement for it.
- **Append-only.** Assertions are never updated or deleted by ordinary
  application operations, on the same terms as audit history.
- **A human assertion never invents evidence.** It records that a person
  took responsibility for the origin; it does not create source metadata
  and is not represented as though the report had stated the project.

#### Origin state is computed, not stored

No `origin_state` column exists. The state is derived from the immutable
observation, the selected project's identifier and the single assertion, by
the rule below. This follows the existing decision that routing is computed
rather than persisted: a stored state would be a second copy able to drift
from the evidence it summarizes.

Identifiers are **comparable** when the report supplied one and the
selected project has an `external_id`. Where either is missing there is
nothing to compare, which is not the same as a comparison that disagreed.

Evaluated in this order, the first applicable outcome being the state:

1. Comparable identifiers that differ under normalization → `conflict`,
   reason `source_identifier_names_another_project`.
2. Comparable identifiers that match → `verified`, basis
   `source_identifier`.
3. An effective human assertion exists → `verified` with basis
   `human_confirmation`, or `conflict` with reason
   `reviewer_rejected_origin`, according to the assertion's basis.
4. An identifier was supplied but could not be compared, and no effective
   assertion exists → `unverified`, reason
   `project_identifier_not_comparable`.
5. Otherwise → `unverified`, reason `no_origin_evidence`.

Consequences of that order:

- **Comparable source evidence always precedes a human assertion, and a
  source conflict is not overridable in v1.0.** Where the source names
  another project, a human confirmation does not make the report
  `verified`. The conflict stands, and the computed state carries an
  informational indicator that an assertion was made against conflicting
  source evidence. Overriding explicit source metadata requires its own
  defined workflow; v1.0 does not provide one.
- **An uncomparable identifier does not establish origin by itself, but it
  does not block a reviewer either.** A reviewer may confirm or reject the
  origin of such a report, and their assertion decides it. Human
  confirmation therefore works whether or not the report supplied an
  identifier, and in particular it works where the project has no
  `external_id`. An earlier draft of this rule consumed every
  identifier-supplied case before reaching the assertion, which made a
  confirmation ineffective for those reports and contradicted three other
  passages of this document; the order above replaces it.
- **The state is reproducible.** The same evidence always yields the same
  state, and the state of a report is explainable from stored rows alone.
- Every state still requires human approval before any schedule update. A
  `verified` origin is a precondition for an actionable match, never an
  authorization.

#### The assertion-against-conflict indicator

Where step 1 applies and an effective assertion also exists, the computed
state reports that fact alongside the outcome, in the manner routing
already reports reasons beside a primary outcome.

- It is informational only. The state stays `conflict`.
- It is not a separate origin state, and it adds no routing outcome.
- It exists so that a reviewer's assertion against conflicting source
  metadata is visible rather than silently discarded.

#### Normalization for comparison

Identifiers are compared after trimming surrounding whitespace and
case-folding, the same rule the matcher already applies to reported
activity identifiers, applied identically to both sides.

Comparison is performed in application code, not in SQL. PostgreSQL
`lower()` is locale-dependent, so an SQL-side comparison could disagree
with the Python one and make two code paths reach different states from the
same rows. This is the reasoning already recorded for cross-upload
duplicate detection.

#### Audit and transaction behaviour

- Recording a human assertion is a reviewer decision, so it writes one
  audit record with action `origin_confirmed` or `origin_rejected`, whose
  before and after values are the computed origin states either side of the
  assertion.
- The assertion and its audit record commit in one transaction, or both
  roll back, on the same terms as an approved update.

#### Concurrency

Recording an assertion is a read followed by a conditional insert, so it
must be serialized by the database rather than by assumption.

- The report row is locked before the existing-assertion check, so two
  concurrent attempts cannot both find none and both insert. The lock is
  per report and must not serialize other reports.
- The second attempt observes the committed assertion and reports that the
  origin was already asserted, rather than inserting a second one.
- The uniqueness constraint on `(report_id, sequence)` is the backstop, not
  the mechanism.
- A test for this lock must fail when the lock is removed, and must drive
  more than one connection, as the existing concurrency rules require.

#### Persistence changes required

Three schema changes, in one migration, which will be the first since
`0e8b1dbb8b0e`:

- `projects.external_id`: nullable, preserved as supplied, with
  `projects.external_id_normalized` carrying the normalized copy that
  holds the unique constraint. See "Project external identifier".
- `progress_reports.reported_project_id`: nullable.
- `origin_assertions`: the new table, with its unique constraint on
  `(report_id, sequence)`, a self-referencing foreign key for
  `supersedes_id` which is itself unique where present, and foreign keys to
  the report and the project.

Every addition is nullable or new, so existing rows remain valid and every
already-imported report reads as `unverified`.

#### Not specified here

The correction workflow for a mistaken assertion, how a project acquires an
`external_id` during import, and how the synthetic evaluation generates and
measures origin evidence. Each must be specified before it is implemented,
and the revised evaluation criteria must be pre-registered before any run.
Per-state behaviour and the review interaction are specified immediately
below.

### Origin gate behaviour

**Specified 2026-10-30. Design only; not implemented.**

This section defines what the system does in each origin state. It does not
change the matcher, the routing precedence or any threshold.

#### The gate is a stage, not a routing reason

Origin state is not an input to `route`. Routing stays a pure function of a
scoring result and a matching configuration, with the seven-outcome
precedence unchanged, and the origin gate is a separate stage that decides
whether matching runs at all and whether a routed recommendation may be
acted on.

This keeps the separation the policy requires: origin verification
establishes which project a report belongs to, matching establishes which
activity within that project a statement resembles, and neither stage
absorbs the other's decision. It also means no stored match result changes
meaning, because nothing in the existing routing contract is touched.

#### Matching runs only for a verified origin

| Origin state | Matching | Stored candidates | Gate outcome |
| --- | --- | --- | --- |
| `verified` | runs | as the matching contract already defines | none; the routed outcome stands |
| `unverified` | does not run | none | `origin_unverified` |
| `conflict` | does not run | none | `origin_conflict` |

- **`verified`:** the ordinary path. Matching, ranking, pruning, routing,
  explanations and human review all behave exactly as the rest of this
  document specifies. A `single_strong_candidate` outcome may be acted on,
  subject as always to human approval.
- **`unverified`:** the event is held for origin confirmation. No candidate
  is scored and no match result is stored. The event is routed to origin
  review, not to activity review: what a reviewer is asked is which
  project the report belongs to, not which activity it resembles.
- **`conflict`:** the event is blocked. No candidate is scored and no match
  result is stored. The conflict is flagged for review, naming the
  identifier the report supplied and the selected project's identifier.

**Why candidates are withheld before the origin is known.** Showing a
reviewer a ranked list of activities from the selected project, while
asking them whether the report belongs to that project, invites them to
answer from the similarity of the top candidate. That is precisely the
inference this policy forbids: origin must never be derived from textual
similarity, activity names or the best-scoring candidate. A ranked list
presented at that moment is that inference, made by a human instead of by
the matcher, and it would be recorded as independent human confirmation.
Withholding candidates until the origin is settled is therefore part of the
gate, not an incidental consequence of it.

This is stricter than blocking the strong-match outcome alone. Blocking
only the outcome would still let a conflicted or unconfirmed report display
a ranking, with the same biasing effect and no gain: a report whose origin
is unsettled has no actionable match to show.

#### Progression through the states

- An `unverified` report becomes `verified` when a reviewer records a
  confirmation. Matching then runs by the ordinary path, with no special
  case and nothing to re-interpret, because nothing was stored while the
  report was unverified.
- A `conflict` is terminal in v1.0: a reviewer cannot override explicit
  source metadata, so a conflicted report is never matched. Resolving one
  requires the separately defined correction workflow.
- The gate is evaluated from current evidence each time it is consulted, so
  it is never stale. There is no stored gate decision to reconcile.

#### A project's external identifier is immutable once set

Setting or changing `Project.external_id` changes the computed origin state
of every report in that project: a `verified` report could become
`conflict`, or the reverse. Where match results already exist, that would
silently invalidate them.

Therefore `external_id` is immutable once set. Setting it on a project that
already has reports, or changing an existing value, requires a separately
defined workflow that states what happens to the affected reports and their
stored match results. v1.0 provides no such workflow, so the value is set
when the project is created or not at all.

#### Approval revalidates the origin

Section 10 already requires approval to revalidate the event, the selected
activity and the project association inside the transaction. Origin joins
that list:

- Approval revalidates that the report's origin is `verified` at approval
  time, inside the same transaction, not merely that it was verified when
  the match was computed.
- An origin that is no longer `verified` blocks the approval. No permitted
  update is applied and no audit record claims one was.
- This matters because an origin state is computed from current evidence.
  Although `external_id` is immutable and an assertion is append-only, a
  correction workflow added later must not be able to widen an approval
  path by changing evidence between review and approval.

#### Evaluation implications

The gate is expected to remove the failure the development selection round
exposed, because a cross-project negative would carry either a conflicting
identifier or none, and in neither state is it matched, so it can never be
presented as a strong candidate.

**That expectation must be measured, not assumed.** Specifically:

- A gated system's strong claims arise only from events whose report origin
  is `verified`, so the false-strong-match denominator changes meaning. The
  revised criteria must state every denominator afresh.
- The gate's own error modes become measurable and must be measured: a
  report whose origin is genuinely the selected project but which is held
  as `unverified`, and a report that reaches `verified` while belonging
  elsewhere. The second is the dangerous one, because it restores the
  original failure through a different route.
- An evaluation in which negatives are excluded by the gate before matching
  runs is not evidence that matching improved. It must not be reported as
  an improvement in matching quality.
- The false-strong-match requirement stays at 0.05, and the dataset must
  still contain cross-project negatives. The gate is being tested, not
  excused from the test.

### Origin review interaction

**Specified 2026-10-30. Design only; not implemented.**

This section defines what a reviewer is asked, what they are shown, what
they may do and what is recorded. Defining the interaction does not imply
any particular interface: the same rules bind an API endpoint, a screen or
a command.

#### Two reviews, with different subjects

- **Origin review decides a report.** Its subject is a `ProgressReport`,
  because a report has one origin and one assertion.
- **Activity review decides an event.** Its subject is a `ProgressEvent`
  and its proposed match, as the rest of this document already specifies.

Origin review comes first. Where a report's origin is not `verified`, its
events have no match results, so there is nothing for activity review to
consider.

**An origin assertion is not a `ReviewDecision` and must not be recorded
as one.** The two differ in subject, in vocabulary and in consequence: a
`ReviewDecision` approves, rejects or queries an event's proposed match,
while an assertion states which project a report belongs to. Recording one
as the other would make an origin statement look like a match approval in
the audit trail.

#### No review is needed for a verified source identifier

Where the report supplied an identifier matching the selected project, the
gate is satisfied by the source metadata alone. No reviewer is asked, no
assertion is written, and the report proceeds. A human assertion records
responsibility a human took; it is never written to restate what the
source already said.

#### What the reviewer is shown

For a report awaiting origin review:

- the report's preserved original text;
- its provenance: source filename, format and source row;
- the reported project identifier exactly as read, or an explicit
  statement that the report supplied none;
- the selected project's name and its `external_id`, or an explicit
  statement that it has none;
- the computed origin state and the reason recorded for it;
- for a `conflict`, both identifiers presented side by side.

#### What the reviewer is not shown

No activity-derived evidence of any kind. The origin review must not
display, rank, score or suggest candidate activities, and must not present
the project's activity list as evidence for the origin question.

This follows from the gate's own rule. A ranked or suggested list shown
while asking which project a report belongs to invites the reviewer to
answer from similarity, which is the inference this policy forbids, and
the answer would then be recorded as independent human confirmation. The
restriction binds the interface, not only the matcher: the matcher cannot
be prevented from inferring origin if the interface performs the inference
on its behalf.

A reviewer may of course consult the project's schedule by other means.
The requirement is that the origin review does not offer activity
similarity as the basis for the decision.

#### What the reviewer may do

Exactly three responses:

- **Confirm** that the report belongs to the selected project. Writes an
  assertion with basis `human_confirmation`. The origin becomes `verified`.
- **Reject**, stating that the report does not belong to the selected
  project. Writes an assertion with basis `human_rejection`. The origin
  becomes `conflict`.
- **Decline to decide**, leaving the report as it is. **Writes nothing.**
  The report stays `unverified` and remains in origin review.

Rules:

- **Declining is a first-class response, not a failure.** A reviewer who
  cannot tell must be able to leave the report alone without recording a
  judgement. An absent assertion is an absence of evidence, consistent with
  the rest of this document.
- **Confirming requires an identified reviewer.** An anonymous assertion is
  refused: the record exists to say who took responsibility.
- **A rejection requires a comment.** It blocks the report permanently in
  v1.0, so the reason must be stated. A comment stays optional on a
  confirmation.
- **Confirm is not offered where the source already conflicts.** A report
  whose state is `conflict` from source metadata cannot be confirmed,
  because a human may not override explicit source metadata in v1.0. The
  attempt is refused at the boundary with a clear reason, not silently
  ignored and not recorded as an assertion that had no effect.
- **One assertion per report through this path.** A second confirm or
  reject is refused and reports that the origin was already asserted,
  naming the existing assertion's reviewer and timestamp, so a repeated
  submission is distinguishable from a competing one. Changing a recorded
  assertion is a correction, which is a separate operation with its own
  requirements; the review path never performs one implicitly.
- **Confirmation does not run matching.** It makes the report eligible for
  it. Matching stays a separate operation, on the same terms as importing a
  report not extracting its events.
- **No bulk confirmation in v1.0.** Confirming many reports in one action
  invites rubber-stamping, which would make the assertion record worthless
  precisely where it matters. A file-level assertion, recorded as such on
  every report it covers, is a defensible variant but needs its own
  specification; it is not an extension of this one.

#### What is recorded

- The assertion, as section "Human confirmation is an append-only record"
  defines it: report, project, basis, reviewer, optional comment and
  timestamp.
- One audit record, with action `origin_confirmed` or `origin_rejected`,
  whose actor is the reviewer and whose before and after values are the
  computed origin states either side of the assertion.
- Both commit in one transaction, and the report row is locked before the
  existing-assertion check, as the persistence section requires.
- A declined review writes nothing: no assertion, no audit record and no
  state change.

#### Not specified here

Queue ordering, pagination, filtering and presentation; who is authorized
to review; and notification. None of them changes what is recorded or what
the gate decides.

### Origin assertion correction

**Specified 2026-10-30. Design only; not implemented.**

A reviewer can confirm or reject the wrong report. Because an assertion is
append-only and a rejection is otherwise permanent, there must be a defined
way back that does not rewrite history. This section defines it.

#### A correction supersedes; it never rewrites

- A correction appends a new assertion whose `supersedes_id` names the
  assertion it replaces and whose `sequence` is the next in that report's
  history.
- The superseded assertion is left exactly as recorded. Nothing is updated
  and nothing is deleted, so the record of who asserted what, and when,
  survives the correction.
- Only the effective assertion, the highest `sequence`, is read when the
  origin state is computed. A correction therefore changes the state by
  addition.
- A correction may itself be corrected. The history is a chain, and the
  rule for reading it does not change with its length.

#### What a correction requires

- **An identified reviewer**, as any assertion does.
- **A mandatory reason.** A correction's comment is required, whichever
  basis it records, because a correction says that a recorded human
  judgement was wrong and that claim must be stated rather than inferred.
- **The assertion it supersedes, named explicitly.** A correction naming an
  assertion that is no longer the effective one is **refused as stale**,
  and the refusal names the current effective assertion. This is the same
  discipline the rest of this document applies to a read followed by a
  conditional write: two reviewers correcting at once must not have one
  silently overwrite the other's reasoning.
- **The report's row lock**, taken before the effective assertion is read,
  so the staleness check and the sequence allocation cannot interleave.

#### What a correction cannot do

- **It cannot override source metadata.** The origin state evaluates the
  source identifier before any assertion, so no assertion, corrected or
  not, can make a source-conflicting report `verified`. Where the source
  metadata is itself wrong, the remedy is to correct the report, not its
  assertion. The reported identifier and the original text are preserved
  evidence and are never edited in place; a re-import or source-correction
  workflow is out of scope here and remains undefined.
- **It cannot reverse an applied schedule update.** See below.
- **It cannot delete an assertion.** Withdrawing a confirmation without
  replacing it is recorded as a correction to `human_rejection`, or, where
  the reviewer no longer wishes to assert anything, the report cannot
  return to `unverified` in v1.0: an assertion once made stays on the
  record. A deliberate return to `unverified` would need its own basis
  value and its own justification, and v1.0 does not provide one.

#### Effect on work already done

A mistaken confirmation is the dangerous direction, because the report may
have been matched, reviewed and approved while it was `verified`. The
design already contains most of the answer, which is the reason the origin
state is computed rather than stored.

- **Nothing already recorded is deleted or rewritten.** Match results,
  review decisions and audit records stand. They are evidence of what the
  system did under the evidence it had.
- **Everything not yet applied is blocked immediately and without further
  action.** The gate is evaluated from current evidence, and approval
  revalidates the origin inside its transaction, so the moment the
  correction commits, no pending event of that report can be approved.
  Stored match results remain readable as history but are not actionable,
  because actionability is computed, never stored.
- **An already-applied update is not reversed automatically.** Reversing it
  is a schedule change, and this document forbids autonomous schedule
  changes: only an authorized approval workflow may alter approved data.
  The correction therefore records that those updates rest on withdrawn
  origin evidence and surfaces them for human attention. It never mutates a
  planned activity.
- **The correction states what it affected.** Its result reports the
  report's new origin state, the count of its events, how many had stored
  match results, how many had approved updates applied, and that those
  applied updates were not reversed. A correction that silently left
  applied data in place would be worse than one that refused.

Reversal of an applied update under withdrawn origin evidence is a
deliberate human decision with its own approval workflow, which is not
defined here.

#### Audit and transaction behaviour

- A correction writes one audit record with action
  `origin_assertion_corrected`, whose actor is the correcting reviewer,
  whose before and after values are the computed origin states either side
  of the correction, and which names the superseded assertion.
- The new assertion and its audit record commit in one transaction, or both
  roll back.
- Audit history is never rewritten by a correction. The earlier
  `origin_confirmed` or `origin_rejected` record stands beside the
  correction's own.

#### Not specified here

Who is authorized to correct, as distinct from who may assert; the
reversal workflow for an applied update; and the source-correction or
re-import path for a report whose own metadata is wrong.

### Project external identifier

**Specified 2026-10-30. Design only; not implemented.**

`Project.external_id` is what a report's reported project identifier is
compared against, and it is immutable once set. This section defines how a
project acquires one, and what imports may and may not do with it.

#### It is set when the project is created, or never

- The identifier is supplied explicitly by the caller creating the
  project. It is optional.
- It is **never inferred from the contents of a file.** Reading a project
  identity out of a schedule or a report and adopting it would make the
  system's notion of which project is which depend on the same
  unverified source material the gate exists to check.
- A project created without one cannot acquire one in v1.0, because the
  value is immutable once set and setting it later would change the
  computed origin state of reports already imported. Changing or
  late-setting it requires the separately defined workflow named in
  "A project's external identifier is immutable once set", which v1.0 does
  not provide.

**The operational consequence must be stated plainly.** Where a project has
no `external_id`, no report in it can ever be verified by source metadata:
every reported identifier is uncomparable, so every such report is
`unverified` and reaches `verified` only by human confirmation. A project
that is expected to receive reports carrying project codes should therefore
be created with its identifier. This is a real constraint on deployment,
not an implementation detail, and it follows directly from immutability.

#### Validation at creation

- Blank or whitespace-only is not an identifier: it is rejected, not
  stored as an empty string that would later compare equal to nothing
  meaningful.
- The value is preserved as supplied, so it can be displayed as the source
  writes it.
- It must be unique across projects under the contract's normalization.
  Uniqueness is enforced on a stored normalized copy,
  `external_id_normalized`, computed by the same Python normalization used
  for comparison. A unique index over an SQL-side `lower()` would
  reintroduce the locale dependence this document already rejected for
  duplicate detection, and could disagree with the comparison that decides
  origin states.
- Creating a project is a read followed by a conditional insert, and here
  the unique constraint **is** the mechanism rather than a backstop: there
  is no parent row to lock, so a competing creation is serialized by the
  constraint and reported as a conflict naming the existing project. This
  differs deliberately from an origin assertion, where a report row exists
  to be locked.

#### What the planned-activity importer may do

The planned-activity importer **does not create projects, does not set a
project's identifier and does not change one.** It imports activities into
a project the caller names, as it already does.

It may, however, verify. Where a schedule file carries a project code, the
importer compares it against the target project, through a caller-supplied
mapping on the same three-state terms as the progress-report mapping, under
the documented default column name `project_id`:

- **The file's code disagrees with the target project's identifier:** the
  import is refused as a whole, naming both identifiers. Every row carries
  the same project code, so this is a property of the file rather than of
  a row, and it almost always means a file was imported into the wrong
  project. Refusing the file is safer than reporting several hundred
  invalid rows, and it leaves the project untouched.
- **Rows disagree with each other:** the import is refused, naming the
  distinct values. A schedule file covering several projects is not
  something this importer may silently split.
- **The file's code agrees:** the import proceeds, and the agreement is
  reported as a diagnostic. It is corroboration, not authorization.
- **The target project has no identifier:** the file's value is reported as
  an advisory diagnostic and **is not adopted.** The import proceeds. This
  is the case where adopting it would be most tempting and least
  defensible: it would set project identity from file contents and would
  retroactively change the origin state of reports already imported.
- **The column is unmapped or absent:** nothing is verified and nothing is
  reported beyond the unmapped-field note the import summary already
  carries. Verification is available, not required.

#### Persistence change

In addition to the changes listed in "Persistence changes required":

- `projects.external_id`: nullable, preserved as supplied.
- `projects.external_id_normalized`: nullable, carrying the normalized
  copy, with the unique constraint on it.

Both are nullable, so existing projects remain valid and acquire no
identifier.

#### Not specified here

The project-creation interface itself, including who may create a project;
and the workflow for changing or late-setting an identifier, which stays
undefined and which v1.0 does not provide.

### Evaluating the origin gate

**Specified 2026-10-30. Pre-registered before any run; not implemented.**

This section defines how the synthetic evaluation generates origin
evidence, what it measures, and the revised criteria. It is written before
the generator changes and before any dataset exists, so that the criteria
cannot be fitted to a result.

#### The gate adds no configuration, so there is nothing new to select

The matcher has weights and thresholds, which is why it needed a selection
round. **The gate has none.** It is deterministic logic over source
metadata and a single assertion: given the evidence, exactly one state
follows, and there is no parameter to search.

Three consequences:

- The development search is unchanged in purpose. It searched the same 420
  matching configurations for the first gated round, evaluating them over
  the events the gate admits. **The grid is re-centred for the round the
  2026-11-09 amendment governs; see "The re-centred grid" below.** The
  gate still contributes no configuration of its own.
- The gate's own correctness is a matter of exhaustive unit tests over its
  five-step rule, not of a measured rate on a dataset. A misclassification
  is a bug, not a tuning outcome.
- What the dataset measures about the gate is its **consequence** at system
  level and its **operational cost**, not its accuracy as if it were a
  classifier being trained.

#### Two independent truths

The dataset must carry two truths per report, because the gate and the
matcher answer different questions:

- **Origin truth:** does the report belong to the selected project?
- **Matching truth:** does the event correspond to a planned activity in
  that project?

These are independent, and conflating them is the mistake this section
exists to prevent. A cross-project negative is origin-false. An
off-schedule negative is **origin-true** and matching-false: the report
does belong to the project, the work it describes simply is not a planned
activity. A gate that blocked off-schedule negatives would be malfunctioning,
not helping.

#### A report layer, with one event per report

Origin is a property of a report, so the generator gains a report layer.
Each report carries its provenance, its origin truth and its reported
project identifier.

In v1.0 each generated report yields exactly one event. The simplification
is deliberate: origin is decided per report, so multi-event reports add no
origin evidence, and one event per report keeps the report and event
denominators equal and therefore readable. Its cost is stated: a
single-event report is exactly the case where extraction *does* attach
report-level observations, so the multi-event withheld-observation path
stays covered by unit tests alone, as it is today.

#### Project identifiers in the dataset

- A fixed proportion of projects, **80 per cent**, are generated with an
  `external_id`; the remaining 20 per cent have none. Without that minority
  the `project_identifier_not_comparable` path would never be exercised.
- Project identifiers are drawn from the split's own vocabulary partition,
  and the generator asserts that no normalized project identifier occurs in
  both splits, alongside the existing assertion for activity names.
- A reserved prefix marks a project code that no project holds, mirroring
  the existing reserved prefix for non-existent activity identifiers.

#### Reported project identifier distribution

Fixed before any run, per report, by origin truth. Realized integer counts
are reported, never assumed, as the existing parameters already require.

Reports that **do** belong to the selected project — positives and
off-schedule negatives alike, since both are origin-true:

- 55 per cent name the project's own code.
- 40 per cent name nothing.
- 5 per cent name a different existing project's code, modelling a filing
  or transcription error. These become `conflict` and are **legitimate work
  wrongly blocked**, which is a cost the evaluation must show.

Reports that do **not** belong to the selected project, the cross-project
negatives:

- 50 per cent name the project they actually describe, so the gate sees a
  conflict and blocks them correctly.
- 35 per cent name nothing, so they are held as `unverified` rather than
  blocked on evidence.
- **15 per cent name the selected project's own code** despite describing
  another project's work. This is the dangerous case the gate cannot
  detect, and it is generated on purpose so that it is measured rather than
  assumed away.
- A share of the first group names a code no project holds, recorded as its
  own generator kind for diagnostics. It still computes to `conflict`,
  because it differs from the selected project, so it needs no new state.

#### Human confirmation is not simulated

**The evaluation does not model reviewer behaviour, and must not.** Any
figure for how often a reviewer confirms correctly would be an invention,
not a measurement, and reporting it beside measured quantities would lend
it their credibility.

Therefore:

- An `unverified` report is reported as **held**, counted, and excluded
  from the matching metrics. It is never scored as correct or incorrect.
- Where held reports would change a conclusion, the result is reported as
  an **envelope rather than a point estimate**: the metric computed as if
  no held report were ever confirmed, and as if every held report were
  confirmed correctly. A criterion is met only if it is met across the
  whole envelope. A conclusion that holds only under the optimistic end is
  reported as not established.

#### Gate metrics and their denominators

- **Gate classification exactness:** reports whose computed state equals
  the state their evidence determines, over all reports. Expected to be
  1.0, because the rule is deterministic.
- **False-verified rate:** reports computed `verified` that do not belong
  to the selected project, over all reports computed `verified`. The
  headline consequence metric.
- **Wrongly-blocked rate:** origin-true reports computed `conflict`, over
  all origin-true reports.
- **Hold rate:** reports computed `unverified`, over all reports. The
  operational cost: a gate that holds everything is useless even when it is
  never wrong.
- **Not-comparable rate:** reports whose identifier could not be compared
  because the project has no `external_id`, over reports supplying an
  identifier. Diagnostic.
- Every matching metric already defined is recomputed **over events whose
  report is `verified`**, with every denominator restated. A denominator
  that changed meaning is never compared against a figure from the
  pre-gate run.

#### What is a criterion, and what is only characterization

This distinction is the heart of this section.

The gate is deterministic logic, so the false-verified, wrongly-blocked and
hold rates are determined almost entirely by **the generated distribution**
above, not by the quality of the implementation. A threshold on them would
test the generator, not the system, and passing it would mean only that the
proportions had been chosen conveniently.

They are therefore reported as **characterization**, with their
denominators and their generated proportions stated alongside, and they are
**not** pass/fail criteria. What they establish is the gate's ceiling: the
gate cannot detect a foreign report that carries the selected project's
code, and no threshold on synthetic data changes that. Stating the ceiling
is the honest result; dressing it as a passed criterion would not be.

The criteria below are the things the implementation actually controls.

#### Revised pre-registered criteria

**Superseded for any future round by "Second revision of the criteria and
selection rule" below, which was adopted on 2026-11-09 after the held-out
run under seed `20261104` failed.** The criteria in this subsection are
the ones the first gated round applied, and they are kept as the record of
that round.

A configuration qualifies only if all of:

1. **Gate classification exactness is exactly 1.0.** Any report whose
   computed state differs from the state its evidence determines is a bug
   and fails the run outright.
2. **False-strong-match rate at or below 0.05**, over strong claims among
   verified-origin events, with at least 100 claims as a hard minimum and
   300 as the target, reported with its 95 per cent Wilson interval. The
   limit is unchanged from the original criteria.
3. **Stored-candidate recall at or above 0.90**, over verified-origin
   positives.
4. **Escalation at or below 0.40**, over verified-origin positives.
5. Each of 2 to 4 met **across the whole held-report envelope**, not only
   at its pessimistic end.

The selection rule among qualifying configurations is unchanged: maximize
top-1 accuracy, then lower escalation, lower fuzzy weight, lower accept
floor, lower margin, lower candidate floor.

If no configuration qualifies, the outcome is reported exactly as the
previous round was: no configuration selected, no constraint relaxed, and
no held-out set generated.

#### Second revision of the criteria and selection rule

**Adopted 2026-11-09, before the round it governs. Not yet implemented.**

**This subsection is the sole authoritative statement of the eligibility
criteria and the selection rule**: gates **G1 to G5** and preferences
**P1 to P6**. The selection-constraints and selection-rule bullets under
"Matching configuration and evaluation policy" state the ungated round's
point-estimate constraints and its tie-break, and are retained there,
under a superseded banner, as the record of that round.

**Corrected 2026-11-15.** The Phase A phase table under "Revised protocol"
described what that commit put into force as "the **P1 to P4** preference
order". That was a drafting slip in a summary, not a second rule: six
preferences are tabulated here and in the superseded-bullet table, and
nothing anywhere states four. It is corrected to **P1 to P6**, and the
slip is recorded rather than silently overwritten, because a reader of the
committed history will find the earlier wording. **No preference, no
direction and no threshold is changed by this correction.**

This revision follows a failed held-out run. Two of its three substantive
changes are **stricter** than what they replace, and the third corrects a
bias; none relaxes a limit. Every threshold carried over from the previous
subsection — 0.05, 0.90, 0.40, 100 claims, exactness 1.0 — is unchanged.

**Why it was needed.** Criterion 2 above tested a *point estimate*. A rate
of 0.0401 over 274 claims was never strong evidence of being below 0.05,
and the criterion as written could not say so: the configuration it
admitted then failed the held-out run at 0.0605. The point estimate's own
95 per cent interval had reached 0.0704 on development data, so the
evidence was available and the criterion simply did not read it.

**Eligibility gates.** These are a filter. All five must hold, and each
must hold **at both ends of the human-confirmation envelope**:

| Gate | Requirement |
|---|---|
**G1** | Gate classification exactness is **exactly 1.0** |
**G2** | Strong claims **at or above 100** — a hard minimum |
**G3** | False-strong-match rate: the **95 per cent upper confidence bound at or below 0.05** |
**G4** | Stored-candidate recall **at or above 0.90**, over verified-origin positives |
**G5** | Escalation **at or below 0.40**, over verified-origin positives |

G3 replaces the point-estimate test. The point estimate is still
reported, next to the bound and the claim denominator.

**Optimization preferences.** These order the eligible set and nothing
else. Applied in sequence:

| Preference | Direction |
|---|---|
**P1** | Top-1 accuracy — **higher** |
**P2** | Escalation over positives — **lower** |
**P3** | Fuzzy weight — **lower** |
**P4** | Accept floor — **higher** |
**P5** | Margin — **lower** |
**P6** | Candidate floor — **lower** |

**P4's direction is reversed** from the superseded rule, which preferred a
*lower* accept floor. The reversal is not a preference about
conservatism for its own sake; it corrects a demonstrated defect. Top-1
accuracy is **invariant** to the accept floor, because it is read from the
full scored set rather than from a threshold comparison, and escalation
ties across much of the floor range. P4 is therefore frequently the
deciding key, and in its old direction it selected the least conservative
configuration that still passed. Where two configurations are
statistically indistinguishable, the rule now prefers the one that claims
less.

**Gates and preferences are computed in that order, and reported
separately.** Eligibility is determined for every configuration first,
with each configuration's failed gates recorded; only then is the eligible
set ordered. A preference can therefore never reach a configuration that
failed a gate, and a run whose eligible set is empty reports **no
selection**, exactly as the ungated round did.

**Claim volume.** The 100-claim minimum in G2 is **hard**. The figure of
**300 claims is aspirational**: it is reported at both ends with
"target met" or "target unmet" stated, and it is **not** a gate. Two
reasons. It is unreachable at the pessimistic end at the dataset sizes
this document fixes — a development run produced 266 claims at an accept
floor of 0.80 from 405 admitted events — so binding it would make every
configuration ineligible for a reason that is a measurement artifact
rather than a safety property. And G3 already does the work: thin claim
volume widens the interval, and a wide interval fails the upper bound on
its own.

**G3 is not weakened if it proves unsatisfiable.** If no configuration can
reach an upper bound at or below 0.05 at achievable claim volumes, the
permitted responses are a larger split, pre-registered, or an accepted and
documented limitation with no configuration selected. Lowering the bound,
widening the interval's nominal coverage, or reverting to the point
estimate are not permitted responses.

#### The interval method, and the design-effect safeguard

The interval in G3 is fully specified here so that a run cannot choose a
method after seeing a result.

**Primary method: the 95 per cent Wilson score interval** on the
claim-level count, as "Evaluation metrics and their denominators" already
defines it, with the quantile fixed at 1.959963984540054.

It is the primary method because clustering was looked for and not found,
and because it is the **more conservative** of the two methods
considered. On the development split the false strong claims fell in
distinct projects — eleven claims in eleven different projects, none with
two — the estimated intraclass correlation was at most 0.0031 and the
estimated design effect between 1.00 and 1.03. A project-level cluster
bootstrap produced a **narrower** interval than Wilson at every accept
floor examined. Wilson is also deterministic, which a pre-registered gate
requires, and it handles a zero-error run natively.

**Diagnostic reported every run:** claims per project, and the estimated
design effect. Both the intraclass correlation and the design effect are
computed **only** by the estimator set out in "ICC and the design effect,
stated mathematically" below, which uses the unequal-size corrected
cluster size *m₀*. That definition is the single authoritative one: no
other formula for either quantity appears in this document, and in
particular the design effect is **not** computed from a plain mean cluster
size, which overstates the effective size when claim counts per project
differ.

**The safeguard, in three parts.** Clustering is mechanistically possible
even though it was not observed: activity names are drawn from a shared
pool, so a project that happens to hold two near-identical names is
error-prone for every report touching that element, which is a
project-level property. The safeguard is therefore pre-registered rather
than chosen later, and it is stated as three separate rules so that
nothing about it is left to a run's discretion:

> 1. **Wilson is the default interval.** G3 is read from the Wilson upper
>    bound in every run.
> 2. **The project-level cluster bootstrap is computed every run, as a
>    diagnostic**, and reported alongside Wilson whatever the design
>    effect turns out to be. It is always computed, so the decision to
>    compute it can never depend on a result.
> 3. **Where the estimated design effect exceeds 1.5, the larger of the
>    two upper bounds governs G3.** Below that threshold the bootstrap
>    remains a reported diagnostic and does not govern.

**The rule is "larger bound", never "whichever passes."** Reading the
bound that admits a configuration would make the safeguard a loophole, and
it is written as a maximum for that reason. The larger bound is used even
where the Wilson bound passes and the cluster bound does not, and
regardless of which method the run's author might prefer. Equally, below
the 1.5 threshold a *narrower* bootstrap bound never displaces Wilson:
the safeguard can only ever tighten the gate, never loosen it.

Phrased plainly, so that no summary of this document can soften it: a
cluster-aware interval is **not adopted as the criterion**. Wilson is the
criterion. The bootstrap is a diagnostic that becomes binding only when
the clustering it diagnoses actually appears, and then only in the
direction that makes G3 harder to pass.

**The cluster bootstrap is fully specified**, so that it is deterministic
and reproducible:

| Parameter | Value |
|---|---|
Resampling unit | the **project** — every claim belonging to a resampled project is included, and projects are drawn with replacement |
Number of units per replicate | the **full project count** of the split, including projects with no claims |
Statistic | the **ratio estimator**: total false claims over total claims, across the resampled projects |
Replicates | **4000** |
Interval method | **percentile**, at the 2.5th and 97.5th percentiles |
Percentile estimator | **linear interpolation between the two nearest order statistics** — NumPy's `method="linear"`, equivalently Hyndman and Fan type 7. Fixed here because NumPy offers thirteen estimators and a later default change must not move an interval |
Replicate ordering | the interval is computed from the **sorted** replicate statistics, so it does not depend on draw order |
Bootstrap seed | **20261109** — see "A newly registered bootstrap parameter" below |
Random number generator | **NumPy `numpy.random.default_rng`**, bit generator **PCG64** |
NumPy version | **exactly the version pinned in `backend/requirements.txt`** (2.5.4 at adoption) — see "Version enforcement" below |
Degenerate replicates | a replicate whose resampled projects contain no claims at all is discarded and redrawn, and the number of redraws is reported |

**A newly registered bootstrap parameter.** The value `20261109` is a
**new parameter registered by this amendment**. It is *not* a dataset
seed, it is not one of the seeds listed under "Dataset sizes, seeds and
leakage", and it is unrelated to the unchosen development and held-out
seeds **D** and **H**. It seeds only the resampling of projects inside the
diagnostic interval; it never influences which data is generated, and
changing it could change an interval's third decimal place but no row of
any split. It is recorded here, in the contract, because a reproducible
interval needs its seed fixed in advance as much as a reproducible dataset
does.

**Reproducibility requires the generator as well as the seed.** A seed
alone does not determine a stream: the same integer yields different draws
under different generators, and NumPy's legacy `RandomState` and modern
`default_rng` differ. The rows above therefore fix the generator family,
the bit generator, the percentile estimator and the library version.

**Version enforcement.** Every run records the NumPy version it used.

> A run executed under **any NumPy version other than the one pinned in
> `backend/requirements.txt`** is classified as **non-reproducible** and
> is **ineligible for configuration selection** until the discrepancy is
> resolved — either by running under the pinned version or by
> pre-registering a new pinned version and re-running.

A version mismatch is therefore not a caveat attached to an otherwise
usable result. It disqualifies the run from selecting anything, in the
same way an unassessable claim volume does. Nothing in this clause
authorizes changing the pin: `backend/requirements.txt` is a complete
freeze and is altered only by its own deliberate decision.

**ICC and the design effect, stated mathematically.** Let the clusters be
the projects with **at least one strong claim**; projects with no claims
contribute no information to the correlation and are excluded from the
estimator, though they are still resampled by the bootstrap. For cluster
*i* of *k*:

- *n_i* — strong claims in cluster *i*; *N* = Σ *n_i*;
- *y_i* — false strong claims in cluster *i*;
- *p̂_i* = *y_i* / *n_i*, and the pooled rate *p̂* = Σ *y_i* / *N*.

Then:

| Quantity | Definition | Degrees of freedom |
|---|---|---|
Between-cluster mean square | **MSB** = ( Σ *n_i* ( *p̂_i* − *p̂* )² ) / ( *k* − 1 ) | *k* − 1 |
Within-cluster mean square | **MSW** = ( Σ *n_i* *p̂_i* ( 1 − *p̂_i* ) ) / ( *N* − *k* ) | *N* − *k* |
Unequal-size corrected cluster size | **m₀** = ( *N* − ( Σ *n_i*² ) / *N* ) / ( *k* − 1 ) | — |
Intraclass correlation | **ICC** = max( 0, ( MSB − MSW ) / ( MSB + ( m₀ − 1 ) × MSW ) ) | — |
Design effect | **deff** = 1 + ( m₀ − 1 ) × ICC | — |

- **Unequal cluster sizes** are handled by *m₀* rather than by a plain
  mean cluster size. Claim counts per project differ substantially — 6 to
  18 on the first gated development split — and the plain mean overstates
  the effective size when they do.
- **Projects with zero claims** are excluded from *k*, *N* and every sum
  above. They remain in the bootstrap's resampling universe, because a
  claim-free project is a possible draw.
- **Negative ICC is truncated to zero**, as the `max(0, ·)` shows. A
  negative estimate means less within-cluster similarity than chance and
  carries no information that would widen an interval.
- **Degenerate cases.** Where *k* < 2 the between-cluster mean square is
  undefined and the ICC is **unavailable**, not zero; the design effect is
  then reported as unavailable and the safeguard's 1.5 trigger cannot
  fire, which is reported explicitly rather than read as "below 1.5".
  Where *N* = *k*, the within-cluster mean square is undefined and the
  same applies.

**The trigger threshold stays at 1.5**, unchanged by this specification.

**A note on previously quoted figures.** The intraclass correlation of at
most 0.0031 and the design effect of 1.00 to 1.03 quoted earlier in this
section were computed, before this estimator was specified, with a
simplified within-cluster term that used the pooled rate rather than the
per-cluster sum above. The qualitative finding they support is robust and
does not depend on the estimator: the false strong claims fell in eleven
distinct projects with none holding two, which is dispersion rather than
clustering. The **numeric** ICC and design effect are to be recomputed
under the estimator specified here in the next run, and that run's figures
supersede the quoted ones.

The bootstrap's known limitations are recorded rather than discovered
later: at low error counts many replicates contain no errors, so the lower
bound collapses to zero and the upper tail is unstable; and percentile
cluster bootstraps are weak below roughly thirty clusters, which is close
to the project counts this document fixes. Those limitations are why it is
a safeguard rather than the primary method.

#### Locator agreement as a strong-claim precondition

**Adopted 2026-11-09. Not yet implemented.** This is a change to the
matcher, so it requires a new matcher version. It changes **no score and
no ranking**, and it **introduces no new routing outcome** — but it
**can change which existing outcome an event receives**, by withholding
`single_strong_candidate` and making `low_confidence` applicable instead.
Those are different claims, and the distinction matters: "no new outcome"
is a statement about the vocabulary, while the outcome an individual event
receives does change. See "Resolved: a locator conflict routes to
`low_confidence`" below.

**The rule.**

> A `single_strong_candidate` outcome additionally requires that the
> statement and the leading candidate do **not conflict on a locator**.

A **locator** is a pair of a *kind* and a *value*, both drawn from a
deployment-configured lexicon.

**Locator-bearing, defined at the level of a side.** Specified
2026-11-13, resolving an ambiguity in the extraction rules below:
"accompanying" had no definition once tokens are compared without position
or adjacency.

> After normalization and tokenization, each side — the statement, and the
> leading candidate's activity name — yields a set of canonical locator
> **kinds** and, for each value family, a set of canonical **values**. A
> side is **locator-bearing** if and only if it yields at least one kind
> **and** at least one value.
>
> Where **either side is not locator-bearing, the rule abstains.** No kind
> set and no value family is compared, and no conflict can arise.
>
> The conflict test below is applied only where **both** sides are
> locator-bearing. This is a precondition on when the test runs; the
> test's own definition is unchanged by it.

"Accompanying" is defined at the level of the **side**, not the fragment,
because that is the only level at which it is decidable. Tokens are
compared individually and never by position or adjacency, so which value
accompanies which kind is not determinable, and a fragment-level rule
could not be implemented deterministically by two implementations
agreeing. A side carrying kinds but no values, or values but no kinds, is
a **partial extraction and establishes nothing** — which is the rule this
document already states, applied at the level where it can be applied.

**The cost is recorded here rather than discovered later.** A statement
truncated to a bare kind — `commission balustrade grid` against a
candidate `commission balustrade bay four` — abstains under this rule,
where a reading that admitted bare kinds into the kind-set comparison
would find a conflict. One such case sits among the eleven false strong
claims of the inspected development split, so the stricter reading would
measure higher power. It is **refused** on two grounds. That split is
retired from selection as inspected, so a rule adopted because it catches
a claim visible there would be fitted to inspected data and its power
would be unfalsifiable. And a partial extraction is an uncertainty, which
this rule resolves to abstention in every other case; an exception made
for this one would be the invented conflict the rule may not have.

**The conflict test, stated once and precisely.** Compare the statement
with the leading candidate. Each side yields a set of locator kinds, and,
for each value family, a set of values. Then:

> A **conflict** exists if and only if there is at least one **kind set or
> value family that both sides mention and in which their sets are
> disjoint** — that is, they share no member of it.
>
> Equivalently: compare only what both sides speak about, and conflict on
> any such comparison where they have nothing in common.

In every other case there is no conflict. The test is applied
independently to the kind sets and to each value family, and the overall
verdict is a conflict if any one of those independent comparisons
conflicts.

**Partial overlap is not a conflict, and this is a decision.** Where both
sides mention a family and their value sets **intersect without being
equal**, there is no conflict on that family. The worked example the
decision turns on:

| | Values in one family |
|---|---|
Statement | { A, B } |
Candidate | { A, C } |

The sets share **A**, so they are not disjoint, so **this is not a
conflict** — even though the statement also says B and the candidate also
says C.

The alternative reading, under which any non-identical pair of sets
conflicts, is **rejected** for two reasons. First, it contradicts the
asymmetry this rule is built on: a shared value is positive evidence of
agreement, and the extra values make the comparison *ambiguous about
scope* rather than *contradictory about place*, so abstention is the
required treatment of it. Second, a statement that legitimately spans two
locations — "poured bays one and two" against a schedule activity for bay
one — is ordinary reporting, and manufacturing a conflict there would
withhold a correct strong claim on the basis of the statement covering
more ground than the activity.

The consequence is stated plainly so that no implementation has to infer
it: **a single shared member in a family or kind set is enough to clear
that comparison**, whatever else either side mentions. Conflict requires a
comparison with *nothing* in common.

**A conflict withholds a strong claim. It does not reject the
candidate.** Precisely, and exhaustively:

| The rule does **not** | The rule **does** |
|---|---|
modify any score | withhold the existing `single_strong_candidate` outcome |
remove or exclude any candidate | let the event follow the **existing** escalation behaviour |
reorder or re-rank anything | record that locator evidence conflicted, as a reason and in the explanation |
add a new routing outcome | — |
change the outcome **vocabulary** or its precedence | — |

The candidate keeps its score, its rank and its position in the stored
list. A rule that nudged a score would re-enter the threshold argument
this rule exists to avoid, and a rule that removed the candidate would
destroy the evidence a reviewer needs.

**Reconciling "changes no routing outcome" with "withholds the strong
claim."** The two are consistent in this sense: the rule adds no outcome
to the vocabulary and alters no outcome's definition or precedence. It
changes *which existing outcome a particular event receives*, in exactly
the way an identifier conflict already does — that case, too, withholds
`single_strong_candidate` without having introduced any outcome of its
own.

**The problem this resolves.** The identifier case works because
`identifier_conflict` is itself a member of the outcome precedence, so
withholding the strong claim leaves that outcome applicable. A locator
conflict has no such member. Verified against the current router: for a
leader above the accept floor with an adequate margin and no identifier
blocker, the only precedence member present is
`single_strong_candidate`, and the remaining reasons are informational.
Withholding it with nothing in its place would leave **no applicable
outcome**, which the router treats as an unreachable error.

#### Resolved: a locator conflict routes to `low_confidence`

**Decided 2026-11-09.** Of the three possible resolutions — overload
`low_confidence`, overload `ambiguous`, or add a `locator_conflict`
outcome — the first is adopted. `ambiguous` is semantically wrong, because
ambiguity is a statement about the margin between two candidates. A new
outcome is excluded by the v1.0 constraint against adding one.

**The rule.**

> A locator conflict **blocks an otherwise applicable
> `single_strong_candidate` outcome and makes the existing
> `low_confidence` outcome applicable.** The primary outcome is then
> `low_confidence`, by the unchanged precedence, and **`locator_conflict`
> is recorded as a distinct reason** alongside it.

**What `low_confidence` means in this case, which is not what its name
suggests.** Read here, it means **no defensible strong activity claim can
be made** — *not* that the similarity score is low. A locator-blocked
event may carry a high score; on development data such candidates scored
up to 0.915. The score is not reinterpreted, reduced or doubted. What is
withheld is the system's willingness to present one candidate as *the*
match when the locator evidence contradicts it.

This overloading is the cost of the resolution and is recorded plainly:
`low_confidence` now carries two distinguishable situations, a leader
below the accept floor and a leader blocked by locator evidence. **The
reason is what distinguishes them**, and both must be distinguishable
wherever the outcome is read:

| Situation | Primary outcome | Reason recorded |
|---|---|---|
Leader below the accept floor | `low_confidence` | the ordinary score-based case; no locator reason |
Leader blocked by locator evidence | `low_confidence` | **`locator_conflict`** |

A consumer that needs the score-based meaning alone must therefore read
the reason list, exactly as a consumer of a stored match result already
has to read the explanation to tell an identifier-only row's zero from a
measured zero.

**What is preserved**, restating the constraints this resolution operates
under:

- The candidate keeps its **score, its rank, its position in the stored
  list, and its availability to the reviewer**. It is not removed, not
  rejected and not reordered.
- Only the **existing escalation behaviour** applies: `low_confidence` is
  already an escalating outcome, so the event escalates by the ordinary
  path with nothing added.
- Only the **existing outcome vocabulary** is used. `locator_conflict` is
  a **reason, never an outcome**: it is not added to the outcome
  precedence, and no new routing path exists.
- No `no_match` outcome, and no other new outcome, is introduced in v1.0.

**Interaction with higher-precedence outcomes is unchanged.** Where
`no_candidates`, `insufficient_text`, `identifier_conflict` or
`identifier_not_found` also applies, that outcome still takes precedence
over `low_confidence`, since it sits above it in the unchanged order. A
locator conflict never displaces a higher-precedence outcome, and the
`locator_conflict` reason survives in the reason list in that case, in the
same way an identifier reason survives being outranked.

#### Code changes this resolution requires

Documented here rather than implemented, because the current router cannot
express the resolution as written. Two changes are needed, and neither
alters an outcome, a threshold or the precedence:

1. **`locator_conflict` must be addable to the reason list.** The router
   builds its reasons as `tuple(name for name in REASON_ORDER if name in
   applicable)`, and `REASON_ORDER` is exactly the outcome precedence
   followed by the informational reasons. A reason absent from both is
   **silently dropped**. Verified: `'locator_conflict' in REASON_ORDER` is
   `False` today, so recording it would require extending the reason
   ordering.

   It must **not** simply be appended to `INFORMATIONAL_REASONS`. That
   tuple is documented as reasons describing identifier evidence that are
   never an outcome, and the router uses membership in it as a test on the
   identifier state. A locator conflict is neither identifier evidence nor
   informational — it **blocks** an outcome. It is therefore the first
   *blocking reason that is not itself an outcome*, and the reason
   vocabulary needs a third category to hold it, distinct from both
   outcomes and informational reasons.

2. **The locator verdict must reach the router.** `route` takes a scoring
   result and a configuration, and neither carries any locator
   information today. The verdict for the leading candidate must be
   computed where the text and the candidate are both available — the
   assembly path — and carried on the scoring result, or else passed to
   `route` explicitly. Whichever shape is chosen, the router must remain
   a pure function of its inputs, and the lexicon must stay configuration
   loaded outside it.

**The locator rule is not implementable until both changes are made**,
and they are specified here so that the decision precedes the code rather
than being taken inside it.

#### How G3 and G5 account for these events

Locator-blocked events must not vanish from the measurement. Stated
explicitly for each affected criterion:

- **G5, escalation over positives.** A blocked positive receives
  `low_confidence`, which is an escalating outcome, so it **counts in the
  escalation numerator** and remains in the positive denominator. It is
  not excluded from either. The rule therefore shows up as a *higher*
  escalation rate, which is the honest cost of withholding a claim.
- **G3, the false-strong-match rate.** Its denominator is the set of
  strong claims. A blocked event is **no longer a strong claim**, so it
  leaves that denominator — not by exclusion but because it is genuinely
  no longer a claim about anything. That movement must be **visible, not
  silent**: the locator conflict rate reports exactly how many events left
  the denominator, over the evaluated population, which is why that figure
  is required separately.
- **The consequence runs both ways, and is recorded.** Removing claims
  shrinks G3's denominator, and a smaller denominator **widens** the
  Wilson interval. The locator rule can therefore make G3 harder to pass
  in interval terms even while it lowers the point estimate. A run must
  not present the point-estimate improvement without the interval
  alongside it.
- **Unaffected metrics.** Top-1 accuracy and stored-candidate recall are
  computed from the scored set and the stored list, not from the outcome,
  so a locator conflict changes neither. No metric definition in
  "Evaluation metrics and their denominators" is modified by this
  resolution; the metrics follow the outcome, and only the outcome moves.

**Extraction is order-insensitive and typographically tolerant.** Both
properties are load-bearing rather than refinements. A positional,
exact-match variant was measured against the order-insensitive,
typo-tolerant one on development data: it caught two fewer false claims
and wrongly withheld **28 of 263** true claims, because reordered text
breaks adjacency and because abbreviations and single-character typos read
as conflicting values.

**Deterministic extraction rules.** Fixed here so that two
implementations cannot disagree:

| Step | Rule |
|---|---|
Normalization | the matcher's existing `matching_text` normalization is **not** reused; locator extraction lowercases, replaces hyphens and underscores with single spaces, strips other punctuation, and collapses whitespace runs. Stated separately because the matcher's normalization may change under its own version and this rule must not move with it |
Case | compared case-insensitively, after lowercasing |
Tokenization | split on whitespace, after normalization; tokens are compared individually, never by position or adjacency |
Locator-bearing | a side participates in the comparison only where it yields at least one canonical kind **and** at least one canonical value; where either side does not, the rule **abstains**. See "Locator-bearing, defined at the level of a side" above |
Edit distance | **Levenshtein** distance, as provided by the pinned RapidFuzz version |
Maximum edit distance | **1**, and only for tokens of **4 characters or more**; shorter tokens must match exactly. **Asymmetric**: a near-miss resolves only where the canonical term is strictly **longer** than the token. See "The edit-distance step is asymmetric" below |
Abbreviation matching | prefix match where the shorter token is a prefix of the longer and is at least **4 characters** long |
Canonical kinds and families | supplied by the **versioned deployment lexicon**: a set of locator kinds, and a set of named value families each listing its member values. **Kinds and value families are independent dimensions: any kind may co-occur with any family, and no kind-to-family mapping acts as an extraction filter.** The lexicon's contents are configuration, not contract |
Alias resolution | each alias maps to exactly one canonical kind or one canonical value, through the versioned alias table, applied before comparison |

**Resolution order**, applied in this sequence and stopping at the first
that matches: exact token match; alias-table lookup; prefix match;
edit-distance match. Fixing the order matters because an alias and a
near-miss could otherwise resolve differently depending on which was tried
first.

#### The edit-distance step is asymmetric

**Amended 2026-11-14, before the round it governs, after measurement on
the frozen lexicon.** The edit-distance step resolves a token to a
canonical term only where that term is **strictly longer** than the token.
An equal-length near-miss resolves to nothing.

> Formally: a token *t* resolves to a canonical term *c* by edit distance
> only if `len(c) > len(t)`, `len(t) >= 4`, and the Levenshtein distance
> between them is at most 1.

**Why the amendment was needed.** The symmetric rule produced a measured
defect. Of the 125 distinct non-locator tokens in the synthetic
generator's vocabulary, exactly two resolve to a frozen canonical value
under a symmetric edit distance, and both are generated **actions**:

| Token | Resolved to | Family |
|---|---|---|
`pour` | `four` | ordinal |
`test` | `west` | compass |

Both are 4 characters, as are their targets. They are 2 of the 10
generated actions, so roughly a fifth of generated statements and activity
names carried a spurious locator value.

**The consequence, measured rather than supposed.** A spurious value makes
a comparison **intersect** that should have been disjoint, so the rule
cleared pairs it exists to catch:

| Statement | Leading candidate | Symmetric | Asymmetric |
|---|---|---|---|
`pour handrail bay one` | `install handrail bay four` | agreement | **conflict** |
`test duct zone north` | `inspect duct zone west` | agreement | **conflict** |

**This amendment is stricter in the direction that matters and looser in
none.** It removes resolutions, so it can only ever reduce the set of
extracted values. A smaller value set can make a comparison disjoint that
previously intersected, which turns a missed conflict into a caught one;
it cannot turn a caught conflict into a missed one, and it cannot
manufacture a conflict where neither side carried a locator.

**What it costs, stated plainly.** An equal-length substitution typo no
longer resolves — `alpba` against `alpha` abstains where it previously
matched. The cost is bounded for the generated data and unbounded in
principle for real text:

- The generator's `TYPO` transformation **deletes** a character and
  `ABBREVIATE` **truncates**, so every variant either produces is strictly
  shorter than its canonical term and still resolves. `alph`, `brav`,
  `char`, `delt`, `thre`, `nort` and `gree` are unaffected.
- On real text a transposition or a substitution of equal length — a
  plausible typing error — will now abstain. That is the safe direction:
  abstention withholds a claim, which costs review workload, where the
  defect it replaces produced a false agreement.

**Three alternatives were considered and refused.** A stop list of
non-locator words is the stop-word mechanism this document prohibits.
Raising the minimum token length from 4 to 5 would disable typo tolerance
altogether, because `ABBREVIATE` truncates to exactly 4 characters.
Restricting a value by the kind present on the same side is the
kind-to-family filter this document prohibits.

**Prefix matching is unchanged** and remains bidirectional under its own
rule, because neither measured collision arises through it: neither `pour`
and `four` nor `test` and `west` is a prefix of the other.

**Ambiguity always resolves to abstention.** Every case below abstains
rather than inventing a conflict:

| Case | Behaviour |
|---|---|
An alias maps to more than one canonical kind or value — an **alias collision** | **abstain**, and report the collision as a lexicon defect |
A token matches two value families | **abstain** |
A token matches a value within a family by edit distance but a different value exactly | the **exact** match wins, by the resolution order |
A side yields kinds but no values, or values but no kinds | the side is **not locator-bearing**, so the rule **abstains**: a partial extraction establishes nothing. Decided at the level of the side, never the fragment — see "Locator-bearing, defined at the level of a side" |
A kind and a value a deployment would not normally pair — `block one`, `bay red` | **extracted normally**; pairing is unrestricted, and expected pairings are documentation and a lexicon-defect diagnostic only, never a filter |
Any token or phrase the lexicon does not recognize | **ignored**, never treated as a locator |
Extraction yields nothing comparable on either side | **abstain** |
Multiple locators on one side | all are extracted; the conflict test is applied independently to the kind sets and to each value family, and conflicts only where a comparison both sides make is **disjoint** |
Partial overlap in a family — statement { A, B } against candidate { A, C } | **no conflict**: the sets share A, so the comparison is not disjoint. Extra values on either side make the comparison ambiguous about scope, not contradictory about place |
The two sides extract **conflicting** readings of the same text — a kind present with two different values | **abstain**, because the statement's own locator is then indeterminate |

**Unrestricted pairing between kinds and value families.** Specified
2026-11-13, resolving a question the lexicon's definition left open.

> A locator **kind** and a value **family** are independent dimensions of
> the lexicon. Any kind may co-occur with any family, and **no
> kind-to-family mapping acts as an extraction filter**: no token is
> discarded because the pairing it would imply is implausible.
>
> A lexicon **may record** the pairings a deployment expects, as
> documentation and as a lexicon-defect diagnostic, in the way an alias
> collision is already reported as a defect. A recorded pairing is
> **never** consulted during extraction and **adds no abstention case** to
> the table above.

Three reasons, recorded so the decision can be reviewed on its own terms.
The conflict test compares kind sets and value families
**independently**, so a pairing matrix has no role in the test as written
and would amount to a second semantics for the rule. A mapping is a second
thing to extend for every new locator scheme, and a scheme whose kinds
were added while its pairings were forgotten would abstain silently rather
than fail visibly — which is the opposite of what the out-of-lexicon
requirement exists to achieve. And on data this generator produces the two
readings are **equivalent**, because every generated locator is already a
coherent pair, so a mapping's entire effect would fall on real text and on
unseen schemes.

**The residual risk is stated rather than designed around.** An ordinal or
colour word appearing incidentally in locator-bearing text can enter a
value family and make a comparison disjoint. A pairing matrix would not
prevent it, because such text may carry a real kind token as well. What
suppresses it is the **locator-bearing** requirement, which admits values
only from a side that also yields a kind. What measures it is the
**true-claim sacrifice** figure, which this document already requires be
reported even when it is zero.

**An invented conflict is the one failure mode this rule may not have.**
Withholding a correct strong claim is a cost paid in review workload;
manufacturing a conflict from a lexicon gap would be the rule producing
false evidence about the schedule. Hence the asymmetry: every uncertainty
abstains.

**No generator knowledge enters the deployment matcher.** The lexicon and
alias table are deployment configuration, loaded by the matcher and
recorded in its version. The matcher contains no synthetic vocabulary, no
list drawn from the evaluation generator, and no branch that behaves
differently on generated input. The requirement that a split include
out-of-lexicon schemes exists precisely so that this separation is
measured rather than asserted.

**Edge cases.** Every uncertain case resolves to *abstain*, so the rule
can only ever withhold a strong claim on positive evidence of
disagreement:

| Case | Behaviour |
|---|---|
Same value family, different values | **conflict** |
No locator on either side, or on one side — including a side yielding kinds but no values, or values but no kinds | **abstain**: such a side is not locator-bearing |
Multiple locators | **conflict** only where some kind set or value family that both sides mention is **disjoint** |
Partial overlap — statement { A, B } against candidate { A, C } in one family | **no conflict**: they share A. One shared member clears that comparison, whatever else either side mentions |
Typographical variation | tolerated before comparison, so it is not a conflict |
Synonyms and aliases | resolved through the configured alias table; an unresolved alias **abstains** |
Different kinds, same value | **conflict** — a bay and a level are different places |
Ambiguous or unrecognized extraction | **abstain** |

Missing or ambiguous evidence is never treated as proof of conflict. This
is the same discipline the origin gate applies to an uncomparable
identifier: an absence of evidence is not a disagreement.

**No ground-truth label is read.** The rule is computed from the
statement's text, the candidate activity's name, and the configured
lexicon — all available at production time. Nothing in it consults a
synthetic truth field, and it behaves identically on real and generated
input.

**The lexicon is frozen and versioned before the development split is
generated.** The lexicon and its alias table carry a version identifier,
are committed before any dataset for the round exists, and are recorded in
the matcher version that uses them. This is required because the rule's
measured performance on the first gated split was partly an artifact: the
lexicon's vocabulary coincided with the generator's own qualifier
vocabulary, which is why it abstained on nothing and sacrificed no true
claim. A lexicon written after seeing a split, or fitted to it, would make
any result unfalsifiable.

**Both splits must include out-of-lexicon locator schemes.** A split
generated for this rule deliberately contains locator schemes the frozen
lexicon does not know — for example chainage, room numbering or drawing
references — so that the rule's abstention behaviour is measured rather
than assumed. A split whose locators are wholly inside the lexicon is not
an adequate test of the rule.

This applies to the **held-out split as well as the development split**.
Four requirements bind both:

1. Each **includes locator schemes outside the frozen deployment
   lexicon**. A held-out split wholly inside the lexicon would measure the
   rule under easier conditions than the development split and would
   overstate it.
2. Both use the **same frozen, versioned lexicon and alias table** — the
   one committed before the development split was generated. The lexicon
   is not revised between the two generations.
3. They **share no locator value assigned to the same locator kind**, as
   "Dataset sizes, seeds and leakage" requires.
4. Each of these is **checked by explicit assertion at generation**, and
   the assertions are reported, not assumed from the vocabulary
   partition.

**The population the rule is measured over.** The rule is a precondition
on one outcome, so it is consulted for exactly one candidate per event:
the leading candidate of an event that **would otherwise receive
`single_strong_candidate`** — one whose leader has cleared the accept
floor and the margin and carries no identifier blocker. That set is named
here the **evaluated population**, and it is the denominator basis for all
three figures.

This is a decision, and it is recorded rather than assumed. The
alternative reading of "all candidates evaluated" — every scored
candidate, at every rank, for every event — is **rejected**, because the
rule never examines ranks 2 and below nor any event that was not otherwise
strong. Under that reading the abstention rate would be dominated by
candidates the rule cannot affect and would fall as the stored-candidate
limit rose, which measures the grid rather than the rule.

**Three figures, reported separately**, never combined into one headline.
Each is reported as an explicit numerator and denominator pair as well as
a rate, so a reader can recompute it over a different population if they
wish:

| Figure | Numerator | Denominator |
|---|---|---|
**Locator abstention rate** | evaluated candidates for which the rule found no comparable locator, by any of the abstention cases in the edge-case table | the evaluated population |
**Locator conflict rate** | evaluated candidates for which the rule found a conflict | the evaluated population |
**True-claim sacrifice** | evaluated candidates that were **correct** and whose strong claim the rule withheld | evaluated candidates that were **correct** |

Eligibility for inclusion, stated for each:

- **Abstention and conflict rates** include every member of the evaluated
  population and nothing else. Events the gate held or blocked never enter
  it, because they reach no candidate ranking at all. Events whose leader
  fell below the accept floor, or failed the margin, or carried an
  identifier blocker never enter it either, because the rule is not
  consulted for them.
- **True-claim sacrifice** is restricted further, to those members of the
  evaluated population whose leading candidate **is the event's true
  activity**. A negative has no true activity and is therefore outside
  this denominator entirely, in either part of the fraction.
- **Abstention, conflict and agreement partition the evaluated
  population.** Their three counts sum to it exactly, which is a
  checkable property and should be asserted in the run's report.

**Zero denominators.** Where a denominator is zero the figure is reported
as **unavailable**, never as 0.0, under the rule this document already
applies to every rate: an empty denominator is an absence of evidence, not
a measured absence of the thing counted. In particular, a split producing
no strong claims at all reports all three figures as unavailable rather
than as a perfect score.

**True-claim sacrifice is the rule's cost and is reported even when it is
zero**, because a zero on a split whose locators all sit inside the
lexicon means something quite different from a zero on a split that
includes schemes the lexicon cannot read. The **relationship to the
contract's existing metrics is additive**: none of these three figures
replaces or modifies the false-strong-match rate, stored-candidate recall,
escalation or any denominator defined in "Evaluation metrics and their
denominators". They are reported alongside them.

**Realistic usefulness is not assumed.** Construction schedules do use
locators, so the mechanism transfers, but coverage on real text will be
lower and alias handling is the known weak point: `grid A` against `grid
alpha` must resolve through the alias table or abstain, never conflict.

#### Dataset sizes, seeds and leakage

- **New seeds, pre-registered:** `20261103` for development under
  partition A, `20261104` for held-out under partition B. The earlier seeds
  `20261101` and `20261102` are retired for this purpose: a revised design
  is evaluated against new splits, and `20261102` remains ungenerated and
  uninspected.
- **Minimum sizes, raised:** at least 30 projects, 600 activities, 700
  positives, 350 negatives and 1050 events per split. The increase is
  required by the gate, because only verified-origin events reach the
  matcher. Sizes are fixed before any run.

  The share available to the matching metrics follows from the proportions
  above, and an earlier draft of this subsection stated it incorrectly as
  55 per cent. Verification by source metadata requires both that the
  report names the project's own code, 55 per cent of origin-true reports,
  and that the project has an `external_id` at all, 80 per cent of
  projects: **roughly 44 per cent**, not 55. Reports held as `unverified`
  are not counted, because reviewer behaviour is not simulated.

  The proportions, the minimum sizes and the criteria are unchanged by this
  correction; only the arithmetic describing them was wrong. At these sizes
  the 100-claim hard minimum is comfortably clear, while the 300-claim
  target may not be reached. If it is not, it is reported as unmet, exactly
  as the claim-volume guard already requires. **The sizes are not raised
  after a run to reach the target.**
- Splitting by project, the disjoint-vocabulary partition, the assertion of
  no shared normalized activity name, and the rule that generated datasets
  are not committed all carry over unchanged, extended by the assertion
  that no normalized project identifier is shared between splits.
- **Added 2026-11-09:** the two splits must share **no locator value
  assigned to the same locator kind**. The locator-agreement rule reads
  that vocabulary, so a value shared between a development and a held-out
  split under the same kind would leak the very distinction the rule is
  measured on. Checked by assertion at generation, alongside the existing
  checks, rather than assumed from the partition.
- Both runs report report, event, positive, negative, verified, held,
  blocked and strong-claim counts, every denominator, and whether each
  criterion was assessable. Insufficient evidence is reported as
  insufficient and failing, never as a pass.

#### One assembly path, extended

The evaluation computes origin states through the same code as production,
exactly as it already ranks and routes through the production matcher. It
may cache component scores, which do not depend on the configuration, but
it carries no second copy of the five-step state rule, the comparison
normalization or the gate's admission decision. Equivalence is asserted
over complete results.

#### Negative mechanisms and the blind-spot assumption

**Adopted 2026-11-09.** Cross-project reports arise by four mechanisms,
which the single proportion in "Reported project identifier distribution"
bundles. They are separated here **for reporting only**:

| Mechanism | Identifier carried | Detection |
|---|---|---|
No identifier | none | the gate **holds** the report |
True-project identifier | the project it actually describes | the gate **catches** it as a conflict |
Nonexistent identifier | a code no project holds | the gate **catches** it as a conflict |
**Destination-project identifier** | the project it was imported into | **admitted — the gate's blind spot** |

**The 15 per cent blind-spot proportion is unchanged.** It is not reduced,
and the reason is recorded so that a later reader can judge it. The
argument for reducing it is that a relabelled negative requires two
correlated mistakes — filing into the wrong project *and* carrying that
project's code — where detectable mis-filing requires one, so it should be
rarer. That argument is **logically plausible but empirically
unsupported**, and its independence premise is its weak point: a template,
a copied header, or an export that stamps the destination project's code on
every row makes both mistakes share one cause, under which the conjunction
is common rather than rare. This project has no production corpus that
could settle it. **Reducing a parameter after it caused a failure, on an
argument whose premise cannot be checked, is not permitted.**

**Composition may be reported; magnitude may not be reduced.** Splitting
the assumption into parts that sum to less than 15 per cent would be a
reduction dressed as a reclassification, and is forbidden.

**The baseline, which is not a scenario.** The blind-spot share of **15
per cent is the baseline**, and it is the *only* share at which a
configuration's eligibility is determined. It is a parameter of the
dataset the round is evaluated on, not one reading among several.

| Share | Role |
|---|---|
**15 per cent** | **the baseline — determines pass and fail** |
5 per cent | sensitivity analysis only |
10 per cent | sensitivity analysis only |
20 per cent | sensitivity analysis only |

**Sensitivity reporting.** Alongside the baseline result, each run reports
the false-strong-match rate and its interval at blind-spot shares of **5,
10 and 20 per cent**. These three are **sensitivity analysis only**:

- **No sensitivity scenario can qualify a configuration**, and none can
  disqualify one. Eligibility is read at the baseline and nowhere else.
- The 20 per cent scenario is a robustness check: a configuration that
  fails it is **reported as fragile** and is not thereby disqualified.
- The 5 and 10 per cent scenarios exist so a reader can see how much of
  the result rests on this assumption.
- Where a run's report tabulates all four shares together for comparison,
  the baseline must be labelled as such in that table, so that its role
  stays distinct from the three scenarios surrounding it.

**The scenarios are computed by exact re-cut of the same split.**
Specified 2026-11-13, fixing a method this subsection previously left
open.

> Each scenario share *s* in {0.05, 0.10, 0.20} is evaluated against the
> **same generated split** the baseline uses. For every report, the
> evidence kind and the expected origin state are recomputed with the
> blind-spot cut at *s* in place of 0.15; admission is re-derived from
> those recomputed states; and every metric is recomputed over the
> resulting admitted set.
>
> A scenario is a **deterministic derived view** of the baseline dataset.
> It is **not** a second dataset and **not** a second generation
> procedure. No generated row changes, and the split keeps the single
> dataset hash it is recorded under.
>
> Each scenario's interval is the ordinary **95 per cent Wilson interval**
> on that scenario's own claim count, computed by the **Primary method**
> statement of "The interval method, and the design-effect safeguard" —
> that is, Wilson alone, at the quantile that subsection fixes, and
> **not** the safeguard that follows it there. See "Scope of the
> design-effect safeguard over the sensitivity scenarios" below, which
> settles that boundary.
>
> The re-cut itself introduces **no weighted estimator and no
> reweighting**, and this method adds **no pre-registered parameter**.

**Why a re-cut is exact rather than an approximation.** The generator
consumes **one uniform draw per report, unconditionally**, before any
branch is taken, and the two bands the share parameter moves between —
naming nothing, and naming the destination project — **consume no further
randomness**. Moving the cut therefore perturbs no part of the random
stream: every report keeps its own draw, its activity, its text, its
transformation and its reported activity identifier, and the only thing
that changes is which of those two bands a report falls in. A scenario is
consequently the dataset the generator would itself produce at that share
under the same seed, rather than an estimate of it.

Three consequences follow, each of them checkable:

- **The 20 per cent scenario extrapolates nothing.** The reports it admits
  are already present in the baseline split, carrying full text and a real
  source activity; at 15 per cent they are merely held. Their component
  scores are already computed, because the evidence cache covers every
  event rather than only the admitted ones.
- **The realized-against-generated interaction is preserved
  automatically.** The fallback for a project with no `external_id` is a
  property of the project, not of the draw, so the effect that realized
  8.4 per cent from a generated 15 per cent operates identically at every
  share.
- **Gate classification exactness is unaffected.** A scenario's expected
  state is recomputed from its own counterfactual reported code, so G1
  remains exact by construction. Eligibility is in any case read at the
  baseline and nowhere else.

**The assumption this rests on, stated for the record.** Reducing the
blind-spot share frees probability mass, and the re-cut reallocates it to
the **adjacent "names nothing" band**, which is what a cumulative cut over
a single draw implies. The alternative, reallocating it to the
described-project band, is **immaterial to every criterion**: a report in
either band is not admitted — one is held, the other caught as a conflict
— so the admitted population, the claim denominator and the
false-strong-match rate are identical under either reading, and only the
reported mechanism composition differs. The assumption is therefore
recorded for honesty, not because a measured quantity turns on it.

**Scope of the design-effect safeguard over the sensitivity scenarios.**
**Resolved 2026-11-13. This is a decision taken here, not a restatement of
something the contract already settled.** The safeguard's rules 1 and 3
are scoped to **G3**, which this subsection reads at the baseline and
nowhere else, while its rule 2 is scoped to the **run**. Both readings
were defensible from the text, so the boundary is fixed here rather than
left to an implementation.

> **A. The baseline is unchanged in every respect.** The ordinary 95 per
> cent Wilson interval remains the primary interval method. The
> project-level cluster bootstrap remains exactly as specified — its
> resampling unit, statistic, replicate count, percentile estimator,
> registered seed `20261109`, generator and version enforcement all
> unaltered. The design-effect threshold remains **1.5**, estimated only
> by "ICC and the design effect, stated mathematically". Where that
> threshold is exceeded, **the larger of the two upper bounds governs
> baseline G3**, exactly as rule 3 requires.
>
> **B. A sensitivity scenario reports an ordinary Wilson interval, and
> nothing further.** Each of the 5, 10 and 20 per cent scenarios reports
> the ordinary 95 per cent Wilson interval on its own claim count. **No
> scenario-specific cluster bootstrap, no scenario-specific design-effect
> calculation and no scenario-specific application of the 1.5 threshold is
> introduced.** A scenario remains incapable of qualifying or
> disqualifying a configuration.
>
> **C. The four-share table must distinguish the two.** Where a report
> tabulates the four shares together, the baseline's figure is labelled
> the **safeguard-governed eligibility bound** and the three scenario
> figures **ordinary Wilson bounds**, so that no reader takes all four
> rows to have undergone the same interval adjustment. This is additional
> to the existing requirement that the baseline be labelled as the
> baseline.

**Why the safeguard stops at the baseline.** It protects an **eligibility
decision**: it exists so that no configuration is admitted on an interval
that clustering has made too narrow. A sensitivity scenario decides no
eligibility — it describes how the measured rate moves under a different
blind-spot assumption. Extending the safeguard to scenarios would widen
its scope beyond the decision it was registered to protect, and would
require a methodological choice that has not been approved: a seed or
stream rule for several bootstraps in one run, which the single registered
seed does not provide.

**A baseline diagnostic is not transferable to a scenario, which is why it
is not reported as one.** The design effect estimated at the baseline
characterizes the baseline's claim set. It is **not** read as
characterizing the uncertainty of any scenario's different claim set, and
no scenario bound is flagged, widened or annotated on the strength of it.

**What this clarification may not become.** Prohibited, so that neither an
implementation nor a later reading can drift:

- changing the bootstrap algorithm, its statistic, its replicate count,
  its percentile estimator or its degenerate-replicate rule;
- changing the resampling unit from the **project**;
- introducing a new seed, or any rule allocating seeds or streams across
  more than one bootstrap;
- introducing a scenario-specific estimator of any kind;
- changing the **1.5** threshold, in either direction or for any scope;
- reading an **unavailable** design effect as a below-threshold result —
  the degenerate-case clause already requires that it be reported
  explicitly rather than read as "below 1.5", and that clause is
  unchanged;
- allowing a sensitivity scenario to influence eligibility, whether
  directly or by informing a judgement that does.

**Realized against generated proportions.** The first gated split
generated 15 per cent but realized 8.4 per cent of cross-project reports
in this mechanism, because 20 per cent of projects carry no identifier and
those reports fall back to naming nothing. That interaction between two
pre-registered parameters is documented here; the **generated** parameter
stays at 15 per cent and the realized figure is reported as the figure of
record, as "Counts are reported, never assumed" already requires.

#### The re-centred grid

**Adopted 2026-11-09.** **This subsection is the sole authoritative
definition of the development search grid.** The grid bullet under
"Matching configuration and evaluation policy" states the ungated round's
420-cell grid and is retained there, under a superseded banner, as the
record of that round.

The searched configurations for the round this amendment governs are the
product of:

- fuzzy weight 0.30, 0.40, 0.50, 0.60, 0.70, with the TF-IDF weight always
  one minus the fuzzy weight;
- accept floor 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, **0.75, 0.80,
  0.85**;
- margin 0.05, 0.10, 0.15, 0.20;
- candidate floor 0.10, 0.15, 0.20.

**Configuration-level comparison of the old and new grids.** The change is
confined to one dimension, and the consequences are stated as checkable
facts rather than as a summary:

| | Old grid | New grid |
|---|---|---|
Fuzzy weights | 0.30, 0.40, 0.50, 0.60, 0.70 (5) | **identical** (5) |
Accept floors | 0.40 … 0.70 in steps of 0.05 (7) | the same 7, **plus 0.75, 0.80, 0.85** (10) |
Margins | 0.05, 0.10, 0.15, 0.20 (4) | **identical** (4) |
Candidate floors | 0.10, 0.15, 0.20 (3) | **identical** (3) |
Configurations | 5 × 7 × 4 × 3 = **420** | 5 × 10 × 4 × 3 = **600** |

1. **All 420 original configurations are retained.** The old accept-floor
   set is a subset of the new one and the other three dimensions are
   unchanged, so the old grid is a strict subset of the new: **0
   configurations removed**. Every configuration the first gated round
   searched is searched again, under the same identity of fuzzy weight,
   accept floor, margin and candidate floor.
2. **The 180 additional configurations are genuinely additional.** They
   are exactly the configurations whose accept floor is 0.75, 0.80 or
   0.85: 5 × 3 × 4 × 3 = 180, and 600 − 420 = 180. None duplicates an
   existing cell, and every added cell differs from every retained cell
   in its accept floor.
3. **No eligibility gate changes as a consequence.** G1 to G5 are
   evaluated per configuration against fixed thresholds, so a
   configuration's eligibility is a function of its own measured metrics
   and nothing else. Widening the grid cannot alter the verdict on any
   configuration already in it: the 420 retained cells are judged by
   exactly the criteria that judged them before, and the 180 new cells
   are judged by the same criteria. The grid determines what is
   *considered*, never what is *allowed*.
4. **P4 changes ordering only, and only after filtering.** The reversed
   accept-floor preference is applied to the eligible set, which the
   gates have already produced. A higher accept floor therefore cannot
   make an ineligible configuration selectable, and the wider grid cannot
   admit a configuration that fails a gate. The only thing P4's direction
   can change is which of several *already-eligible* configurations is
   chosen.

**Why the old ceiling was wrong for this regime.** The 0.40–0.70 range was
derived for the **ungated** matcher, which saw every event including
foreign reports, whose scores spread across the range. The gate changed the
input distribution: the events it admits are dominated by near-exact
matches, so on development data the correct strong claims scored a minimum
of 0.827 with a median of 1.000, while the false ones ranged from 0.653 to
0.915. The region that separates them sits at roughly 0.75 to 0.85 and lay
entirely outside the searched space. The grid was never re-derived for the
regime the gate created.

**Re-centring alone would change nothing**, which is why it is adopted
together with the revised selection rule and not instead of it. Because
top-1 accuracy is invariant to the accept floor and escalation ties across
much of the range, the superseded rule's preference for a *lower* accept
floor would have re-selected the same configuration from the wider grid.
The grid and P4 are a single change in two places.

#### Retired splits

**Adopted 2026-11-09.** Neither existing gated split may be used to select
a configuration again:

- Seed **`20261104`** is a **spent held-out split**. Its run failed, that
  result stands permanently, and it is never rerun, never tuned against
  and never reported as a held-out result again.
- Seed **`20261103`** is **retired from selection as inspected**. Its
  per-project error structure, score distributions and four candidate
  locator-rule variants were analysed in detail during the design reviews
  that produced this amendment. A configuration selected on it would be
  selected on data already examined closely.

Both remain generated-on-demand and reproducible, and both remain valid
for regression and reproducibility checks. Neither is deleted.

#### The generator vocabulary is versioned

**Amended 2026-11-14, before the round it governs.** A generated split's
identity carries a **vocabulary version** alongside its seed and its
partition. Vocabulary versions are **append-only**: a registered version is
never edited, and a change of any kind is a new version.

| Version | Used by | Status |
|---|---|---|
`vocabulary-v1` | the four existing splits, seeds `20261101` to `20261104` | **frozen; never edited** |
`vocabulary-v2` | the round this amendment governs, under **D** and **H** | carries the locator schemes |

**Why versioning was required.** The out-of-lexicon locator schemes the
locator rule needs cannot be introduced into `vocabulary-v1` without
changing what the retired seeds generate. Activity names are built as
*action element locator*, so a change to the locator vocabulary changes
every activity name and every event text, and with them:

| Artifact | Recorded value |
|---|---|
Held-out dataset hash, from the one authorized run | `fa600e4dc57eba4a1c0dce4e22fb052bf3be561616e3dc3c5974d9c56521baa5` |
Development dataset hash | `f17dc78f83191893f6b75d29db5c577a60ea6d123fc3f66b2f71c286491507c4` |
Recorded development figures | 405 admitted events, top-1 305/317, false-strong-match rate 11/274, interval [0.0226, 0.0704], escalation 0.1703 |

"Retired from selection" was never permission to make a split
unreproducible. This document already requires that both retired splits
"remain generated-on-demand and reproducible", and the held-out hash is
the evidence of a failure that stands permanently. Versioning the
vocabulary is what lets the new round carry different data while leaving
every one of those values verifiable.

**`vocabulary-v2` replaces locators rather than adding them.** Each
partition must supply **exactly** the names the dataset needs, and the
arithmetic is tight: 5 actions × 10 elements × 12 locators = 600 = 30
projects × 20 activities. Adding four locators per partition would make
800 and break that invariant. The out-of-lexicon schemes therefore
**replace** the locators whose kinds the frozen lexicon excludes:

| Partition | In lexicon, 8 | Out of lexicon, 4 | Replaced |
|---|---|---|---|
**A**, development | `bay` with ordinals, `grid` with NATO | **chainage** | `level one` to `level four` |
**B**, held-out | `zone` with compass, `block` with colours | **room numbering**, **drawing references** | `wing upper`, `wing lower`, `core central`, `core service` |

**The 8-in-lexicon / 4-out-of-lexicon balance per partition is therefore
unchanged**, and the figure recorded in the lexicon audit stands. An
earlier reading of this change expected the balance to become 8 and 8;
the name-supply invariant rules that out, and replacement is the better
outcome in any case.

**The replacement is a stronger test than what it replaces.** Under
`vocabulary-v1` the out-of-lexicon locators of partition A carried a kind
the lexicon does not know but **values it does** — `level one` shares the
ordinal family with `bay one` — so an unrecognized *value* token was never
exercised there. Chainage, room numbers and drawing references are unknown
to the frozen lexicon in both their kinds and their values, so the rule's
abstention is measured against a scheme it can read no part of.

**New split identities.** The round uses two new splits, carrying
`vocabulary-v2`, partition A for development and partition B for held-out,
under the seeds **D** and **H**.

**Recorded by commit B2, 2026-11-15:**

| Seed | Value | Split |
|---|---|---|
**D** | `173816561` | `locator_development`, partition A |
**H** | `611310571` | `locator_held_out`, partition B |

They were drawn by `secrets.randbelow` as candidate pair 1 of 10, the
first to pass Stage A, under the method commit B1 pre-registered before
any value existed. **No person chose them.** The verbatim execution
record, every assertion result, and the four conditions under which Stage
A's validation-only generation was permitted are in
`docs/phase-b2-seed-draw.md`, which is written once and never edited.

The Stage A validation-only development split hashed
`cd5a7c48f47ac577095d7c863adec1fd8e540f49c1401274038309981c14283f`. Step 4
regenerates that split from **D** and confirms the hash matches; a
mismatch means the generator changed after Phase B and **halts the
round**.

**H has not been generated.** It is spent the moment its generation
begins, and that may not happen before step 6 has completed. Before
commit B2 existed, generation refused both splits with an error naming B2
rather than defaulting a seed, which is what kept step 3's implementation
from being able to generate anything.

**The leakage assertions bind the new splits as they bound the old**, all
four of them: no shared project, no shared normalized activity name, no
shared normalized project identifier, and no locator value shared under
the same locator kind. Under `vocabulary-v2` the two partitions share no
locator **kind** at all, so the fourth assertion holds trivially — and it
is still asserted at generation rather than inferred from that fact, for
the same reason the other three are.

#### Protocol

**Superseded for any future round by "Revised protocol" below.** The steps
in this subsection are the ones the first gated round followed.

1. Update this contract first; this section is that update.
2. Implement the gate and extend the generator, metrics and search.
3. Generate the development split under seed `20261103` and run the
   development search over the unchanged 420-cell grid.
4. Only if a configuration qualifies, freeze it under a new matcher
   version and commit it.
5. Only then generate the held-out split under seed `20261104` and run it
   once.
6. A failing held-out run is reported as a failure with its error cases. It
   is not rerun against the same data, and its results never select a
   configuration or revise these criteria.

#### Revised protocol

**Adopted 2026-11-09, for the round this amendment governs.**

Two new seeds are required: a development seed **D** and a held-out seed
**H**. **Neither is chosen in this amendment**, and neither may equal a
seed listed under "Retired splits".

**Who decides what, stated once to prevent a later misreading.** Authority
over the *procedure* and authority over the *values* are separate:

| | Who |
|---|---|
Approving the method, the range, the exclusions and the assertions | the **user**, in commit B1 |
**Authorizing** commit B2 to execute | the **user**, explicitly |
**Selecting the values** of D and H | the **pre-registered `secrets.randbelow` procedure** — ten ordered candidate pairs, first passing Stage A |
Recording the values, with their verbatim output | commit B2 |

**No one hand-picks D or H** — not the user, not an implementer, not a
session. A hand-picked value would void the pre-registration, because the
whole claim the procedure makes is that the values were not chosen by
anybody with an interest in the result. The user's authority is to permit
the draw and to approve what it recorded, never to choose its output.

**Three phases, in order.** The phases separate approving this
documentation from pre-registering the seeds from running anything, so
that no single step both decides a parameter and uses it:

| Phase | Content | Gate to leave the phase |
|---|---|---|
**A — Contract approval** | Incorporate every correction; present the complete documentation diff; wait for **explicit approval**. Only then may the documentation be committed. The commit puts into force the corrected **matcher evaluation** criteria and configuration selection rule (gates **G1 to G5** and the **P1 to P6** preference order, which judge matcher configurations and say nothing about seeds), the **custody rules**, the **seed-authority clarification** and this phase order; it carries the seed-selection method and its assertions only as **approved draft wording, not as a pre-registration**. **No seed is selected in this phase, and no draw is permitted.** | the documentation is approved and committed |
**C, steps 1 to 3 — Prerequisites** | The confirmations, the lexicon freeze and the generator and evaluation work. **No dataset is generated.** | the generator is final and committed |
**B — Pre-registration** | Two commits, in order: **B1** commits the finalized seed-selection *method* and the full set of structural assertions — this commit **is** the pre-registration, and it contains no drawn value; **B2** executes the draw and records the values with their verbatim output. The text B1 registers is the draft in "Phase B1 pre-registration draft" below. | both seeds are committed |
**C, steps 4 to 8 — Evaluation** | The remaining steps, in order. | — |

**Phase B sits between Phase C steps 3 and 4, and the reason is
mechanical.** The generator draws from a single sequential random stream.
Adding the locator work at step 3 inserts draws into that stream and
therefore **changes the dataset any given seed produces**. A candidate
pair validated before step 3 would have been validated against a
different dataset from the one step 4 generates — a different hash, and
possibly a different blind-spot count. Ordering the draw after the
generator is final is what makes the Stage A record describe the data the
evaluation actually uses.

It follows that **any change to the generator after Phase B invalidates
the Stage A record.** The response is to re-run Stage A validation
against the pre-declared pairs in their existing order, recording the new
results. It is **not** to draw new seeds: re-validation preserves the
pre-registration, re-drawing destroys it.

Phase C's steps, with Phase B between steps 3 and 4:

| Step | Action | Committed before the next step? |
|---|---|---|
1 | Confirm this contract carries every threshold, the gates and preferences, the interval method and safeguard, the locator rule, the mechanism split, the grid and the minimum sizes. **The seeds are not confirmed here**: under the revised ordering Phase B has not yet run, so step 1 cannot reference them. They are confirmed at the start of step 4. | **yes** |
2 | Freeze and version the locator lexicon and its alias table. | **yes** |
3 | Implement the locator rule and the evaluation changes. No dataset is generated. | **yes** |
4 | Confirm **D** and **H** are recorded from Phase B. Regenerate the development split under **D** and **confirm its dataset hash equals the one recorded by Stage A validation**; a mismatch means the generator changed after Phase B and halts the round. | yes |
5 | Run the development search. Report by mechanism, with the sensitivity scenarios, the locator abstention, conflict and true-claim-sacrifice figures, and the design-effect diagnostic. | yes |
6 | **If and only if** a configuration is eligible: freeze it under a new matcher version and commit it, with its fingerprint and every development figure. **This is the freeze point.** | **yes** |
7 | Generate the held-out split under **H**, under the same frozen lexicon. Apply **Stage B structural acceptance** before the run: it is a mandatory gate, not a check. Then run it **once**. Record its dataset hash. | yes |
8 | Report the outcome, pass or fail, with every denominator. | — |

**Held-out generation may not begin before step 6 has completed** — that
is, before a development configuration has been frozen and every piece of
required evidence below has been committed. Steps 4 to 8 are not
reorderable, and the lexicon frozen at step 2 is the one both splits use.

#### Custody of the held-out seed and its data

**Resolved 2026-11-10, and in force from the Phase A commit.** This rule
binds independently of the B1 pre-registration: it settles what becomes of
**H** and of its generated split, which the staged-validation design
previously left open. It refers to **Stage A** and **Stage B**, which are
defined in "Phase B1 pre-registration draft" below; the custody rule
applies to whatever those stages are when B1 registers them.

**H is spent the moment held-out dataset generation begins.** Not when the
run completes, not when a result is produced — at the start of generation.
The rule is deliberately early, because the alternative invites arguing
after the fact that a seed whose data was generated but not fully used
remains "unused".

#### An incidental generation under H, and the decision taken on it

**Recorded 2026-11-15. This is the record of one event and a decision the
user took about it. It changes no rule: the wording above is unaltered,
and any further generation under H spends it.**

What happened, stated without mitigation. Commit B2 recorded both drawn
seeds in the generator's `SPLIT_SEEDS`, which made `locator_held_out`
generatable by any caller. Two tests still asserted the pre-B2 behaviour,
that both new splits refuse to generate. One of them therefore called
`generate_gated_dataset(LOCATOR_HELD_OUT)` expecting a refusal, received
a dataset instead, and failed. **Generation under H began**, which by the
rule above is the moment H is spent.

What that generation did and did not do, as a matter of fact rather than
of argument:

| | |
|---|---|
Where it ran | in memory, inside a test asserting a refusal |
What became of the dataset | discarded when the test failed |
Hash computed or recorded | **no** |
Matcher run, metric computed, outcome distribution read | **no** |
Anything about it inspected, reported or committed | **no** |

**The decision: H stands.** The user decided that this generation does not
spend H, on the ground that nothing about the split was observed — no
hash, no metric, no performance information of any kind — so the
isolation the held-out protocol protects is intact. The decision is the
user's and is recorded as theirs.

**What this is not.** It is not a precedent, not a reinterpretation of
"begins", and not a general exception for generation that is later judged
harmless. The rule's purpose is to foreclose exactly that argument, and
a second such event would not be decided by pointing at this one. The
honest reading of this entry is that the rule was broken by an
implementation error, the breach exposed nothing, and the user chose not
to spend a seed over it.

**What prevents a recurrence.** `LOCATOR_HELD_OUT_SEED` is recorded as a
value but **kept out of `SPLIT_SEEDS`**, so no ordinary call can generate
that split: a seed in `SPLIT_SEEDS` is one any caller may generate from,
and for an irreversible generation that is the wrong default. The
authorized step must name the seed explicitly. Generation now refuses
with an error naming the consequence — that it spends H irreversibly —
rather than naming commit B2, which has run.

**If Stage B fails, the generated held-out dataset is quarantined.** It is
not deleted and not reused:

- The dataset's **hash is preserved**, together with the **failure
  evidence**: which assertion failed, with what values, and the counts
  behind it.
- The dataset is **marked as quarantined** so it cannot be mistaken for a
  usable held-out split or for a validation-only artifact.
- **H remains spent** and joins the retired splits.

**What Stage B is permitted to inspect**, and nothing beyond it:

> Stage B may read **only the information its pre-registered structural
> assertions require** — locator vocabulary, locator kinds and values, and
> the counts needed to evaluate those assertions.
>
> It must **not** inspect matcher scores, any metric, outcome
> distributions, matching performance, or anything else that could guide a
> favourable seed or configuration choice.

That boundary is what keeps a Stage B failure from becoming a held-out
*result*. Reading which locator values a split contains says nothing about
how well the matcher performs on it, so a quarantined split carries no
performance information that a later decision could be tuned against. If
Stage B were ever extended to read a metric, this whole custody rule would
have to be rewritten, because the split would then carry exactly the
information the held-out protocol exists to protect.

**Reuse is not automatic.** A quarantined dataset may be reused only under
a **separately approved amendment** that:

1. explicitly addresses the **prior structural exposure** — what Stage B
   read, and why that does not compromise the split; and
2. **decides whether reuse is permissible** at all, rather than assuming
   it.

**What is forbidden after a Stage B failure**, restated so that no reading
of "halt" is softer than intended:

- **No replacement seed** and **no redraw**, by any procedure.
- **No silent modification** of the lexicon, the generator, or any
  structural assertion.
- **No reinterpretation** of a failed assertion as a warning or a
  diagnostic.

The permitted response is to stop, record, and seek an amendment.

### Phase B1 pre-registration — registered by this commit

**Status, stated once and binding on every subsection below.** This
section **is the pre-registration**, registered by this commit, which is
commit **B1**. It was approved draft wording until this commit existed.

| | |
|---|---|
**What this commit does** | registers the seed-selection method, its range, its exclusions, its candidate count and the full set of structural assertions below. From here they are fixed, and a change to any of them is an amendment to a pre-registration, governed by the failure policy. |
**What this commit does not contain** | **any drawn seed value.** D and H do not appear here and are recorded separately, by commit **B2**, with their verbatim execution output. |
**What it permits** | the draw, under commit **B2**, which needs its own explicit authorization. Registration permits the procedure; it does not run it. |
**The one correction carried from Phase C steps 1 to 3** | the Group 3 row's stated expectation, which measurement contradicted. See "Structural assertions, frozen by this commit" below. No range, exclusion, separation rule, candidate count or assertion changed. |

The wording was settled ahead of this commit deliberately: fixing the
method while no seed value and no final generator existed is what keeps
the method from having been shaped around either. The dates in the
subsections below record when each piece of wording was agreed; this
commit is the registration date.

#### Seed selection method

**Drafted 2026-11-10; pre-registered by commit B1.** This subsection
contains **no drawn seed value**, by design: it is the content of commit
**B1**, and the values are recorded separately in **B2**.

**Range and exclusions.**

- The permitted range is the inclusive nine-digit interval
  **100000000–999999999**.
- It is chosen to be **structurally disjoint from the eight-digit
  date-like seed family** `20261101`–`20261109`, so the retired dataset
  seeds and the bootstrap parameter are excluded by the range itself
  rather than only by a list that could be forgotten.
- **Explicit exclusions are retained as well**: `20261103` and `20261104`
  may never be drawn. They lie outside the range, so the exclusion is
  belt-and-braces, and it is kept because a later range change must not
  silently re-admit them.
- **The generator imposes no restriction on this range.** `PCG64` accepts
  any non-negative integer seed, and nothing in the generator constrains a
  seed's magnitude or its number of digits; the nine-digit choice is
  therefore free and costs nothing.

**Minimum separation: `abs(D − H) >= 1000`.**

The generator initializes the origin-evidence stream as
`PCG64(SPLIT_SEEDS[split] + ORIGIN_STREAM_OFFSET)` with
`ORIGIN_STREAM_OFFSET = 1`. If **H = D + 1**, the development split's
origin-evidence stream and the held-out split's activity and text stream
would be seeded identically. A thousand-unit minimum separation gives a
margin against that known offset collision and against any future offset
constant of similar size.

**This is protection against a known stream-offset collision, not a
guarantee of statistical independence.** Two PCG64 streams seeded a
thousand apart are not provably independent, and nothing here claims they
are. The claim is narrower and checkable: the specific collision the
current offset can produce cannot occur.

**Cryptographically secure selection.** Values are drawn with Python's
`secrets.randbelow`, as `100000000 + secrets.randbelow(900000000)`. A
seeded pseudo-random generator is **not** used to choose the seeds,
because that would merely move the question to the choice of its own
seed.

Four properties are kept distinct, and only the second is reproducible:

| Property | What holds |
|---|---|
**Seed selection** | unpredictable and pre-committed — **not** reproducible, and not described as such |
**Dataset generation** | fully reproducible from the selected seed |
**Dataset verification** | by recorded dataset hash |
**Selection integrity** | verifiable through the Git history of B1 before B2, and through the recorded execution output |

**Ten ordered candidate pairs.** Exactly ten are drawn, no more. For each
pair the first value is **D** and the second is **H**; both must lie in
the range, neither may be an excluded value, and the pair must satisfy
`abs(D − H) >= 1000`.

The **first pair passing Stage A candidate-pair eligibility is
selected** — see "Staged structural validation" below, and note that this
is deliberately *not* "every structural assertion". Every rejected pair is
recorded with its exact rejection reason. The procedure forbids:

- discarding a candidate pair silently;
- changing a validation criterion during selection;
- consulting any evaluation performance figure when deciding structural
  eligibility;
- drawing an eleventh pair.

**If all ten pairs fail, the procedure stops.** No further draw may occur
until a separately documented amendment is agreed. Exhaustion is an
outcome to be reported, not a reason to continue drawing.

#### Structural assertions, frozen by this commit

Every assertion a candidate pair is judged against is listed here. The
list is **frozen by this commit, before any draw**. **None may be
weakened, removed or reinterpreted to make a pair pass.** They are
grouped by what each actually depends on, because that determines when it
can be evaluated at all.

**Group 1 — properties of the drawn numbers.** Evaluable at draw time,
requiring no data:

| Assertion | How it is evaluated |
|---|---|
Range | `100000000 <= value <= 999999999` for both D and H |
Exclusions | neither value equals `20261103` or `20261104` |
Separation | `abs(D - H) >= 1000` |
Distinctness | implied by the separation rule, and asserted separately |

**Group 2 — deterministic given the fixed dataset parameters.** These
hold for *every* seed in the range, so they cannot discriminate between
candidate pairs; they are asserted as guards against a generator
regression, not as selection criteria:

| Assertion | How it is evaluated |
|---|---|
Minimum sizes | `counts.projects >= 30`, `activities >= 600`, `positives >= 700`, `negatives >= 350`, `events >= 1050` |
One report per event | `origin_counts.reports == counts.events` |
Identified-project threshold | `origin_counts.projects_with_identifier == int(0.80 × 30) == 24`, by exact equality |
At least one unidentified project | `origin_counts.projects_without_identifier > 0`, which is 6 at these parameters |
Identifier uniqueness | the project identifiers present form a set of equal length to the list |
Partition prefix | every project identifier starts with the split's partition letter followed by a hyphen |

**Group 3 — seed-dependent, and requires generating a split.** This is
the only listed assertion that can actually reject a pair on the data:

| Assertion | How it is evaluated |
|---|---|
`blind_spot_reports > 0` | `origin_counts.blind_spot_reports != 0` — cross-project reports naming the destination project, where that project has an identifier. **Realized at 15** on the first gated split at these parameters, not the roughly 21 that the 15 per cent share alone suggests: 20 per cent of projects carry no identifier, so those reports fall back to naming nothing, and the figure of record is the realized one. The assertion stays `> 0` and is not a target, so failure remains improbable but possible |

**Group 4 — evaluable only after the held-out split exists.** These are
agreed requirements of the amendment, deferred to **Stage B** at step 7
because they cannot be evaluated at the time of the draw:

| Assertion | Why it cannot be evaluated at draw time |
|---|---|
Each split contains out-of-lexicon locator schemes | the held-out half of it cannot be checked until that split exists, which is step 7 |
No locator value shared between the splits under the same locator kind | it is a property of the **pair of generated splits**, so evaluating it requires the held-out split to exist |

Under the revised ordering the lexicon and the generator are already final
before Phase B, so Group 4 is no longer blocked by missing work. What
blocks it is held-out isolation alone: the held-out split must not exist
yet.

#### Staged structural validation

**Drafted 2026-11-10; registered by commit B1.** Validation happens in two
stages, because the
assertions do not all become evaluable at the same moment and held-out
isolation must survive the difference.

**Why the stages are necessary.** Group 4's cross-split assertion compares
the development and held-out splits, so evaluating it requires the
held-out split to exist. Held-out generation may not happen before the
step 6 freeze. Those two facts cannot both be honoured at draw time, so
Group 4 is deferred rather than relaxed — and deferring it means a
candidate pair is **not** fully structurally validated when it is
selected. That is stated plainly rather than papered over, which is what
the two-stage split exists to make honest.

**Stage A — candidate-pair eligibility.** Applied to the ten pre-declared
pairs in order, before selection:

| Group | Assertions | Needs data? |
|---|---|---|
1 | range, exclusions, minimum separation, distinctness | no |
2 | every deterministic generator assertion, as a regression guard | yes, development only |
3 | `blind_spot_reports > 0` | yes, development only |

Assertion-level results are recorded for **every** candidate pair, not
only the rejected ones. The **first pair passing all of Stage A is
selected.**

**Validation-only development generation** is permitted for Groups 2 and
3, under four conditions:

1. It is **explicitly documented as validation-only** at the point of
   record.
2. It **does not constitute an evaluation**: no matcher is run, no metric
   is computed, no configuration is compared, and no parameter is tuned
   from it. Its sole use is to answer the Stage A assertions.
3. Its **artifact hashes are recorded**, so that step 4's regeneration can
   be checked against them.
4. Its artifacts are **labelled so they cannot be mistaken for the final
   evaluation datasets**, and they are not the datasets the evaluation
   consumes; step 4 regenerates from the committed seed.

**No validation-only held-out generation is permitted**, at any stage, for
any purpose.

**Stage B — post-freeze structural acceptance.** Applied at step 7, after
the development configuration has been frozen at step 6 and the held-out
split has been generated under its existing authorization:

| Assertions |
|---|
each split contains out-of-lexicon locator schemes |
no locator value is shared between the splits under the same locator kind |
every remaining cross-split structural assertion |

These are **mandatory acceptance gates, not optional checks.** The
held-out run does not proceed until they pass.

#### Failure policy for each stage

**Stage A.** A failing candidate pair has its exact reason recorded, and
the procedure advances to the next of the ten pre-declared pairs, in
order. If **all ten fail, the procedure stops**; there is no eleventh
pair, and no further draw may occur until a separately documented
amendment is agreed.

**Stage B.** A failure after a pair has been selected and a configuration
frozen is a **halt**, not a retry:

- **Stop the evaluation.**
- **Do not draw replacement seeds.**
- **Do not modify the lexicon or the generator** to make the assertion
  pass.
- **Do not change any structural assertion.**
- Require a **separately documented and explicitly approved protocol
  amendment** before anything further.

**A Stage B failure is not permission for post-hoc seed selection.** It
arrives after the freeze, when the favourable seed *is* identifiable, so
treating it as grounds to redraw would invert the whole point of
pre-registration. That is precisely why it is a halt.

#### Selection terminology

A selected pair has passed **Stage A candidate-pair eligibility**. It has
**not** passed every structural assertion, because Group 4 cannot be
evaluated before the held-out split exists. The two must be named
separately wherever selection is described:

| Term | Meaning | When |
|---|---|---|
**Stage A candidate-pair eligibility** | Groups 1 to 3 pass | before selection, in Phase B |
**Stage B structural acceptance** | Group 4 and the remaining cross-split assertions pass | at step 7, after the freeze |

No statement in this document may claim that the selected pair passed
every structural assertion before selection. The distinction is not
pedantry: collapsing the two would require either generating held-out data
during Phase B, which would destroy held-out isolation, or quietly
dropping Group 4, which would remove the only check that the two splits do
not share locator vocabulary.

#### Rationale for the method

Recorded so the procedure can be reviewed on its own terms:

Seed selection happens **before** dataset generation and before any
evaluation. The procedure is committed in advance, draws with
cryptographically secure randomness, and admits no selection based on
observed evaluation performance. Structural rejection criteria are
pre-declared above and fully auditable, and every rejected pair is
recorded with its reason.

**What this guarantees**, stated no more strongly than it holds: the
method, range, exclusions, separation rule, candidate count and rejection
criteria are fixed in commit B1 before any value exists in B2; the drawn
values are recorded with their execution output; and the Git history makes
that ordering checkable by a third party. Selection on the basis of
evaluation results is therefore visible as a departure from the recorded
procedure rather than being indistinguishable from following it.

**What it does not guarantee:** it does not establish that the drawn
seeds are statistically typical, that they are independent of one another
beyond the offset-collision margin, or that no favourable seed could ever
be identified by someone willing to depart from the procedure. The
protection is procedural and auditable, not mathematical.

#### Execution and recording requirements for commit B2

The draw occurs **only after commit B1 exists**, in a **single
invocation**, and the record includes:

- the method identifier and version, naming this subsection;
- the range and the exclusions applied;
- the timestamp of execution;
- **all ten ordered candidate pairs**, in draw order;
- each pair's structural validation result, assertion by assertion;
- the exact rejection reason for every rejected pair;
- the selected **D** and **H**;
- the **verbatim execution output**, included unedited.

No dataset is generated by commit B1, and no seed value appears in it.

**Evidence that must be committed before step 7**, the held-out
generation: the amended contract including both seeds; the versioned
locator lexicon and alias table; the new matcher version and its
fingerprint; the complete development report, listing every configuration
with its failed gates, the mechanism breakdown, the sensitivity scenarios,
the locator figures, the design-effect diagnostic and the development
dataset hash; and a statement that **H has not been generated**, verifiable
by inspection of every generation call site and by the absence of any
committed dataset artifact.

A failing held-out run under **H** is reported as a failure with its error
cases. It is not rerun against that data, its results never select a
configuration or revise a criterion, and **H joins the retired splits.**

### What the 2026-11-09 amendment does not change

Recorded explicitly, because the amendment follows a failure and the
temptation at such a moment is to reopen everything:

- **The origin gate is unchanged.** Its policy, the five-step state
  precedence, the assertion-against-conflict indicator, persistence,
  admission, the review and correction operations, the approval
  revalidation guard, its schema and its locking all stand exactly as
  specified. The design reviews that produced this amendment looked for an
  origin-state defect and **found none**: the gate behaved as specified,
  and the failure lay in what the matcher claimed about the events the
  gate admitted.
- **No `no_match` routing outcome is added in v1.0.** The seven outcomes
  already express "the report belongs here and nothing is a defensible
  match", through `low_confidence`, and on development data that outcome
  carried 62 of 88 admitted negatives and **none** of 317 admitted
  positives. A distinct outcome would be a rename unless it came with a
  second threshold below the accept floor to separate "a weak but
  plausible leader" from "nothing close at all" — which would be a new
  configuration parameter, a new matcher version and its own
  pre-registration. It is worth revisiting when a review interface exists
  whose users report the conflation as a problem; that evidence does not
  exist yet.
- **No threshold is relaxed.** 0.05, 0.90, 0.40, the 100-claim hard
  minimum and exactness 1.0 are carried over untouched. The amendment's
  substantive changes are an upper-bound test in place of a point
  estimate, a reversed tie-break direction, and a wider grid — two
  stricter, one bias-correcting.
- **The failed held-out result stands.** It is not revisited, re-run or
  re-described.
- **`planbridge-matcher-2` stays frozen and stays not the default**, and
  it is not held-out validated. Any configuration this round selects is a
  new matcher version; matcher-2 is neither promoted nor edited.

### Not specified here

The generator's phrasing for project names and codes; the report layer's
field names; and how the envelope is presented in the report output. None
of them changes a criterion or a denominator.

The locator lexicon's contents and its alias table are configuration
rather than contract: this document fixes that they are frozen and
versioned before a split is generated, and that out-of-lexicon schemes
must appear in the data, not which kinds or values they hold.

**What is contract, as of 2026-11-13**, so that the boundary is not
mistaken: that kinds and value families are **independent dimensions** and
that no kind-to-family mapping may filter an extraction; and that a side
participates in the comparison only where it is **locator-bearing**.
Which kinds exist, which families exist and which members they hold remain
configuration. Whether a recorded pairing may be used to discard a token
does not: that is fixed here, and a lexicon may not reintroduce it.

Evaluation implications:

- The failed development result must not be reused as evidence that this
  design works. It measured a system without an origin gate.
- Before another held-out evaluation, in order: update this contract with
  the origin-verification policy; define how origin evidence is represented
  and persisted; define the behaviour for verified, unverified and
  conflicting reports; extend the synthetic evaluation to exercise both
  origin verification and activity matching; pre-register the revised
  evaluation criteria; generate a new development split and evaluate
  against it; and only after a development selection succeeds, generate a
  new held-out split under a different seed.
- The false-strong-match requirement stays at 0.05, and every other
  criterion in this section stays as written, unless a revision of the
  evaluation contract is decided explicitly and with stated justification.
- The existing held-out seed `20261102` and partition B remain ungenerated
  and uninspected. A revised design evaluates against a new split from a
  new seed, not against this one.

### Routing outcomes and reasons

Every matched event receives exactly one primary outcome and a list of every
applicable reason. The primary outcome is the first applicable outcome in
this precedence.

These outcomes describe a matched event. Once the origin gate is
implemented, an event is matched only where its report's origin is
`verified`; an unverified or conflicting origin yields a gate outcome
instead and no match result at all. The gate adds no outcome to the
precedence below and changes none of it. See "Origin gate behaviour" in
section 5.

`no_candidates` > `insufficient_text` > `identifier_conflict` >
`identifier_not_found` > `low_confidence` > `ambiguous` >
`single_strong_candidate`

Applicability conditions:

- **`no_candidates`:** the primary outcome whenever the project has no
  eligible planned activity. No candidate rows are stored, and neither the
  top score nor the margin is available. It takes precedence over every
  other outcome, including a reported identifier, because there is nothing
  to name. Identifier reasons are still recorded: where an identifier was
  supplied, no eligible activity can match it, so `identifier_not_found` is
  retained as a reason; where none was supplied, `identifier_absent` is
  recorded. `identifier_conflict` is never recorded here, because the named
  activity cannot exist among eligible activities.
- **`insufficient_text`:** the event's normalized matching text contains no
  usable token. No text similarity is computed, so neither the top score nor
  the margin is available; both are unavailable rather than zero. Where the
  reported identifier names an eligible activity, exactly one
  identifier-only candidate row is stored at rank 1. Where the identifier is
  absent or names no eligible activity, no candidate rows are stored and
  neither the top score nor the margin is available, so there is no zero
  score for a consumer to misread as a failed similarity calculation or as a
  strong-match decision.
- **`identifier_conflict`:** the reported identifier names an activity that
  exists among the project's eligible activities, and that activity differs
  from the text-ranked leader. It is therefore recorded only where a
  text-ranked leader exists, which requires both usable matching text and at
  least one eligible activity. The named activity and the leading candidate
  are both annotated.
- **`identifier_not_found`:** the event supplied an identifier and no
  eligible activity in the project matches it. The reason is recorded
  whenever that holds, including where `no_candidates` or
  `insufficient_text` takes precedence as the primary outcome.
- **`low_confidence`:** the leading candidate's combined score is below the
  accept floor. This outranks ambiguity, because a leading candidate below
  the accept floor makes the margin moot.
- **`ambiguous`:** the leading candidate's combined score is at or above the
  accept floor and the margin to the next candidate is below the configured
  margin.
- **`single_strong_candidate`:** the leading candidate's combined score is
  at or above the accept floor, the margin is at or above the configured
  margin, and no identifier conflict or not-found reason applies.

Reasons recorded alongside the primary outcome:

- `identifier_absent`: the event reports no identifier. Informational; it
  never changes the outcome. An event whose report-level observations were
  withheld during extraction supplies no identifier and is recorded this
  way.
- `identifier_agrees`: the reported identifier names the leading candidate.
  Informational only: it never promotes a candidate, relaxes a threshold or
  changes the primary outcome.
- `identifier_matched_without_text`: the reported identifier names an
  eligible activity, but the event has no usable text, so there is no
  ranking for the identifier to agree or conflict with. It is recorded
  alongside the `insufficient_text` outcome and the identifier-only
  candidate row, so that this case stays distinguishable from a textless
  event that named nothing. Informational only, like the two reasons above.
- Every applicable condition above is recorded as a reason, including one
  whose outcome was outranked. An `identifier_conflict` or
  `identifier_not_found` reason therefore remains visible when
  `no_candidates` or `insufficient_text` takes precedence, so identifier
  evidence can never silently resolve or mask conflicting text evidence.

An identifier-only candidate, stored solely because the report names it and
carrying scores of zero because no similarity was computed, is never the
leading candidate for routing and can never produce
`single_strong_candidate`. Every outcome above requires human approval
before any schedule update.

### Matching configuration and evaluation policy

**Scope, recorded 2026-11-13.** This subsection carries the search and
selection provisions of the original **ungated** round, and its text is
kept as the record of that round rather than deleted. Three of its bullets
are **superseded** for any future round:

| Superseded bullet | Governing provision |
|---|---|
Development search grid | **"The re-centred grid"** — the sole authoritative grid, of 600 configurations |
Selection constraints | **"Second revision of the criteria and selection rule"** — the eligibility gates **G1 to G5** |
Selection rule | **"Second revision of the criteria and selection rule"** — the preferences **P1 to P6** |

**Every other provision of this subsection remains in force**, and later
sections depend on several of them: `Configurable parameters`,
`Provisional initial values`, `No qualifying configuration`, `Freeze`, the
`Held-out protocol`, `Evaluation metrics and their denominators` — which
"The interval method, and the design-effect safeguard" cites for the
Wilson definition — and `Dataset adequacy and leakage`. Nothing in this
banner changes any threshold, gate, preference or interval rule; it
records which of two existing statements governs.

The same treatment was already applied to "Revised pre-registered
criteria", whose text is likewise retained under a superseded banner. This
banner exists because that treatment was not extended to this subsection
when it was written, leaving two statements of the grid and the selection
rule in force at once.

Weights and thresholds are configuration, selected on development data and
frozen before the held-out evaluation.

- **Configurable parameters:** the component weights, which sum to 1; the
  candidate floor, below which a candidate is not stored except at rank 1 or
  as identifier evidence; the accept floor, below which the leading
  candidate is low confidence; the margin, below which the leading two
  candidates are ambiguous; and the number of candidates stored.
- **Provisional initial values:** equal component weights, candidate floor
  0.15, accept floor 0.55, margin 0.10, five stored candidates. These are
  provisional until the development selection below has run.
- **Development search grid:** **Superseded** — see "The re-centred
  grid". Retained as the ungated round's record. The configurations
  searched are exactly the product of
  - fuzzy weight 0.30, 0.40, 0.50, 0.60, 0.70, with the TF-IDF weight
    always 1 minus the fuzzy weight;
  - accept floor 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70;
  - margin 0.05, 0.10, 0.15, 0.20;
  - candidate floor 0.10, 0.15, 0.20.
- **Selection constraints:** **Superseded** — see "Second revision of the
  criteria and selection rule", which replaces this point-estimate test
  with gates G1 to G5. Retained as the ungated round's record. A
  configuration qualifies only if it satisfies
  all of a false-strong-match rate at or below 0.05, at least 100 strong
  match claims, stored-candidate recall at or above 0.90, and an escalation
  rate over positives at or below 0.40.
- **Selection rule:** **Superseded** — see "Second revision of the
  criteria and selection rule", whose preferences P1 to P6 reverse the
  accept-floor direction. Retained as the ungated round's record. Among
  qualifying configurations, maximize top-1
  accuracy; break ties by lower escalation rate, then lower fuzzy weight,
  then lower accept floor, then lower margin, then lower candidate floor.
  The rule is fixed before the search runs.
- **No qualifying configuration:** report that none exists, with the search
  grid and the binding constraint for each configuration. No target is
  relaxed and no configuration is selected. The held-out set is not
  generated or run.
- **Freeze:** the selected configuration is recorded under a new matcher
  version, and both are committed, before the held-out evaluation runs.

Held-out protocol:

- The configuration and its matcher version are committed first. The
  held-out evaluation runs once, against that committed configuration.
- Held-out results must not be used to select a configuration, to tune
  weights or thresholds, or to revise acceptance criteria.
- A held-out run that fails its pre-registered criteria is reported as a
  failure, with its error cases. The permitted responses are to accept and
  document the limitation, or to change the design and then evaluate
  against a new held-out split generated from a new seed, with criteria
  pre-registered before that run.
- A repeated run against the same held-out data is not a held-out result
  and is not reported as one.
- If no development configuration qualifies, the held-out set is neither
  generated nor run.

Evaluation metrics and their denominators:

- Positives are events derived from a known activity; negatives are events
  with no corresponding activity. Retrieval recall is undefined for
  negatives, which are therefore excluded from recall denominators.
- **Top-1 accuracy:** events whose leading candidate is the true activity,
  over all positives.
- **Stored-candidate recall:** positives whose true activity appears among
  the candidates actually retained for review, including any identifier
  row, over all positives. This is the operational acceptance criterion,
  because it measures what a reviewer can see.
- **Scored recall at 5 and at 3:** positives whose true activity appears in
  the leading five or three scored candidates before storage pruning, over
  all positives. Diagnostic only.
- **Pruning loss:** positives whose true activity was within the leading
  five scored candidates but is not retained for review, over positives
  whose true activity was within the leading five.
- **False-strong-match rate:** events presented as a single strong candidate
  whose leading candidate is not the true activity, over all events
  presented as a single strong candidate. A negative presented as a strong
  candidate counts as a false strong match. The denominator is the set of
  strong-match claims, not all events.
- **Claim volume guard:** the false-strong-match rate is assessable only
  with at least 100 strong-match claims, which is a hard minimum; 300 is
  the target. Below the minimum the criterion is reported as insufficient
  and fails; an insufficient denominator is never reported as a pass.
- **Interval reporting:** the false-strong-match rate is reported as the
  point estimate, a 95% Wilson score interval for that estimate, and the
  claim denominator, so a borderline result reads as borderline rather than
  as a clean pass.
- **Escalation rate:** positives not presented as a single strong candidate,
  over all positives. Escalation over all events is reported as a
  diagnostic, since a negative that escalates is behaving correctly.
- **Negative strong-claim rate:** negatives presented as a single strong
  candidate, over all negatives. Diagnostic.
- An event with no computable leading candidate still counts in the positive
  denominators as a retrieval failure. It is never excluded.

Dataset adequacy and leakage:

The seeds and minimum sizes in this subsection are those of the original,
ungated evaluation, whose development round ran and failed. They are kept
as the record of that round. A gated evaluation uses the new seeds and
raised minimums pre-registered in "Evaluating the origin gate", and those
supersede the figures here for any future run.

- Development and held-out sets are generated deterministically from
  recorded seeds: `20261101` for development and `20261102` for held-out.
- The two sets are split by project, so no project's activities appear in
  both, and no normalized activity name may occur in both sets. Splitting by
  event rather than by project would leak phrasing between the sets.
- Generated datasets are not committed. They are reproducible from the
  generator and its recorded seeds, and committing them would invite
  inspection of held-out rows.
- Each set requires at least 20 projects, 400 activities, 400 positives, 200
  negatives, and 600 events. Minimum sizes are fixed before any run.
- Both runs report event, positive, negative and strong-claim counts, every
  metric denominator, and whether each criterion was assessable.
- Insufficient held-out evidence is reported as insufficient and failing. It
  is never reported as a pass, and the held-out set is not regenerated and
  rerun to obtain a better number.

### Synthetic generator parameters

Generator parameters are fixed before any run. The experiment is made
deterministic, measurable and reproducible before its results are seen; it
is never adjusted to obtain a better result.

The parameters below are those of the original, ungated evaluation. They
remain in force for everything the gate does not change, and the seeds,
minimum sizes and origin-evidence proportions pre-registered in
"Evaluating the origin gate" supersede them where the two differ. The
partition mechanism itself is unchanged: development draws from partition
A, held-out from partition B, under whichever seeds the run uses.

- **Vocabulary partition:** the phrase vocabulary and the templates built
  from it are partitioned deterministically into two disjoint parts.
  Development draws from partition A under seed `20261101`. Held-out draws
  from partition B under seed `20261102`. The partition applies at the
  vocabulary and template level rather than to generated rows, so no
  generation path can produce a name shared between the splits.
- **Independent generation:** each split is generated from its own seed
  alone. Held-out generation never reads the development set, so a held-out
  dataset does not depend on development output.
- **Overlap validation:** generation asserts that the normalized activity
  names of the two splits have an empty intersection, and that no project
  appears in both.
- **Identifier distribution:** each event's reported identifier is drawn
  deterministically from its own split's generator, in these fixed
  proportions:
  - positive events: 25 per cent name their true activity; 10 per cent name
    a different activity that exists in the same project; 65 per cent name
    nothing.
  - negative events: 15 per cent name an identifier that no activity holds;
    85 per cent name nothing.
- **Counts are reported, never assumed:** the evaluation output reports the
  actual integer counts and every denominator. At the minimum dataset sizes
  the proportions above do not divide into whole numbers of events, so the
  realized counts are the figures of record.
- **Identifier evidence stays evidence:** a correct identifier supports a
  candidate but never accepts it. An incorrect but existing identifier is
  conflict evidence but never rejects a candidate. A non-existent
  identifier is not-found evidence, and is not proof that the event is
  negative. The matching and routing policies are unchanged by this
  distribution.
- **Textless stress cases:** 2 per cent of negative events are generated
  with no usable text, and the dataset metadata records them as synthetic
  stress cases rather than as realistic reports. They count toward the
  negative denominator and toward overall escalation, and are reported
  separately as a diagnostic subgroup. At the minimum dataset sizes this is
  a handful of events: enough to exercise the insufficient-text path, not
  enough to measure it. Unit tests remain the exhaustive verification of
  textless routing.
- **Evidence cache identity:** cached component scores are keyed by event
  identifier and activity identifier. No cache may rely on incidental
  dictionary, set or frame ordering to associate a cached score with its
  candidate.
- **One assembly path:** evaluation ranks, prunes and routes through the
  same code as production matching. It may precompute and cache component
  scores, because those do not depend on the configuration, but it must not
  carry its own ranking, rounding, tie-break, margin or routing logic.
  Equivalence with the production matcher is asserted over complete
  results, not over scores alone.

### Recorded held-out result, 2026-12-13

**This is the outcome of the round the 2026-11-09 amendment governs. It is
a record of a run, not a change of policy: no threshold, gate, preference,
grid value, interval rule or matching rule in this document was altered
before, during or after it.**

- **Outcome: PASS.** Every eligibility gate, G1 to G5, held at **both**
  ends of the human-confirmation envelope. This is the first held-out run
  in this project to pass; the previous one, under the retired seed
  `20261104`, failed at 0.0605 against the same limit.
- **Configuration:** `planbridge-matcher-4`, fingerprint
  `2d0b37345bf7c4dce3b5e0e66b1ca78e05225eab78e61410612477b37813daf0` —
  fuzzy weight 0.30, TF-IDF 0.70, accept floor 0.70, margin 0.05,
  candidate floor 0.10, five stored candidates, reading locator registry
  `locator-lexicon-v1`. Frozen at step 6 before the split was generated.
- **Split:** `locator_held_out`, partition B, `vocabulary-v2`, seed
  **H = 611310571**, dataset hash
  `5ae9ca9e407fb1edf791a455a9fb55ea0b3eaab934e9506aeec91e4c41bde0c8`.
  **H is spent** and joins the retired splits.
- **Stage B structural acceptance passed** as a mandatory gate before the
  run, all six assertions. Both splits carry out-of-lexicon locator
  schemes, and under `vocabulary-v2` they are unknown in **both kind and
  value** — chainage in partition A, room numbering and drawing
  references in B — which is the stronger test the vocabulary versioning
  was adopted to provide. No project, normalized activity name,
  normalized project identifier, or locator value under the same locator
  kind is shared between the splits.
- **Gate classification exactness:** 1.0000 (1080/1080).
- **Pessimistic end**, where no held report is ever confirmed: 417
  admitted events, top-1 accuracy 0.9599 (311/324), stored-candidate
  recall 1.0000 (324/324), false-strong-match rate 0.0217 (6/277) with a
  governing Wilson upper bound of **0.0464**, escalation 0.1636 (53/324).
- **Optimistic end**, where every held report is confirmed correctly: 887
  admitted events, top-1 0.9554 (664/695), recall 1.0000 (695/695), rate
  0.0186 (11/590) with a governing bound of **0.0331**, escalation 0.1640
  (114/695).
- **The margin is thin, and that is part of the result.** 0.0464 against
  a limit of 0.05 leaves 0.0036 of room on 277 claims. It is a pass on
  the upper-bound test that the previous configuration failed, and it is
  not a comfortable one. The 300-claim target is unmet at that end at 277
  claims, and met at the other at 590; the target is aspirational and is
  not a gate.
- **The design-effect safeguard did not bind here.** The estimated design
  effect is 1.0000 at both ends, so Wilson governs G3. It bound at the
  optimistic end of the development run, at 1.5909; it does not on this
  split.
- **The locator rule caught one claim at each end**, 1 of 278 and 1 of
  591, with abstention 0.4245 and 0.4332 and true-claim sacrifice zero at
  both. That is more than the nothing it caught on the development split
  and far too little to attribute this pass to it. **The pass rests on
  the upper-bound criterion and the re-centred accept floor**, and a
  statement that the locator rule fixed the earlier failure would not be
  supported by either run.
- **The blind spot is unchanged and remains undetectable.** 19
  blind-spot reports, all 19 verified, and both blind-spot strong claims
  at each end are false. No synthetic threshold changes this, as this
  document has recorded from the outset.
- **Evaluation integrity:** the run happened once; Stage B was applied
  before it, not after; no criterion was relaxed; no cross-project
  negative was removed; the configuration was frozen and committed before
  the split existed; and NumPy matched the pin, so the run is
  reproducible and was eligible to select nothing further.
- **What this does not establish.** `planbridge-matcher-4` is not the
  production default: `CURRENT_MATCHER_VERSION` is still
  `planbridge-matcher-1`, and promotion is a separate, explicit decision
  that changes what every future match is scored with. A passing held-out
  run licenses the claim that the configuration met its pre-registered
  criteria on data it had never seen. It does not license a claim about
  real reports, which this project has never evaluated against.

### Recorded development selection result, 2026-10-30

This is the outcome of the pre-registered development selection round. It
is a record of a run, not a change of policy: no threshold, constraint,
grid value or matching rule in this document was altered before, during or
after it. The run is reproducible from `evaluation/development_search.py`
against the development split alone.

- **Selection outcome:** no eligible configuration. All 420 configurations
  in the frozen grid were evaluated and all 420 were rejected.
- **Binding constraint:** the false-strong-match rate, for every one of the
  420. The other three constraints were satisfiable: stored-candidate
  recall reached 1.0000 (400/400), escalation over positives 0.2950
  (118/400), and the claim volume exceeded both the 100 minimum and the 300
  target in most cells.
- **Closest configuration:** fuzzy weight 0.30, accept floor 0.70, margin
  0.20, candidate floor 0.10, with a false-strong-match rate of 0.0754
  (23/305), 95 per cent Wilson interval [0.0508, 0.1106], against the limit
  of 0.05. The interval's lower bound is above the limit, so this is a
  clear failure and not a borderline pass. Across the grid the rate ranged
  from 0.0754 to 0.2237.
- **No selected configuration:** `planbridge-matcher-1` remains
  provisional. It must not be described as evaluation-approved, and no
  configuration may be registered as selected on the strength of this run.
- **Failure cause:** every false strong claim was a negative event, and
  every one of those was a cross-project negative: 23 of the split's 96.
  No positive event presented as a single strong candidate had an
  incorrect leading candidate, and all 100 off-schedule negatives and all
  4 textless negatives escalated correctly. The failure is therefore in
  rejecting negatives, not in retrieving the right activity.
- **Known limitation:** matching weighs textual evidence against the
  current project's candidate set. It does not establish whether a report
  refers to work performed in that project, so a statement describing a
  similar activity in another project can be ranked as a strong match. No
  threshold in the grid separates those cases, because the textual
  similarity is genuine and only the project of origin is wrong.
- **Operational safeguard:** unchanged and load-bearing. A strong match is
  a recommendation for human review, never authorization for a schedule
  update. Every outcome requires human approval, so this limitation bears
  on what the matcher may claim, not on what the system may apply.
- **Evaluation integrity:** no criterion was relaxed, no cross-project
  negative was removed from the dataset, no rule was added to suppress the
  failing cases, and the best-scoring configuration was not selected. The
  held-out split has not been generated, read or inspected; seed
  `20261102` and partition B remain untouched.
- **Response, since decided:** the limitation was accepted and documented
  for v1.0, and project-origin verification was adopted as a separate
  prerequisite rather than a change to the matcher. The gate's design and
  its pre-registered evaluation are specified earlier in this section. This
  result stands as the record of the ungated round and is never reused as
  evidence about the gated design.
- **Candidate floor measured as inert:** every cell's metrics were
  identical at candidate floors 0.10, 0.15 and 0.20. The floor pruned
  nothing at any grid value, which confirms that it sits inside the
  scoring noise. Recorded, not acted on.

### Matcher promotion and the matching service

**Specified 2026-12-14.**

#### `planbridge-matcher-4` is the default

New matching runs use `planbridge-matcher-4` and the locator registry it
declares. This is the separate promotion decision that "Recorded held-out
result, 2026-12-13" left open, and it supersedes that record's statement that
the default is `planbridge-matcher-1`.

- Every earlier version stays registered and unedited. A stored result keeps
  the version it names.
- Evaluation rounds that began from `planbridge-matcher-1` name it
  explicitly, so that rerunning them reproduces what was recorded.
- Promotion adds no evidence. The held-out result is on synthetic data, and
  licenses no claim about real reports.

#### The service matches one event in one transaction

1. It locks the event's report in share mode, then the event. A correction
   of the report's origin therefore cannot commit between the gate check and
   the stored results, while events of one report can be matched at once.
2. It consults the origin gate. Unless the origin is `verified`, it returns
   the gate outcome and stores nothing.
3. The eligible activities are all planned activities of the report's
   project. They are not locked.
4. Where the event already has a settled run under the current matcher
   version, it writes nothing and returns that run and its stored results.
5. Otherwise it scores and routes, stores the run, stores the retained
   candidates with rank and explanation, and commits.

Matching writes only matching runs and match results. It changes no planned
activity, and it records no review decision and no audit record.

**Matching runs.** *Amended 2026-12-15; this replaces the earlier rule that
the routing outcome was not stored.* Every matching run that passes the gate
writes one `MatchingRun` in the same transaction as its results, holding the
outcome, reasons, scores and counts the run produced.

- A run that retains no candidate, because the outcome is `no_candidates` or
  `insufficient_text` with no identifier row, stores no match results and does
  not settle the event. A later call may append the next run, so the event can
  be matched again once the schedule changes. Every earlier run is kept with
  its outcome and sequence.
- A later call appends a run only where its outcome, reasons, scores, eligible
  count and stored count differ from the latest run's. An unchanged situation
  writes nothing and returns the latest run, so repeated calls do not
  accumulate identical records.
- A run that stores candidates settles the event and version. Later calls
  return its stored results and its original routing outcome, whatever the
  schedule has become since.
- Results stored before this amendment have no run record. Their outcome is
  reported as unavailable, never recomputed as history. No database holds
  such rows today.

## 6. Approval and transaction contract

- Importing a report does not approve its extracted events.
- Matching does not modify planned activities.
- Only an authorized approval workflow can apply a permitted progress
  update.
- Validate the selected event, activity, project association, and reported
  values before applying an update.
- Record the review decision, before/after values, and audit record.
- Apply the permitted update and audit record in one database transaction.
- Roll back the complete operation if a required write fails.
- Preserve planned schedule dates, durations, dependencies, and baselines.
- Duplicate approval requests must not apply the same event twice.
- Rejected or unresolved events must leave approved schedule data unchanged.

### Review decisions and the approval service

**Specified 2026-12-15, not implemented.** This subsection specifies the
review and approval operations. It adds no rule to the permitted-update
policy in section 7, which governs what an approval may write; it states
who may decide, in what order operations lock, and what each refusal says.

#### Who may be decided, and how often

- An event may be decided only where a `MatchingRun` exists for it under the
  current matcher version. An event that was never matched has nothing for a
  reviewer to review.
- The selected activity may be **any planned activity of the event's
  project**, not only a stored candidate. The audit record states whether it
  was a stored candidate and its stored rank where it was.
- Decisions are append-only. A rejected or clarification-needed event may
  later be approved. Once an event has an approved decision, no further
  decision of any kind is accepted.
- A repeated request to approve an event that is already approved applies no
  second mutation and returns a result saying it was already processed. Any
  other decision on an approved event is refused as `already_approved`.
- A rejection or a clarification request applies nothing, so it does not
  require the origin to be verified. It writes the decision and one audit
  record and never touches a planned activity.
- A rejection or a clarification request **records no selected activity.**
  The decision row carries no activity, so there is no activity to validate,
  no project association to check and no activity lock to take. A request
  that supplies one is refused as malformed, not silently ignored.
- The database enforces that an event has at most one approved decision, by
  a partial unique index on the event where the decision is `approved`. The
  event lock and the already-approved check remain the first line; the index
  is an independent safeguard.

#### Lock order

Every operation that locks more than one row takes locks in this order, and
no operation takes them in any other: the report, then the event, then the
planned activity. Matching, origin correction and approval all obey it.

| Operation | Report | Event | Activity |
|---|---|---|---|
| Matching | share | no key update | none |
| Origin correction | no key update | none | none |
| Approval | share | no key update | no key update |
| Rejection, clarification | share | no key update | none |

The activity lock is taken on the one selected activity only. Approvals of
different events for the same activity therefore serialize on it, so each
sees the result of the one before.

#### The approval transaction

In one transaction, in this order, with every check reading the rows as
locked and never values shown on an earlier review screen:

1. Lock the report, then the event.
2. If the event already has an approved decision, return "already
   processed" and write nothing. This comes first, so a repeated request is
   answered the same way whatever has changed since.
3. Recompute the origin state and require `verified`.
4. Require a matching run for the event, and require the selected activity to
   belong to the report's project.
5. Lock the selected activity and read its stored status and progress.
6. Apply the permitted-update policy: incoming-evidence conflicts, the
   fields to be written, the nothing-to-write refusal, resulting-state
   conflicts, regressions against the acknowledgement, and staleness.
7. Insert the review decision, update only the written fields, and insert
   the audit record.
8. Commit.

Any refusal or failure rolls the whole transaction back, so no decision, no
update and no audit record survives it. The decision, the update and the
audit record commit together or not at all.

Should the approved-decision index ever reject an insert, which the event
lock is meant to prevent, the service rolls the whole transaction back and
answers the request as "already processed", exactly as step 2 does. It never
surfaces a raw database error and never leaves a decision, an update or an
audit record behind.

#### Refusals

A refusal names one reason from this vocabulary and carries the evidence
that triggered it.

| Reason | Meaning |
|---|---|
| `origin_not_verified` | the report's origin is not `verified` at approval time |
| `not_matched` | the event has no matching run under the current version |
| `wrong_project` | the selected activity is not in the report's project |
| `already_approved` | a different decision was requested for an approved event |
| `evidence_conflict` | stage 1 of the conflict check fired |
| `resulting_state_conflict` | stage 2 of the conflict check fired |
| `nothing_to_write` | the event states neither a usable status nor a progress value |
| `regression_not_acknowledged` | a regression has no matching acknowledgement |
| `acknowledgement_mismatch` | an acknowledgement does not match the computed regression, or is malformed |
| `stale_report` | the event's reported date is earlier than that of the latest applied update |

#### Audit records

| Action | Entity | When |
|---|---|---|
| `activity_update_applied` | `planned_activity` | an approval applied an update |
| `review_rejected` | `review_decision` | an event was rejected |
| `review_needs_clarification` | `review_decision` | clarification was requested |

The audit record of an applied update links the decision and the event. Its
creation time is assigned explicitly by the service, while the activity lock
is held, so that the creation times of the updates to one activity follow the
order in which they were applied. The database default is not used for it,
because that default is the start time of the transaction, which can precede
the moment the lock was won. The value is the later of the database statement
clock and one microsecond after the creation time of the latest applied
update already recorded for that activity, so two updates to one activity
never share a creation time. The staleness rule finds the latest applied
update for an activity from these records, using that order. A test must
show that two approvals started in one order and applied in the other are
ordered by application.

## 7. Initial status and progress rules

The initial status vocabulary is:
- not_started
- in_progress
- completed
- blocked
- on_hold
- unknown

Input aliases are mapped to this vocabulary through explicit validation
and normalization rules.

The accepted input aliases are listed below. Matching is case-insensitive;
underscores, hyphens and slashes are treated as spaces and repeated
whitespace is collapsed before lookup. An input that matches no alias is
reported as an error; it is never silently recorded as `unknown`.
Aliases are listed in normalized form, so `n a` matches the input `N/A`.

| Canonical status | Accepted aliases |
| --- | --- |
| `not_started` | `not started`, `notstarted`, `pending`, `to do`, `todo`, `yet to start` |
| `in_progress` | `in progress`, `inprogress`, `ongoing`, `started`, `under way`, `wip`, `work in progress` |
| `completed` | `closed`, `complete`, `completed`, `done`, `finished` |
| `blocked` | `blocked`, `blocker`, `impediment`, `stuck` |
| `on_hold` | `deferred`, `on hold`, `onhold`, `paused`, `suspended` |
| `unknown` | `n a`, `na`, `tbd`, `unknown` |

A status reported for an activity remains an observation. Normalizing it
does not approve a schedule update.

Progress is a percentage from 0 to 100. An absent progress value is
unknown; it must not be interpreted as zero. A reported status and reported
percentage may conflict, so conflicting evidence must be flagged rather
than silently reconciled.

### Permitted update fields

**Specified 2026-12-13, revised the same day after review, and amended
2026-12-14. Design only; not implemented, and no approval service exists to
apply it.** This section
discharges the requirement that "the exact permitted update fields and
conflict-resolution behavior must be defined before implementing the
approval service".

#### What `current_progress` means

Fixed first, because three rules below depend on it and the review found
that they could not be judged without it.

> `current_progress` is **the proportion of that activity's own scope of
> work that has been carried out**, from 0 to 100. It is a measure of work
> done. It is **not** a lifecycle indicator, and it says nothing about
> whether the activity is open, impeded, or closed out administratively.

The consequence that matters: **100 means the work is done, not that the
activity is closed.** An activity whose work is finished may still be
awaiting inspection, sign-off or a dependency, and `blocked` or `on_hold`
is the correct status for it. Treating 100 with those statuses as a
contradiction would reject a commonplace and legitimate report.

`status` is the activity's current lifecycle state, drawn from the
vocabulary in this section. The two fields answer different questions,
which is why both are writable and why only some combinations contradict.

#### Exactly two fields may be written

`PlannedActivity` carries eleven columns. An approved update may write
**two** of them:

| Field | May an approval write it? |
|---|---|
`current_progress` | **yes** — the approved proportion of work done |
`status` | **yes** — the approved lifecycle state |
`planned_start`, `planned_finish`, `planned_progress` | **never** |
`external_id`, `name`, `description` | **never** |
`id`, `project_id`, `source_metadata` | **never** |

**The three planned fields are forbidden by existing text**, not by this
section: "Planned dates and planned progress are not overwritten by
reported progress" and "Preserve planned schedule dates, durations,
dependencies, and baselines." An approval that wrote them would be the
autonomous rescheduling this document forbids throughout.

**Identity and source fields are forbidden because an approval is not an
import.** `external_id`, `name` and `description` come from the source
schedule, and changing them would make a stored match result refer to an
activity that no longer says what it said when the match was computed.
`source_metadata` is import provenance; an approval is not an import and
may not rewrite how the row arrived.

**Why `status` is included.** It is the **simplest consistent way to
maintain current activity state**: the activity has a lifecycle state, a
report states one, section 7's alias table exists to normalise it, and
without this field an approved observation that work is complete could
never be recorded anywhere.

An earlier draft of this subsection argued that section 9's "project
summaries reflect approved progress data" *logically requires* a writable
`status`. **That claim was too strong and is withdrawn.** A summary could
report progress percentages alone, or report that no status has been
approved. Admitting `status` is a design choice made for consistency, not
a conclusion forced by another clause.

#### A field is written only where the event states a value

An approval may write a field **only** where the event carries an explicit
value for it. Where `reported_progress` is unknown, `current_progress` is
left exactly as it was; where `reported_status` is unknown, `status` is
left exactly as it was.

This follows the rule the whole document rests on: "An absent progress
value is unknown; it must not be interpreted as zero."

**A reported status of `unknown` does not overwrite a stored status.**
`unknown` is a member of the vocabulary, so it is a *stated* value, but
what it states is that the source did not know — which carries no
information about the activity. For the purpose of writing `status` it is
therefore treated exactly as an absent status: the stored value stands.

Two consequences follow, and both are stated so that no implementation has
to infer them. A reported `unknown` **never constitutes a regression**,
because it changes nothing. And it never triggers an incoming-evidence
conflict, because there is no asserted lifecycle state for a progress value
to contradict. The stored status that stands can still take part in the
resulting-state check below.

An approval therefore writes one field, both fields, or — where the event
states neither a usable status nor a progress value — **nothing at all**.
An approval that would write nothing is refused rather than recorded,
because an audit record claiming an update that changed nothing
misrepresents what happened.

#### Conflicting evidence blocks the approval

Section 7 requires that "a reported status and reported percentage may
conflict, so conflicting evidence must be flagged rather than silently
reconciled". Under the definition of `current_progress` above, exactly
**three** combinations are contradictions:

| | Condition | Why it is a contradiction |
|---|---|---|
**K1** | `completed` with progress **below 100** | completed asserts the work is done; the percentage asserts it is not |
**K2** | `not_started` with progress **above 0** | not_started asserts no work has been carried out; the percentage asserts some has |
**K3** | `in_progress` with progress of **exactly 100** | in_progress asserts work remains; the percentage asserts none does |

**The three conditions are applied in two stages**, to two different pairs
of values. An approval must pass both.

| Stage | Status and progress examined | Refusal reason |
|---|---|---|
| 1. Incoming evidence | the two values the event itself states | `evidence_conflict` |
| 2. Resulting state | the two values the activity **would hold** after the approval | `resulting_state_conflict` |

**Stage 1** examines only what the event states, without reference to the
activity. A contradiction here cannot be resolved by preferring the
activity's stored values.

**Stage 2** runs only where stage 1 passes, so that no resulting state is
ever built from contradictory evidence. It constructs that state field by
field:

- a field the approval **will write** takes the event's value;
- a field the approval **will not write**, because the event states no
  value or states a status of `unknown`, keeps the stored value.

K1 to K3 are then applied to the pair, wherever both values are known. A
condition that needs a value which is unknown cannot fire.

Stage 2 reads the stored values from the activity **inside the approval
transaction, under its row lock**, never from values shown on an earlier
review screen.

**Nothing is inferred to make a state consistent.** The approval never
writes, derives or adjusts a field the event does not state. A report that
states one field, where changing only that field would contradict the other,
is refused; the remedy is a report that provides the necessary corrected
evidence.

**Only the resulting state is judged, not the stored one.** An activity whose
stored values already contradict each other can be corrected by an approval
whose resulting state is consistent. One whose resulting state would still
contradict is refused.

**The refusal says which stage fired**, using the reason in the table above,
with the condition (K1, K2 or K3) and both values examined. For
`resulting_state_conflict` it also says, for each value, whether it came from
the event or from the stored activity.

**A regression acknowledgement never overrides a conflict in either stage.**
Both stages are evaluated before acknowledgements are matched, and a
conflicted approval is refused whatever the decision acknowledges.

Every other combination is free of conflict at either stage, and three
cases are called out because the review asked for them. The verdicts
describe the pair being examined:

| Case | Verdict | Reason |
|---|---|---|
`blocked` or `on_hold` at **100** | **not a conflict**, and no diagnostic is recorded | the work is done and closure is impeded; this is ordinary construction reporting, and a legitimate state under the definition of `current_progress` |
`in_progress` at **0** | **not a conflict** | an activity can be mobilised, with materials delivered and nothing yet installed, and report no measurable progress |
`completed` with progress **absent** | **not a conflict** | an absent percentage is unknown, and the rule above already leaves `current_progress` untouched |

An absent percentage being no conflict in the evidence does not excuse the
resulting state: `completed` with progress absent passes stage 1, and is
refused at stage 2 where the stored progress is known and below 100.

##### Examples

"Silent" means the event states no value for that field.

| # | Stored | Event states | Resulting state | Outcome |
|---|---|---|---|---|
| 1 | `in_progress`, 40 | `completed`, 80 | not built | refused, `evidence_conflict` K1 |
| 2 | `completed`, 100 | progress 40; status silent | `completed`, 40 | refused, `resulting_state_conflict` K1 |
| 3 | `completed`, 100 | `in_progress`; progress silent | `in_progress`, 100 | refused, `resulting_state_conflict` K3 |
| 4 | `in_progress`, 40 | `completed`; progress silent | `completed`, 40 | refused, `resulting_state_conflict` K1 |
| 5 | `not_started`, 0 | progress 30; status silent | `not_started`, 30 | refused, `resulting_state_conflict` K2 |
| 6 | `completed`, 100 | `unknown`, 40 | `completed`, 40 | refused, `resulting_state_conflict` K1 |
| 7 | `completed`, 100 | `in_progress`, 40 | `in_progress`, 40 | no conflict; needs both regression acknowledgements |
| 8 | `completed`, 40 (already inconsistent) | `in_progress`; progress silent | `in_progress`, 40 | no conflict; needs `completion_withdrawn` |
| 9 | `completed`, 40 (already inconsistent) | progress 100; status silent | `completed`, 100 | no conflict |
| 10 | `completed`, 40 (already inconsistent) | progress 60; status silent | `completed`, 60 | refused, `resulting_state_conflict` K1 |
| 11 | `in_progress`, 100 (already inconsistent) | `blocked`; progress silent | `blocked`, 100 | no conflict |
| 12 | `in_progress`, unknown | `completed`; progress silent | `completed`, unknown | no conflict |

#### Blocking a conflicted approval is a deliberate safety restriction

**A conflict refuses the approval even where the reviewer approved the
event.** This is stated plainly as a restriction rather than as a
discovered truth:

> For v1.0 an enumerated conflict is a **hard block**. The system declines
> to apply an update derived from an observation that contradicts itself, or
> one that would leave the activity contradicting itself, and no reviewer
> action available in v1.0 overrides that.

The reviewer decides *which activity* a statement describes. They are not
being asked whether a contradiction is true, and v1.0 gives them no way to
say that it is.

**Overriding a conflict would require a separately defined
conflict-resolution workflow**, which this document does not provide. Such
a workflow would have to state which of the two contradicting values is
authoritative, record that the reviewer asserted it against the source,
and carry that assertion into the audit trail — the same shape the origin
gate uses for an assertion made against conflicting source metadata. Until
that exists, the honest remedy for a refusal at either stage is a corrected
report, not a stronger approval.

#### Regression requires a structured acknowledgement

A later report may legitimately revise progress downward, and a project
may genuinely reopen completed work. Neither may happen quietly.

There are exactly two regression types. Each concerns one field.

| Type | Field | Condition, comparing the stored value with the value the approval would write |
|---|---|---|
| `progress_decrease` | `current_progress` | both values are known and the value to be written is **lower** |
| `completion_withdrawn` | `status` | the stored status is `completed` and a **different** status would be written |

A field the approval does not write cannot regress. A stored
`current_progress` that is unknown cannot be decreased, and an equal value
is not a decrease. A reported `unknown` is never written, so it cannot
withdraw completion.

> An approval that would cause either regression is refused unless the
> review decision acknowledges **each** regression it causes.

**One approval may cause both.** A stored `completed` at 100, followed by
an event stating `in_progress` at 40, is consistent in itself and raises no
conflict, yet lowers progress and withdraws completion. The two are
acknowledged separately, each with its own values and its own reason.

**The acknowledgement is part of the reviewer's authorisation, and is
stored on the `ReviewDecision`** in `regression_acknowledgements`. It is
structured, not free text, so that it can be queried, tested and audited
rather than merely read. It is a JSON object keyed by the affected field,
holding one entry per regression:

```json
{
  "current_progress": {
    "type": "progress_decrease",
    "field": "current_progress",
    "previous_value": "100.00",
    "proposed_value": "40.00",
    "reason": "Re-inspection found the second bay not poured."
  },
  "status": {
    "type": "completion_withdrawn",
    "field": "status",
    "previous_value": "completed",
    "proposed_value": "in_progress",
    "reason": "Activity reopened following the same re-inspection."
  }
}
```

Keying by field means a decision cannot carry two acknowledgements of the
same regression, and no ordering of entries carries meaning. All five
elements of an entry are required. `reason` is non-blank free text stating
why, recorded beside the structured elements rather than instead of them; a
`comment` on the decision does not satisfy it. Progress values are strings
with exactly two decimal places, so that no value passes through binary
floating point. An entry's presence is the acknowledgement: there is no
separate flag.

**A decision with no regression stores no value at all**, not an empty
object. Only an `approved` decision with a selected activity may carry one.

**Validation happens before the approval is applied.** Inside the approval
transaction, against the activity as currently stored and locked, the
service computes the regressions the update would cause and requires the
acknowledgement to match them exactly:

| Refused where | Why |
|---|---|
| a computed regression has no entry | it has not been acknowledged |
| an entry has no computed regression | it claims a change that will not happen |
| `previous_value` differs from the stored value | the activity changed after the reviewer saw it |
| `proposed_value` differs from the value to be written | the reviewer authorised something else |
| an entry is malformed or its `reason` is blank | it cannot be tested or audited |

A refusal writes nothing: no decision, no update and no audit record. The
database additionally enforces the shape of the stored object. It cannot
check that the entries match the activity, or that a needed entry is
present; those are the service's obligations.

**The acknowledgement is also recorded in the audit trail**, as described
under "Audit record contents for an applied update".

**This is not a prohibition on going backwards.** It is a prohibition on
going backwards *by default*, so that a mistyped report cannot erase
approved progress behind an audit entry that looks ordinary.

#### Reported dates are days, and staleness follows from that

`ProgressEvent.reported_date` is a **calendar date**, not a timestamp. The
schema stores day granularity, so no finer ordering exists to read.

> An approval is refused where the event's `reported_date` is **strictly
> earlier than** the `reported_date` of the event behind the most recently
> applied update for that activity.

Three consequences, each stated because the review asked for them:

- **Equal reported dates are permitted.** Two events dated the same day
  carry no evidence of their order, because the schema records none.
  Refusing the second would be treating an absence of ordering evidence as
  proof of staleness, which contradicts the reading this document applies
  to an uncomparable project identifier and an unavailable score. It also
  has a practical consequence worth having: a same-day correction can be
  approved.
- **Where no update has yet been applied to the activity, the check does
  not apply.** There is no predecessor to be earlier than, so no staleness
  can be established. The first approval for an activity is never refused
  on this ground.
- **Where either date is unknown, the check does not apply**, for the same
  reason.

The ordering evidence is the reported date rather than the import or
approval time, because the order in which two reports were imported says
nothing about the order of the work they describe.

**The limitation this leaves is recorded rather than designed around.**
Day granularity cannot order two reports describing the same day, so a
same-day pair can be applied in either order and the later-applied one
wins. Finer ordering would need a timestamp on the reported observation,
which is a schema change and is not proposed here.

#### What an approval may never do, restated

- Create a `PlannedActivity`. Only an import creates activities.
- Write any activity outside the event's own project, which section 6
  already requires be validated.
- Apply the same event twice; section 10 governs that.
- Write anything at all where the origin is not `verified` at approval
  time, inside the transaction; section 5's gate behaviour governs that.
- Write anything where the event is unresolved or the decision is
  `rejected` or `needs_clarification`; section 3.6 already requires it.

#### Audit record contents for an applied update

The before and after values of **exactly the fields written**, and no
others. A record listing a field the update did not change would imply a
write that did not happen; one omitting a field it did change would hide
one.

Where the decision carries regression acknowledgements, the audit record's
`after_state` also holds an unaltered copy of the whole object under the
key `regression_acknowledgements`. That key is reserved and is not a field
of the activity, so it claims no write. The copy makes the audit trail
readable on its own; the `ReviewDecision` remains the authorisation.

The `after_state` of an applied update also holds the reserved key
`selection`, stating whether the selected activity was among the event's
stored candidates and, where it was, its stored rank. It too claims no
write.

#### Decisions this section does not take

- **The conflict-resolution workflow** that would let a reviewer override
  an enumerated conflict, described above and deliberately absent.
- **The corrected-report path** for an event refused at either stage.
- **Whether an approval may ever write a field the event does not state**,
  which this section answers no for v1.0 and which would need its own
  justification to revisit.

## 8. API and data-handling principles

- Use JSON for application API request and response bodies.
- Use consistent identifiers and ISO 8601 date/time representations.
- Validate requests at the API boundary and enforce data integrity in
  the database where appropriate.
- Return actionable validation errors without exposing secrets or
  internal stack traces.
- Keep original report evidence separate from normalized matching text.
- Do not introduce autonomous schedule changes.
- Keep the initial implementation within the frozen monolithic
  React/Vite and FastAPI architecture.

## 9. MVP acceptance criteria

The MVP is acceptable when:

- Planned activities and progress reports can be imported and validated.
- Original report text and source provenance are preserved.
- Structured events can be matched to ranked candidate activities.
- Matching results include scores, explanations, and ambiguity handling.
- Human review is required for uncertain cases.
- Unapproved, rejected, and unresolved events cannot mutate schedule data.
- Approved changes and audit history are committed atomically.
- Project summaries reflect approved progress data.
- Unit and API tests cover validation, matching, review, transactions,
  and audit behavior.
- Matching quality is evaluated on a held-out synthetic test set.
- Evaluation reports stored-candidate recall, the false-strong-match rate
  and the escalation rate, each with its denominator stated, together with
  the event, positive, negative and strong-claim counts for the development
  and held-out runs.

**The held-out criterion is met, as of 2026-12-13.** Every clause of the
statement that previously stood here — that no configuration had been
frozen, that the held-out set had not been generated, and that the
criterion was unmet — is now false. `planbridge-matcher-4` was frozen at
Phase C step 6 and passed a single held-out run under seed **H** at step
7, with every gate holding at both ends of the human-confirmation
envelope. See "Recorded held-out result, 2026-12-13" in section 5 for the
figures, the denominators and the qualifications that travel with them.

The criterion itself is unchanged, and so is every threshold it reads.
What changed is the evidence, not the bar.

Two of the other criteria above remain unmet, and this result does not
touch them: project summaries reflecting approved progress data, and API
tests covering review, transactions and audit behaviour, because no
approval workflow, matching persistence or HTTP surface exists yet.

### Test execution prerequisites

- Unit tests must not require a database connection.
- Database integration tests run against a dedicated test database. They must
  never fall back to the development database: a configured database other
  than the dedicated test database is an unconditional failure, in every
  mode.
- When integration tests are requested explicitly, an unavailable database or
  a test database behind the latest migration must fail clearly. A run that
  silently skips its integration tests and reports success is not acceptable.
- Test setup never creates, drops, truncates or migrates a database.

## 10. Concurrency and idempotency

- Approval must revalidate the event, selected activity, project association,
  and permitted update fields inside the database transaction.
- Specified but not implemented: approval also revalidates that the
  report's origin is `verified` inside the same transaction, and an origin
  that is no longer verified blocks the approval. See "Origin gate
  behaviour" in section 5.
- The approval workflow must prevent concurrent requests from applying the
  same progress event more than once.
- Use PostgreSQL transaction and row-locking capabilities where appropriate
  to serialize competing approvals.
- If the event has already been approved, a repeated approval must not
  apply another mutation. Return a clear result indicating that it was
  already processed.
- If the activity changes between review and approval, revalidate the
  proposed update against the current stored state before applying it.
- A failed validation or database write must not leave a partial approval
  or an audit record claiming that an unsuccessful update was committed.
- Tests must cover duplicate approvals, conflicting approvals, transaction
  rollback, and preservation of unchanged schedule fields.
- The same rule applies wherever a check decides whether to write: a read
  followed by a conditional insert must be serialized by the database, not
  by assumption. Under the default read-committed isolation an uncommitted
  insert is invisible to a competing transaction, so an unlocked
  check-then-insert admits duplicates. Tests covering such a check must
  exercise it from more than one connection, since a single session cannot
  reproduce the interleaving.
- Matching is such a check. It locks the progress event before testing
  whether results already exist for the matching configuration, so two
  concurrent attempts cannot both find none and both insert. The lock is per
  event, and planned activities are not locked, because matching only reads
  them and must not block imports.
- A test for a lock of this kind must fail when the lock is removed. A
  holder that takes a conflicting lock on a parent row can block the child
  insert through the foreign key check alone, which would make such a test
  pass whether or not the code locks anything.
