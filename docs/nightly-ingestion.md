# Nightly ingestion: three stages

1. **Complete source traversal and coverage reporting (implemented here).** Explicit
   exhaustive single-source ingestion, declared scope, quota/safety boundaries,
   durable coverage results and offline regression tests.
2. **Batch orchestration (future).** Run the source list sequentially under one
   lock, aggregate failures, assess records and generate a report even after partial
   ingestion. Allocate remaining SAM account allowance across the batch/reruns.
3. **Scheduling and operations (future).** Install a systemd oneshot service/timer
   for 23:00 America/New_York, missed-run handling, operational monitoring and a
   supervised rollout. No units, cron jobs or batch command are installed here.

## Stage 1 source audit — 2026-12-01

This is a code/configuration audit against the connector registry and the recorded
2026-11-25 validations in [sources.md](sources.md), not a new live validation. No
historical network pull or operational database import was performed. "Exhausted"
means the declared query or selected snapshot was traversed; it does not establish
complete portal history, eligibility, or authoritative current availability.

| Source | Supported scope and filters | Pagination and exhaustion evidence | Existing bounded truncation / access limitations |
| --- | --- | --- | --- |
| `nyc` | NYC-local `start_date` publication calendar window; fixed `section_name='Procurement'`; includes awards and informational notices | SODA zero-based row offsets, stable `start_date DESC,request_id DESC,:id DESC`; a short/empty page proves query traversal ended | Default 30-day lookback / 100 rows, pages 100. Up to 1,000/page; no verified fixed anonymous quota. Missing publication dates are excluded by query. Old amendments outside the window are missed. |
| `delaware` | NYC-local `opendate` window over the weekly informational open-bid snapshot | Shared SODA pagination; short/empty terminal page | Same 30/100/100 defaults. Optional token; shared anonymous throttling, no verified fixed quota. Snapshot does not include full history or prove live status. |
| `montgomery` | NYC-local `issuancedate` window, including active/closed/cancelled records | Shared SODA pagination; short/empty terminal page | Same 30/100/100 defaults. Recorded dataset describes seven years of retained notices; future issuance dates exist and are excluded unless explicitly included. Optional token, no verified fixed quota. |
| `sam` | Inclusive UTC `postedFrom`/`postedTo`, at most one year/query. Type filters plus NAICS × PSC union searches (maximum 25 combinations); state/ZIP restrict place of performance. Latest API versions, no description/attachment retrieval | Zero-based **page index**, fixed page size ≤1,000; reported total and page consistency checked. Every query in every date partition must finish | Core defaults 30 days/100 rows/100 per page; example config uses 14 days. Default 10 search calls, configured maximum 100. Role/account quota must be verified; no universal allowance assumed. Live authenticated validation is still pending in the registry. Exhaustive mode requires a verified remaining request budget and disables transport retries. |
| `passport` | One official `rfxData.js` snapshot or configured local file. Inclusive NYC-local release-date window; undated/unparseable dates retained for review; no hidden lifecycle filter | Whole file parsed and schema/unique IDs validated before writes; all matching rows must be selected | Default 30 days / 100 matches; 20 MB file ceiling. No pagination or detail/package retrieval. No published fixed quota recorded; one paced/retried download. Local file processing is not upstream refresh. |
| `world_bank` | Inclusive UTC publication window via verified `submission_strdate`/`submission_enddate`; no extra category/country filter | Zero-based `os` row offsets, pages capped at 100, `submission_date desc`; response total/offset checked; repeated IDs, empty premature or short premature pages fail | Default 30 days / 100 rows. Public API without key; no contractual fixed quota established. Offset reads are not immutable snapshots. Historical earliest available date is unverified. |
| `undp` | Authorized current listing HTML only, inclusive UTC publication window; undated rows retained | One listing download; matching rows selected without pagination. `snapshot_selection_complete` proves only local listing traversal; `complete_window` remains false | Default 30 days / 100 matches; 20 MB snapshot ceiling. No complete historical access established. Existing bounded authorization is not unrestricted portal access. Detail enrichment is separately opt-in (0–50 reads, default 0, cached 7 days), never made exhaustive by this mode. |
| `checkbook` | Inclusive registration dates; fixed registered expense contracts. Optional purpose, agency, industry, expense category, vendor code, amount range; vendor-name filtering is local. Existing `registration_after/before` override generic dates | One-based `records_from`, pages ≤1,000, reported match count. Scan every transaction before selecting highest numeric contract version; malformed/truncated/repeated pages fail before this batch writes | Core default 30 days/100 scanned transactions; example config uses 365 days/50 per page. Anonymous XML POST verified; no fixed quota established. Registration windows miss older ongoing contracts/amendments outside scope. Award/partner intelligence, never active bid leads. |
| `nyscr` | Selected local `.eml` file/directory only, no publication-date filter; latest dated snapshot per CR number within a complete batch | No pagination or network access; all selected files read before yielding final snapshots | Default 100 distinct notices/invalid blocks, ≤200 files, ≤2 MiB/file, no recursion/symlinks. Exhaustive mode retains file limits. Real email layout remains unverified. No upstream refresh, supported API, mailbox integration or historical portal access. |

