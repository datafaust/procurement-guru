# Milestone 6 — NYSCR feasibility and local email fallback

Delivered **2026-11-25**. Baseline **298 tests passed**; final **331 passed**;
source/tests compile. **Schema v3**, existing assessment engine/weights, dependencies
and operational data remain unchanged. This is a supported manual-import fallback
with an **unverified live email layout**, not a validated automated NYSCR feed.

## Access decision

Reviewed AGENTS.md, README, source register, relevant ingestion/assessment/browser
milestone documentation and existing configuration, connectors, pipeline and storage.
Investigated official NYSCR homepage, Find Contracts, registration terms, policies,
public search, export controls and official ESD documentation. See
[sources.md](sources.md#nys-contract-reporter--milestone-6-feasibility-2026-11-25)
for evidence, mappings and limitations.

No supported current public API or structured export was established. Search offers
PDF downloads, which would add document parsing outside scope. Daily profile-based
e-Alerts and bookmarked-ad updates are officially documented. Registration terms
require interactive access and prohibit automated bulk access bypassing interactive
controls, so no scraper was built. Anonymous informational page GETs succeeded;
robots.txt returned 404. No login, account creation, access bypass or bulk ingestion.
Terms also restrict copying/reuse; official email delivery does not itself establish
permission for redistribution or every form of commercial processing.

Selected path: **manually save received alerts as local `.eml` files**. Production
format validation is blocked by missing representative emails. The default-disabled
fallback accepts a documented labeled format, including operator-transcribed verified
fields when real notifications differ. Preserve untouched originals locally; clarify
acceptable internal processing/use with ESD if needed before production.

## Implementation

- Reusable standard-library email decoding/file bounds in `connectors/local_email.py`;
  MIME plain-text preference, structural HTML fallback, preserved links, no remote
  content or attachment processing. NYSCR-specific parsing lives in `connectors/nyscr.py`.
  No PASSPort/BidNet/OpenGov implementation or mailbox credentials.
- Explicit CR number, title and supplied official notice URL required. Retains agency,
  solicitation ID, category/division, descriptions, eligibility text, original date
  strings, type/status, email hash/sent time and UTC retrieval provenance. Email sent
  date/ad end date never substitute for publication/response deadline. Unsupported
  formats and ambiguous/repeated fields reject visibly; no fabricated URLs or facts.
- Existing registry, settings, pipeline, upserts/observations, assessment and source
  runs reused. Repeat records preserve reviewer decisions/notes and assessments.
  Latest dated duplicate within a fully read inbox wins; equal-time/undated conflicts
  reject. An older separately selected batch can replace imported fields; keep current
  complete snapshots in the inbox. Partial update messages are not field-merged.
- Alert availability stays unknown, including an email claiming Open. Explicit closure,
  expiry and awards are honored. Sole-source, RFI and grant intent outrank title acronyms.
  Eligibility language produces evidence/review flags, never an assumed certification.
  Category alone contributes no relevance points; no scoring vocabulary changes.
- CLI `ingest --source nyscr --eml FILE_OR_FOLDER`, dry runs, Sources readiness/local
  ingestion, Ingest and Assess, combined refresh, assessment selection, Dashboard
  source links, Explorer, details, human review/shortlist and combined/source reports.
  Browser inputs use a configured inbox, with no arbitrary path form/upload. Details
  reuse the metadata panel. Refresh explicitly rereads files, never NYSCR/mailboxes.
- Bounds: 200 files, 2 MiB each, notice cap; no symlinks/recursion. Reports/run metadata
  distinguish local-batch completion from portal completeness and source freshness.

## Validation and results

| Validation | Result |
| --- | --- |
| Synthetic CLI fixture, first import | 3 fetched/inserted, 0 rejected/errors |
| Identical repeat | 0 inserts/updates, 3 unchanged; 3 observations retained |
| Assessment | 3 assessed: RFP 100/unknown/review; sole-source administrative 80/unknown/review; award 100/closed/excluded from bidding |
| Live NYSCR import | **0**; no representative received email or permitted structured interface established |
| Full automated suite | **331 passed** (33 new cases); compile successful |
| Actual Chrome, operational backup copy | **532 → 535** opportunities, schema **3**; original SHA-256 unchanged |

Synthetic scores test routing/arithmetic only; these records are **not real leads**.
Tests cover idempotency, changed records with preserved notes/assessment, MIME/HTML,
attachment exclusion, invalid layout/URL/date, calendar precision/DST, duplicate-time
conflicts, bounds, dry runs/failures, conservative availability, awards/sole-source
and eligibility evidence, CLI/config, browser refresh/review/filter/report workflows.

Chrome used the existing local Playwright installation against production code and
synthetic `.eml` input, without mocked acquisition. Verified Sources readiness, dry
run, import/assessment, Dashboard source links, Explorer/details, saved shortlist
notes surviving repeat combined refresh, disabled-source explanations, and report
generation/view/download. Desktop and 390px mobile pages had no overflow/script
errors. Initial browser assertions incorrectly expected a Dashboard source dropdown
and used the wrong review label; corrected the validation script to existing controls.
An early temporary-database test also inherited NYC's enabled default and made a
bounded NYC request; it was corrected to load the disabled-source test configuration.
No development test wrote to the operational database; no live SAM requests.

## Representative public notices and QTB fit

Research examples below were visible in official search results, **not ingested**;
deadlines are listing dates without confirmed hours. No qualified direct bid or
identified subcontracting relationship was established.

- [CR 2140979 — Board Governance Management Software RFI](https://www.nyscr.ny.gov/Ads/Search?DateFilter=All&Keyword=2140979&Status=Open),
  Homes & Community Renewal, due **December 21, 2026**. Monitor as market research.
  Possible implementation/integration adjacency is an inference; scope and small-team
  role are unverified. An RFI is not an open contract bid.
- [CR 2140341 — Enterprise Risk Management Software](https://www.nyscr.ny.gov/Ads/Search?DateFilter=All&Skip=650&Sort=-DateIssued&Status=Open&Top=25),
  Office of the State Comptroller, due **December 9, 2026**; listed under MWBE/SDVOB
  discretionary procurement. Prime eligibility cannot be assumed. A data/integration
  subcontract niche is only a hypothesis requiring package and eligible-prime review.
- [CR 2141056 — University at Buffalo Salesforce Marketing Cloud Renewal](https://www.nyscr.ny.gov/Ads/Search),
  SUNY Buffalo, due **December 18, 2026**. Renewal title suggests product/reseller
  purchasing rather than custom consulting; do not pursue without evidence of a
  separate services scope. Public search also includes awards and ad-end dates,
  reinforcing the need for conservative filtering.

Read-only recalculation of existing data found **522 NYC** records (4 high, 9 moderate
relevance; 140 insufficient-information) and **10 SAM** records (all insufficient
information). These are local sample findings, not verified qualified-lead counts.
No real NYSCR sample exists for a defensible yield comparison; synthetic scores are
excluded. Description availability and sample size differ between sources.

## Required actions and next milestone

Manually activate an NYSCR business account; configure relevant IT/consulting and
NYC/NYS profile alerts plus bookmarked-ad updates. Retain one original daily digest
and one update `.eml` privately, validate their layout against the parser and official
notices, then enable `[nyscr].inbox_dir` on a database copy first. Instructions and
the labeled manual fallback are in [README](../README.md#nys-contract-reporter-local-emails-milestone-6).

Next milestone: validate those real notifications, then manually review 10–20
NYSCR/NYC notices for current scope, prime eligibility and plausible subcontracting
roles. Record shortlist precision before choosing further engineering. No new sources,
AI, document analysis, scheduling, cross-source merging or UI redesign recommended yet.

Ignored artifacts: `data/milestone-6/` contains research page snapshots, fixture and
browser databases/results, comparison counts, reports, Chrome script/log/screenshots
and operational hash evidence. No credentials/private emails were added to fixtures.
