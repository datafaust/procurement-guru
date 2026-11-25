# Milestone 7.3 — UNDP listing-only procurement

Completed **2026-11-25** under explicit user-granted authorization for listing-only
HTML collection. Operational database untouched.

`undp` integrates [procurement-notices.undp.org](https://procurement-notices.undp.org/)
through the existing connector registry, shared bulk-read retry/timeout handling,
settings, ingestion/run logging, SQLite upserts and review storage. Sources, Refresh
and Assess, Explorer, CLI and reporting use the same registered source. No new
dependencies or schema changes; scoring arithmetic unchanged. One bounded listing
request per run; detail pages, documents and attachments are never requested.

Fixture tests cover row parsing, link validation, date/timezone handling,
classification, normalization warnings, window/cap selection, partial failure,
idempotent re-ingestion, reviewer-data preservation and reporting. The full suite
passed: **434 tests** (baseline 420 + 14 new).

Live validation used a temporary database (`/tmp/qtb-undp-73/validation.sqlite3`,
deleted with the sandbox session) and one bounded request per ingest run:

- First live ingest: 30-day window (October 26–November 25), 50-record cap; the
  snapshot held 502 rows, 470 in-window; 50 fetched/inserted, 0 rejected/errors;
  cap reached, window incomplete.
- Second live ingest: snapshot moved to 503 rows; 48 unchanged plus 2 newly
  published inserted; a saved reviewer note/state survived unchanged.
- Assessment: 52 records assessed; all flagged `REQUIRES MANUAL REVIEW`; 1
  moderate-relevance scope-check lead surfaced (UNDP-LBY JP-IIS RFP) plus 51
  insufficient-information records retained for manual filtering; report and
  source caveats rendered correctly.

Limitations: listing-only scope, no descriptions; publication lookback/cap can miss
older open notices and amendments; an empty listing fails visibly rather than
asserting no opportunities; individual and corporate consulting notices are retained
with unverified international, US-based contractor and remote eligibility; status
and eligibility require manual review. Legacy `notice_id` rows are namespaced
(`notice:<id>`) to keep the two ID spaces distinct.

Activation: add `[undp]` with `enabled = true`, `days = 30` and `limit = 100` to the
TOML configuration and restart with `--config` for browser Refresh and Assess. CLI:
`ingest --source undp --days 30 --limit 100` in a temporary database first, then
source-scoped `assess` and `report`. Respect the UNDP authorization: one request per
run, listing only, no detail/document fetching or portal automation.
