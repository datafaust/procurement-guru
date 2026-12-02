# Nightly ingestion: three stages

1. **Complete source traversal and coverage reporting (implemented here).** Explicit
   exhaustive single-source ingestion, declared scope, quota/safety boundaries,
   durable coverage results and offline regression tests.
2. **Batch orchestration (implemented).** Run the source list sequentially under one
   lock, aggregate failures, assess records and generate a report even after partial
   ingestion. Allocate remaining SAM account allowance across the batch/reruns.
3. **Scheduling and operations (implemented and deployed on the local workstation).**
   Verified systemd user-service/timer templates for 23:00 America/New_York,
   missed-run handling, runtime limits, an installer and an operations runbook.
   Fixture validation and an authorized supervised live run completed. The local
   production timer is enabled; source coverage limitations remain visible below.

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
rerun. Single-source ingestion does not coordinate shared keys across processes or
prove that a large historical SAM scope can finish within the actual allowance.
The Stage 2 nightly command uses the separate durable daily allocation described below. If not, report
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


## Stage 2 — nightly batch orchestration

`procurement-guru nightly` is a synchronous command, ready for a future scheduler.
It does not install or start any recurring job. The implementation reuses the
source registry, Stage 1 ingestion/coverage rules, deterministic assessment and
Markdown report. No subprocess orchestration, queue service or schema migration
is needed; schema v3's `operations` table stores batch parameters and JSON results.

### Selection, configuration and command

```bash
# All nine registered sources, using their configured scopes and filters:
procurement-guru --config config/settings.toml nightly

# An explicit subset, processed in the supplied order:
procurement-guru --config config/settings.toml nightly --source nyc --source passport

# Separate database/report directory for manual validation:
procurement-guru --config config/settings.toml --db data/manual.sqlite3 nightly --source nyc --output-dir data/manual-reports
```

`[nightly].sources` configures the default selection; omission means all nine in
registry order. Repeated `--source` overrides that selection. Lists must be nonempty,
unique and contain registered source names. Browser `[source].enabled` flags do not
control this command: selecting `nightly` explicitly authorizes its configured
source list. No source is silently skipped because its browser flag is disabled.

Every selected source uses exhaustive traversal within its own configured dates,
filters, page size, request interval, timeout, retries and `max_records`. This command
does not silently widen the scope to all history. Set those source sections using
the Stage 1 audit/recommendations above. Existing explicit end dates are retained;
otherwise end dates are frozen at batch start in the source's calendar timezone,
so a long batch crossing midnight does not silently change later sources' windows.
NYSCR remains a local email batch with no date-window filter. UNDP detail enrichment
stays separately opt-in and bounded; the batch does not enable it automatically.
Global `--db` / `--profile` and dotenv/environment precedence remain supported.
`nightly --limit` sets report entries per section, not acquisition limits.

### Execution and persistence

1. Validate global nightly settings and the business profile, then acquire the
   existing database-adjacent execution lock once. An overlapping CLI/browser/batch
   operation fails clearly before acquisition or batch database writes.
2. Mark interrupted prior operations/imports failed, preserving completed writes,
   reviewer decisions and conservative SAM charges. Create a durable `nightly`
   operation listing all planned sources.
3. Process each selected connector sequentially. Source configuration, readiness,
   malformed-response, quota and transport failures are recorded as source runs;
   other selected sources continue. Source-level failures include safe messages,
   timestamps, counters, scope and the Stage 1 coverage object.
4. Assess pending/stale records for each selected source independently, including
   records retained after failed refreshes. An assessment failure does not block
   assessment of other sources or the report attempt. User decisions are preserved.
5. Attempt a dated UTC Markdown report after ingestion/assessment, even when every
   source failed. It includes a batch/source coverage table, errors, stale/local
   input caveats and SAM allocation accounting. Replacement is atomic; a failed
   write preserves the previous report and is recorded as a batch failure.
