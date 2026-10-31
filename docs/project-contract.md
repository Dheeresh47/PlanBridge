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

- The development search is unchanged in purpose and in grid. It still
  searches the same 420 matching configurations; it simply evaluates them
  over the events the gate admits.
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

#### Protocol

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

#### Not specified here

The generator's phrasing for project names and codes; the report layer's
field names; and how the envelope is presented in the report output. None
of them changes a criterion or a denominator.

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
- **Development search grid:** the configurations searched are exactly the
  product of
  - fuzzy weight 0.30, 0.40, 0.50, 0.60, 0.70, with the TF-IDF weight
    always 1 minus the fuzzy weight;
  - accept floor 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70;
  - margin 0.05, 0.10, 0.15, 0.20;
  - candidate floor 0.10, 0.15, 0.20.
- **Selection constraints:** a configuration qualifies only if it satisfies
  all of a false-strong-match rate at or below 0.05, at least 100 strong
  match claims, stored-candidate recall at or above 0.90, and an escalation
  rate over positives at or below 0.40.
- **Selection rule:** among qualifying configurations, maximize top-1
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

The exact permitted update fields and conflict-resolution behavior must
be defined before implementing the approval service.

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

The held-out criterion above is currently unmet and gated: the development
selection round found no eligible configuration, so no configuration has
been frozen and the held-out set has not been generated. The criterion is
unchanged; see the recorded development selection result in section 5.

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