All paginated connectors retain request intervals, timeouts, maximum response sizes,
and existing retry/Retry-After handling. Standard defaults are 30-second timeout,
two retries and 0.25-second page interval; source sections can override these (the
example config uses 1 second for SAM/Checkbook and a 60-second Checkbook timeout).
HTTP 401/403 means unavailable access; HTTP 429 is separately reported as quota
exhaustion after the source's existing retry policy. Bulk/SAM 429 is never retried.
No authentication, CAPTCHA or access control bypass is added.

## Configuration and CLI

Existing commands stay bounded unless `--exhaustive` or source TOML
`exhaustive=true` is explicitly selected. `--bounded` overrides that TOML setting.
Browser operations keep their existing bounded windows/caps regardless of exhaustive
CLI settings. Canonical `--fixture` continues using `--limit`; source-shaped SAM,
PASSPort and NYSCR fixture inputs support exhaustive validation.

New source-specific TOML/CLI settings:

| TOML | CLI | Meaning |
| --- | --- | --- |
| `exhaustive` | `--exhaustive` / `--bounded` | Use separate exhaustive scan ceiling instead of `limit` |
| `max_records` | `--max-records` | Positive record ceiling, default 100,000; reaching it without exhaustion is incomplete |
| `start_date` | `--start-date` | Inclusive YYYY-MM-DD publication date, or registration date for Checkbook |
| `end_date` | `--end-date` | Inclusive YYYY-MM-DD, defaults to source-calendar today |
| `partition_days` | `--partition-days` | SAM only, 1–365 days per inclusive partition |
| `verified_request_budget` | `--verified-request-budget` | SAM only: verified remaining allowance allocated to this invocation |

Without an explicit start, `days` looks back from the end date. Without an explicit
end, it looks back from today in the source's documented timezone. Socrata/PASSPort
convert the inclusive end to next midnight exclusive. Reversed/invalid dates fail
configuration. NYSCR rejects explicit date bounds. Undated snapshot rows remain for
review; SQL/API date filters cannot guarantee retrieval of undated records.

The record ceiling counts scanned rows for paginated Socrata/World Bank/Checkbook,
selected snapshot rows for PASSPort/UNDP, local notice/invalid blocks for NYSCR, and
yielded unique notices for SAM. SAM additionally counts raw `records_received`;
request budgets bound union-query overhead even when duplicate notices are skipped.

SAM scopes longer than one year require exhaustive mode and explicit partitions.
Partitions are disjoint, newest first, and share one request budget across all code
unions. IDs repeated across union queries/partitions are deduplicated; repeated IDs
within the same query fail as possible page drift. Effective request allowance is
`min(max_requests, verified_request_budget)`. Exhaustive transport uses no retries,
so each attempted search is one HTTP call, including failures. Bounded retry behavior
is unchanged unless a verified request budget is explicitly supplied, which also
disables hidden retries. The historical search cap alone is not an HTTP-attempt
quota guarantee.

The budget is a **manually verified remaining allocation**, not a discovered account
quota or an automatic daily reset. Account roles, other consumers, and earlier runs
must be accounted for before assigning it. Do not reuse an exhausted allocation on
rerun. This stage does not coordinate shared keys across processes or prove that a
large historical SAM scope can finish within the actual allowance. If not, report
incomplete coverage and reduce scope or defer it; do not rotate credentials or evade
quota limits. No numeric account allowance was verified during implementation.

Example single-source commands (live examples are documentation, not executed):

```bash
procurement-guru --config config/settings.toml ingest --source nyc --exhaustive --start-date 2025-01-01 --page-size 100 --max-records 100000
procurement-guru --config config/settings.toml ingest --source sam --exhaustive --start-date 2025-01-01 --partition-days 365 --verified-request-budget REMAINING_VERIFIED_ALLOWANCE
```

Replace the SAM placeholder with a verified positive integer; its `max_requests`
setting must also be large enough for the approved allocation (maximum 100).

## Coverage contract

CLI JSON has a separate `coverage` object, also persisted under
`source_runs.metadata.coverage_result` and included in Markdown reports:

