# Milestone 4.1 development report

Implemented **2026-11-25**: browser operation of the existing local procurement
pipeline. No next-milestone features were implemented.

## Repository assessment and plan

Reviewed AGENTS.md, README, Milestones 1–4, source documentation, environment/settings
loading, connectors, ingestion, normalized persistence, assessment/staleness,
reporting, CLI, explorer queries, Flask security/templates and tests. Existing
source runs already retain ingestion counters, windows, checkpoints and coverage;
reviews are stored separately from imported data and assessments. Reused these
services rather than introducing a parallel pipeline.

Baseline: **236 passing tests** in `.venv` (system `pytest` is unavailable). Repository
files were already untracked on arrival; no git reset, cleanup or commit was made.
The operational database was available; all development writes used temporary
SQLite databases or an explicit backup copy.

Plan executed incrementally: add durable operation history and local execution
locking; expose ingestion/assessment; add dashboard/review/report controls; exercise
failure/security cases; run controlled Chrome validation and update documentation.

## Delivered features

- Sources retains readiness, counts, latest attempts/successes and paginated source
  runs. Adds enabled/configured explanations, credential-free connector settings,
  targeted profile codes and browser ingestion controls for NYC and SAM.
- Per-source lookback/record limits, SAM targeted/configured/broader discovery and
  request budget, ingestion-only dry run, and individual Ingest and Assess actions.
  Dry runs retain job history but never create opportunities or source runs; they
  still consume API quota. No fixture-path input or new connector is exposed.
- Dashboard Refresh and Assess independently refreshes enabled/configured sources,
  preserves successful writes after another failure, and assesses new/stale stored
  records. Missing configuration/disabled sources are explicitly skipped.
- Operations supports unassessed-only, stale-only, combined new/stale, and explicit
  complete reassessment. CLI `assess` shares the extracted `assess_pending` service;
  existing deterministic scoring and evidence requirements are unchanged.
- Persistent queued/running/completed/partial/failed statuses, start/end timestamps,
  sanitized errors, requested parameters, per-source counters and metadata, skipped
  reasons, assessment counts, and report links. Latest 30 jobs are displayed; all
  history is retained in SQLite. Reload for progress; normal browsing stays available.
- Capped browser imports with unproven window completeness are partial, including
  their source-run entries. Successful HTTP calls never imply exhaustive coverage.
  Unexpected pipeline exceptions preserve counters and earlier records while
  reporting a sanitized partial/failure. Existing CLI capped-success behavior and
  explicit coverage metadata remain compatible.
- Dashboard retains existing metrics/navigation, adds operation-specific inserted,
  newly assessed and total assessed counts, current/latest operation, and links to
  today's UTC first imports and high-relevance unreviewed records. Existing source
  latest-success, unassessed and stale metrics continue to use actual stored data.
- Explorer adds first-import date filtering. Existing New review state, freshness
  filters and filter-preserving detail/back links support daily review. Human notes,
  decisions and next actions survive imports/reassessment. No CRM or review-history
  subsystem was introduced; an updated-since-review filter remains out of scope.
- Reports page generates combined or source-specific Markdown through the existing
  writer, 1–100 entries per section. Reports are viewed as plain text or downloaded;
  dated filenames and the configured reports directory bound access. Symlinks are
  refused. Same-day/source generation replaces the previous file, as in the CLI.
  Reporting sanitizes source facts before Markdown formatting, with another
  credential-redaction check before browser delivery.

## Execution architecture and database changes

**Schema v3** adds an `operations` table containing kind/status, UTC start/end,
validated parameter JSON and sanitized result JSON. A partial unique index permits
only one queued/running row. The existing `PRAGMA user_version` migration sequence
transactionally upgrades v1→v2→v3 without changing opportunity, observation, review
or assessment contents. Take a backup before first production startup; old v2 code
cannot open v3. No operational database was migrated during development.

A daemon thread owns a separate SQLite connection. Imports/assessments use the
existing short transactions; request-local connections remain separate, so reads
and review saves can continue. Source failures are isolated; completed writes are
retained. No thread shares a SQLite connection with a Flask request.

