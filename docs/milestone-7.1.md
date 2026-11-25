# Milestone 7.1 — deterministic discovery recall

Implemented 2026-11-25. Engine **3.2**, profile **qtb-2026-11-25.1**; no schema,
dependency, connector, AI, document retrieval or cross-source merging changes.
Technical relevance remains separate from eligibility; all other bid/no-bid criteria
remain unassessed. No external requests were made.

## Baseline and method

Used SQLite backup of `data/procurement.sqlite3` into ignored
`data/milestone-7.1/evaluation.sqlite3`. Compared old engine/profile with the new
rules on identical 3,966 records at **2026-11-25 19:00 UTC**, holding the clock fixed.
Baseline assessments covered all records, all dated November 25: **3,958 current,
8 stale** (deadline/status transitions). Recomputed the baseline rather than using
stale scores. Default CLI `list` limit is 20, applied **after** filters/sorting;
Explorer defaults to 25/page, maximum 100; report defaults to 10 **per section**.
The seven ≥40 results were real assessment output, not truncation.

Last-seen ingestion times were 18:46 UTC for NYC/PASSPort, 18:46–18:47 for SAM,
and 18:47 for Delaware/Montgomery. Missing descriptions: NYC **217/913**,
PASSPort **2,230/2,230**, SAM **737/737**, Delaware and Montgomery **43/43 each**.
These are local retrieval timestamps, not proof of current source completeness.

Reviewed 28 representative records (below), including title, description or its
absence, classification/status, source metadata and current scoring evidence.
Findings: missing vocabulary, nested synonyms counting as corroboration, a 55-point
single-group ceiling, sparse scope, and commercial-product ambiguity. This was a
bounded local audit; no package-level scope or eligibility was established.

## Changes

- Expanded service phrases for analytics/modeling, information systems, development,
  maintenance/support, integration and modernization. Explicit core service phrases
  have a configurable 65-point floor, capped at 75/group. Weak technology/tool
  mentions retain 35-point weight. Nested synonyms count once within a group;
  repetition remains capped. Forecasting is 35/cap 40, not proof of software work.
- Exact structured SAM NAICS/PSC matches add 5 each, maximum 10, **only with positive
  keyword evidence**. Codes alone score zero. Code/term evidence and adjustments are
  retained and exposed; generic software/technology/consulting hints earn no points.
- Commercial licensing, renewal, subscriptions, resale and hardware/product wording
  receive a bounded penalty and cap at 25 without explicit custom-work evidence.
  Mixed custom services retain a penalty; negative context still cannot erase more
  than half the positive signal before the separately disclosed commercial cap.
- Separate `evidence_completeness` (`sparse` / `scope_text_present`) and
  `investigation_priority` (`scope_check` / `metadata_check` / `routine`). Scope text
  presence does not mean complete scope. Sparse low-evidence records can remain
  insufficient information even with a small score. Commercial/negative evidence
  distinguishes demonstrated low priority from absent information.
- Explorer/CLI filters and row/detail indicators expose these findings. Reports add
  a limited, separately labeled low-score scope-check queue; codes/hints alone use
  the lower-priority metadata filter instead. No UI redesign. Stale findings cannot
  satisfy the new filters or enter suggestions. Human exclusions still apply.

## Before/after

Each distribution is **0 / 1–39 / 40–59 / 60–79 / 80–100**. Threshold columns are
cumulative **≥40 / ≥60 / ≥80**. Counts include historical and intelligence notices;
they are not qualified leads.

| Source (records) | Distribution before → after | Thresholds before → after |
| --- | --- | --- |
| NYC (913) | 894/15/0/1/3 → 891/18/0/0/4 | 4/4/3 → 4/4/4 |
| PASSPort (2,230) | 2221/7/2/0/0 → 2205/21/0/4/0 | 2/0/0 → 4/4/0 |
| SAM (737) | 730/6/1/0/0 → 720/7/5/5/0 | 1/0/0 → 10/5/0 |
| Delaware (43) | 43/0/0/0/0 → unchanged | 0/0/0 → unchanged |
| Montgomery (43) | 43/0/0/0/0 → 42/1/0/0/0 | 0/0/0 → unchanged |
| **Total** | **3931/28/3/1/3 → 3901/47/5/9/4** | **7/4/3 → 18/13/4** |

| Actionability | ≥40/≥60/≥80 before → after |
| --- | --- |
| bid | 2/1/0 → 2/2/1 |
| monitor | 2/0/0 → 12/7/0 |
| partner_intel | 3/3/3 → 3/3/3 |
| unknown | 0/0/0 → 1/1/0 |

The 407 provisionally open bid notices have **2 → 3 at ≥35**, **2 → 2 at ≥40**,
**1 → 2 at ≥60**, and **0 → 1 at ≥80**. The 213 PASSPort Planned notices remain
monitoring intelligence: **1 → 3 at ≥35**, **1 → 2 at ≥40**, **0 → 2 at ≥60**,
none at ≥80. Awards ≥40 remain **3**, separated from bid candidates.

Insufficient-information labels: NYC **222 → 185**, PASSPort **2,067 → 1,929**,
SAM **716 → 664**, Delaware **41 → 41**, Montgomery **41 → 38**; total
**3,087 → 2,857**. This is reclassification, not recovered scope: **3,297** records
still have sparse scope evidence. There are **73 scope checks** and **399 metadata
checks**, including historical records. Lower insufficient counts partly reflect
explicit commercial context being labeled low/irrelevant rather than unknown.

