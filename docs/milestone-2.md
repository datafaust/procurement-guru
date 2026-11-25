# Milestone 2 development report

Completed: **2026-11-25**. Scope: deterministic business-development triage.

## Outcome

A configurable QTB profile now drives explainable technical relevance, conservative
eligibility screening, persisted assessments, CLI filtering/ranking, and dated
Markdown shortlists. **Relevance is not a comprehensive bid/no-bid score.** No notice
in the live evaluation was established as a qualified QTB bid. The useful next action
is human investigation of a small number of leads and possible teaming roles.

Read AGENTS.md in full, README, the Milestone 1 report, the source register, application
modules, configuration, fixtures and tests before implementation. Existing local
validation databases were available. Baseline: **40 tests passed**. Kept the connector,
immutable normalized model, ingestion pipeline, SQLite storage, TOML/argparse and
JSON CLI conventions. No new source connector or third-party runtime dependency.

## Features and architecture

- Packaged default TOML profile, custom profile path/setting/environment override,
  validation and canonical SHA-256 fingerprint. Core/emerging services and penalties
  are editable without changing Python. Business preferences, financial/operational
  constraints, individual experience and company past performance remain distinct.
- Deterministic phrase/boundary matching across titles/descriptions, unique-term
  contributions, group caps, bounded negative penalties, matched terms/service areas
  and transparent arithmetic. No agency-name or source-category scoring shortcut.
- Assessment classification preserves original normalized type and raw source
  notice/method/category. Award/administrative intent takes precedence over method;
  corrections/amendments are not active bid actions. IFB is distinct from legacy `bid`.
- Deadline exclusions; uncertain restriction hints with excerpts/URLs; explicit
  content-bound human requirement reviews for certification, clearance, geography,
  staffing, contract vehicles, insurance and other named qualification facts.
  Unknown never becomes approval or a confirmed exclusion. Only a verified unmet
  nonwaivable proposal-time condition (or passed deadline) confirms exclusion.
- One current persisted assessment per notice, inspectable explanations and hashes,
  and staleness-aware filters/reports. Human review notes and decisions are untouched.
- `assess [--source SOURCE] [--force]`; `list` filters for source, score, relevance,
  eligibility, type, agency, search, deadline bounds; score/publication sorting;
  `show` explanations; `report [--limit N] [--output-dir PATH]`.
- Reports separate potentially actionable solicitations, uncertain-date leads and
  non-biddable intelligence; expose source coverage/failures, counts, parsing warnings,
  provenance, caveats, human notes and next manual actions. No filler when empty.

Formula:

```text
positive = min(100, sum(min(group.cap, group.weight * distinct term matches)))
penalty = min(positive / 2, sum(negative group contributions))
technical_score = round(max(0, positive - penalty))
```

Core weight/cap: 35/55; emerging/adjacent: 25/40; negative: 10/20.
Thresholds: high ≥65, moderate ≥35, low >0, irrelevant =0. Missing descriptions or
configured portal boilerplate without term evidence produce insufficient information.
Each term counts once; overlapping configured phrases can both contribute up to caps.
These are initial triage choices, not calibrated probabilities of winning.

The assessment exposes future weights 30/25/20/10/10/5, but all nontechnical criteria
and the comprehensive score remain **null**. Business context that lacks reliable
notice-level evidence is never converted into invented criterion scores.

## Database and persistence

Schema v2 adds `assessments`, with an opportunity primary/foreign key, assessment
UTC timestamp, engine/profile/content identifiers, score, relevance, eligibility,
classification and complete explanation JSON. Score has a 0–100 SQL check and an
index. A transactional v1→v2 migration preserves every existing source/review table.
No ORM or new storage service. A current assessment is upserted, not duplicated.
Assessment history is not archived; original source payload history remains intact.

