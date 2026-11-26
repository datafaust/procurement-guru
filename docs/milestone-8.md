# Milestone 8 — Checkbook NYC award intelligence

Implemented anonymous XML POST contract ingestion, configurable bounded filters,
source-run metadata, award normalization, amendment/transaction consolidation,
and Subcontracting Leads in CLI, daily Markdown reports and the local browser.
Sources, ingestion controls and Explorer reuse the source registry. No schema,
dependency or scoring changes; no operational database writes. Contract reviews
remain in the existing review table. The compact award-facts projection is a
foundation for future award sources; USAspending is not implemented.

## Validation

November 25, 2026 NYC time / November 26 UTC. Temporary database:
`/tmp/m8-checkbook.sqlite3`; report: `/tmp/m8-reports/2026-11-26-checkbook.md`.

- Live `registered` expense API: 100 `purpose=data` rows across two 50-row pages,
  consolidated into 92 contracts; 50 `purpose=software` rows into 50 more.
- Registration window 2024-11-26–2026-11-26 inclusive. Both queries hit their caps:
  match counts 167 and 279 respectively; coverage is incomplete.
- Repeat data query: 92 unchanged, zero inserted/updated/rejected. Manual status,
  notes and next action preserved. Combined temporary database: 142 contracts,
  all assessed; 14 technically matched provisional contractor groups.
- 116 targeted integration/configuration/CLI/web/operations tests passed; 18 new
  Checkbook cases cover pagination, filters, identity, amendment deduplication,
  distinct spending/value, history/reviews, dates, report/view, failures and retries.
- Full suite run once: **482 passed** (baseline 464). A final targeted Checkbook
  run validates the official Citywide search-link correction.

## Ten representative contracts inspected

Amounts are published current value / spent to date in USD. Source links search
by exact contract ID. These are prospects/intelligence, never active bid leads.