6. Persist final results, output path and completion timestamp in Operations
   history, print the JSON summary, then release the lock. Later ordinary combined
   reports also include the latest nightly summary. Recovered interrupted batches
   explicitly list planned sources whose processing was not completed.

Reports keep the existing `YYYY-MM-DD.md` UTC naming convention; same-day reruns
replace that file after successful rendering. Every batch's JSON results remain in
Operations history. The Markdown summary's outcome/timestamp describes ingestion
and assessment; final report-write errors and the final completion timestamp are in
CLI JSON and Operations history. `report_path` identifies the actual CLI artifact;
custom output directories do not change the web app's configured report directory.

Sources that only processed local inputs (`nyscr`, configured PASSPort bulk files)
never count as successful **upstream** refreshes. Their local import/coverage can be
successful while the aggregate batch remains partial. UNDP listing completion is
accepted only as listing-snapshot coverage; optional detail errors are separately
visible and make the batch partial. Every source failing makes the batch failed even
if a report of existing records can still be written.

Exit codes:

| Exit | Meaning |
| --- | --- |
| `0` | All selected imports exhausted their declared scope, upstream was attempted successfully, assessments completed and the report was written |
| `3` | Some useful processing succeeded, but a source/assessment/detail failed, a ceiling/quota stopped traversal, or local data did not refresh upstream |
| `1` | All imports failed, report output failed, execution lock was busy, or global settings/profile/database access failed |
| `2` | Invalid command-line syntax |

There is no `nightly --dry-run`: network reads can consume quota and must be recorded.
Use single-source dry runs with their documented quota behavior or mocked/local-file
validation. No live or operational-database pull was performed during implementation.
HTTP timeouts, pacing and safety ceilings remain connector protections; no batch
wall-clock termination, automatic whole-batch retry or new process supervisor is
introduced. The Stage 3 service adds a six-hour wall-clock timeout; direct CLI invocation retains
connector-level limits only.

### SAM allocation across batches and interruptions

Stage 1's `[sam].verified_request_budget` is a per-invocation setting and is **not**
sufficient for `nightly`. Supply both:

- `[nightly].sam_request_budget`: a manually verified daily allocation available to
  this database's nightly batches, after accounting for other account consumers.
- `[nightly].sam_budget_date`: the UTC date on which that allocation is valid.

`--sam-request-budget` and `--sam-budget-date` override those nightly settings. A
missing/stale/future date or missing API key makes SAM unavailable without issuing
a request; other sources still run. A current date must be supplied explicitly:
there is no automatic assertion that yesterday's account allowance reset. SAM
requests also check the date before each transport call and stop if it has elapsed.

Before SAM network access, the batch sums prior nightly charges in this SQLite
database for that date and reserves
`min([sam].max_requests, max(0, nightly_allocation - prior_charges))`.
The reservation is committed to operation results **before** any request. All SAM
partitions/code unions share this allowance and have transport retries disabled.
A normal return replaces the charge with recorded HTTP attempts, including failed
attempts. Unknown usage, process interruption or failure before trustworthy attempt
counts retains the full reservation. Remaining allowance is never automatically
refunded after an interrupted run. A rerun replays the source scope; it does not
resume mutable page offsets or replay the entire batch automatically.

Corrupt saved accounting fails closed for SAM. `:memory:` databases cannot be used
for nightly SAM acquisition because they cannot preserve the ledger across runs.
Increasing the declared daily allocation is an explicit assertion of additional
verified allowance; it does not clear prior charges. Retain history/database when
rerunning. Do not delete failed operations or create another database to evade the
allocation. No raw API key or credential fingerprint is stored in the ledger.

This ledger covers **nightly batches in one retained database**, not unrelated
single-source CLI imports, other databases/processes, or other users of the SAM key.
Allocate those consumers separately and verify the actual account quota/reset rules.
The UTC validity label is a conservative local accounting boundary, not a claim that
SAM resets its quota at UTC midnight. Account-role numeric quota and authenticated
live interface remain unverified in this checkout. The safeguards do not guarantee
that a broad historical scope fits the available allowance.

