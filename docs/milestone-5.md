# Milestone 5 — reusable Socrata sources

Implemented and validated **2026-11-25**. Baseline: **262 tests passed**.
Final: **298 tests passed**; source/tests compile. No runtime dependencies or schema
migration; **schema v3** remains. No operational database writes occurred: its
SHA-256 remained unchanged through live and browser validation.

## Delivery and decisions

- `connectors/socrata.py` shares NYC's bounded HTTP/retries/Retry-After, optional
  header tokens, pacing, deterministic pagination/window queries and checkpoints.
  A small Python dataclass defines identity, field/type/status mappings, default
  solicitation/award kind, filters/order and source metadata. Subclasses can override
  normalization. No configuration language or generic orchestration was introduced.
- NYC inherits pagination but retains its custom normalizer and public injection
  points. Five live payloads normalized **identically** to the pre-refactor local
  build; exact query URLs and checkpoint metadata also matched. Existing NYC tests
  pass. SAM acquisition behavior is unchanged; no live SAM calls were made.
- `connectors/registry.py` registers NYC, Delaware and Montgomery datasets plus SAM
  workflow metadata. CLI ingestion, Sources/forms, refresh/assessment selection,
  and report access use registered sources. Explorer and Dashboard source filters
  already derive from stored data. No source-specific UI was added.
- Existing pipeline/upserts/observations/source runs/operations/reviews are reused.
  Both new sources reject missing IDs and retain original sanitized payloads.
  Per-source optional tokens fall back to SOCRATA_APP_TOKEN; registry tokens join
  credential redaction. Localhost, CSRF/Origin/Host, escaping and file bounds remain.
- Montgomery closure/cancellation overrides future deadlines and Active. Unknown
  flags cannot establish openness; elapsed deadlines remain closed. Source types
  outrank title acronyms, with conservative amendment handling. Local reserve flags
  cause review, never inferred approval or rejection. County attribution is displayed.
- New sources default **disabled for browser acquisition**, reflecting secondary
  geography and unmeasured yield. Explicit CLI imports work; enable their TOML
  sections to use browser ingestion/Refresh and Assess. Engine **3.1** marks prior
  assessments stale; refreshing them preserves human reviews and payload history.
  Scores/profile vocabulary remain unchanged and technical only.

## Live validation

Anonymous endpoint/schema/aggregate queries verified official provenance, public
access, identifiers, freshness, status semantics and policies before source mapping.
See [sources.md](sources.md) for field tables, primary documentation and limitations.
Production CLI used a separate initially empty `data/milestone-5/live.sqlite3`:

| Source | Window / cap / page | First import | Identical repeat | Coverage | Assessed open / unknown / closed |
| --- | --- | --- | --- | --- | --- |
| Delaware | 365 days / 100 / 25 | 43 inserted | 43 unchanged, 0 inserts | queried window complete | 39 / 1 / 3 |
| Montgomery | 365 days / 100 / 25 | 100 inserted | 100 unchanged, 0 inserts | capped, incomplete | 14 / 1 / 85 |
| NYC regression | 7 days / 5 / 5 | 5 inserted | 5 unchanged, 0 inserts | capped, incomplete | 0 / 0 / 5 |

No import errors, rejected rows or changed rows. All **143 new-source records**
were assessed: each scored 0 with insufficient scope evidence under the existing
profile; **zero shortlist candidates or qualified bids established**. All budgets
and geographic/remote eligibility remain unverified. Reports state the empty result.
No arbitrary broad “system/data” keywords were added to inflate yield.

## Representative manual inspection

These are discovery examples, **not bid recommendations**:

- Delaware [GSS27929-SEED_SALE — Marijuana Seed to Sale Tracking System](https://mmp.delaware.gov/Bids/Details/9409):
  software/integration adjacency; feed deadline December 22, 2026, date-only.
  The primary page separately confirms 3 PM local time; the connector correctly
  retains only feed precision. Scope, incumbent-product requirements, delivery size
  and QTB eligibility need manual package review before considering any role.
- Montgomery [1200740 — Commissary Services and Accounting System](https://data.montgomerycountymd.gov/resource/eeq6-nnwe.json?number=1200740):
  Active, December 4, 2026, date-only. Accounting-system adjacency is bundled with
  commissary services; no demonstrated small consulting scope. API record fallback
  was independently fetched and returned exactly the matching solicitation number.
- Montgomery [1193673 — Law Enforcement Records Management System](https://data.montgomerycountymd.gov/resource/eeq6-nnwe.json?number=1193673):
  possible data/integration demand, but **Closed**, deadline July 27, 2026.
  Never a current bid; do not infer a teaming relationship from the title.
- Montgomery [1197276 — Database Information Services](https://data.montgomerycountymd.gov/resource/eeq6-nnwe.json?number=1197276):
  superficially relevant, **Closed**, deadline May 29, 2026. Title alone does not
  establish engineering services versus an information subscription.

Delaware's weekly snapshot even contains three elapsed deadlines. Montgomery's
full aggregate includes seven Active-but-cancelled/postponed RFPs. Neither source
is a complete or authoritative current-availability feed. Montgomery has no package
URL in this dataset; bid-tabulation links are not reused as solicitation links.

## Automated and browser validation

36 additional offline cases cover shared pagination/window filters, retry/token
selection/redaction, partial retention and dry runs; both mappings and IDs; preserved
reviews/assessments/observations on repeat and changed imports; date precision/DST;
unknown/closed/cancelled status, malformed availability fields and reserve flags; award-kind safety; custom normalizer
registration; escaped API identity links; CLI routing; browser source forms, combined
refresh, source filters, details, review preservation and combined/source reports.

Actual headless Chrome used the existing local Playwright installation, not a new
project dependency. Backed up the operational database via a read-only source
connection to `data/milestone-5/browser-copy.sqlite3` (**532 → 675 opportunities**).
Browser network adapters replayed the bounded API payloads already retrieved above;
these checks consumed no further source requests. Verified both Ingest and Assess
controls, Dashboard combined refresh with disabled-source skips and Montgomery cap
reported partial, Explorer filters/details, saved notes/Shortlisted decision surviving
refresh, and combined/Delaware/Montgomery report view/download. Desktop and 390px
mobile pages had no page overflow or browser script errors. Browser automation
initially needed a less restrictive label selector and a longer operation wait for
full engine-refresh assessment; the final run passed without application changes.

Ignored artifacts under `data/milestone-5/`: live results/payloads/metadata, validation
scripts, browser results/copy/screenshots/logs and reports. No credentials or raw
contacts were added to fixtures. Existing files were untracked at session start;
no commit, reset or operational migration was performed.

## Use and next steps

See [README](../README.md#additional-socrata-sources-milestone-5) for commands and
[sources.md](sources.md#adding-a-socrata-source) for adding future datasets. Set
`[delaware].enabled=true` / `[montgomery].enabled=true` and restart for browser
acquisition. Run assessment after upgrading to engine 3.1.

Pause connector expansion. Manually inspect the two still-active examples above
and a small sample of NYC leads, recording real scope, remote eligibility and feasible
prime/subcontract roles. Keep secondary feeds optional unless review demonstrates
useful yield. Only then consider evidence-driven vocabulary changes or different
query defaults; title-only metadata and lookbacks are the immediate limitations.
No additional source, document analysis, AI, cross-source merging, award intelligence
feature, proposal automation or agency communication was added.