| Contractor / contract | Agency / scope evidence | Value / spent | Performance end | Manual conclusion |
| --- | --- | ---: | --- | --- |
| [ANA-DATA CONSULTING INC — CT184120268806609](https://www.checkbooknyc.com/smart_search/citywide?search_term=CT184120268806609) | DOT: Data Integration Developer | 99,949 / 65,532 | 2027-04-05 | Best current research prospect; 65/100 technical alignment, registered 2026-04-15. Verify small scoped integration role and identity. |
| [DONNELLY & MOORE INC — CT185820258806009](https://www.checkbooknyc.com/smart_search/citywide?search_term=CT185820258806009) | DoITT: MyCity ODA Senior Data Engineer | 654,451.20 / 464,605.19 | 2026-12-27 | Second current research prospect; 35/100. Near performance end; verify timing and staff-role fit. “MWBE” in purpose is not QTB eligibility. |
| [Visionaryz Inc — CT186620258805023](https://www.checkbooknyc.com/smart_search/citywide?search_term=CT186620258805023) | DCWP: Data Migration Consultant | 218,880 / 218,880 | 2025-06-30 | Relevant historical relationship intelligence; 65/100, completed/fully spent, no remaining-budget inference. |
| [RANGAM CONSULTANTS INC — CT185820268803386](https://www.checkbooknyc.com/smart_search/citywide?search_term=CT185820268803386) | DoITT: MyCity Careers Senior Data Engineer | 397,280 / 324,891 | 2026-08-09 | Historical engineering alignment; stated performance ended. |
| [3iap Inc — CT181620261414030](https://www.checkbooknyc.com/smart_search/citywide?search_term=CT181620261414030) | DOHMH: Data visualization | 19,800 / 19,800 | 2026-06-30 | Relevant historical work, ended/fully spent. |
| [GARUDA TRAVEL LLC — CT184120258805689](https://www.checkbooknyc.com/smart_search/citywide?search_term=CT184120258805689) | DOT: GIS & Data Analysis Training | 150,000 / 87,000 | 2028-02-02 | Training/name ambiguity; not promoted as engineering prospect despite 65/100. |
| [K SYSTEMS SOLUTIONS LLC — CT181620251416847](https://www.checkbooknyc.com/smart_search/citywide?search_term=CT181620251416847) | DOHMH: Data Analysis Software | 6,475.68 / 6,475.68 | 2025-05-21 | Software purchase, ended; keyword false positive for consulting. |
| [KAMBRIAN CORPORATION — CT185820278803348](https://www.checkbooknyc.com/smart_search/citywide?search_term=CT185820278803348) | DoITT: Mainframe SAS Maintenance/Support | 991,736.20 / 991,736.20 | 2027-06-30 | Recent registration, 2026-11-13; maintenance/fully spent, no scoped delivery niche established. |
| [PRECISELY SOFTWARE INCORPORATED — CT185820268802033](https://www.checkbooknyc.com/smart_search/citywide?search_term=CT185820268802033) | DoITT: Mainframe Software Maintenance | 1,022,710.63 / 396,975.31 | 2030-06-30 | Potentially ongoing but weak QTB consulting evidence; not promoted. |
| [EMPIRE ELECTRONICS INC — CT184620258807093](https://www.checkbooknyc.com/smart_search/citywide?search_term=CT184620258807093) | Parks: Tablet Accessories for Data Systems & Analytics Team | 10,480.38 / 10,480.38 | 2025-05-23 | Hardware false positive; do not qualify based on department keywords. |

No recorded subcontracts in these ten. ANA-DATA reports “Not Required”; Donnelly
reports “No Data Entered”. Neither establishes an invitation, available budget or
an absence of possible future teaming. Two current prospects are supported; do
not pad to five. No contact discovery or communications were performed.

## Activation and limits

Use the README commands with a separate database and configure `[checkbook]`
from `config/settings.example.toml`. For browser refresh, explicitly set
`enabled = true`; explicit ingestion is available without enabling refresh.
`leads --format markdown` and source-specific `report` expose the results; review
links edit existing per-contract status, notes and actions. No separate contractor
CRM/review table is introduced.

The API has no documented returned vendor identifier; all live groups are
provisional exact source names. Identifier grouping is fixture-tested for sources
that supply IDs. Verify identity before acting. No fuzzy entity consolidation.
Older performance may be omitted by registration lookbacks. Query caps, offset
drift, sparse purposes, hardware/training/license matches and missing subcontract
entries limit qualification. Values are never summed across versions, sub-vendors,
master agreements or releases. Highest observed versions drive the leads view;
subcontract observations can be historical. No funding availability is inferred.
Stop feature development here and manually qualify the two current prospects.

### PR #2 review remediation

Checkbook upserts now resolve the highest observed numeric amendment before
updating normalized fields. Within a version, the latest distinct observation
wins (import order breaks timestamp ties); missing/non-numeric versions rank
below numeric versions. Older observations retain their original payloads and
retrieval timestamps. Identical payloads are not appended again, including
out-of-order repeats. `last_seen_at` tracks refreshes separately from the
winning observation's `retrieved_at`. Existing inconsistent normalized rows are
repaired on their next import from retained observation history; no automatic
operational database rewrite is performed.

Explorer, assessments, reports and Leads use this same normalized record. Leads
checks the persisted assessment against that record, including its full grouped
payload, so a current assessment is reused rather than recalculated on reads.

Leads applies the same `skip`/`submitted`/`won`/`lost` suggestion exclusions as
the daily report. This affects suggestions only; imported evidence, assessments
and human notes/actions remain available in the contract record.

Subcontract evidence includes all retained prime versions, including evidence
absent from later amendments. Leads excludes placeholder-only rows: a substantive
vendor/name or reference, purpose, date, or nonzero published amount/payment is
required; status and default flags alone do not establish an observation. Missing
vendor names/references do not exclude otherwise substantive evidence. This filter
is shared by CLI, browser and report projections; raw payloads and observation
history remain unchanged. Distinct `sub_*` field sets within a prime version
are preserved even when vendor names or references match. Identical field sets
are shown once per version, with the original retrieval timestamp and all
retained observation retrieval timestamps, contract/version and official source
link. This is an evidence count, not a count of unique subcontract arrangements;
amounts/payments are never summed. Published subcontract status is retained,
while current status remains explicitly unknown in both Markdown and browser
Leads. An absent subcontract on a newer amendment does not prove termination.

Remediation validation (offline fixtures and temporary databases only): 191
focused Checkbook/assessment/foundation/CLI/web/operations tests passed; the full
suite then ran once with **492 passed** (baseline 482). Added regressions cover
out-of-order numeric/unknown amendments, legacy-row repair on import, consistent
normalized/assessment/Explorer/Leads evidence, preserved timestamps and reviewer
data, current persisted assessment reuse with grouped payloads, all four review
exclusions, distinct unidentified same-vendor subcontracts, historical evidence,
changed payments under one reference, and repeat-ingestion deduplication.