A nonblocking `fcntl.flock` on a database-adjacent `.operations.lock` file is acquired
before enqueue and held through completion. Duplicate/concurrent browser submissions
return HTTP 409; there is no backlog. The canonical database path makes multiple
local web instances coordinate. CLI ingestion/assessment/report/init writes use the
same lock (except dry runs and in-memory databases); CLI reads remain available.
SQLite still serializes short human-review transactions safely. This targets the
existing Ubuntu workstation and local filesystem, not distributed/network storage.

The daemon does not delay application exit. Wait for completion before Ctrl+C.
Abrupt shutdown retains committed work and releases the OS lock. At the next startup
or submission, recovery acquires that lock before marking unfinished operations and
source runs failed with an interruption warning. It does not infer success or resume
network calls. Interrupted source counters can be incomplete. Thread-start failures
also leave a failed history entry and release the execution lock.

No Redis, Celery, queue service, scheduler, worker process, ORM or framework was added.
**No new third-party dependencies.** Flask remains optional and lazily imported by
the CLI web branch. Threading, fcntl and JSON use the standard library. Profile files
retain existing per-request/per-operation loading; TOML source settings are captured
at startup and environment changes require restart.

## API behavior and defaults

Inspection confirmed SAM performs separate NAICS/PSC union searches, deduplicates
notice IDs, and enforces shared result/search limits. A low record count can still
cost multiple API calls. Targeted query order can bias capped results toward earlier
codes. Search attempts now include failed search calls in metadata; CLI transport
retries can add HTTP calls beyond that search counter.

Browser defaults respect lower settings and cap defaults at NYC **30 days / 100
records**, SAM **14 days / 25 records / 2 search attempts**. Form overrides allow
1–365 days, 1–1,000 records and 1–10 SAM search attempts. SAM browser transport has
zero retries, and HTTP 429 stops immediately in both CLI and browser. Existing
bounded CLI transient/transport retry handling remains. No universal allowance or
remaining account quota is claimed. Descriptions and attachments are not requested.

Source enablement is configured by `[nyc].enabled` / `[sam].enabled`; absence means
enabled. NYC token remains optional; SAM key is required. Explicit CLI ingestion
remains available for a source disabled for browser refresh. Readiness is separate
from a successful source run and from QTB's contractual eligibility.

The user reports SAM access now works after resolving SAM_API_KEY. This milestone
performed **no live integration requests**; that report is not relabeled as an
independent live validation. Existing endpoint/access-method limitations remain.

## Files created or modified

Created:

- `src/procurement_guru/operations.py`: assessment service, validation, worker,
  locking, recovery, durable operation history and execution orchestration.
- `src/procurement_guru/templates/_ingest_form.html`, `operations.html`,
  `reports.html`: operation controls, results/history and safe report UI.
- `tests/test_operations.py`: offline operation, concurrency, security, migration,
  failure and browser-route workflows.
- `docs/milestone-4.1.md`: implementation and validation report.

Modified:

- `db.py`: schema v3 and migration/index.
- `config.py`, `config/settings.example.toml`: validated source enablement and docs.
- `cli.py`: pass selected configuration into web startup, share assessment service
  and coordinate write operations with browser execution.
- `pipeline.py`: sanitized unexpected failures with retained counts/partial writes.
- `connectors/sam_gov.py`: attempted-search metadata and immediate 429 stop.
- `report.py`: sanitize source evidence before Markdown formatting.
- `web.py`, `explorer.py`: operation/report routes and context, safe report delivery,
  readiness/settings and first-import date filter.
- Existing templates `base.html`, `dashboard.html`, `sources.html`,
  `opportunities.html`: navigation, operations, results and import filter.
- `tests/test_assessment.py`, `test_cli.py`: expected schema version advanced;
  `test_sam.py`: 429 now tested as a no-retry error; invalid Retry-After handling
  remains tested on retryable 503 responses.
- `README.md`, `docs/sources.md`: operating instructions and current validation limits.

AGENTS.md and dependency declarations remain unchanged. Generated databases,
reports, screenshots, logs and browser-validation scripts remain ignored under data/.

## Automated validation

