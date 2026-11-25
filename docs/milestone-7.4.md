# Milestone 7.4 — selective UNDP detail enrichment (Stage 2)

Implemented 2026-11-25 on the existing Milestone 7.3 branch / PR #1. Existing local
Stage 2 work was completed in place. No dependencies, schema, scoring changes,
attachments, AI or UI redesign. Operational database untouched.

Details default off. Existing relevance and sparse-evidence investigation signals
select open notices, ranked by technical score and stable ID. `[undp]` settings:
`detail_limit=0` (0–50), `detail_request_interval=1` seconds (0–60),
`detail_refresh_days=7` (1–365). CLI supports `--detail-limit` and
`--detail-interval`; browser refresh uses the same TOML settings.

Only Introduction/Description `postContent` sections become scope. Procurement
references and listing fields remain authoritative; detail URL, UTC retrieval time,
parser version and transport metadata remain in the existing source payload.
Listing-only refreshes preserve scope/provenance. Cache hits do not consume the
request cap; stale/changed-reference details can refresh. Each failed attempt counts
toward the cap and delay, is visible in run metadata, and leaves listings and prior
scope intact. Existing pending/stale assessment logic reassesses enriched records.
Human reviews remain separate and survive refreshes.

Validation:

- Full suite run once: **450 passed in 28.58s** (Milestone 7.3 baseline: 434).
  Final cache-reference correction and regression: **30 focused tests passed**.

- Focused HTML/regression tests cover scope boundaries, boilerplate/short content,
  disabled/dry-run behavior, cache reuse/expiry, listing-only preservation, reference
  changes, partial failures, cap/delay handling, conservative status selection,
  reassessment, reviewer data, configuration/CLI and browser Refresh and Assess.
- Synthetic Python developer notices score **35 → 100** after substantive pipeline,
  ETL, SQL and API scope is extracted; eligibility remains manual. This verifies
  reassessment, not that the fixture is a qualified business lead.
- One live public negotiation detail returned HTTP 200 before an access restriction
  was discovered. Inspected offline in a newly created disposable SQLite database:
  `52066` / `UNDP-HQ-02420`, As-Salt digital platform; **2,986 scope characters**,
  score **0 → 0**. Scope includes bilingual platform development, CMS modules,
  testing/deployment/handover. This listing's investigation signal is routine, so
  automatic selection would skip it; existing keyword coverage is a limitation.
  Saved extracted scope, procurement reference and reviewer note survived a
  listing-only import. No additional detail pages or attachments were requested.
- Browser workflow was exercised through Flask's test client using fixtures and a
  temporary database: refresh enriched and assessed the record; the second refresh
  reused details and preserved reviewer notes. No browser automation was used.

Live validation is **limited**, not a claim of production access approval:
`robots.txt` returned HTTP 200 with `Disallow: /`; the
[UNDP terms](https://www.undp.org/copyright-terms-use) describe non-commercial
collection and technical restrictions. Earlier authorization covered listings;
further detail requests stopped pending authorization explicitly covering these
restrictions. Leave details disabled unless that access condition is satisfied.
Legacy Description layout is fixture-tested only. Unknown deadlines/status stay
for manual review; publication limits can miss older open notices and amendments.
Full source/access notes: [sources.md](sources.md#selective-detail-enrichment--milestone-74).
