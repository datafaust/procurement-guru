# Milestone 7.4 — selective UNDP detail enrichment (Stage 2)

Completed 2026-11-25 on the existing Milestone 7.3 branch / PR #1. Stage 2 is a
separate commit. No dependencies, schema, scoring changes, attachments, AI or UI
redesign. Operational database untouched.

Details default off. Existing relevance and sparse-evidence investigation signals
select open notices, ranked by technical score and stable ID. `[undp]` settings:
`detail_limit=0` (0–50), `detail_request_interval=1` seconds (0–60),
`detail_refresh_days=7` (1–365). CLI supports `--detail-limit` and
`--detail-interval`; browser refresh uses the same TOML settings.

Only Introduction/Description `postContent` sections become scope. Navigation,
documents and generic portal submission/registration footers are excluded, including
footers sharing a paragraph with scope. Procurement references and listing fields
remain authoritative; detail URL, UTC retrieval time, parser version and transport
metadata remain in the existing source payload. Listing-only refreshes preserve
scope/provenance. Cache hits do not consume the request cap; stale/changed-reference
details can refresh. Failed attempts count toward the cap/delay, remain visible in
run metadata, and leave listings and prior scope intact. Existing assessment logic
reassesses enriched records. Human reviews remain separate.

Access: robots.txt returned HTTP 200 with `Disallow: /`; the
[UNDP terms](https://www.undp.org/copyright-terms-use) describe technical/reuse
restrictions. After these were reported, the project owner explicitly confirmed
authorization to continue bounded detail retrieval. This is project-specific
authorization, not unrestricted access or redistribution rights.

Validation:

- Final full suite: **454 passed in 34.11s**. Focused fixtures cover extraction,
  embedded portal footers, short scope, disabled/dry-run behavior, cache/expiry,
  reference changes, partial failures, caps/delays, conservative selection,
  reassessment, reviewer data, configuration/CLI and Flask browser refresh.
- One fresh live listing: 503 snapshot rows, 471 within the 30-day window;
  **471 inserted**, no rejected records/errors, using a new temporary database.
- **Nine additional live detail pages** retrieved successfully, retries disabled,
  one-second delay; **ten total** including the earlier As-Salt inspection.
  Manual inspection of five representatives exposed embedded portal boilerplate.
  The final extraction was validated by replaying those same downloads offline,
  with no further live requests: **8 enriched/reassessed, 1 sparse-detail failure**,
  listing import successful (8 updated, 463 unchanged). The sparse Software
  Development Specialist notice (`51791`) lacks substantive scope after cleanup.
- Same-cohort repeat: **8 unchanged, 8 cache hits, zero detail requests**. Replaying
  the full listing with details disabled: **471 unchanged**, all enriched scope and
  reviewer state/notes/actions preserved. A full enabled refresh may legitimately
  select the next uncached cohort rather than make zero requests overall.
- Controlled partial failure on two expired details: one simulated failure, one
  successful replay, listing ingestion successful; all prior descriptions retained.
- Source-scoped CLI Markdown report generated successfully with 471 current
  assessments, source links, technical evidence and manual eligibility caveats.
- Browser Refresh and Assess was exercised with Flask's test client, fixtures and
  a temporary database: enrichment, assessment, cache reuse and review preservation.
  No browser automation was used.

Five inspected representatives (technical scores; eligibility remains manual):

| Reference | Before → after | Scope finding / next investigation |
| --- | --- | --- |
| [UNDP-LAO-00761](https://procurement-notices.undp.org/view_negotiation.cfm?nego_id=51997) | 35 → 100 | National individual MEL consultant; tracker/dashboard work within a broader 125-day assignment. Verify nationality/individual eligibility and scope fit. |
| [UNDP-ZWE-02203](https://procurement-notices.undp.org/view_negotiation.cfm?nego_id=51938) | 70 → 100 | FHIR/REST ingestion, ETL/ELT and training within 28 days. Investigate capacity, eligibility and teaming. |
| [UNDP-ZWE-02224](https://procurement-notices.undp.org/view_negotiation.cfm?nego_id=51939) | 35 → 35 | Health warehouse/data marts and analytics, 28-day delivery. Check prime scope and requirements. |
| [UNDP-BRC-00246](https://procurement-notices.undp.org/view_negotiation.cfm?nego_id=51766) | 35 → 18 | Existing risk-platform subscription with configuration/support; weaker custom consulting fit. |
| [UNDP-HQ-02358](https://procurement-notices.undp.org/view_negotiation.cfm?nego_id=51222) | 35 → 35 | Visualization/web support LTA; fixed unit rates, no guaranteed minimum volume. Review full requirements manually. |

Limitations: legacy Description layout is fixture-tested only; attachments and full
requirements were not read, so no qualified-lead or eligibility claims are made.
Keyword coverage still misses some relevant titles: earlier As-Salt platform
`52066` yielded 2,986 scope characters and score 0 → 0 and is not automatically
selected. Unknown deadlines/status require review; publication limits can miss
older notices/amendments. Raw validation files remain outside git in temporary
storage. See [source/access notes](sources.md#selective-detail-enrichment--milestone-74).
