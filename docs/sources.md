# Source register

## NYS Contract Reporter — Milestone 6 feasibility, 2026-11-25

Decision: **local user-received `.eml` imports**, disabled by default. Delivery is
officially supported; actual email parsing is **unverified**, pending representative
notifications. No automated website connector or mailbox authentication is implemented.

| Preference | Evidence and result |
| --- | --- |
| Official API | No current official public endpoint/schema/access contract found in homepage, Find Contracts, registration/policy documentation or targeted searches. Not a claim that none exists. The [2021 ESD RFP Q&A](https://esd.ny.gov/sites/default/files/rfp/QandA-NYSCR-RFP-Nov2-2021.pdf), question 4, discusses API/XML/RSS as possible value-added services, not a published interface. |
| Structured export | Public search exposes a **Download PDF** control; no supported JSON/CSV export was established. PDF parsing is outside this milestone; no hidden endpoints were probed. |
| Email | [Find Contracts](https://www.nyscr.ny.gov/Home/Contracts) documents free registration, category/location/ad-type profiles, daily e-Alerts, update notifications and sharing. Best supported acquisition path; no email sample was available to validate delivered layout, completeness or delay. |
| Website extraction | Some [search cards](https://www.nyscr.ny.gov/Ads/Search) are anonymously readable, but [registration terms](https://www.nyscr.ny.gov/AccountBusiness/Step1), Acceptable Use, require interactive browser access and prohibit automated bulk access bypassing interactive controls. No scraper implemented. |

Bounded anonymous GETs verified HTTP 200 for `/`, `/Home/Contracts`,
`/AccountBusiness/Step1`, `/Home/Policies`; `/robots.txt` returned **404**, which
does not grant extraction permission. Official pages/search were also inspected
through web research. No account was created, no credentials consumed, no ad detail
pages or downloadable packages fetched, and no bulk notice ingestion attempted.
The [Policies & Disclaimers](https://www.nyscr.ny.gov/Home/Policies) and registration
terms include ownership/reuse restrictions and disclaim accuracy/timeliness. Local
email delivery does not establish a general commercial reuse/redistribution license.
Clarify the intended internal processing with ESD if needed before production use;
no raw content redistribution is implemented. Registration terms are stronger access
evidence than an absent robots file or anonymously visible search results.

Coverage: Find Contracts describes statewide agency/authority/university/public
benefit corporation opportunities of $150,000+, plus participating municipal and
other entities. Registration terms separately mention SUNY/CUNY $50,000+ notices;
search includes discretionary procurements below $150,000. These descriptions do
not establish exhaustive small-purchase coverage. Public cards expose CR number,
title, agency/division, issue date, due date **or ad end date**, location, category,
ad type and sometimes notes. Search labeled “Open” can include awards/sole-source
notices and elapsed deadlines. Neither that label nor an ad end date proves a
currently biddable solicitation. Budgets, full descriptions, actual mandatory
requirements and amendment history were not established from search cards.

Implementation: `connectors/local_email.py` decodes MIME, prefers plain text then
HTML with preserved line/link boundaries, skips attachments/scripts/styles and
performs no network access. `connectors/nyscr.py` owns NYSCR block/field parsing,
official-link validation and conservative type/status rules. Future notification
adapters can reuse decoding/file bounds without sharing source-specific assumptions;
PASSPort/BidNet/OpenGov are not implemented. See the README for the provisional
labeled format and manual transcription fallback. Website fields do **not** prove
an email template. No synthetic fixture URL is represented as a verified live route.

| Available email field | Retention / normalization |
| --- | --- |
| `CR#`, `Title`, `URL` | Required, explicit 7-digit identity/title/supplied HTTPS NYSCR `/Ads/…` notice link; stable `(nyscr, CR#)` upserts. Search/unsubscribe/token links rejected. No URL construction. |
| Agency, category, division, contract # | Agency and solicitation ID normalized; category/division retained in source payload. Category does not earn technical relevance points. |
| Description, eligibility requirements | Preserved as source text; eligibility also joins description for existing review flags, never inferred approval/disqualification. |
| Issue/publication date, due date/response deadline | ISO plus explicit US calendar dates; exact original strings retained. Existing date/DST rules apply. Email Date and ad end date never substitute. |
| Procurement type, ad type, status | Raw values retained. Explicit award/sole-source/RFI/grant intent outranks title RFP/RFQ. Known closure overrides future dates; otherwise snapshot availability stays unknown. |
| Email provenance | SHA-256 of input bytes, email sent timestamp if timezone-aware, parsed block and UTC retrieval time. No recipient/sender headers, subject or attachments persisted. Original email stays local. |

Selected inbox processing is bounded to 200 files, 2 MiB each, plus the notice cap;
symlinks and recursion are refused. Within a completed batch newest dated duplicate
CRs win; unorderable conflicts are rejected. Older batches can still replace imported
fields; keep latest complete snapshots and retain originals elsewhere. Partial update
emails are not field-merged. Source runs distinguish local-batch completion, file and
record counts, duplicate skips, parser validation, errors and cap state. Successful
local import never establishes complete portal coverage or source freshness.

Required next evidence: user-created/activated NYSCR account with a QTB opportunity
profile and bookmark-update opt-in; one original daily digest and one update `.eml`
with their official notice links (private, local storage). Validate parser/layout
against those before any production claim. No live NYSCR leads were ingested.

## NYC City Record Online — validated 2026-11-25

- Publisher: NYC Department of Citywide Administrative Services (DCAS).
- Dataset: [City Record Online, dg92-zbpx](https://data.cityofnewyork.us/City-Government/City-Record-Online/dg92-zbpx).
- Access: official SODA 2 JSON API, HTTPS GET to
  `https://data.cityofnewyork.us/resource/dg92-zbpx.json`.
- Schema: [official view metadata](https://data.cityofnewyork.us/api/views/dg92-zbpx.json),
  including field descriptions and an attached data dictionary. Metadata and real
  representative records were inspected before implementing the adapter.
- Metadata declares a daily update schedule and `licenseId: PUBLIC_DOMAIN` as
  observed on the validation date. Raw responses may include contact/personal
  information; keep them local. No redistribution of raw notices is implemented.
- Procurement filter: exact `section_name='Procurement'`. Other dataset sections
  include personnel changes, hearings and rules; they are excluded.
- Access was successfully tested **without credentials**. An optional app token
  uses `X-App-Token`, never URL parameters. No CROL/PASSPort login is used.

### Fields verified against the live schema

| Source field | Normalized meaning / constraint |
| --- | --- |
| `request_id` | Numeric notice identifier, distinct from PIN; stable upsert key. |
| `pin` | Procurement identification number; retain verbatim, not an upsert key. |
| `short_title`, `agency_name` | Title and issuing agency; a missing title rejects that record. |
| `start_date` | First newspaper publication date, generally floating midnight; stored as a date. |
| `end_date` | Last newspaper publication date; retained in raw payload, never used as a deadline. |
| `due_date` | Response date/time when supplied; missing is unknown. Floating times use NYC timezone with a warning. |
| `type_of_notice_description` | Observed Procurement values include Award, Solicitation, Intent to Award, Intent to Negotiate, Vendor List. |
| `selection_method_description` | Deterministic type mapping only for Solicitations; otherwise preserved in payload. |
| `additional_description_1..3`, `other_info_1..3` | Plain-text description, combined in order with HTML/control characters stripped. |
| `document_links` | Optional SODA URL object pointing to CROL document information; original object retained in payload. |
| `contract_amount` | Present in schema; retain raw, without promoting to estimated opportunity budget. Currency/context not validated. |
| `category_description`, `special_case_reason_description` | Raw evidence retained for later classification; no eligibility conclusions. |
| `city`, `state`, addresses | Schema describes event/contact locations; not assumed to be work location. |

A supplied valid HTTP(S) `document_links` URL is retained as `notice_url`. Without
one, use a tested official API query, for example
[notice 20261104023](https://data.cityofnewyork.us/resource/dg92-zbpx.json?%24where=request_id%3D20261104023).
Without either a usable URL or record ID, `notice_url` stays null and a warning is
stored. Never infer a CROL HTML route. Normalization retains the full original
payload; `show` makes it available for manual verification.

### Access policies and request behavior

The adapter queries a supported public API. It does not scrape HTML, fetch linked
documents, submit requests to agencies, or bypass access controls. The following
primary documentation was reviewed:

- [Socrata application tokens and throttling](https://dev.socrata.com/docs/app-tokens):
  anonymous clients share an IP pool; use an optional token for application-level
  limits; honor HTTP 429. Do not assume a fixed requests-per-hour quota.
- [Socrata ordering](https://dev.socrata.com/docs/queries/order.html): explicit
  ordering is required for pagination. Queries use
  `start_date DESC,request_id DESC,:id DESC`, `$limit` and `$offset`.
- [NYC terms of use](https://www.nyc.gov/main/terms-of-use): no disruptive access;
  source data is supplied as-is and may be incomplete or stale. Dataset licensing
  metadata does not establish access rights to linked solicitation documents.

Pages are sequential, default to 100 records, and are capped at 1,000 records per
page. Total default cap is 100. Queries bound publication dates from local midnight
N days ago to tomorrow exclusive. Default 0.25-second inter-page delay, 30-second
HTTP timeout, and up to two exponential retries on transport failures, HTTP 429,
and selected transient 5xx codes. Numeric or HTTP-date Retry-After is honored;
delays over 60 seconds cause a visible failure and require a later manual retry.
Responses over 20 MB are refused. Malformed records do not abort other records.
Malformed response envelopes or exhausted HTTP retries fail the run visibly.

### Live validation evidence

On 2026-11-25 using Python 3.12.3, without an app token:

1. Metadata, notice-type groups, recent awards and recent solicitations returned
   successfully. Fields above were verified directly against the API schema.
2. CLI import with `--days 7 --limit 12 --page-size 5` fetched/inserted 12 records
   across three pages, with no errors or rejections.
3. Identical CLI rerun fetched 12, inserted 0, updated 0, unchanged 12. The database
   remained at 12 opportunities and 12 payload observations.
4. Expanded bounded CLI import with `--limit 25 --page-size 10` fetched 25, inserted
   13, unchanged 12, with no errors/rejections. It included the real RFP
   “Asset Management Services (AIMS),” PIN `00227P0001`, ID `20261104023`.
   Its published response time normalized to `2027-01-20T14:00:00-05:00`, with a
   timezone-assumption warning. Listing via CLI displayed the parsed deadline,
   source link, source ID, type and status. This is an ingestion example, not a
   recommendation to bid or evidence that QTB is eligible.
5. The individual API fallback link was fetched separately and verified to return
   exactly the matching request ID. CLI `show` and `stats` were also exercised.

The capped imports have `limit_reached=true`, `complete_window=false`; they are
not a completeness claim. Local validation databases and raw metadata are under
ignored `data/`. Checked-in fixtures are synthetic, not copies of live contacts.

### Known limitations

- Publication lookbacks miss older notices with recent amendments or future deadlines.
- CROL links are missing in recent sampled notices; API record links preserve
  provenance but do not provide the complete solicitation package.
- No official timezone offset is carried in floating dates. NYC local time is
  a documented assumption; confirm deadlines manually. Midnight placeholders
  and DST ambiguity receive conservative treatment.
- Source status/cancellations are not reliably exposed. A future deadline only
  supports a provisional date-based `open` status, not authoritative availability.
- Award intent and vendor lists retain unknown type/status and cannot be bid actions.
- Offset pagination may shift while the dataset changes. Upserts handle repeated
  sightings, but no point-in-time snapshot or automatic resume guarantee exists.
- `next_offset` records progress after fully processed pages. Failed imports retain
  successful records; rerun the window rather than assuming a checkpoint is stable.

## Other sources

At Milestone 1, no other connector was implemented. Milestone 3 adds the SAM.gov
connector documented below; its authenticated live validation remains pending.
PASSPort, NYS Contract Reporter and subcontracting sources remain deferred.

### Milestone 2 bounded revalidation — 2026-11-25

The existing connector successfully imported **200** recent Procurement records
without credentials, in two sequential 100-record pages. Query publication window:
2026-10-26 inclusive through 2026-11-26 exclusive. Returned publication dates span
2026-10-30–2026-11-25. The cap was reached: **this is not a complete window**.
No rejects or HTTP errors occurred. Raw data and SQLite stay local under `data/`.

Observed notice types: 128 Awards, 48 Solicitations, 24 Intents to Award. Categories
were Services other than human services (64), Human Services (47), Goods (42),
Construction (28), Construction Related Services (13), Goods and Services (6).
128 notices lack a parsed response deadline; 48 lack a description. All 200 lack
`document_links`, so the verified official per-record API fallback is essential.
Two notices share PIN `05627Y0269` but have different request IDs: retain both
sightings rather than assuming the PIN uniquely identifies a notice/amendment.
Nine titles are corrections; automatic amendment linking remains unimplemented.

Titles and descriptions provide keyword evidence; notice intent and selection
method support classification. Category labels alone are inadequate: the Facility
Maintenance Information System RFP mixes software/reporting with HVAC and plumbing.
Contact/event city/state fields still do not establish geographic eligibility.
Contract amounts still do not establish solicitation budgets. Eligibility generally
requires the actual package, not these feed fields.

Representative official records:

- [Facility Maintenance Information System, 20261118002](https://data.cityofnewyork.us/resource/dg92-zbpx.json?%24where=request_id%3D20261118002): technically relevant RFP; broad implementation scope, not proven suitable for QTB as prime.
- [SNAP payment-error IT consulting award, 20261028013](https://data.cityofnewyork.us/resource/dg92-zbpx.json?%24where=request_id%3D20261028013): analytics/AI/automation demand evidence, not an open bid.
- [BCR Flood Forecasting, 20261117023](https://data.cityofnewyork.us/resource/dg92-zbpx.json?%24where=request_id%3D20261117023): portal boilerplate rather than usable scope; manual investigation required.

The same API access method and policy constraints apply; no new portal scraping,
linked-document retrieval, authentication or source connector was introduced.
See [milestone-2.md](milestone-2.md) for the 25-notice informal assessment review.

## SAM.gov Opportunities — documentation reviewed 2026-11-25

**Access status: implemented with synthetic fixtures/mocked HTTP; authenticated live
validation pending.** No `SAM_API_KEY` or local `.env` was available. No federal
record retrieval, live opportunity review or federal yield estimate is claimed.

Official references:

- [GSA Opportunities Public API](https://open.gsa.gov/api/get-opportunities-public-api/),
  including request/response tables, OpenAPI specification, examples and set-asides.
- [SAM.gov](https://sam.gov/): account/key setup, public opportunity UI and Data Services.
- [GSA System Account User Guide v3.01, official DoD-hosted copy](https://toolbox-piee.eb.mil/uploads/System_Account_User_Guide_v3_01_5f66649acf.pdf).
  This is older guidance, not proof of a current numeric account quota.
- [Census 2022 NAICS manual](https://www.census.gov/naics/reference_files_tools/2022_NAICS_Manual.pdf)
  and [BLS official 2022 code/title crosswalk](https://www.bls.gov/cew/classifications/industry/qcew-naics-hierarchy-crosswalk.htm).
- [GSA PSC Manual, April 2025](https://www.acquisition.gov/sites/default/files/manual/PSC%20Manual%20April%202025.pdf),
  pp. 23–24 (applications/compute), 75 (electronic records).

### Access contract and verification limits

Production GET endpoint: `https://api.sam.gov/opportunities/v2/search`. Use the
current endpoint rather than the older `/prod/` paths still visible in examples.
API authentication requires a public account API key as `api_key`. Obtain it from
SAM Account Details; entity vendor registration is a separate eligibility question.
The current API page states quotas depend on account roles but does not provide a
universal numeric daily allowance. Verify the user's actual quota before running
experiments; do not assume a system-account allowance applies to an individual key.

The API documentation's current parameter tables and older examples are internally
inconsistent in places (paths, field spellings, UI-link access and type multiplicity).
Tests validate our documented interpretation, not SAM's actual live responses.
The UI-link table warns of role/login restrictions while examples use public notice
routes: preserve supplied `uiLink`, flag absence, and manually verify accessibility.
No synthesized public URL is presented as verified. Response examples were examined
in the official documentation; checked-in fixtures are synthetic, not recorded live data.

Search contract implemented:

| Parameter | Handling |
| --- | --- |
| `postedFrom`, `postedTo` | Required MM/DD/YYYY; inclusive UTC-calendar lookback, 1–365 days. |
| `limit` | Fixed page size, at most 1,000; separate total result cap. |
| `offset` | Zero-based **page index**, not row offset; constant size prevents skipped final pages. |
| `ptype` | Repeated values per official OpenAPI `collectionFormat: multi`; live validation pending. |
| `ncode`, `ccode` | Single NAICS/PSC per query; multiple configured values generate bounded union queries. |
| `state`, `zip` | Place of performance only; issuing-office addresses are not performance geography. |

Other documented searches (title, notice/solicitation ID, organization, deadline,
set-aside) are not exposed in this milestone. `status` is marked “Coming Soon” in
the official request table; the connector does not depend on it as a search filter.
HTTP 429 stops immediately without retry. Retries honor transient 5xx/transport failures, bounded Retry-After, timeout,
response size and sequential pacing. Ten search-page calls per run by default;
retries add actual calls. No quota-evasion behavior. Authentication failures stop.
Successful earlier pages persist after a later failure; source-run status and
checkpoints expose partial coverage. Capped filters are not a representative sample.

### Normalized versus source-specific metadata

| Source | Common representation |
| --- | --- |
| `noticeId` | Stable source ID; unique within `sam`, never deduped against NYC by title. Missing ID rejects the record. |
| `solicitationNumber` | Solicitation reference, not identity. |
| `title`, `fullParentPathName` | Title and publishing hierarchy; older department/office fields are fallbacks. |
| `postedDate` | Publication date/time; timezone-free publication time retains only its date. |
| `responseDeadLine` | Response deadline; tolerate table typo `reponseDeadLine` and `responseDeadline`. Missing/ambiguous zones stay unknown. |
| `type`, `baseType` | Current/original classification retained; only actual solicitation/combined types support bid action. |
| `active`, optional `status` | No/inactive/archived/cancelled/deleted block bid action; missing is not proof of availability. |
| `placeOfPerformance` | Work geography, never remote inferred from omission. |
| `uiLink` | Supplied original link; missing remains not stated. |
| `description` | Usually a separate API URL; reference stays raw, normalized scope stays empty. |
| `naicsCode`, `classificationCode` | Discovery context; raw evidence, zero automatic relevance points. |
| `typeOfSetAside`, description; `setAsideCode`, `setAside` | Alternative documented field names; conservative qualification evidence. |
| `resourceLinks`, `award`, archive/modification fields | Source-only metadata, preserved in sanitized payload/history and opportunity details. |

Schema v2 already supports this: no migration, new database service or dependency.
Every original field is retained except credential-bearing material, which is removed
or redacted. Actual source modification timestamps are retained where supplied;
retrieval time is never relabeled as a source update. Award amounts are historical
award evidence, not estimated opportunity budgets.

### Discovery vocabulary and applicability

Official NAICS titles verified against the 2022 code/title references:

| Code | Title | QTB discovery interpretation (not eligibility evidence) |
| --- | --- | --- |
| 541511 | Custom Computer Programming Services | Strong software/API development starting point. |
| 541512 | Computer Systems Design Services | Integration/design; inspect implementation size. |
| 541519 | Other Computer Related Services | Broader adjacent services; may include installation/recovery outside QTB scope. |
| 518210 | Computing Infrastructure Providers, Data Processing, Web Hosting, and Related Services | Data processing/cloud adjacency; may return hosting rather than consulting. |
| 541690 | Other Scientific and Technical Consulting Services | Valid code, but broad scientific consulting; not included in the default software-focused target; Census directs computer consulting to 541512. |

[Census 541690 definition and cross-references](https://data.census.gov/profile/541690_-_Other_scientific_and_technical_consulting_services?n=541690)
confirm the distinction from computer consulting. Applicability is a discovery hypothesis, not an assertion that QTB is registered
under these codes or meets size standards. Default target uses the first four.
For PSC, **DA01** covers application development/support labor; **R617** covers
electronic records management and digitization. Editable settings show both as
optional filters; the default leaves PSC unrestricted to reduce missed opportunities.
DA10 is SaaS/subscriptions rather than bespoke labor, and DC01 is data-center
facilities support: neither is a default QTB target. No legacy D302 shortcut is
assumed. Missing/different codes never automatically reject a technical notice.

### Classifications, eligibility and remaining coverage gaps

Awards are historical partner intelligence even with `active=Yes`. Presolicitations,
sources sought/RFIs and special notices are intelligence, not bid opportunities.
Intent-to-award and amendment hints remain separate; an amended base solicitation
is not reconstructed. Some changes retain the current solicitation type and cannot
be identified as amendments from summary metadata. Source payload history records
changes observed by this tool, not SAM's full amendment history.

Set-asides support small-business, 8(a), HUBZone, WOSB/EDWOSB and SDVOSB qualification
checks. Unknown facts mean manual review. Metadata does not prove proposal-time
non-waivability; confirmed exclusions require the existing evidence-bound human
review or authoritative closure/deadline. Other designations, local restrictions,
registration/UEI, clearances, vehicles, staffing and past performance require review.
A public API key establishes access only, never QTB contracting eligibility.

The API exposes latest versions rather than full historical amendments. Official
coverage notes distinguish daily active and weekly archived refreshes; a publication
lookback may miss changed older notices. No archived/cancellation completeness claim
is made. API-returned inactivity is honored, but current availability must be checked.

The documented description access method appends the API key to a separate description
request. One request per notice could exhaust a limited quota. Automatic description
retrieval is deferred; title-only relevance may miss scope or create false positives.
No attachment retrieval, document rights review or analysis is performed. Only the
official structured API is used; no SAM HTML scraping or login bypass. Keep public
payloads with contact information local; no raw redistribution is implemented.
See README and [milestone-3.md](milestone-3.md) for commands and pending evaluation.


## Milestone 4.1 operational update — 2026-11-25

The user reports SAM.gov ingestion is now working after resolving SAM_API_KEY
configuration. This is user-reported operational access, not a new live validation
performed for this milestone. Earlier reports above preserve their historical
validation limits. No new endpoints, access methods or redistribution are introduced.

Browser SAM operations default to at most 14 days, 25 records and two search
attempts (lower configuration respected); forms expose bounded overrides and
profile-targeted/configured/broader discovery. Browser transport retries are disabled;
HTTP 429 stops immediately in both CLI and browser. `search_attempts` counts attempted
search calls including failures; CLI retries can add HTTP attempts. No remaining
account quota is inferred. Capped browser imports without proven complete windows
are partial. Controlled fixture-backed browser validation used zero live API calls.

## Delaware Open Bids — validated 2026-11-25

- Official [dataset](https://data.delaware.gov/d/2hnj-zwix),
  [schema/field dictionary](https://data.delaware.gov/api/views/2hnj-zwix.json),
  [API](https://data.delaware.gov/resource/2hnj-zwix.json).
  Publisher: OMB Government Support Services; metadata marks provenance official
  and public read access. No login or token was required.
- Metadata describes a **weekly informational open-bid list**, directing users to
  the [primary bids portal](https://mmp.delaware.gov/Bids) for current information.
  Observed row update: **2026-11-24 18:15:41 UTC**. The 43 rows had 43 distinct
  contract numbers; publication range 2026-09-02–2026-11-20.
- Mapping: `contractnumber` → source ID and solicitation reference;
  `contracttitle` → title; `agencycode` → agency **code**, not expanded name;
  `opendate` → publication; `deadlinedate` → deadline; `bidurl.url` → notice URL.
  UNSPSC stays in payload, supplies no relevance points. No scope text or status
  field exists; normalize as solicitation, with conservative date-based status.
- Missing/invalid bid URLs use an escaped official API record query. Missing IDs
  reject the row; no inferred identity. Original payload/history stays local.
- [State portal terms](https://opendatacouncil.delaware.gov/open-data-portal-terms-of-service/)
  describe public data supplied as-is, without accuracy/completeness/timeliness
  guarantees, and reserve removal/discontinuation. Metadata has no license ID;
  do not assume linked documents share open-data reuse rights.
- Limitations: snapshot disappearance does not close a stored notice; publication
  lookbacks miss older open bids, and weekly refresh can lag changes. No change or
  cancellation completeness is claimed. Current primary pages must be checked.

## Montgomery County Solicitations — validated 2026-11-25

- Official [dataset](https://data.montgomerycountymd.gov/d/eeq6-nnwe),
  [schema/field dictionary](https://data.montgomerycountymd.gov/api/views/eeq6-nnwe.json),
  [API](https://data.montgomerycountymd.gov/resource/eeq6-nnwe.json).
  Metadata marks official provenance/public read access; anonymous requests worked.
- Metadata describes daily active/closed solicitations covering seven years.
  Observed row update: **2026-11-25 05:20:12 UTC**. Aggregate: 1,266 rows and
  1,266 distinct solicitation numbers; issuance 2019-11-26–2026-11-30.
  A future issuance date exists; the normal query excludes dates after today.
- Mapping: `number` → source ID/solicitation reference; `description` → **title**,
  not a scope description; `department` → agency (may be absent for informal bids);
  `issuancedate` → publication; `closingdate` → deadline. `bidtab` is bid results,
  **never a solicitation-package link**. Official per-record API queries are used
  and were separately tested to return the matching number.
- Types: RFP → RFP, IFB → IFB, Informal → solicitation (no assumed small-purchase
  threshold), REOI → administrative intelligence pending human investigation.
  Unrecognized types stay unknown. Explicit source type outranks title acronyms;
  correction/amendment hints remain conservative. No award feed was added.
- `status`: Active permits date-based provisional availability; Closed blocks bids.
  `cancelledpostponed='Cancelled or Indefinitely Postponed'` blocks bids even when
  Active. Aggregate inspection found **7 Active RFPs with that cancellation flag**.
  Missing/unrecognized status or cancellation values cannot establish openness;
  trustworthy elapsed deadlines still close notices. `lsbrpindicator=Y` produces
  a Local Small Business Reserve Program review concern, never assumed eligibility
  or automatic rejection. Buyer/contact fields remain only in local payloads.
- [County terms](https://data.montgomerycountymd.gov/terms-of-use) permit data
  download subject to their terms, disclaim accuracy/timeliness/completeness,
  reserve discontinuation, and require application attribution/disclaimer (§5).
  That notice is included in browser pages and reports containing County records.
  No endorsement or document access rights are inferred; no raw redistribution.

### Shared access and bounded validation

Both use official SODA JSON, with the existing sequential pacing, timeout, 20 MB
response bound, bounded retries/Retry-After and visible failures. Optional tokens
use HTTPS `X-App-Token`; see [Socrata token documentation](https://dev.socrata.com/docs/app-tokens.html).
No fixed anonymous allowance is assumed. Only metadata and bounded structured
queries were used for source investigation; no portal scraping/login bypass.

Production CLI validation used **365 days / 100 total / pages of 25** per new source.
Delaware: 43 inserted, then 43 unchanged; complete queried window. Montgomery:
100 inserted, then 100 unchanged; cap reached, incomplete window. Both had zero
rejects/errors/updates. Assessments: Delaware 39 open, 1 unknown, 3 closed;
Montgomery 14 open, 1 unknown, 85 closed. All 143 scored 0 under the unchanged
profile (title-only evidence); none reached the shortlist threshold. Availability
counts are provisional, not qualified leads. See [milestone-5.md](milestone-5.md)
for manual examples and browser/NYC regression results. Raw artifacts stay ignored
under `data/milestone-5/`; fixtures are synthetic.

## Adding a Socrata source

1. Verify official metadata/API access, publisher, freshness, field descriptions,
   identity uniqueness/stability, type/status semantics, terms and token needs.
   Record evidence and limitations here before claiming live validation.
2. Add one trusted `SocrataDataset` definition to `connectors/registry.py` and include
   it in `SOCRATA_DATASETS`. Configure domain/dataset ID, identifier, publication
   field, canonical field map, type map/default kind, status/cancellation fields,
   timezone, optional query filter/order, token environment name and limitations.
   Set `kind='award'` only for a verified award dataset; it cannot become a bid.
   `validated_on` defaults to `unverified`; set a date only after testing.
3. Simple mappings use `SocrataConnector` automatically. For complex normalization,
   subclass it and override `canonical_record` or `normalize`; register a settings-
   accepting factory in `SOCRATA_CONNECTORS`. NYC demonstrates a retained custom
   normalizer. Keep original payload evidence and canonical date/identity rules.
   Unusual query semantics can override `records`; document departures explicitly.
4. Source names populate CLI/operation allowlists and browser controls/report access
   from the registry. Explorer/Dashboard filters already derive from stored sources.
   New datasets default disabled for browser acquisition; add `[source].enabled=true`
   to opt in. All Settings transport/window fields work in that TOML section.
   Declare optional credential **names only** in `.env.example`; registered token
   values are automatically redacted. Add sample settings and source documentation.
5. Add small synthetic fixtures and test mapping, missing/ambiguous dates, explicit
   closure/unknowns, paging/failures, unchanged/changed upserts and preserved reviews,
   assessment and source-specific reports/browser workflows. Run the suite and a
   bounded live sample on a separate database, then repeat it. Reuse schema v3;
   source-only fields normally belong in retained payloads, not new columns.

Definitions, filters and URLs are application code, never browser-provided SQL or
arbitrary endpoints. Publication lookbacks, offset movement and record caps remain
coverage limitations; checkpoints are diagnostic, not automatic resume guarantees.

## PASSPort Public — Milestone 7 (2026-11-25)

**Selected:** anonymous official bulk data used by the public transparency portal:
[`dataJs/rfxData.js`](https://a0333-passportpublic.nyc.gov/dataJs/rfxData.js).
No public supported API established. MOCS explicitly links the portal and its
[data index](https://a0333-passportpublic.nyc.gov/datainfo.html) from
[PASSPort Public](https://www.nyc.gov/site/mocs/passport/passport-public.page).
The [Download PASSPort Data guide](https://www.nyc.gov/site/mocs/passport/articles/download-data.page)
describes logged-in organization invoice/contract exports, not this public feed.
[Browse Public RFx](https://passport.cityofnewyork.us/page.aspx/en/rfp/request_browse_public)
is anonymously readable, but its interactive postback grid is not the selected
acquisition mechanism. City-generated detail URLs redirect to login in the tested
request; retain them as official references and search EPIN in Browse Public RFx.
Discovery never requires QTB's pending vendor registration.

[Databook's methods](https://databook.nyc/procurement/data-sources) document nightly
public PASSPort file downloads. Its [tables register](https://databook.nyc/about/tables)
identifies rfxData.js, contractData.js and vendorData.js as official upstreams.
Its solicitation table reported 12,658 rows ingested November 25; our actual
upstream GET returned **12,664 rows**, all 12 text columns. Databook's download
schedule and network limitations are its observations, not a service guarantee or
instructions to evade controls. No Databook mirror/API or network workaround used.
Contract data is amendment-granular and requires care with identities/accounting
negatives; vendor reports may be old. Both remain future research only.

Access/policies: ordinary workstation urllib GETs to portal, rfx.html, rfx.js,
datainfo.html and rfxData.js returned 200. Portal robots.txt returned 403; no page
scraper was added. MOCS informational pages were readable via research browser but
urllib returned 403; no retry/bypass of denial. The site links NYC's
[terms](https://www.nyc.gov/main/terms-of-use) and privacy policy. Terms prohibit
disruption/unlawful use and reserve intellectual-property rights; they do not
establish a blanket redistribution license. Chosen use reads one already-public
static data resource used by the portal, privately and on demand; no crawl, login,
CAPTCHA, POST export emulation or authenticated data. No published SLA/rate limit
found: one request/run, bounded transient retries; 403/429 stop immediately. Recheck
terms before redistributing notices or files. Raw live files remain gitignored.

Actual file: **3,616,226 bytes**, Last-Modified **2026-11-25 05:37:01 UTC**, ETag
`b42525ae9ac4982154f9bbbb619a2e29`, SHA-256
`c97f5ff35a096457d695fdd99224a219f7d10a51c6498b4b8f70b844e095075f`.
Observed releases through November 24. Portal chartData.js still advertises
`06/05/2026`; this conflicting shared chart label is not treated as notice freshness.
Header freshness is file freshness, not confirmation of each notice's availability.
No contractual daily update frequency or exhaustive coverage asserted.

Positional schema verified against live file, City rfx.js and public grid:

| Position | Source field | Use |
| --- | --- | --- |
| 0 / 1 | RFP-ID / BPM-ID | Stable source ID / retained secondary ID; leading BOM stripped |
| 2 / 3 | Program / Industry | Payload and details; no relevance points |
| 4 | EPIN | Solicitation ID; retained for future matching, no merging |
| 5 / 6 | Procurement Name / Agency | Title / agency |
| 7 | RFx Status | Lifecycle retained; conservative availability override |
| 8 / 9 | Release Date / Due Date | Source strings plus parsed date/precision |
| 10 / 11 | Main Commodity / Procurement Method | Payload/details; deterministic type mapping |

Wrapper is `var public_rfx_data = [ ... ];`; JSON parser only, never JS execution.
Literal tabs inside observed string values require JSON `strict=False`; unexpected
wrappers/trailing code, non-string fields or column counts reject the entire batch
before writes. Duplicate source IDs reject the snapshot. UTF-8, 20 MB limit,
no local symlinks, transport timeout/bounded retries. Optional manually saved exact
rfxData.js is supported; arbitrary Excel/CSV/reformatted files are not silently
accepted. No new runtime dependencies. Bulk helper is intentionally limited to
safe reading/provenance and assigned-JSON parsing rather than a framework.

Observed lifecycle counts: Released 238, Planned 854, Closed 3,552, Responses
Received 6,865, Selections Made 1,155. Only Released may accept responses according
to the portal. Planned maps to presolicitation; closed/evaluation/selection states
block bidding. Selections Made does not imply registered/awarded contract.
Cancelled/Awarded are defensively mapped but were absent in this snapshot. Unknown
states need review. Future date alone never overrides unavailable lifecycle status.
The page says competitive-only but the file includes 8,795 `RFI (M/WBE)` rows;
actual coverage is not assumed exhaustive. MOCS's index explicitly distinguishes
AM72 M/WBE small-purchase RFIs from research RFIs; mapping preserves that difference
and flags certification applicability/timing as unknown, never approved/disqualified.

No description, estimated value/currency, subcontracting indicator or full
certification/eligibility terms exist in these 12 columns. They remain not stated.
NYC floating times assume America/New_York (source lacks an explicit zone); this
is surfaced in warnings. Midnight values stay date-only; malformed/DST ambiguous
values stay unknown. Release-date lookback uses NYC calendar and includes undated
records for review; capped recent-first selection may omit older open notices and
amendments. Local snapshots have unknown upstream freshness; import time is not
publication/verification time. Disappearance does not close stored records.

## World Bank procurement notices

Validated **2026-11-25** using small anonymous JSON requests and a separate 100-record
import. Source key: `world_bank`; disabled by default for browser refresh.
[Official catalog/documentation](https://datacatalog.worldbank.org/search/dataset/0037795/world-bank-procurement-notices)
links the [public API](https://search.worldbank.org/api/procnotices).
The catalog classifies the data as public under **CC BY 4.0**. Attribute the World
Bank when sharing derived notices; this connector renames fields, strips HTML for
search/display and adds conservative classification. Raw live payloads stay local.
No authentication/key or vendor account was needed to read the API; this does not
establish eligibility to respond. No contractual rate quota was found in the catalog;
use bounded pages, configured delays and shared timeout/retry/Retry-After handling.
Socrata credentials are explicitly excluded from these requests.

Verified request example:

```text
https://search.worldbank.org/api/procnotices?format=json&rows=2&os=0&srt=submission_date&order=desc&submission_strdate=2026-11-24&submission_enddate=2026-11-24
```

- Envelope: `procnotices` array plus `total`, `os`, `rows`, `page`; totals/offsets
  can be strings. `rows`/`os` are page size/zero-based offset. The connector caps
  pages at 100 and total fetched at `limit`. Repeated IDs, malformed envelopes,
  inconsistent offsets and truncated pages surface failures, preserving prior pages.
- `submission_strdate`/`submission_enddate` filter publication dates inclusively:
  November 24 returned 158 records; November 25 returned zero. A January 1–2, 2020
  control returned 62 dated records. `srt=submission_date&order=desc` sorts newest
  publication first. Guessed `strdate`/`enddate`, `notice_strdate`/`notice_enddate`
  were ignored, and `noticedate` is not the verified sort field.
- `id` (`OP...`) is the notice identity; `id=OP00483568` returned exactly one
  matching notice. This tested official API record URL is the primary link.
  The human portal detail page returned HTTP 403 in this environment; no bypass
  was attempted. The API response includes full HTML notice text where published.
- Map `bid_description` to title (project name fallback), `notice_text` plus
  `bid_description` to searchable description, `contact_organization` to agency,
  `project_ctry_name` to location, `bid_reference_no` to solicitation reference.
  Preserve every original field in `source_payload`, including project ID/name,
  procurement group/method, status, contact links, full HTML and deadline time.
- `noticedate` is `DD-Mon-YYYY`. `submission_date` is publication metadata,
  **never a response deadline**. `submission_deadline_date` commonly contains a
  midnight Z placeholder and `submission_deadline_time` a separate local time.
  Keep midnight dates date-only with unknown timezone; preserve original time
  for manual checking. Missing/malformed deadlines remain unknown. No foreign
  deadline inherits America/New_York; dates within one day of UTC today remain
  conservative under the existing unknown-zone rules.
- Explicit types: Invitation for Bids → IFB; Request for Expression of Interest →
  solicitation (active selection, not research RFI); Invitation for Prequalification
  → RFQ; General Procurement Notice → presolicitation/monitor; Contract Award →
  award/closed. Unknown types/statuses require review. Published/Revised still need
  a trustworthy future deadline; Cancelled/Closed/Withdrawn/Expired override dates.

Coverage is bounded, not exhaustive: 4,192 records matched the tested 30-day window;
100 newest records were all published November 24. Publication windows miss older
open notices and amendments to older notices. Offset pages are not an immutable
snapshot; same-day ordering is not guaranteed, and caps can hide useful consulting
notices behind awards. Disappearance is not closure. No new cross-source merge
heuristic, document fetching, translation, eligibility inference or price extraction
was added. Budgets remain not stated unless separately verified. US-based firms,
remote work and individual-consultant eligibility are never inferred from Bank funding.

## UNDP procurement notices

Validated **2026-11-25** under an explicit user-granted authorization for
listing-only HTML collection. Source key: `undp`; disabled by default for browser
refresh. [Portal](https://procurement-notices.undp.org/) listing rows are read with
the standard library HTML parser. No API or RSS is assumed. Listing links are
validated against `view_negotiation.cfm?nego_id=` and `view_notice.cfm?notice_id=`
only. Milestone 7.4 adds optional bounded detail reads (disabled by default); no
documents or attachments are fetched.

- Rows expose title, procurement reference, office/country, procurement method,
  deadline and publication date. The legacy notice and negotiation ID spaces are
  independent; `notice_id` rows are stored as `notice:<id>` to avoid collisions.
- `nego_id` detail URLs are the identity links. Missing descriptions and
  unverified international/US-based/remote eligibility are flagged in warnings.
- Deadlines labeled `(New York time)` keep that zone; unlabeled times are
  unknown-zone dates; date-only values stay date-precision.
- Publication window and cap can omit older open notices and amendments; an empty
  or changed listing fails visibly rather than asserting no opportunities.
- Snapshot coverage does not establish complete historical coverage or current
  eligibility; individual-versus-firm consulting conditions need manual review.

### Selective detail enrichment — Milestone 7.4

Access checked **2026-11-25**: a public negotiation detail returned HTTP 200;
`robots.txt` returned HTTP 200 with `User-Agent: *` / `Disallow: /`.
[UNDP copyright and terms](https://www.undp.org/copyright-terms-use) describe
non-commercial automated access, technical restrictions and limits on reuse.
After these restrictions were reported, the project owner explicitly confirmed
authorization to continue bounded detail retrieval on **2026-11-25**. Validation
resumed within the ten-page total cap; this does not establish unrestricted access
or redistribution rights. Details remain opt-in.

Implementation: `[undp].detail_limit = 0` defaults off (range 0–50);
`detail_request_interval = 1` seconds between attempts (0–60);
`detail_refresh_days = 7` (1–365). Existing HIGH/MODERATE relevance and sparse
scope/metadata investigation signals select open notices, highest technical score
first then stable ID. Closed, unknown-status and routine low-signal listings are
not fetched. Candidate cap is applied after cache skips. No scoring rules changed.

Only `postContent` sections headed Introduction or Description are accepted;
navigation, metadata, generic portal onboarding and Documents blocks are excluded.
Missing/short scope fails per notice, retaining listing data and any prior detail.
Legacy Description support is fixture-tested, not live-validated. No linked portal,
document, attachment or login traversal. Existing bounded transport handles timeout,
retry/backoff; 403/429 are not retried by that transport.

Successful scope is stored in existing source payloads with URL, UTC retrieval time,
parser version and transport hash/headers. Seven-day reuse avoids repeated detail
requests; changed procurement reference/URL forces reconsideration. Listing refreshes
preserve detail provenance and descriptions while updating listing metadata; reviewer
state/notes/actions remain independent. Failed attempts are recorded by ID/type in
run metadata and can retry next run. Changed scope is reassessed by the existing
assessment infrastructure; eligibility remains manual. Dry-runs do not persist cache.

Authorized live validation used one fresh listing (503 snapshot rows, 471 in-window)
and nine additional detail pages, capped at ten total including the earlier As-Salt
inspection. All nine HTTP reads succeeded. Inspection of five representatives led
to removal of embedded portal submission/registration footers; final extraction was
replayed offline using those same downloads: **8 enriched/reassessed, 1 sparse
failure**, listing import successful. The sparse notice `51791` contains only brief
assignment metadata once unrelated instructions are excluded. Same-cohort repeat:
8 cache hits, zero detail requests. Listing-only replay: 471 unchanged, enriched
scope/provenance and reviewer decisions preserved. A controlled expired-detail
failure also preserved old scope without failing listing ingestion.

Technical score changes included **35 → 100** (Lao MEL consultant), **70 → 100**
(Zimbabwe health ingestion/FHIR) and **35 → 18** (risk-platform subscription).
All remain manual eligibility review. Earlier As-Salt platform `52066` scored
0 → 0 and would not be automatically selected: a keyword-coverage limitation.
No scoring changes were made. Full suite: **454 passed**. See
[milestone-7.4.md](milestone-7.4.md) for five inspected records and validation scope.

## Checkbook NYC — registered expense contract intelligence (Milestone 8)

Validated **2026-11-25 America/New_York** (2026-11-26 UTC). Official
[Contracts API documentation](https://www.checkbooknyc.com/contract-api),
[API endpoint](https://www.checkbooknyc.com/api), and current Comptroller-owned
[schema/examples](https://github.com/NYCComptroller/Checkbook/tree/master/source/web/modules/custom/checkbook_api/src).
The documentation page returned an access challenge here; no bypass attempted.
The published official repository provided the schema, verified with live API POSTs.
Legacy repository clients mention keys; this live endpoint accepted anonymous XML.

POST XML uses `type_of_data=Contracts`, `records_from` (one-based), `max_records`
(up to 1000), and `search_criteria/criteria` entries containing `name`, `type`,
`value` or range `start`/`end`. Direct tags such as `<status>` are unsupported.
This connector fixes `status=registered`, `category=expense`, omits fiscal year,
and reads default response columns. It excludes pending/revenue/other-entity data.
`result_records/record_count` is the match count, not the current page length;
`contract_transactions/transaction` contains rows. HTTP-200 XML failure statuses
are errors. Reads use bounded timeouts/bytes, retry/backoff and Retry-After,
page intervals, a scan cap and source-run checkpoints; offsets are not snapshots.
A failed page prevents this bounded batch from being imported, preserving prior data.

Schema-supported filters implemented: `registration_date` range (default `days`),
`agency_code`, description `purpose`, `industry`, `expense_category`, `vendor_code`,
and `current_amount` range. Registration range, purpose and offset pagination
were live-tested; other filter combinations remain fixture/schema validated.
The API also documents performance date ranges; response start/end dates are
preserved, but acquisition currently uses registration dates. Vendor names are a
local substring filter, not an invented Citywide API parameter. All filters AND.
Reference code lists are linked from the official documentation.

Stable identity: `prime_contract_id`; amendment `prime_contract_version`,
`parent_contract_id`, document code, PIN/APT PIN/OCA and all remaining source
fields survive in payload/history. Current/original contract amounts and prime
spent-to-date remain distinct USD source amounts; no parent/child/transaction
sums. Sub-vendor fields are included by the default supported response and retained
without extra requests. Recorded arrangements may be historical; absence, “Not
Required” and “No Data Entered” do not establish available or unavailable work.

The documented/live response omits vendor codes. Group by source vendor identifier
when supplied; otherwise group only exact, case-sensitive source names with an
explicit provisional-identity warning. Missing names remain separate by contract.
No fuzzy matching, contact discovery or outreach. Leads use the highest observed
version and deduplicate subcontract references; ordinary normalized records retain
the latest bounded import, with observations preserving earlier source versions.
No totals or claims of remaining budget. Registration lookbacks omit older ongoing
contracts and caps truncate coverage. Official links use the published Citywide
smart-search route and contract ID; they are search links, not verified detail pages.

Live validation: 150 targeted rows (`data`: 100; `software`: 50), 142 distinct
contracts; all assessed. Repeating the 100-row query produced 92 unchanged
contracts, no inserts/updates, and preserved manual review. No operational database
writes. Raw responses remain local, outside git; no redistribution license inferred.
See [milestone-8.md](milestone-8.md) for the ten inspected contracts and prospects.

## Exhaustive traversal audit — 2026-12-01 (offline)

Stage 1 adds explicit exhaustive traversal of declared windows/snapshots while
retaining bounded defaults. See [the nine-source audit, coverage contract and
recommended nightly settings](nightly-ingestion.md). This is an offline code/fixture
validation, not new live validation or evidence of complete historical portal access.
SAM authenticated access/quota and NYSCR upstream acquisition remain prerequisites;
UNDP listing completion remains separate from historical coverage/detail enrichment.
