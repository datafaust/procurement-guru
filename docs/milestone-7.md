# Milestone 7 — PASSPort Public solicitation discovery

Delivered **2026-11-25**. Reviewed AGENTS.md, README, source register and milestones
4, 4.1, 5 and 6. Baseline **331 passed**. No dependency or schema change; **schema
v3**, assessment weights/profile and localhost protections remain intact.

## Access and implementation

Selected **official anonymous public bulk file**, not vendor access. MOCS links
the transparency portal; Databook documents consuming the same City's files.
The download-data guide is for authenticated organization exports and is not
needed. Verified 12-column, 12,664-row `rfxData.js`, 3.6 MB; HTTP Last-Modified
**2026-11-25 05:37:01 UTC**. Shared chart refresh label was older, so only actual
file headers/hashes are reported as file freshness. No supported public API or
freshness SLA established. Policy/access evidence and mapping are in
[sources.md](sources.md#passport-public--milestone-7-2026-11-25).

- Small reusable bulk reader: timeout, 20 MB bound, limited transient retries,
  no retry/bypass of 403/429, SHA-256/ETag/Last-Modified; local saved-file fallback.
  Strict wrapper/schema validation and JSON parsing, never execution of source JS.
- PASSPort adapter retains RFP-ID, BPM-ID, EPIN, title, agency, program, industry,
  method, commodity, lifecycle and raw date text. Uses existing normalization,
  upserts, payload observations, runs, assessment and reviews. EPIN retained without
  cross-source merging. No invented descriptions/value/subcontracting/requirements.
- Released plus future deadline is provisionally open. Planned is intelligence;
  evaluation/selection/closed/cancelled states block responses. Selections Made is
  not an award. AM72 `RFI (M/WBE)` is a small-purchase method with certification
  review, distinct from research RFI. No verified certification/registration assumed.
- Floating times assume NYC timezone with warnings; midnight/date-only deadlines
  remain date precision. Unknown/malformed/DST ambiguous deadlines remain unknown.
- CLI `--source passport [--bulk-file PATH]`, configuration, Sources readiness,
  browser ingestion/dry run/Refresh and Assess, Dashboard/Explorer, details, human
  shortlist and combined/source reports all use existing infrastructure. Browser
  acquisition defaults disabled until explicitly enabled. File path is configuration
  only, never browser input. No credentials, authenticated automation or detail fetches.

## Validation

| Check | Result |
| --- | --- |
| Live CLI, 30-day release window, cap 200 | 200 inserted, 0 updated/rejected/errors |
| Repeated actual public download | 200 unchanged, 0 inserts/updates/rejections/errors |
| Selection coverage | 226 matching rows of 12,664; cap incomplete (CLI established success semantics, browser partial) |
| Assess imported 200 | 76 provisionally open, 94 closed, 30 unknown; all technical scores 0 |
| Relevance | 191 insufficient information, 9 irrelevant; no qualified bids established |
| Chrome with copied operational DB + saved live file | 532 → 732 rows, schema 3; 200 inserted/assessed, repeat unchanged; operational SHA-256 unchanged |
| Regression suite | **359 passed**, compile successful |

Tests use synthetic notices for lifecycle, dates/DST, missing metadata, AM72 review,
idempotency/changed payload with retained notes/assessment, dry runs, bounds,
transport/rate limits, schema drift/duplicate IDs/injection rejection, configuration,
CLI and browser review/refresh/report workflows. Prior verified eligibility-override,
weights and all other source tests remain passing. Actual Chrome verified Sources
readiness, local-file dry run, Ingest and Assess, Dashboard/Explorer filters, details,
saved shortlist notes after combined refresh, skipped-source explanations, combined
and source report view/download, desktop/390px layouts without script/overflow errors.
An initial validation port (5060) was blocked by Chrome; rerun on 5062 succeeded.
No production code workaround. Browser validation used the saved real public file;
CLI validated actual repeated HTTP acquisition. No operational database writes or
live SAM calls. Ignored artifacts: `data/milestone-7/`.

## QTB discovery examples and comparison

These are **manual investigation examples**, not qualified bids, and earned no
technical points under the unchanged profile. Times below are bulk values with
NYC timezone assumed. City-generated detail links redirected to login during a
separate read-only check; use anonymous [Browse Public RFx](https://passport.cityofnewyork.us/page.aspx/en/rfp/request_browse_public)
and search EPIN. Packages and individual eligibility remain unchecked.

- **85827Y1435 — NG911 Lead Test Engineer**, DoITT, Released, due **December 2,
  2026, 10 AM**; [City reference](https://passport.cityofnewyork.us/page.aspx/en/bpm/process_manage_extranet/39632).
  Closest scoped engineering-services example, but lead staffing and M/WBE method
  make a direct QTB bid unqualified. Investigate an eligible prime's small testing/
  automation role only if the package supports it; no partner identified.
- **82627Z0004 — BCR Flood Forecasting RFP 7900004X**, DEP, Released, due
  **December 22, 2026, 2 PM**, Task Order;
  [City reference](https://passport.cityofnewyork.us/page.aspx/en/bpm/process_manage_extranet/39386).
  Possible data/analytics subcontract niche is an inference from title. Check
  vehicle access and an eligible prime first; no direct-bid eligibility established.
- **83627Y0160 — Web-Based Payment Portal Services**, Finance, Planned, due date
  listed **December 9, 2026, 2 PM**;
  [City reference](https://passport.cityofnewyork.us/page.aspx/en/bpm/process_manage_extranet/39049).
  Potential future scoped web/integration work, but planned status overrides the
  future deadline. Monitor release and M/WBE requirements; not currently biddable.
- **85827Y1432 — ODS Senior Data Engineer** was already past its **November 25,
  11 AM** deadline at validation. Relevant title alone must not resurrect it.
  SurveyMonkey licenses and software renewals in the same sample suggest reseller
  purchasing rather than consulting; do not pad the shortlist with them.

Compared with the **existing read-only 522-record NYC City Record sample**:
PASSPort has response dates in **181/200 (90.5%)** vs **175/522 (33.5%)**, EPINs in
**200/200** vs PINs **511/522**, and descriptions **0/200** vs **390/522 (74.7%)**.
Agencies are complete in both. Existing NYC data produces 4 high and 9 moderate
relevance assessments; PASSPort produces none. Samples/windows differ, so this is
metadata completeness and observed output, not a controlled lead-yield comparison.
PASSPort adds useful lifecycle evidence; City Record adds scope text. Neither
establishes eligibility; no source merge or scoring vocabulary expansion was added.

## User actions and next milestone

No vendor approval required to discover. Enable `[passport]` for browser refresh,
or first use the README trial-database commands. With access errors, manually save
the official `rfxData.js` and configure `bulk_file`; local refresh does not update it.
Verify public RFx packages, exact timezone/deadlines, M/WBE eligibility and task-order
access before a bid. Finish pending vendor registration separately.

Next: manually qualify 10–20 NYC/PASSPort notices, record actual fit and identify
eligible primes for viable small roles. Measure false positives and shortlist
precision before adding features. No more connectors, award intelligence, AI,
document analysis or merging recommended until this review supplies evidence.