A result is stale after profile/content/engine changes, a new UTC day, or a deadline
status/expiry transition. Retrieval-only refreshes do not invalidate content hashes.
`assess` skips current rows unless forced. Ranked filters and reports exclude stale
rows and expose missing coverage; `show` retains the old explanation with a stale
flag. Human requirements reviews include the notice content hash and must be
rechecked after content changes. Human skip/submitted/won/lost states suppress
report suggestions. Imports and assessments do not replace human notes or decisions.

## Live source examination

Used the existing verified official SODA connector, without credentials:

```bash
procurement-guru --db data/milestone-2.sqlite3 ingest --source nyc --days 30 --limit 200 --page-size 100
```

Successfully fetched/inserted **200** records in two bounded pages; zero rejects/errors.
Window: 2026-10-26 inclusive to 2026-11-26 exclusive. Returned publication span:
2026-10-30–2026-11-25. The cap was reached, so coverage is **incomplete**. This newest
sample is not a random sample of NYC procurement or a completeness claim. Raw
responses/database remain ignored local data. Public titles/IDs below omit contacts.

Observed source fields:

- Notice type: 128 Awards, 48 Solicitations, 24 Intents to Award.
- Category: 64 other services, 47 human services, 42 goods, 28 construction,
  13 construction-related services, six goods-and-services.
- 128 missing/unusable response deadlines; 48 empty descriptions; all 200 missing
  document links. The existing official per-record API URL fallback retains provenance.
- `request_id` distinguishes notices; two records share PIN `05627Y0269`.
  Nine correction titles suggest amendments, but linking/extension detection is deferred.
- `start_date` is useful for coverage; publication `end_date` is not a response deadline.
  Floating deadlines retain the existing timezone assumption and warnings.
- Broad categories cannot separate technical systems from physical work. Titles and
  substantive descriptions are useful; portal boilerplate is insufficient scope.
  Contact/event locations cannot establish work geography. Award amounts do not
  establish solicitation budget or financial attractiveness.

Final assessment counts: **2 high, 6 moderate, 1 low, 137 irrelevant, 54 insufficient**.
Types: 128 awards, 26 administrative, 25 IFBs, nine RFPs, nine amendments, two RFIs,
one RFQ. Eligibility: 185 manual reviews, 15 deadline exclusions, zero established
eligible-for-further-review notices. Only one open solicitation meets the initial
shortlist relevance threshold. Counts describe this local snapshot only.

## Informal review of 25 notices

Inspected titles, descriptions (where present), agency, original notice/method,
normalized deadline/type, matched terms and assessment results. Selected all nine
positive-score notices, plus 16 ambiguous/low-information/clearly unrelated examples.
This purposeful small review **does not measure statistical classification accuracy**.
Official record links for key examples are in [sources.md](sources.md).