### Offline checks for Stage 2

```bash
PYTHONPATH=src python -m pytest tests/test_nightly.py tests/test_cli.py tests/test_operations.py -q
PYTHONPATH=src python -m pytest -q
```

Tests use synthetic connector responses, local source fixtures and temporary databases.
Coverage includes all-nine sequencing, shared locking, configuration isolation,
unavailable sources, partial-page failures, empty successful scans, preserved reviews,
repeated imports, aggregate exit codes, assessment/report failures, atomic report
replacement, dated shared quotas, failed HTTP attempts, durable reservations before
fetch, interruption/recovery, stale budgets, malformed ledger values and local-only
upstream caveats. Stage 3 deployment is described below.


## Stage 3 — systemd scheduling and operations

The repository includes:

- `deploy/systemd/procurement-guru-nightly.service.in`: one foreground `nightly`
  command, absolute runtime/config/database/report paths, private umask, journal
  logging, lower CPU priority and no automatic restart.
- `deploy/systemd/procurement-guru-nightly.timer.in`: 23:00:00 America/New_York
  every day, one-second accuracy, no randomized delay and persistent catch-up.
- `scripts/install-nightly-systemd.py`: standard-library-only renderer, read-only
  runtime preflight, real systemd syntax verification and optional user installation.

Use systemd rather than cron for this workstation. The timer supervises one oneshot
service and does not spawn a second instance while that service is active. The
existing database lock also protects manual CLI and browser operations. A calendar
zone keeps 11 p.m. New York time through DST; `Persistent=true` triggers a catch-up
when the timer becomes active after missed occurrences, rather than replaying every
missed night. See the [systemd timer documentation](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html).

