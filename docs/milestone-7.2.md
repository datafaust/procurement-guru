# Milestone 7.2 — World Bank procurement

Completed and live-validated **2026-11-25**. Operational database untouched.

Implemented `world_bank` through the existing connector registry, shared HTTP
retries/timeouts, settings, ingestion/run logging, SQLite upserts and review storage.
Sources, Refresh and Assess, Explorer and reports use the same registered source.
Details/reports expose World Bank metadata; original payloads retain full notice
text, project, country, organization, method, status, dates and links. No new
runtime dependencies or schema changes. Scoring arithmetic is unchanged; default
profile `qtb-2026-11-25.2` adds only the requested focused service vocabulary.

Public access, publication filters, offset pagination, IDs and API record links were
tested directly. See [source validation](sources.md#world-bank-procurement-notices).
General notices stay upcoming intelligence, awards closed partner intelligence,
and uncertain status/deadlines/eligibility stay reviewable. Foreign local times do
not inherit NYC timezone. No bids, agency messages or portal automation were used.

Validation:

- Targeted connector/config/Socrata tests: **76 passed**, including **31 new**
  World Bank cases covering pagination/caps, normalization, date uncertainty,
  classification, partial failure, malformed records/pages, retries without
  Socrata credentials, idempotency, review preservation, CLI, browser and report.
- Full suite, run once after targeted tests passed: **420 passed in 27.42s**
  (baseline 389).
- Temporary DB: `/tmp/procurement-guru-wb-7l6o330f/validation.sqlite3`;
  report: `/tmp/procurement-guru-wb-7l6o330f/report.md` (temporary local artifacts).
- Live settings: 30-day inclusive publication window, October 26–November 25;
  100-record cap, two 50-record pages, **4,192** API matches. Cap reached; window
  incomplete. All imported records were published November 24.
- First import: **100 fetched/inserted**, 0 updated/rejected/errors. Second live
  import: **100 unchanged**, 0 inserted/updated/rejected/errors. Human note survived.
- Assessment: **72 awards**, **14 IFBs**, **13 active selection notices**, **1 general
  procurement notice**; statuses **72 closed / 27 open / 1 unknown**. All 100 assessed;
  all require manual eligibility review. Relevance: 3 moderate, 1 low, 96 irrelevant;
  no high-relevance or confirmed-qualified QTB leads.

Manual inspection of the four keyword matches:

| Official notice | Assessment and next action |
| --- | --- |
| [OP00483444 — NICHE MIS enhancement / ADoP MIS, Kenya](https://search.worldbank.org/api/procnotices?format=json&id=OP00483444) | **35, open selection**, project P504218, State Department for Children Services. Due December 16, 2026, 11:00 EAT stated in text. Relevant MIS development; individual selection requires a relevant bachelor's degree and five years of experience. Review the referenced TOR and whether an individual working with QTB can participate; firm/US/remote eligibility unverified. |
| [OP00483437 — NICHE communication strategy, Kenya](https://search.worldbank.org/api/procnotices?format=json&id=OP00483437) | **35, open selection**, same project/deadline. Shared notice text also describes MIS and website assignments, producing technical matches for this communication-strategy record. Do not treat these as two independent technical leads; inspect the specific assignment reference. |
| [OP00483432 — IT equipment, Tanzania](https://search.worldbank.org/api/procnotices?format=json&id=OP00483432) | **35, open IFB**, due December 8, 2026, 10:00 local time. Hardware supply; dashboard keyword comes from NeST payment instructions. Manual exclusion for consulting outreach; notice also mentions portal registration/fees and bid security. No scoring adjustment added. |
| [OP00483285 — Grants/Training Coordinator, Caribbean](https://search.worldbank.org/api/procnotices?format=json&id=OP00483285) | **25, open selection**, due December 22, 2026. Text describes a full-time Grants Manager based at the PIU office in Saint Vincent and the Grenadines. Title/text differ; reporting/program duties do not establish a scoped remote software engagement. Low priority for QTB. API time `04:00` needs confirmation. |

One additional zero-score civil-works notice was checked and excluded. The useful
next business action is manual TOR review of the MIS assignment, not more features.
Budgets, actual QTB qualifications and remote/US eligibility remain unverified.

Limitations: newest-first capped imports are dominated by awards; publication
windows miss older open notices/amendments. Offset pages lack snapshot consistency.
English vocabulary misses untranslated opportunities, and shared multi-assignment
text/portal instructions can create false positives. No document fetching,
translation, monetary extraction or additional source was added. Human portal
access returned 403; tested API record links are used instead.

Activation: see [README commands](../README.md#milestone-72-world-bank-procurement).
CLI: `ingest --source world_bank --days 30 --limit 100`, then source-scoped `assess`
and `report`, with an explicit temporary `--db` first. Browser: set
`[world_bank] enabled = true` in the loaded TOML and restart using the same config;
choose World Bank in Sources or Refresh and Assess, then filter Explorer/reports
by `world_bank`. No API key is required. Merge new vocabulary into custom profiles
manually and reassess; existing custom profiles do not inherit defaults.