**262 tests passed**: 236 baseline cases plus 26 new offline operational cases.
Tests use mocked connectors/HTTP and temporary databases, requiring no external
credentials or live procurement API access. Existing assertions were retained apart
from intentional schema-version and 429-policy updates.

Coverage includes browser ingestion, ingestion followed by assessment, all-source
refresh, unassessed/stale/full modes, current-assessment skipping, readiness and
source disablement, parameter bounds, queued/running/final states, cross-manager
concurrent-operation rejection, browsing during slow retrieval, interrupted/start
failure recovery, retained partial writes, unexpected exception sanitization,
credential redaction, review preservation, dashboard operational values, first-import
filtering, report generation/view/download, source filters, traversal/symlink refusal,
CSRF/Origin checks, schema migration, attempted-call counting, SAM discovery modes
and request budgets, and CLI locking/read/assessment compatibility. Existing web
suite continues to cover escaping, Host validation and optional Flask behavior.
Source/tests also compiled successfully.

## Browser validation on a database copy

Backed up `data/procurement.sqlite3` using SQLite's read-only source connection and
backup API to ignored `data/milestone-4.1-validation.sqlite3`. Initial copy contained
**532 opportunities**. Only that copy was migrated, imported, assessed or reviewed.
The original database's SHA-256 remained unchanged after validation.

Launched the actual CLI web command on `127.0.0.1:5057` with a controlled local
configuration and fixture-backed NYC/SAM adapters. Used headless Google Chrome via
the existing local Playwright validation installation; neither is a new application
or automated-suite dependency.

Verified:

1. Source readiness/configuration renders without credentials.
2. Browser NYC ingestion starts and navigation to Opportunities remains responsive
   during deliberately delayed retrieval.
3. Operation results show completion; assessment-only workflow runs.
4. SAM broader ingestion followed by assessment completes with controlled responses.
5. Combined targeted Refresh and Assess retains both sources and shows **partial**
   after the configured search budget prevents a complete union search.
6. Current assessment filtering finds opportunities; detail shows keyword/relevance
   explanations and eligibility caveats.
7. Reviewer notes, next action and Shortlisted decision save on the copy.
8. Combined Markdown report generates and can be retrieved safely without credentials.
9. Dashboard, Sources, Operations and Reports fit a 390px viewport without page
   overflow; no browser script errors were observed.

Copy ended at **536 opportunities** (four added synthetic fixture records). Recorded
jobs: ingestion completed, assessment completed, individual refresh completed,
combined refresh partial, report completed. These are usability/persistence checks,
not qualifications of procurement leads. No live NYC/SAM calls were made.

Local artifacts: `data/milestone-4.1-browser-results.json`,
`data/milestone-4.1-operations.png`, controlled validation script/config/log, the copied
database and `data/milestone-4.1-reports/`. They are ignored and contain no live key.

## Security and limitations

Localhost binding, disabled debug/reloader, optional Flask packaging, trusted local
Host validation, CSRF tokens, same-origin checks, SameSite/HttpOnly cookies, escaped
source content, credential redaction, request-size bounds and security headers remain.
All new state changes use protected POST forms. Sources/modes/limits are allowlisted;
no shell commands, shell evaluation, browser-selected filesystem paths, uploads,
external assets or arbitrary procurement URLs are executed. Report content is served
as plain text with nosniff and optional attachment headers.

Known limits: one operation and one local user; manual status reload; no automatic
resume/cancellation/schedules; latest 30 jobs in UI; interrupted counters may be
incomplete; same-day report replacement; existing one-current-assessment/review
storage; source lookbacks can miss amendments; capped/targeted searches are biased;
missing solicitation scope/eligibility still requires human verification. Lock files
must not be removed during execution. No distributed-filesystem guarantee. No live
quota/coverage measurement was attempted. Full bid/no-bid scoring remains absent.

## Recommended next milestone

Use the browser workflow to review 20–30 real notices and identify 3–5 qualified
leads only when evidence supports them. Record false positives, missing information,
prime/subcontract feasibility and a concrete next action. Choose the next engineering
milestone from observed review friction and business yield. No additional connector,
AI, document analysis, proposal generation, email, authentication or deployment was
implemented here.