These are **user** units: they run as the installing user without root-owned service
files or credentials. Unattended operation across logout requires user lingering;
it starts/retains the user manager without an interactive session. See
[loginctl lingering](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html#enable-linger%20%5BUSER%E2%80%A6%5D).
The installer checks lingering before its explicit `--enable` action and never
changes the account setting itself. `WakeSystem=false`: keep the workstation awake
for an actual 11 p.m. start. A powered-off host cannot execute a job; missed work
catches up when the user manager/timer is active again. A network outage remains a
visible source failure; no unsupported user-manager network-online dependency is
assumed to guarantee Internet access.

### Prepare a stable deployment

Use a stable checkout containing all three stages and a Python 3.11+ environment
installed from that checkout. Do not remove/move its worktree, runtime or configuration
while units reference it. The renderer sets `PYTHONPATH` to the chosen checkout's
`src` directory, so another editable installation cannot silently run older code.
It preserves the venv Python launcher path rather than resolving its interpreter
symlink out of the virtual environment.

At implementation time (2026-12-01), the feature worktree had no operational `.env`,
`config/settings.toml` or venv of its own. The original checkout had local
configuration/database and unrelated uncommitted work; those files were not changed. Before production activation, merge
or deploy the reviewed code into the intended checkout and choose its actual paths.
TOML profile/inbox/bulk-file paths resolve from the service's **project working
directory**, not the configuration file's directory. Prefer explicit absolute paths
when sharing configuration across checkouts; do not accidentally create a second
operational database in a feature worktree.

Keep dotenv files private (mode 600), outside git. The unit references the selected
file through `PROCUREMENT_GURU_ENV_FILE`; it never copies secrets into unit files,
uses systemd `EnvironmentFile=` on dotenv text, or sources it in a shell. Inherited
manager API keys and application overrides are unset before the app loads that file,
so the selected credentials/configuration govern the run. A keyless deployment still
needs an explicit empty dotenv file. No key is inferred or copied by the installer.

Review each configured query scope and ceiling before activation. Preparation checks
imports, config and profile only; it creates no database, connectors or network
requests and does not certify live source availability. NYSCR still imports local
files only; local PASSPort inputs are still not an upstream refresh. The original
configuration had no verified nightly SAM allocation/date at validation time. This implementation does
not invent one, automatically advance `sam_budget_date`, or change quota behavior.
Without a current verified allocation, SAM remains visibly unavailable while other
selected sources can run. Validate account quota/reset rules and allocate other
consumers before enabling unattended SAM acquisition.

### Render and install disabled

From the deployment checkout (replace paths with the chosen deployment):

```bash
python3 scripts/install-nightly-systemd.py \
  --project-root "$PWD" \
  --python "$PWD/.venv/bin/python" \
  --config "$PWD/config/settings.toml" \
  --env-file "$PWD/.env" \
  --db "$PWD/data/procurement.sqlite3" \
  --reports "$PWD/data/reports"
```

Default output is `data/systemd/`. Inspect both generated unit files. Run the same
command with `--install` to copy them into `$XDG_CONFIG_HOME/systemd/user` (default
`~/.config/systemd/user`) and reload the user manager. Installation leaves the timer
**disabled** and starts no acquisition. Units are created privately and preparation
refuses to stage directly over the installed directory. Updates are refused while
the timer is enabled or either unit is active/activating/deactivating.

```bash
systemctl --user cat procurement-guru-nightly.service procurement-guru-nightly.timer
systemd-analyze calendar --iterations=3 '*-*-* 23:00:00 America/New_York'
```

### Supervise the first run, then activate

After reviewing scopes, runtime paths and SAM allocation, run the installed service
once manually. **This command performs real configured ingestion and writes to the
selected database.** It is not a dry run:

```bash
systemctl --user start procurement-guru-nightly.service
systemctl --user show procurement-guru-nightly.service -p Result -p ExecMainStatus
journalctl --user -u procurement-guru-nightly.service --since today --no-pager
```

Inspect the dated Markdown report and Operations/source history. Exit 3 is expected
for incomplete coverage or local-only input, and stays a failed service state so it
cannot be mistaken for a clean upstream refresh. Exit 1/2 and timeouts also remain
failures. No `SuccessExitStatus=3` masking or automatic restart is configured.
The next scheduled trigger can start a previously failed service normally.

For reliable logout/boot behavior, enable lingering for the deployment user:

```bash
loginctl enable-linger "$USER"
loginctl show-user "$USER" -p Linger
systemctl --user enable --now procurement-guru-nightly.timer
systemctl --user list-timers --all procurement-guru-nightly.timer
```

Lingering may require administrator authorization under the host's policy; do not
bypass it. Alternatively, after lingering is enabled, rerun the installer with
`--install --enable`. That is its only automatic activation option. Enabling a
persistent timer may trigger an immediate catch-up, so do this only after the
supervised run and scope review. The installer itself never enables lingering.

### Morning checks and first two nights

On each of the first two actual overnight runs, check:

```bash
systemctl --user show procurement-guru-nightly.timer -p LastTriggerUSec -p NextElapseUSecRealtime
systemctl --user show procurement-guru-nightly.service -p Result -p ExecMainStatus -p ExecMainStartTimestamp -p ExecMainExitTimestamp
journalctl --user -u procurement-guru-nightly.service --since yesterday --no-pager
procurement-guru --config config/settings.toml --db data/procurement.sqlite3 stats
```

Confirm the run occurred, report timestamp/source refreshes are current, every
selected source is represented, caps/quotas/errors remain visible, and no duplicate
records/reviewer changes occurred. Check reports and durable Operations JSON as well
as the systemd result: a powered-off host has no service invocation to fail. Journal
stdout contains the batch JSON; stderr contains application diagnostics. Retention
follows the host's journald policy. No email/Slack messages or external alerts are
sent; journal/status/report inspection is the monitoring interface for this local MVP.

The service has `TimeoutStartSec=6h`, `TimeoutStopSec=30s`, and process-group cleanup.
A hung batch cannot block the next night indefinitely. At a forced timeout/shutdown,
partial SQLite writes and conservative SAM reservations remain; a final report is
not guaranteed. The next batch/browser operation marks unfinished work interrupted.
The last successfully written report is retained and must be checked for freshness.
See [systemd service timeouts](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html).
Do not repeatedly restart a failing batch or erase quota history; fix the cause and
review remaining allowance before a manual rerun. If the application lock was busy,
this invocation fails visibly without launching a competing importer.

### Disable, update and remove

```bash
systemctl --user disable --now procurement-guru-nightly.timer
systemctl --user show procurement-guru-nightly.service -p ActiveState
```

Disabling the timer does not stop an already running import. Prefer waiting for that
batch to finish before updating runtime paths/code. If stopping is necessary,
`systemctl --user stop procurement-guru-nightly.service` interrupts it and retains
conservative quota reservations. Re-render/reinstall disabled units, inspect them,
and explicitly enable the timer again after verification. Do not use automatic
service restarts for code deployment.

To remove units after the service has stopped:

```bash
systemctl --user reset-failed procurement-guru-nightly.service
systemctl --user clean --what=state procurement-guru-nightly.timer
rm -- ~/.config/systemd/user/procurement-guru-nightly.service ~/.config/systemd/user/procurement-guru-nightly.timer
systemctl --user daemon-reload
```

Use the actual XDG config directory if overridden. These commands do not remove
SQLite data, reviewer notes, reports or budget history. Do not disable account
lingering without checking other user services that depend on it.

### Stage 3 validation record

On 2026-12-01, systemd **255** on the local workstation:

- Verified the generated user units with `systemd-analyze --user verify`.
- Checked the next New York calendar occurrences and the 2027 spring/fall DST
  transitions (11 p.m. EDT → 03:00 UTC; 11 p.m. EST → 04:00 UTC).
- Started isolated temporary user services with explicit empty dotenv files,
  local synthetic PASSPort/NYSCR fixtures and separate ignored validation databases.
  The second run also exercised literal spaces, quotes, dollar and percent path names.
  A report was produced; `ExecMainStatus=3` / `Result=exit-code` correctly exposed
  local-only/partial coverage. No source network access was performed.
- Removed the temporary validation units and reset their failed states afterward.
- Added regression tests for read-only preparation, runtime/config failures, secret
  handling, systemd path escaping, disabled/repeated installation, active/enabled
  unit guards, explicit activation, lingering requirements and DST calculation.

During implementation-only validation, production units and lingering were not changed
and the operational database was untouched. The subsequent authorized production
rollout is recorded below; the first two overnight checks remain follow-up work.


### Authorized production rollout — 2026-12-02 UTC

After explicit authorization, deployed a dedicated runtime checkout with its own
virtual environment, sharing the existing operational SQLite database and reports.
The nightly settings snapshot is stored privately in `data/nightly/settings.toml`;
query windows/filters were retained and all nine registry sources selected. It is
independent of browser settings. Machine-specific paths, the deployed commit and
activation details are recorded locally in `data/nightly/deployment.json`.

The operational database was backed up before the supervised run. The run fetched
2,987 records: 1,006 inserted, 166 updated, 1,815 unchanged and zero rejected. Existing
review decisions, notes and next actions matched the backup, and SQLite's quick
integrity check passed. All nine source outcomes appear in the UTC-dated local
report `data/reports/2026-12-02.md` and durable Operations history.

NYC, Delaware, Montgomery, PASSPort, UNDP listing and Checkbook completed their
configured scopes. SAM was unavailable because no current verified nightly request
allocation was configured; NYSCR had no local inbox configured. World Bank stopped
after 1,900 notices because a notice ID repeated across pages; its coverage is
partial, not exhaustive. The batch therefore exited 3, visibly preserving those
source issues. No SAM allowance was invented or automatically dated.

Enabled user lingering and the persistent timer for **23:00 America/New_York**.
The verified first scheduled trigger was December 1, 2026 at 23:00 EST (December 2
at 04:00 UTC). This records deployment on this workstation, not automatic activation
for new clones. It does not claim that subsequent overnight runs have been checked.