## Representative audit

| IDs | Notice | Score before → after; interpretation |
| --- | --- | --- |
| 22 / 929 | BCR Flood Forecasting | 0 → 35 each; sparse scope checks. Same stored EPIN 82627Z0004; separate source sightings, no merge. |
| 3198 | IT TSC Data Analytics and Services | 55 → 70; explicit service 65 + NAICS 5; open bid, requirements still unverified. |
| 3311 / 3368 | VISTA operations and maintenance | 0 → 45 each; information systems 35 + code support 10; sources sought/partner investigation, not bids. |
| 2467 / 2686 | Laboratory Information Systems support | 0 → 35 each; historical/closed; not current bids or sparse report suggestions. |
| 20 | Facility Maintenance Information System | 70 → 80; multi-service signals, group cap and physical-context penalty; large implementation/teaming scope unverified. |
| 219 / 1250 | Adobe renewal | 0 → 0 each; commercial, routine priority. |
| 3322 | Siemens maintenance renewal | 0 → 20; commercial penalty; closed, low priority. |
| 11 / 149 / 173 | SAP renewal / Asana licenses / SAS licenses | 0 → 0 each; purchases, not evidence of custom delivery. |
| 690 | ARCS hosted system support/licensing | 35 → 18; proprietary commercial context; historical intelligence. |
| 796 | Inmate Information System | 35 → 35; server-support ambiguity; historical award, not a new bid. |
| 3159 | Safety-Integrated Risk Information System | 35 → 40; bounded NAICS support; closed sources-sought intelligence. |
| 1084 | Web-Based Payment Portal Services | 0 → 65; explicit web service; Planned, not biddable. |
| 970 | Senior Data Engineer | 0 → 35; relevant role, expired; staffing and capacity need review. |
| 979 / 1050 | Integration Architect | 0 → 35 each; scoped role unclear, closed monitoring notices. |
| 3578 | Research/data engineering/code production | 35 → 75; explicit service + two supporting codes; closed sole-source intelligence. |
| 10 / 49 / 356 | High Line renewal / catch-basin modernization / HOTMA training | 0 → 0 each; generic renewal/modernization does not establish technical services. |
| 214 / 549 / 554 | Water research membership / poverty program research / IP licensing agent | 0 → 0 each; research/licensing wording alone does not earn technical points. |

A final false-positive check caught a NetApp storage-hardware/software-maintenance
award and a brand-name product notice crossing ≥40 through supporting codes. Added
product/hardware wording to the commercial configuration: neither crosses ≥40 now.
This reduced the intermediate count from 20 to **18**, without changing the named
service improvements. Generic brand/product titles without such wording can still
enter a zero-score investigation queue (e.g. Hypermill, GeoJobe, AccuMark); titles
and codes cannot establish whether services or product resale dominate.

## Review workload, validation and next actions

Non-closed, non-disqualified records with ≥35 **or** scope-check priority increase
from **3 to 24 source records** (includes the two flood sightings). Review 10–15
initially: open bids 20/3198/22 first, then 929/1084 and VISTA partner possibilities.
At 3–5 minutes for preliminary inspection, the full 24-record pool is roughly
**72–120 minutes**, plus any package review; this is a planning estimate, not measured.
Keep the 399 metadata checks lower priority rather than turning them into a daily
shortlist. No precision/qualified-lead claim is possible before human review.

The copied-database report has 3 open suggestions, 16 market/partner records (including
historical intelligence), 8 awards, and 14 low-score scope checks; each section is
limited separately and states its total. These counts overlap the larger historical
pool and must not be interpreted as 41 current opportunities. Use Explorer active
status and review exclusions to narrow human work.

**389 tests pass**, including all prior tests (two expected assertions updated for
new phrase weighting/forecasting), with coverage for single-service strength,
non-overlapping matches, sparse/ambiguous evidence, forecasting, bounded/absent codes,
commercial/mixed work, eligibility overrides, Explorer/CLI/report discovery,
invalid configuration, stale suppression, and idempotent reassessment. Upgrade makes
all 3,966 assessments stale; refresh replaces all once; repeat skips all 3,966.
Protected source/review/history tables compare unchanged. The operational database
SHA-256 is unchanged; its records and reviewer decisions were not modified. Existing
operational reviews were all `new`; a regression also verifies nonempty notes and a
`pursue` decision survive refresh.

Reassessment and backup commands are in [README](../README.md#milestone-71-discovery-recall-and-scope-investigation).
Existing custom profiles need explicit merging of the new optional rules while
preserving qualification facts and content-bound human reviews. No force refresh is
needed; use the same profile in CLI/web. Artifacts and comparison scripts are local,
ignored under `data/milestone-7.1/`.

Stop feature development and record real/current/eligible/service-fit outcomes for
these candidates. Remaining limitations: lexical context/negation, sparse titles,
unknown scope/vehicle access/team size, product names, historical/stale source
snapshots and duplicate sightings. Do not infer subcontract availability, current
release, approved registrations or QTB past performance. Refine vocabulary only from
reviewed false positives/misses; defer documents, AI, merging and more connectors.