- `state=exhausted`: terminal evidence for the declared scope and no rejected records.
- `state=partial`: normal row/safety ceiling, rejected records, or exhaustion not proven.
- `state=quota_exhausted`: request allowance reached or server rate limit exhausted.
- `state=failed`: malformed response, page drift, transport/storage failure, or unsafe batch.
- `state=unavailable`: missing required SAM credential/verified allocation or HTTP access denial.

`scope` distinguishes `query_window`, `listing_snapshot`, and `local_email_batch`.
`traversal_exhausted` records retrieval completion separately from rejected rows.
`upstream=unavailable` always accompanies NYSCR local processing, even after a fully
successful local batch. `upstream=not_refreshed` identifies local bulk/SAM fixture
inputs. UNDP includes separate detail counts and `exhaustive=false` for details;
detail errors never turn a completed listing into a claim of full detail coverage.
Legacy `complete_window`, snapshot/local completion flags and counts remain intact.

Existing `status`/exit codes remain backward compatible in bounded mode (capped
bounded ingestion can still exit 0). Exhaustive incomplete-but-error-free traversal
exits 3 (`partial`); operational failures exit 1 with no records or 3 after records
were processed. Coverage distinguishes the cause independently. `--dry-run` still
creates no database/run/lock and consumes real API quota for remote sources.

Rerun the complete declared scope rather than resume saved offsets: pages are mutable
and checkpoints are diagnostic only. SQLite upserts preserve human decisions and raw
observations; disappearance never closes/deletes a notice. Checkbook retains the
highest observed numeric amendment version across reruns. Older/undated NYSCR batches
cannot replace an existing newer dated email snapshot; their observations remain
available for audit. Equal-date changes across separate email batches retain existing
behavior (later local import wins); conflicting copies within one batch are rejected.
Exhaustive NYSCR safety truncation aborts before importing an early subset because a
later file might contain the authoritative update. Select a complete smaller batch.

## Recommended nightly settings for the next stages

Use `exhaustive=true` and an explicit source scope. These are proposed operating
settings, not evidence of current portal coverage or a configured schedule. Keep
`max_records=100000` initially; any reached ceiling needs review and is never success.

| Source | Recommended initial scope / settings |
| --- | --- |
| NYC | Explicit agreed historical floor through source-local today; page size 100, interval ≥0.25 s. A 365-day floor is a practical initial scope, but is not all history. |
| Delaware | `start_date="1900-01-01"` through today to include all ordinarily dated rows in the available weekly snapshot; page size 100, interval ≥0.25 s. Future/undated rows excluded by API date predicate. |
| Montgomery | `start_date="2019-11-26"` (earliest recorded sample) through today; page size 100, interval ≥0.25 s. Choose an explicit future end only if future-issued notices are wanted. Recheck retained-history boundaries before rollout. |
| SAM | Start with a declared ≤365-day scope; partitions of 365 for approved older history. Page size 100 initially, interval ≥1 s; explicit verified remaining budget and matching `max_requests`. Validate authenticated access and runtime feasibility before rollout; broad historical completion is not assured. |
| PASSPort | `start_date="1900-01-01"` through today, official remote bulk file, no local override for upstream refresh. One complete snapshot read; undated rows retained. |
| World Bank | Explicit agreed historical floor through UTC today, page size 100, interval ≥0.25 s. A 365-day initial scope limits cost but is not all history; earliest retained history remains unverified. |
| UNDP | `start_date="1900-01-01"` through today for available listing rows, `detail_limit=0`. Only existing authorized listing access; no portal-history or all-detail claim. |
| Checkbook | Explicit agreed registration-history floor through today, page size 100 initially, interval ≥1 s, timeout 60 s. Existing configured purpose/agency filters remain part of scope and must be reviewed; a 365-day scope is a practical start, not all ongoing contracts. |
| NYSCR | Trusted local inbox, exhaustive within ≤200 files/2 MiB each; no date settings. Keep complete latest notice snapshots; no claim of automatic new upstream email acquisition. |

For a literal full-history requirement, first establish the official retained-history
floor and feasible request volume for each paginated source. This change provides
complete traversal of a **declared scope**; it deliberately does not invent those
floors or represent snapshot-only/local sources as full portal acquisition.

## Offline validation

```bash
PYTHONPATH=src python -m pytest tests/test_exhaustive.py -q
PYTHONPATH=src python -m pytest -q
```

Tests synthesize >100 rows from public/synthetic fixture shapes and use temporary
SQLite databases. They cover terminal-page evidence, safety ceilings, malformed and
repeated pages, reruns/reviewer preservation, disappearance, Checkbook versions,
NYSCR older snapshots, explicit date bounds, leap-year partition boundaries, shared
SAM quota/no hidden retries, snapshot-vs-detail/local-vs-upstream coverage, config/CLI
precedence, dry runs, report output and preservation of browser bounds.