| Source request ID | Notice / score | Review finding |
| --- | --- | --- |
| 20261118002 | Facility Maintenance Information System — 70 | Real technical scope; hospital-system-wide implementation likely exceeds a solo prime. Verify integration/reporting subcontract niche. |
| 20261028013 | SNAP payment-error IT consulting — 100 | Strong analytics/AI/automation alignment; **award**, useful demand/partner intelligence only. |
| 20261119016 | IT consultant services — 35 | HBITS staff augmentation award; potential partner research, no open bid. |
| 20261119015 | HBITS OGS / Greycell Labs — 35 | Same broad consultant wording, separate source notice; not a new solicitation. |
| 20261118001 | Computer Technology Services OGS — 35 | Informational negotiated provider notice; administrative, not an active bid despite a response date. |
| 20261105009 | MRO-SPOS / ACS IT consulting — 35 | Existing-provider renewal; relevant market context, not prime availability. |
| 20261105007 | NYC HOPWA eCOMPAS software — 35 | Relevant client-data platform, but proprietary award. Broad “required reporting” creates a noisy restriction hint. |
| 20261104010 | PEU / OCSS IT consulting — 35 | Systems modernization renewal, not an open opportunity. |
| 20261112009 | City Map document digitization — 25 | Adjacent-service award; missing description and emerging weight suppress it below shortlist threshold. Potential recall weakness for partner research. |
| 20261104023 | Asset Management Services (AIMS) — 0 | Description calls for an architectural/engineering firm; avoiding generic “asset management” keywords prevents a false positive. |
| 20261117023 | BCR Flood Forecasting — 0, insufficient | Portal instructions provide no actual scope; a possible data/modeling niche could be missed. Investigate manually rather than asserting irrelevance. |
| 20261116026 | IXP-MDS gateway maintenance — 0 | Technical adjacency missed by current vocabulary; sole-source/authorized-reseller context limits apparent accessibility. |
| 20261116005 | Digital Mail Systems — 0 | Physical mail machines; not matching generic “digital” prevents noise. |
| 20261112020 | FHA Homes expressions of interest — 0 | Housing rehabilitation/development, not QTB technical consulting. Source method maps to RFI; inspect original RFEI wording for legal nuance. |
| 20261112002 | Temporary Security Staffing — 0 | Physical security staffing; correctly unrelated despite metrics and scheduling language. |
| 20261110001 | UPS upgrades / data center — 0 | Power infrastructure informational notice, not data engineering. Avoid generic “data center” inclusion. |
| 20261104011 | Xerox Docushare support — 0, insufficient | No description; possible document-platform integration niche cannot be assessed. |
| 20261102028 | NYC Voter Guide — 0 | High-volume printing/binding/mailing, not a web or analytics project. |
| 20261030011 | Cyber Security Audit — 0 | Outside current configured core capabilities; not necessarily irrelevant to every software consultant. No invented security expertise. |
| 20261030009 | Asana Enterprise Licenses — 0, insufficient | Empty description, likely licenses rather than consulting. Cannot establish implementation scope. |
| 20261028010 | SAS Analytic Software Licenses — 0 | Existing license maintenance renewal, not analytics delivery. Avoid broad “software” positives. |
| 20261027022 | Mold Assessment Services — 0 | Environmental/physical assessment, not data analysis, despite procurement-system instructions. |
| 20261027012 | Cost Allocation Assessment / Advisory — 0 | Public-sector accounting/methodology RFQ; analytics adjacency uncertain without scope. |
| 20261023009 | Correction: NYC Care Enrollment / Outreach — 0 | Community/nonprofit outreach, not technical consulting; amendment retained separately. |
| 20261027010 | Correction: Wallkill construction management — 0 | Physical works and portal boilerplate; amendment, not a technical systems lead. |

Practical rule choices: exclude generic “data”, “software”, “digital”, and “system”;
use specific service phrases, preserve legitimate software-in-facilities matches,
and flag portal boilerplate as insufficient. Did not add one-off forecast/vendor/product
keywords just to increase this sample's shortlist. Emerging weights remain lower;
the tradeoff for digitization is documented rather than hidden.

Observed false-positive risk: a high technical score on an enterprise implementation
can be mistaken for small-team feasibility. This is why eligibility/capacity remain
unverified and no comprehensive score is emitted. Overlapping phrases can reward
vocabulary density rather than delivery fit. Generic restriction hints such as
“required” can refer to software behavior rather than bidder qualifications; hints
never confirm exclusion. Likely false negatives include forecasting/modeling,
proprietary gateway support and sparse document-platform notices. Core services
without recognized wording will be missed. A future Ollama experiment could help
separate scope from boilerplate, interpret synonyms/context and suggest subcontract
niches, but it cannot recover absent documents or certify legal eligibility.
No AI work was implemented.

## Example shortlist and commands

```bash
procurement-guru --db data/milestone-2.sqlite3 assess --source nyc
procurement-guru --db data/milestone-2.sqlite3 list --min-score 60 --type rfp --sort score
procurement-guru --db data/milestone-2.sqlite3 show 20
procurement-guru --db data/milestone-2.sqlite3 report --limit 10
```

The generated local artifact is `data/reports/2026-11-25.md`:

> Facility Maintenance Information System — NYC Health + Hospitals — RFP.  
> Technical relevance **70/100** (55 software + 35 reporting − 20 physical-context penalty).  
> Published 2026-11-24; deadline 2026-12-28 17:00 America/New_York, timezone assumed.  
> **Requires manual review.** Budget, scope feasibility, past performance and mandatory requirements unverified.  
> Next: inspect the official package and assess a scoped integration/reporting teaming role.

[Official source record](https://data.cityofnewyork.us/resource/dg92-zbpx.json?%24where=request_id%3D20261118002).

The 100/100 SNAP record appears only in the market-intelligence section. Reports do
not promote awards, expired solicitations, or amendments into active bid candidates.

## Files and dependencies

New files:

- `src/procurement_guru/profile.py`, `default_profile.toml`: editable business rules,
  validation and profile identity; default included as package data.
- `src/procurement_guru/assessment.py`: classification, relevance, eligibility,
  evidence, criterion placeholders and staleness.
- `src/procurement_guru/report.py`: safe Markdown formatting and dated output.
- `tests/test_assessment.py`: offline rule, persistence, migration, CLI/report tests.
- `docs/milestone-2.md`: this report.

Modified: `config.py`, `db.py`, `cli.py`, `models.py`, `normalize.py`, `pyproject.toml`,
`config/settings.example.toml`, `.env.example`, `tests/test_cli.py` (schema expectation),
`README.md`, `docs/sources.md`. Existing ingestion/connector modules were preserved.
AGENTS.md was unchanged. No git commit was made. Repository files were initially
untracked; validation does not claim a clean tracked diff.

**No dependencies introduced.** Standard library only at runtime; existing pytest
and setuptools remain test/build requirements.

## Validation

- **95 tests passed**, including the existing 40 tests (schema-version expectation
  advanced to 2). No test requires live access.
- Tested profile parsing/fingerprints/validation, boundaries/phrases/case, weights,
  caps, repeated terms, mixed physical/technical scope, classifications, ambiguity,
  missing metadata, unknown qualifications, timing/nonwaivability, all supported
  requirement families, confirmed exclusions despite high relevance, and expiry.
- Tested idempotent current assessment upserts, content/profile/time staleness,
  stale CLI exclusion, force refresh, filters, explanations, safe Markdown, report
  sections, failures/no-candidate output, human suppression, and migration with
  pre-existing raw payload/history/reviewer notes.
- Live import, assessment, list/show/report and reassessment exercised on 200 notices;
  unchanged rerun assessed zero and skipped 200 current rows.
- Non-editable package installation and external-working-directory fixture workflow
  verified with its packaged profile. The initial `--no-build-isolation` attempt
  lacked setuptools in the development venv; standard isolated installation succeeded
  using the existing declared build dependency. No runtime dependency was added.
- Source compilation and whitespace checks completed. No raw live contacts,
  credentials, generated databases or reports were added to source control.

## Limitations and recommended next milestone

This is a transparent triage baseline, not contract-document analysis or a qualified
bid pipeline. Source descriptions can omit critical eligibility, cancellation,
amendment and scope facts. Synonyms, negation, conflicting metadata, source RFI/RFEI
nuance and generic language require manual reading. Profile review facts can become
outdated externally even when notice content has not changed. Human review editing
is still outside the CLI. Current assessments are replaced rather than historized.
All in-memory ranking is appropriate for this small local tool, not designed for
millions of records. Daily staleness is deliberately conservative.

Pause feature development and manually investigate the one systems RFP, plus a few
partner-intelligence records. Record real/current status, technical niche, mandatory
eligibility, prime versus subcontract feasibility, and whether an action is worth
business-development time. Next milestone should be selected from observed review
friction: verify scope/requirements with citations, improve amendment awareness, or
adjust narrow profile vocabulary if actual missed leads justify it. No new connector,
AI, document downloader, proposal generator, email, scheduling or dashboard was built.
