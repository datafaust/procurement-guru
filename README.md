# Procurement Guru

Owner-run production upgrades and safe image rollback:
[deployment installation and operations](docs/production-deployment.md).

Local-first procurement discovery for **Queens Tech Bros LLC**. The purpose is to
help QTB find contracting opportunities worth investigating with limited business
development time. Milestone 6 adds a conservative NYS Contract Reporter local-email
fallback; its live notification format remains unverified. Milestone 5 adds reusable Socrata connectors and verified Delaware/
Montgomery County discovery. Milestone 4.1 adds browser ingestion, background refresh/assessment,
operation history and Markdown report controls; Milestone 4 provides local browsing and human review.
Milestone 3 adds federal discovery and multi-source reports; Milestone 2 adds deterministic relevance, conservative eligibility triage, and
evidence-backed shortlists. Scores help choose what to investigate; they do not
certify eligibility or recommend submitting a bid.

## Requirements and installation

Python **3.11+**, with SQLite, `venv`, and system timezone data (standard on Ubuntu).
On Ubuntu, install the matching `python3-venv` package if `venv` is unavailable.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
procurement-guru --help
pytest -q
```

For use without development tools, install with `python -m pip install .`.
The core CLI uses `python-dotenv` to read local configuration safely. This small,
well-established dependency handles dotenv quoting and comments without a custom
parser or shell execution. The optional web interface
uses Flask (including Jinja2 and Werkzeug). Pytest is the direct test dependency;
setuptools is the packaging backend. No Ollama or GPU is needed.

## First offline run

```bash
procurement-guru --db data/demo.sqlite3 init-db
procurement-guru sources
procurement-guru --db data/demo.sqlite3 ingest --fixture tests/fixtures/sample.json
procurement-guru --db data/demo.sqlite3 ingest --fixture tests/fixtures/sample.json
procurement-guru --db data/demo.sqlite3 assess
procurement-guru --db data/demo.sqlite3 list --sort score --limit 10
procurement-guru --db data/demo.sqlite3 report
procurement-guru --db data/demo.sqlite3 show 1
procurement-guru --db data/demo.sqlite3 stats
```

The second import reports four unchanged records and zero inserts. Fixture records
are **synthetic**, use the separate `fixture` source namespace, and are not leads.
`show` includes the original source payload, normalized dates, parsing caveats,
source link, retrieval timestamps, and separate human review fields.

## NYC live ingestion

```bash
procurement-guru init-db
procurement-guru ingest --source nyc --days 7 --limit 25 --page-size 10
procurement-guru list --search 'data' --limit 20
procurement-guru show 1
procurement-guru stats
```

The connector uses the official [NYC City Record Online dataset](https://data.cityofnewyork.us/City-Government/City-Record-Online/dg92-zbpx).
Live ingestion was successfully tested on **2026-11-25**. Records include awards
and other procurement intelligence as well as solicitations. A technically
successful import is not evidence that any record is a qualified QTB lead.

Defaults: a 30-day publication lookback, at most 100 records, pages of 100, 30-second
HTTP timeout, two retries, and 0.25 seconds between pages. The lookback starts at
NYC local midnight N days ago and includes today. Results are ordered newest first.
Use small limits initially. `limit_reached: true` means the window may be incomplete;
it is not an API failure. Increase the limit if you need more of that window.
`complete_window: true` means a shorter-than-requested page ended the query.

```bash
procurement-guru ingest --source nyc --days 7 --limit 5 --dry-run
procurement-guru ingest --fixture tests/fixtures/sample.json --dry-run
```

Dry runs retrieve and normalize without creating or modifying a database. Their
insert/update counters stay zero. Malformed records are rejected individually;
partial failures retain prior successful records and appear in `stats`.

## Additional Socrata sources (Milestone 5)

Delaware Open Bids (`delaware`) and Montgomery County, Maryland Solicitations
(`montgomery`) were verified on **2026-11-25**. Both use public official APIs with
optional tokens. They share NYC's bounded pagination, transport, source-run logging,
deduplication and partial-write handling. NYC's normalization and CLI remain compatible.

```bash
# Separate development database; these commands do not use the operational database.
procurement-guru --db data/secondary-demo.sqlite3 ingest --source delaware --days 365 --limit 100
procurement-guru --db data/secondary-demo.sqlite3 ingest --source montgomery --days 365 --limit 100
procurement-guru --db data/secondary-demo.sqlite3 assess
procurement-guru --db data/secondary-demo.sqlite3 list --source montgomery --sort score
procurement-guru --db data/secondary-demo.sqlite3 report --source delaware
procurement-guru --db data/secondary-demo.sqlite3 report
```

The new sources default to **disabled for browser operations**. Set
`[delaware].enabled = true` / `[montgomery].enabled = true` in TOML and restart to
include them in Sources ingestion and Dashboard Refresh and Assess. Browser source
controls, assessment selection and reports use the source registry; Explorer filters
use stored sources. CLI ingestion works even if browser refresh is disabled.
The same transport settings as `[nyc]` apply independently to each source.
Optional `DELAWARE_SOCRATA_APP_TOKEN` / `MONTGOMERY_SOCRATA_APP_TOKEN` override
`SOCRATA_APP_TOKEN`; tokens stay in headers and are redacted from diagnostics.

Delaware is a **weekly informational snapshot**; use its supplied bid link to verify
current terms. Removed rows do not prove closure. Montgomery contains active and
closed solicitations; cancellation/postponement overrides Active, and unknown status
cannot establish openness. Neither feed provides scope descriptions: its title stays
a title, not duplicated evidence. Local reserve requirements, work geography and
remote eligibility require review. Midnight timestamps remain date-only. A publication
lookback misses older bids and amendments; a complete query is not complete coverage.
Montgomery's required attribution appears in the browser and applicable reports.

The bounded sample imported **43 Delaware and 100 Montgomery records**, with zero
inserts on identical reruns. It produced **no candidates at the existing shortlist
threshold**, including titles that deserve manual scope inspection. No keyword/scoring
expansion was made. Schema remains **v3**, with no new dependencies. Assessment engine
**3.1** makes prior assessments stale without deleting them; run `assess` or browser
assessment to refresh. Scores remain technical relevance, not comprehensive bid scores.

See [source validation and adding a dataset](docs/sources.md#adding-a-socrata-source)
and [Milestone 5 results](docs/milestone-5.md).

## NYS Contract Reporter local emails (Milestone 6)

NYSCR supports free daily e-Alerts and ad-update emails after manual registration.
Its [terms](https://www.nyscr.ny.gov/AccountBusiness/Step1) prohibit automated bulk
website access bypassing interactive controls. No supported public API or structured
export was established. The connector reads **local `.eml` files only**, using Python's
standard library. No login, mailbox integration, website extraction or link fetching.
**Real email layout is unverified**; the supplied fixture is synthetic, not a lead.

```bash
# Demonstrate on a separate database, never the operational database:
procurement-guru --db data/nyscr-demo.sqlite3 ingest --source nyscr --eml tests/fixtures/nyscr_sample.eml --dry-run
procurement-guru --db data/nyscr-demo.sqlite3 ingest --source nyscr --eml tests/fixtures/nyscr_sample.eml
procurement-guru --db data/nyscr-demo.sqlite3 assess --source nyscr
procurement-guru --db data/nyscr-demo.sqlite3 report --source nyscr
```

For actual use, manually create/activate an NYSCR account, configure an opportunity
profile for relevant consulting/IT categories and NYC/NYS locations, and save received
notifications as `.eml` under a private, gitignored folder. Enable bookmarked-ad update
notifications separately. Confirm acceptable internal email processing/use with ESD
before production if the terms leave your use unclear; email delivery alone does not
establish redistribution rights. Keep original notices/emails local.

Configure `[nyscr]` with `enabled=true`, `inbox_dir="data/inbox/nyscr"`, `limit=100`
and restart the web app. Sources → Ingest and Assess and Dashboard → Refresh and
Assess reread this folder; they **do not refresh NYSCR**. CLI also accepts a single
`.eml` or folder with `--eml PATH`; explicit CLI imports work when browser ingestion
is disabled. No browser file paths/uploads are accepted. `--days` and `--page-size`
do not apply; `--limit` caps notices. Dry runs consume no API quota.

The provisional parser accepts labeled blocks beginning `CR#: 1234567`, followed
by `Title:` and `URL:` (a supplied HTTPS NYSCR `/Ads/…` notice link), then optional
`Agency:`, `Category:`, `Description:`, `Contract #:`, `Issue date:`, `Due date:`,
`Procurement type:`, `Ad type:`, `Status:`, `Eligibility requirements:` and `Location:`.
See the synthetic fixture for the exact contract. Fields can put values on the next
line; descriptions/requirements may span lines. ISO dates/times and US `MM/DD/YYYY`
calendar dates are supported. Ad end dates and email sent dates are never response
deadlines/publication dates. Unrecognized dates remain unknown with source text.

Unsupported layouts, conflicting fields, missing titles/CR numbers/official links
are rejected visibly. Until a representative original email is tested, do not assume
actual digests conform. A practical manual fallback is to transcribe verified fields
into this labeled local format, retaining the untouched original outside the import
folder. Never invent missing metadata. Each saved block retains parsed fields, an
email hash/sent timestamp and retrieval provenance; recipient headers and attachments
are excluded. Emails are not sender-authenticated; import only trusted material.

Inbox bounds: 200 `.eml` files, 2 MiB each, no recursion/symlinks/attachment parsing.
Keep batches small. Repeated CR numbers use the latest dated email in a fully read
batch; conflicting equal-time/undated copies require manual selection. Retain latest
complete snapshots in the inbox: importing an older batch can replace imported fields;
partial update messages are not merged. Reviews and assessment records survive.
`local_batch_complete` measures only selected files; `complete_window=false` always.
Even an alert saying “Open” remains **unknown availability** until primary-source
review; explicit closure and expired deadlines close it. No automatic bid qualification.

See [source feasibility](docs/sources.md#nys-contract-reporter--milestone-6-feasibility-2026-11-25)
and [Milestone 6 results](docs/milestone-6.md) for blockers and validation.

## Configuration

All commands accept global options **before** the command:

```bash
procurement-guru --config config/settings.example.toml --db data/local.sqlite3 ingest --source nyc
procurement-guru --verbose ingest --source nyc --limit 5
```

Configuration is optional TOML, parsed by Python's standard library. See
[config/settings.example.toml](config/settings.example.toml). Relative database
paths resolve from the working directory. Ingestion flags override TOML values.
`--db` overrides the database environment variable, then TOML, then the default
`data/procurement.sqlite3`.

Environment variables (names documented in `.env.example`):

- `PROCUREMENT_GURU_CONFIG`: TOML path; overridden by `--config`.
- `PROCUREMENT_GURU_DB`: database path; overridden by `--db`.
- `PROCUREMENT_GURU_PROFILE`: business profile path; overridden by `--profile`.
- `SAM_API_KEY`: required for live SAM ingestion.
- `PROCUREMENT_GURU_ENV_FILE`: optional explicit dotenv path, set in the launching
  environment (not inside the dotenv file itself).
- `SOCRATA_APP_TOKEN`: optional token sent as an HTTPS header. The tested bounded
  queries worked without a token; anonymous clients share IP-based rate limits.

The CLI (including ingestion and assessment) and direct Flask `create_app()` entry
point automatically load one `.env` file before reading settings or credentials:

1. If exported, `PROCUREMENT_GURU_ENV_FILE` selects the file. A missing explicit
   file is a configuration error. Relative paths resolve from the working directory.
2. Otherwise, search the working directory and its parents for the nearest `.env`.
3. If none is found, source/editable installs fall back to the repository's `.env`,
   located relative to the installed source code. This works when launched outside
   the repository root. A regular wheel install has no checkout fallback; use an
   explicit dotenv path or exported variables when running elsewhere.

A missing automatically discovered file is fine. `.env.example` is never loaded.
To configure SAM locally, copy `.env.example` to `.env` and edit `SAM_API_KEY` there
using a text editor. Do not run `source .env`: the application reads it as data,
never shell commands. Shell substitutions and `${VARIABLE}` interpolation are not
executed or expanded; quote values containing spaces or comment characters.

Explicitly exported variables always win, even if empty. Precedence is CLI flags,
then process environment, then `.env`, then TOML, then defaults (where supported).
Dotenv values populate the process environment at startup; restart after edits.
Database, profile, report and TOML paths still resolve from the working directory,
not from the `.env` directory. For example, from any directory:

```bash
PROCUREMENT_GURU_ENV_FILE=/absolute/path/procurement-guru/.env procurement-guru sources
```

Do not commit populated environment files, credentials, downloaded records, or
SQLite databases. `.env`, `.env.*` (except `.env.example`), and `data/` remain
gitignored. Credentials are not settings fields or displayed configuration; known
API credential echoes and credential query parameters are redacted from imported
evidence and diagnostics. Keep API keys out of TOML, business profiles and notes.

Commands emit JSON to stdout and timestamped key/value diagnostics to stderr.
Exit codes: `0` success (including capped runs), `1` operational/configuration
failure, `2` invalid CLI syntax, `3` partial import/rejected records, `4` notice not
found. `list`, `show`, and `stats` initialize an absent database for convenience.

## Date and opportunity interpretation

- Publication `end_date` is **not** a response deadline.
- Missing, malformed, or ambiguous deadlines produce `unknown` status.
- Date-only deadlines preserve date precision. On the deadline day, status is
  `unknown`; after that local day, it is `closed`.
- Floating NYC timestamps use `America/New_York`, with an explicit warning for
  response times because the source does not supply an offset. DST transition
  ambiguity is rejected. Midnight placeholders remain date-only.
- Status is recomputed when viewed. `open` means the parsed deadline is future,
  not that the agency has confirmed availability or that QTB is eligible.
- Awards are `closed` / `partner_intel`. RFIs and sources-sought are `monitor`.
  Unknown notice types and intents to award never become `bid` actions based
  solely on their procurement method. Award-intent text remains in the payload.
- Missing budgets, certifications, and eligibility are not inferred. They are
  retained as original evidence. Preliminary screening flags uncertain restrictions
  for human review; verified requirements can be configured explicitly.

## Architecture and tests

Source adapters retrieve raw records and normalize them to an immutable canonical
model. The generic pipeline handles record isolation, counts, and persistence. SQLite
stores normalized columns, raw payloads, changed observations, and source runs.
Stable source IDs drive upserts; missing IDs use a deterministic fingerprint of
source, normalized title/agency, notice URL, and solicitation reference. Human
review data is in a separate table, so imports preserve decisions and notes.

Schema version 3 uses `PRAGMA user_version`. Transactional v1→v2→v3 migrations add
assessments and operation history while preserving opportunities, observations, runs
and reviewer notes.
Initialization is repeatable; newer unknown schemas are refused.
Database queries are parameterized; only internal field names form SQL fragments.

```bash
pytest -q
```

Tests use synthetic fixtures and mocked HTTP responses. They require no network or
credentials. Coverage includes schema initialization, updates, deduplication,
review preservation, payload history, malformed fields, date precision, timezone
handling, pagination/caps, rate limits, retries, partial failures, and CLI workflows.

## Business profile and relevance

The default [QTB profile](src/procurement_guru/default_profile.toml) ships inside the
installed package, so commands work from any directory. Customize it without editing
Python; keep private business facts in ignored `data/`:

```bash
cp src/procurement_guru/default_profile.toml data/profile.toml
procurement-guru --profile data/profile.toml assess
```

Alternatively set `PROCUREMENT_GURU_PROFILE` or `[assessment].profile` in settings.
Global flags precede commands. CLI profile overrides the environment, then settings,
then the packaged default. Paths resolve from the working directory.
`[assessment].report_dir` controls output (default `data/reports`); `report --output-dir`
overrides it. TOML parsing needs no YAML dependency.

The profile includes core and emerging service groups, negative groups, thresholds,
team-size and subcontracting preferences, NYC/NYS and remote preferences, financial
and operational constraint lists, and **separate** company past-performance and
individual-experience lists. These business context fields are recorded preferences,
not automatically scored or converted into requirements. No certification, insurance,
clearance, vehicle, financial capacity or company contract history is preapproved.
`[qualifications]` contains only explicit facts (`met`, `not_met`, `unknown`); a missing
key is unknown. Unknown cannot be treated as either approval or disqualification.

Matching uses title and description, case-insensitively, with word boundaries and
flexible spaces/hyphens. Agency names and broad source categories do not earn points.
A term counts once per notice, regardless of repetition. Avoid adding bare generic
terms such as “data”, “digital”, or “system”: they match many unrelated procurements.
Within each group, nested phrases count once (e.g. “data analytics” does not also
count “analytics”). Each group contributes `min(cap, max(weight × distinct matches,
strong_weight if any strong_terms match else 0))`. Strong terms must be configured
members of the group's terms. Repetition earns no extra points.

Core weak signals contribute 35; configured explicit services such as data analytics,
application support and systems integration contribute at least 65, with group cap 75.
Emerging/adjacent signals remain 25/cap 40. Forecasting is an investigation signal
at 35/cap 40; it does not prove statistical modeling or a software scope.

```text
keyword_score = min(100, sum(positive group contributions))
code_support = min(10, 5 × matching structured NAICS/PSC fields), only with keyword evidence
positive = min(100, keyword_score + code_support)
penalty = min(positive / 2, negative group contributions + commercial penalty)
technical relevance = min(commercial cap, round(max(0, positive - penalty)))
```

`[technical_evidence]` configures code lists, bounded code support, commercial terms,
custom-work terms and investigation hints. Codes alone earn zero points; agency,
location and generic software/technology/consulting words earn no points. Commercial
licenses, renewals, subscriptions, hardware procurement and resale incur a 20-point
penalty (within the half-signal bound) and a final cap of 25 unless explicit custom
work is also present. Mixed services retain the penalty but avoid that cap; verify
actual scope. A commercial signal is not an eligibility disqualification.
Negative terms contribute 10/cap 20. Python + SQL still scores 70, or 50 with HVAC
and plumbing; repeated Python scores 35. Python's normal rounding is used.
Categories: high ≥65, moderate ≥35, low >0, irrelevant =0. Sparse records without
moderate evidence or demonstrated negative/commercial context are `INSUFFICIENT
INFORMATION`. This label is separate from the evidence-completeness indicator.
Tune `[thresholds]`, keyword groups, `[technical_evidence]` and
`[evidence].boilerplate_phrases` in a local profile.
A zero score means no configured technical signal, not proof that a niche is absent.

**This is technical relevance, not a comprehensive bid/no-bid score.** Persisted
assessments reserve the AGENTS.md weights (30/25/20/10/10/5). All five other criterion
scores and `bid_no_bid_score` remain null; there is no fabricated weighted total.

## Classification and preliminary eligibility

Assessment classification supplements rather than overwrites source normalization.
It retains the original notice type, selection method and category. Awards and
intent-to-award/negotiation notices take precedence over method/title acronyms.
Corrections, amendments and addenda are separate notices, requiring investigation
before treating a linked solicitation as open. Supported types: RFP, RFQ, IFB,
small purchase, RFI, sources sought, subcontract, award, amendment, administrative,
and unknown. RFQ may denote quotes **or qualifications**; inspect the original method.
Titles/methods support classification; arbitrary description instructions do not.

Preliminary states:

- `REQUIRES MANUAL REVIEW`: default, including no detected restriction. Keyword
  hints retain excerpts and URLs but cannot resolve negation, exceptions or timing.
- `CONFIRMED DISQUALIFICATION`: a parsed response deadline has passed, or an
  explicitly verified nonwaivable proposal-time requirement is `not_met` in the
  business profile. Conditions due at award remain review items.
- `ELIGIBLE FOR FURTHER REVIEW`: requires an explicit complete human requirements
  review tied to the current notice, all verified qualifications met, an open
  solicitation, description and source URL, and no negative-context concerns.
  It is still preliminary, never permission to submit a bid.

For verified requirements, first inspect `show ID` and its assessment
`content_fingerprint`. You may add a notice-specific review to your **local** profile:

```toml
[qualifications]
example_vehicle = "unknown"  # Replace only with verified business facts.

[notice_reviews."nyc:ACTUAL_SOURCE_RECORD_ID"]
complete = false  # true only after comprehensively reviewing mandatory requirements
content_fingerprint = "COPY_64_HEX_DIGITS_FROM_CURRENT_ASSESSMENT"
evidence = "Human review date and source section/page references"

[[notice_reviews."nyc:ACTUAL_SOURCE_RECORD_ID".requirements]]
qualification = "example_vehicle"
nonwaivable = true
timing = "proposal"  # proposal, award, unknown
evidence = "Exact mandatory wording and source section/page reference"
```

Edit the existing `[qualifications]` table rather than declaring it twice. The example
fingerprint must be replaced to pass validation. Use named qualification facts for
certifications, clearance, geography, staffing, vehicles, insurance, or other mandatory
conditions. No requirement is assumed from an agency's location or a contact address.
Changing notice content invalidates the human requirements review until its evidence
and fingerprint are checked again. This milestone does not extract contractual
requirements from documents; automatic textual hints always remain uncertain.

## Assessment and shortlist workflow

```bash
procurement-guru ingest --source nyc --days 30 --limit 200
procurement-guru assess --source nyc
procurement-guru list --min-score 60 --sort score
procurement-guru list --relevance high --eligibility review --type rfp
procurement-guru list --agency 'Health' --deadline-after 2026-11-25 --deadline-before 2027-01-31
procurement-guru show 20
procurement-guru report --limit 10
procurement-guru --profile data/profile.toml assess --force
```

`assess` replaces stale/missing assessments and skips current ones; `--force` replaces
all selected assessments. One current row per opportunity prevents duplicate current
results. Reassessment does not edit source records, observations or human notes.
Profile content is canonically hashed (comments alone do not change it); opportunity
content is separately hashed, excluding retrieval timestamps. Engine version changes,
profile/content changes, a new UTC day, or a deadline status transition mark assessments
stale. Updating rule logic requires incrementing the engine version.

`show` exposes explanations, matched terms/contributions, excerpts, evidence URLs,
missing information, hashes and staleness. `list` supports source, search, agency,
inclusive source-local deadline-date bounds, type, relevance, eligibility, minimum
score, and score/publication sorting. Score/type/eligibility filters and score sorting
exclude stale/unassessed records; run `assess` first. Ordinary lists keep these records
visible with null scores and a staleness flag. Limits apply **after** filtering/sorting.

`report` reads current assessments and writes `YYYY-MM-DD.md` using the UTC generation
date, replacing that day's report on rerun. It does not silently reassess. Reports show
coverage, timestamps, latest runs per source, failures, counts, technical rationale,
eligibility caveats, missing data, original links, parsing warnings, human notes and
next actions. Open solicitation leads come first; deadline-uncertain leads and
non-biddable market/partner intelligence are separate. Each section has its own limit.
Scored candidates meet the configured moderate relevance threshold. A separate sparse-evidence
investigation section includes lower-scoring scope checks without calling them qualified leads.
Each section reports its full count before applying the display limit. The report does not pad empty results. Human skip/submitted/won/lost states suppress suggestions.

Example from the bounded live review (not a qualified lead):

> Facility Maintenance Information System — NYC Health + Hospitals — RFP.
> Technical relevance: 80/100 under the Milestone 7.1 profile. Requires manual review.
> Deadline: 2026-12-28 17:00 America/New_York (source timezone assumed).
> Software/information systems + reporting; HVAC/plumbing context lowers the score.
> Next: verify the package, implementation scale, eligibility and subcontracting scope.

## Limits and next step

A 200-notice live sample and a 25-notice informal review are documented in
[docs/milestone-2.md](docs/milestone-2.md). No classification accuracy claim is made.
The sample produced one open high-relevance candidate, with significant scope
uncertainty, and useful award intelligence; it did not establish any qualified bid.
Milestone 2 did not implement comprehensive scoring, proposal drafting, AI, additional
connectors, document downloading, CSV export, review editing, a frontend, scheduling
or automated communication. All assessment tests run offline.

Publication lookbacks can miss amendments; capped queries are incomplete and offset
pagination can shift. Unknown deadlines remain unknown. Source availability and
cancellations need manual checks. All 200 sampled notices lacked document links;
official API record URLs preserve provenance but are not solicitation packages.
Source amounts are not validated opportunity budgets. Reports can include public
notice excerpts and private reviewer notes: keep generated files local.

Preserve separate source identities; cross-source matching is deferred. Interrupted
runs may remain `running`, and payload history tracks changed payloads rather than
every retrieval. Current assessments are replaced, not archived as an assessment
history; source payload history and human reviews remain intact.

Next, manually investigate the few leads, record whether each is real/current/eligible,
and test whether a scoped subcontracting path exists. Use that evidence to choose a
future improvement; no next-milestone feature is included here.

## SAM.gov and multi-source discovery (Milestone 3)

SAM support is implemented and tested with synthetic source-shaped fixtures and
mocked HTTP. The user now reports successful SAM ingestion after fixing SAM_API_KEY
configuration. Earlier milestone validation lacked credentials; Milestone 4.1 used
controlled browser fixtures without making new live requests.
The endpoint is `https://api.sam.gov/opportunities/v2/search`; consult the
[official GSA API documentation](https://open.gsa.gov/api/get-opportunities-public-api/)
and [source register](docs/sources.md#samgov-opportunities--documentation-reviewed-2026-11-25).
A SAM user account/public API key is required for API calls. Browsing public notices
and obtaining an API key are distinct from QTB's vendor registration/contract eligibility.

Sign in to SAM.gov, obtain a public API key from Account Details, then enter it
without recording its value in shell history:

```bash
read -rsp 'SAM API key: ' SAM_API_KEY; echo
export SAM_API_KEY
procurement-guru ingest --source sam --days 14 --limit 100 --dry-run
procurement-guru ingest --source sam --days 14 --limit 100
procurement-guru assess --source sam
procurement-guru list --source sam --min-score 60 --sort score
procurement-guru report --source sam --limit 10
procurement-guru stats
```

Credentials are read from the process environment, populated from `.env` as
described above, never from TOML or command-line flags. Keys are sent over HTTPS using SAM's required
`api_key` query parameter. Request URLs/response-envelope links are not stored or
logged; credential fields and echoed keys in records are redacted recursively.
Redirects are refused. HTTP failures expose status codes, not response bodies or URLs.

Offline federal workflow (all five notices are **synthetic**, not opportunities):

```bash
procurement-guru --db data/sam-demo.sqlite3 ingest --sam-fixture tests/fixtures/sam_sample.json
procurement-guru --db data/sam-demo.sqlite3 ingest --sam-fixture tests/fixtures/sam_sample.json
procurement-guru --db data/sam-demo.sqlite3 assess --source sam
procurement-guru --db data/sam-demo.sqlite3 report --source sam
```

The rerun inserts zero records. Keep synthetic demo databases separate from actual
lead databases. `--sam-fixture` and `--fixture` are mutually exclusive with `--source`.
Dry runs fetch and validate but never write a database.

SAM uses `[sam]` in settings; NYC retains `[nyc]`. Shared database/profile/report
settings and global-option placement are unchanged. Default SAM transport/window
values match NYC (30 days, 100 total records, pages of 100, 30-second timeout,
two retries for transient failures, 0.25-second spacing); the example settings choose 14 days/1-second spacing. HTTP 429 stops immediately without retries.
SAM adds `max_requests=10` search-page calls per run; retries can add HTTP calls.
Check the quota for your account's role before choosing volumes. No universal daily
quota is assumed. Long Retry-After values stop visibly rather than sleeping indefinitely.

Federal filters (ingestion options):

- `--days N` (1–365), `--limit N`, `--page-size N` (1–1000).
- Repeated `--ptype CODE`: `o` solicitation, `k` combined synopsis/solicitation,
  `p` presolicitation, `r` sources sought, `s` special notice, `a` award;
  `u`, `g`, `i` are accepted but remain unknown/non-biddable classifications.
- Repeated `--naics CODE` or `--psc CODE`; `--state NY`; `--zip 10001`.
- `--targeted` applies editable `[federal_discovery]` profile preferences.
- `--broad` clears configured type/code/location filters. It conflicts with
  `--targeted`; explicit filter flags can then narrow either mode.

Precedence: explicit filter flags → selected targeted/broad mode → `[sam]` → defaults.
Without either mode, profile discovery preferences are not automatically applied.
NAICS values are unioned, as are PSC values; when both are supplied the two dimensions
are intersected. Each NAICS/PSC pair is a separate query, at most 25 combinations,
subject to the shared result/request cap. Query order can bias a capped targeted
sample toward the first codes. Broader discovery helps expose that blind spot.
Types use repeated `ptype` parameters per GSA's OpenAPI definition; live behavior
still needs validation. Geographic filters exclude missing/nonmatching locations;
missing location never establishes remote performance. Defaults leave geography broad.

```bash
procurement-guru ingest --source sam --targeted --days 30 --limit 200
procurement-guru ingest --source sam --broad --naics 541511 --psc DA01 --state NY --limit 100
procurement-guru ingest --source nyc --days 30 --limit 200
procurement-guru assess
procurement-guru report --limit 20
procurement-guru report --source nyc --limit 10
procurement-guru report --source sam --limit 10
```

Sources run independently against the same database; there is no `--source all`
batch command. A failed SAM import leaves successful NYC records intact. Identical
IDs across sources remain separate; similar titles never trigger cross-source merges.
Federal-only fields live in the sanitized
raw payload/history and are exposed by `show`, assessments and report details.
Engine v3 marks previous engine assessments stale; run `assess` to refresh them.

SAM normalizes `noticeId`, solicitation number, title, publishing hierarchy,
publication date, response deadline, type, place of performance and supplied UI URL.
NAICS/PSC, set-aside, original/current type, activity, awardee, description reference,
attachments and modification fields stay in source evidence. No missing UI URL or
update timestamp is fabricated. Award amounts are not promoted to solicitation budgets.

Descriptions returned as API URLs are **not description text** and earn no points.
Fetching them would consume separate authenticated requests (potentially one per
notice), so this milestone does not fetch them or attachments. Titles can supply
technical signals, but missing scope remains explicit even for a high score.
Federal timestamps with offsets retain them. Floating deadline times remain unknown;
publication times without zones retain just their date. Date-only federal deadlines
remain uncertain within one day of the date because their source timezone is unknown.

Federal types are `solicitation`, `combined_synopsis`, `presolicitation`,
`sources_sought`, `RFI`, `special_notice`, `award`, `intent_to_award`, `amendment`,
`cancelled`, `unknown`. Original `type`/`baseType` remain available. Current awards,
archive/inactivity/cancellation and non-biddable types cannot become active bid leads.
An amendment title is conservatively intelligence until its scope is checked.
Publication search is not an amendment feed; versions are not reconstructed.

Set-aside evidence uses qualification names `small_business`, `8a`, `hubzone`,
`wosb`, `edwosb`, `sdvosb`; other designations require manual checks. Configure only
verified facts in `[qualifications]`. Small size, a small-business set-aside, or an
API account does not establish eligibility. Even `not_met` set-aside facts remain
review items until human evidence verifies applicability, non-waivability and
proposal timing through the existing content-bound `notice_reviews` workflow.
Registration/UEI, clearance, vehicles, staffing, geography and past performance
remain unverified unless reviewed. Unknown facts never become automatic exclusions.
Milestone 7.1 adds bounded supporting NAICS/PSC evidence when service keywords are also
present; codes alone, location and agency do not earn points.

Reports show per-source counts/latest success, failed/partial runs, coverage gaps,
federal evidence, early-stage intelligence and a separate award-intelligence section.
Combined reports keep `YYYY-MM-DD.md`; filtered reports use `YYYY-MM-DD-sam.md` or
`YYYY-MM-DD-nyc.md`, so they do not overwrite the combined report.

Troubleshooting: missing key fails clearly; 401/403 require checking key/access;
429 requires checking quota and waiting for the source's retry window. 404 is a
visible source failure (the API also documents it for no data); inspect the window
manually rather than treating it as a successful empty search. A cap indicates
incomplete coverage unless `complete_window` is also true; a request-budget stop
is a partial/failed run. Rerun bounded windows after errors. Pagination can shift
as SAM updates; checkpoints are diagnostic, not automatic-resume guarantees.

See [Milestone 3 report](docs/milestone-3.md) for validation results and exact
commands for the two pending discovery experiments. Federal business usefulness
is unmeasured until those live samples and human reviews are completed.

## Local web interface (Milestone 4)

Install the optional web dependencies in the project environment:

```bash
source .venv/bin/activate
python -m pip install -e '.[web]'
# For all tests, including the optional Flask test-client suite:
python -m pip install -e '.[web,dev]'
```

The CLI still works with a plain `pip install .`. Web tests are skipped if Flask
is absent. Web queries need SQLite 3.35+ with JSON support (provided by the tested
Ubuntu Python installation). There is no JavaScript build system or CDN dependency;
all styles and templates ship in the Python package and work offline.

Launch with an **existing persistent database**:

```bash
procurement-guru init-db
procurement-guru web
# Select an existing database and another port:
procurement-guru --db data/milestone-2.sqlite3 web --port 5001
# Use your existing TOML settings and business profile:
procurement-guru --config config/settings.example.toml --profile data/profile.toml web
```

Open **http://127.0.0.1:5000** (or the chosen port) in your browser. The server binds
only to `127.0.0.1`; there is no public host option, debug mode or reloader. Stop
with Ctrl+C after active operations finish; see shutdown behavior below. Global `--db`, `--config`, and `--profile` flags precede `web`, with
the same environment/TOML/default precedence as the other commands. The absolute
selected database path appears on every page. The web command refuses missing
files so a path typo does not silently create an empty database. `init-db` can
create one deliberately. In-memory databases are not supported by the web interface.

To run the web interface automatically, use the checked-in **systemd user service**.
It follows the local apps' restart-on-failure and journal logging conventions, using
the current checkout, its virtual environment, private `.env`, local
`config/settings.toml`, and the same database as the nightly job. The supplied unit
assumes the checkout is at `~/apps/procurement-guru`; edit paths before installing
elsewhere. Install `.[web]`, prepare the existing database and local configuration,
and create an empty `.env` if no credentials are needed. Secrets stay outside git.

Check that port 5000 is free before starting (`ss -ltnp 'sport = :5000'`). If it is
occupied, choose a free port and edit `--port` in the installed unit.

```bash
mkdir -p ~/.config/systemd/user
cp deploy/systemd/procurement-guru-web.service ~/.config/systemd/user/
systemd-analyze --user verify ~/.config/systemd/user/procurement-guru-web.service
systemctl --user daemon-reload
# Required for boot startup and operation after logout (already enabled locally):
loginctl enable-linger "$USER"
systemctl --user enable --now procurement-guru-web.service
systemctl --user status procurement-guru-web.service
curl --fail http://127.0.0.1:5000/ -o /dev/null
```

The service listens on **http://127.0.0.1:5000** and starts at boot with lingering
enabled. It restarts five seconds after a process failure. Inspect logs with
`journalctl --user -u procurement-guru-web.service -n 50`; after code, configuration,
or dependency updates, run `systemctl --user restart procurement-guru-web.service`.
After editing the unit itself, run `systemctl --user daemon-reload` before restarting.
To stop it and disable automatic startup, run
`systemctl --user disable --now procurement-guru-web.service`.
Ordinary page loads do not refresh sources; the separate 11 p.m. nightly timer
continues to handle scheduled ingestion and reporting. Stopping/restarting the web
service interrupts any operation started from the browser; wait for those jobs to
finish first. Reload open forms after restarting to renew their session tokens.

Available pages:

- **Dashboard**: counts linked to filters, source counts/latest attempts, assessment
  freshness and upcoming solicitation deadlines within 14 days. Counts describe
  stored data, not complete source coverage. Eligibility and relevance counts use
  current assessments; unavailable findings are explained separately from zero.
- **Opportunities**: server-side search in title/description, source, agency substring,
  type, minimum technical score, relevance, matched service, eligibility, notice/deadline
  status, human status, freshness, scope evidence, investigation priority and inclusive
  source-local deadline date bounds.
  Sort by score, publication, deadline, agency or last import/update. Pages default
  to 25 rows, maximum 100; filters survive pagination and detail/back navigation.
  Search is a case-insensitive substring, not a Boolean/full-text query. Reset
  filters to broaden results. Awards and early-stage intelligence retain their types
  and actionability labels. `active` requires a provisionally open solicitation;
  `expired` means a passed response deadline, not just an award's closed status.
- **Opportunity detail**: source/procurement IDs, description, provenance, exact
  available deadline precision/zone, technical arithmetic, matched terms/services,
  classification reasons, eligibility evidence, concerns, missing information and
  suggested next action. Federal records additionally show NAICS/PSC, set-aside,
  performance location, office, original types and attachment references. Missing
  metadata means **not stated**, never a confirmed negative finding. Official links
  open separately; authenticated references and unsafe links are not clickable.
- **Shortlist**: only human **Shortlisted** and **Pursue** decisions, with a separate
  **Seek subcontracting** filter. Shows latest saved notes, next actions, deadlines,
  current technical scores and eligibility caveats. Defaults to earliest deadline;
  score sorting is available. Human-selected expired/stale records remain visible
  with their caveats so decisions are not silently erased.
- **Sources**: readiness (SAM key presence only), record counts, last successful
  ingestion, latest attempt, paginated run history, errors and coverage/checkpoint
  metadata. Source limitations, settings and ingestion controls are shown. The user reports successful SAM ingestion after resolving configuration; key
  presence alone does not establish access or QTB vendor eligibility. The existing
  environment/.env loader applies to browser startup too.

Scores are **technical relevance only**, never comprehensive bid/no-bid scores.
The opportunities and shortlist tables show published values when supplied: Checkbook
current contract value (USD), SAM award amount (USD), and City Record reported contract
amount (currency unverified). Missing or invalid amounts display **not stated**; amounts
are not inferred from descriptions and do not establish available bidding or subcontracting budgets.
Score/category/service/eligibility/evidence/investigation filters exclude stale and unassessed findings.
Opportunities default to highest current technical relevance, then newest publication
for equal scores. Score sorting puts unavailable scores last. Details retain historical explanations
with a prominent stale warning. Classification and deadline status are computed
from current source data using the existing business logic. No assessment is
silently regenerated when viewing a page. Use browser Operations (below), or the existing CLI:

```bash
procurement-guru --db data/procurement.sqlite3 ingest --source nyc --days 30 --limit 200
procurement-guru --db data/procurement.sqlite3 assess
```

Use the same profile for CLI assessment and the web session. A new UTC day,
engine/profile/source changes or deadline transitions can make findings stale;
reload pages after refreshing. Profile files are re-read on requests.

### Human review and shortlist workflow

Open a notice, inspect its evidence and official source, choose a review status,
write notes and a next action, then **Save review**. Primary statuses are **New**,
**Investigating**, **Shortlisted**, **Pursue**, **Seek subcontracting** and **Skip**.
Existing **reviewing**, **submitted**, **won** and **lost** states remain supported.
Shortlisted/Pursue populate the shortlist immediately; Seek subcontracting populates
its separate filter. Skip removes the record from the shortlist but retains it in
the explorer and preserves notes. Changing status does not contact an agency.

Reviews use the existing separate `reviews` table: imports, source changes,
reassessment, profile changes and app restarts preserve them. Schema v3 adds operation history; v1 and v2 databases migrate transactionally
on startup. Existing reviews, observations and assessments remain intact.
Human selections **do not establish eligibility or change automated findings**.
Verified mandatory-requirement facts still use the existing evidence-bound profile
workflow. Markdown reports retain their existing automated suggestion behavior;
the browser shortlist is explicitly human-selected and does not require report files.
There is one current review per record; the most recent save wins. This is not a CRM
or a multi-user workflow, and review revisions are not archived.

### Local security and troubleshooting

Use this only on your local workstation. There are no accounts or authentication.
Additional authentication, transport, deployment and access controls would be needed
before any network/public exposure; that deployment is outside this milestone.
Do not override the localhost binding or put an unauthenticated proxy in front of it.
Procurement text is escaped, external URLs are restricted to HTTP(S), credential-bearing
links are disabled, and known credentials are redacted. CSRF tokens, strict SameSite
cookies, local Host validation, input limits and security headers protect review
forms. Links do not send referrers; source content is never executed. Report view/download access is restricted to named Markdown files in the configured
reports directory. Browser inputs cannot specify filesystem paths. Notes and raw records
remain private local database content. No external assets or analytics are requested.

- **Missing Flask**: install `pip install -e '.[web]'` in the same environment as
  `procurement-guru`. The rest of the CLI does not require it.
- **Missing/unreadable database**: check the path printed by the CLI, permissions and
  parent directories. Initialize deliberately with `--db PATH init-db`; no automatic
  recreation occurs if a web session's database is removed.
- **Incompatible schema**: use compatible application code and a backup. Unknown
  versions are refused; do not reset schema/version numbers to bypass validation.
- **SQLite query error**: verify SQLite 3.35+ and JSON support in your Python build.
- **Port occupied**: use `web --port 5001`. Browse via `127.0.0.1` or `localhost`,
  not a custom hostname. Keep debug mode disabled.
- **Unavailable scores / empty ranked results**: run `assess` with the same database
  and profile. Reset filters to see unassessed and stale records.
- **Expired/invalid form token**: reload the detail page after an app restart, then
  retry. Process-local signing keys intentionally invalidate older forms, not reviews.
- **Invalid profile or locked database**: fix the TOML or close conflicting writes,
  check configuration and reload. Background jobs perform imports and assessments;
  ordinary browsing does not trigger them.

See [Milestone 4 development report](docs/milestone-4.md) for test results,
real-data/browser validation and remaining limitations.


## Browser operations (Milestone 4.1)

Start as above with `procurement-guru --config PATH web`, then use **Sources** to
inspect readiness, actual ingestion history and limitations. NYC needs no key;
SAM needs `SAM_API_KEY` in the environment or loaded `.env`. Configure sources in
`[nyc]` / `[sam]` / `[delaware]` / `[montgomery]` in your TOML; `enabled = false` excludes a source from browser
refresh. Restart after environment/configuration changes. Explicit CLI ingestion
continues to work for disabled sources. Keys are never editable or displayed in
the browser. Configuration readiness does not establish vendor eligibility.

- **Sources → Run ingestion**: choose a source's publication lookback and total
  record cap. SAM additionally offers targeted profile discovery, configured
  filters, broader discovery (clears filters), and a search-attempt budget.
  **Ingest and Assess** refreshes that source then assesses its new/stale records.
- **Dashboard → Refresh and Assess**: independently refresh registered sources if enabled
  and configured, then assess new/stale stored records. Successful source writes
  survive failures in the other. Assessment includes existing stored sources,
  even if a connector is currently disabled. Skipped sources have an explanation.
- **Operations → Assess**: choose all stored sources or a registered source; assess unassessed only,
  stale only, both (default), or explicitly replace all current assessments.
  Current rows are skipped unless complete reassessment was requested. Human notes,
  pursuit decisions and next actions remain untouched. A new UTC day, changed
  source content/profile/engine, or deadline transition can make assessments stale.
- **Reports**: generate combined or source-specific Markdown using existing report rules;
  choose 1–100 entries per section. Assess first for current findings. View as
  plain text or download. Reports stay under configured `[assessment].report_dir`;
  named same-day/source files are replaced, so older history links can point to
  the latest version. No arbitrary path or report-directory input is accepted.

Conservative **browser defaults** use `[nyc]` settings up to 30 days / 100 records,
`[sam]` up to 14 days / 25 records / 2 search attempts. Lower configured values
are respected; forms can request larger bounded runs: 1–365 days, 1–1,000 records,
and 1–10 SAM search attempts. These form overrides apply only to that operation.
Different source limits are shown before a combined refresh. Publication windows
end today (Socrata source local calendar, SAM UTC). Publication searches can miss amendments
to older notices; a complete query window is not complete procurement coverage.

**Quota:** record caps differ from API requests. SAM targeted NAICS/PSC combinations
make separate union searches, sharing the record/request cap; earlier codes can
consume the budget before later codes. Browser SAM requests use **zero retries**.
HTTP 429 stops immediately in both browser and CLI; check your account and wait
before trying again. Attempted search calls, including failed calls, are shown for
SAM. CLI transient/transport retries can add HTTP calls beyond that counter.
No actual remaining quota or universal allowance is assumed. Descriptions and
attachments are never fetched. A dry run still uses real API quota; it validates
without saving opportunities, assessments or source runs. Its operation history
and results are retained. Dry run is available for ingestion alone.

Operations transition **queued → running → completed / partial / failed**. A partial
operation retained some work, skipped a source, rejected records, or did not fully
process a requested window. Capped browser ingestion is partial when completeness
is unproven, even if every HTTP request succeeded. Existing CLI capped-success exit
behavior remains compatible and exposes coverage metadata. Source/run results show
counts, errors and window/limit/checkpoint metadata; unmeasured counters say so.
Dashboard shows the latest operation's inserted/newly assessed counts, links to
today's UTC imports and high-relevance unreviewed records, plus existing freshness
metrics and latest successful ingestion by source. Explorer's first-import date,
New review state and assessment-freshness filters survive detail/back navigation.
Review states and notes stay separate from automated classifications.

A single daemon thread runs one operation at a time with its **own SQLite
connection** and short transactions. Browsing and review saving remain available;
review writes are serialized safely by SQLite. An OS file lock adjacent to the
selected database prevents duplicate concurrent submissions and concurrent browser
or CLI write commands against the same database. A second submission returns a
clear conflict; it is not enqueued. CLI reads remain available. The UI shows the
latest 30 operations; the database retains all history. Reload Operations/Dashboard
to update progress; no automatic polling or recurring scheduling is installed.

**Shutdown:** wait for completion before Ctrl+C. The worker is not a durable queue:
shutdown interrupts outstanding work, and there is no automatic resume/retry.
Committed records and assessments survive; unfinished operations/source runs are
marked failed with an interruption warning at the next startup/submission, once
the OS lock proves no worker is active. They are never marked successful by recovery.
Interrupted source counters may be incomplete; inspect retained opportunities.
Do not delete the lock file during execution. Keep the database/lock on a local
filesystem. Take a backup before upgrading schema v2→v3; older code cannot open v3.
No third-party dependency or external worker service was added.

Troubleshooting: a busy message means an operation or CLI writer owns the database
lock; inspect Operations and wait. A configured source can still fail authentication
or quota checks; inspect both source history and operation results. Partial coverage
is visible and should not be interpreted as an exhaustive search. Restart after key
changes; reload forms after restart to renew CSRF tokens. Browser report links refuse
symbolic links and filenames outside the dated Markdown naming convention. All
state-changing forms retain CSRF/Origin/Host checks and escaped/redacted output.

The user reports SAM ingestion now works. This milestone validated browser workflows
with controlled connectors on a database copy and made no live SAM requests. See
[Milestone 4.1 development report](docs/milestone-4.1.md). No new source, AI, document
analysis, proposal automation, scheduling, authentication or cloud deployment is added.

## PASSPort Public (Milestone 7)

Anonymous discovery uses the **official public solicitation bulk file**, not vendor
accounts or an undocumented authenticated API. QTB's pending vendor registration
is independent of discovery and does not establish bid eligibility.

```bash
# Safe validation database; no operational database changes:
procurement-guru --db data/passport-trial.sqlite3 ingest --source passport --days 30 --limit 200
procurement-guru --db data/passport-trial.sqlite3 assess --source passport
procurement-guru --db data/passport-trial.sqlite3 report --source passport
# Offline synthetic example:
procurement-guru --db data/passport-fixture.sqlite3 ingest --source passport --bulk-file tests/fixtures/passport_sample.js --limit 20
# A manually saved official rfxData.js uses the same parser:
procurement-guru ingest --source passport --bulk-file data/inbox/passport/rfxData.js --dry-run
```

Enable `[passport] enabled = true` in TOML for browser ingestion and combined
Refresh and Assess. Optional `bulk_file = "data/inbox/passport/rfxData.js"` makes
browser refresh reread that local file; remove it to download the public file.
No upload/arbitrary path entry is exposed in the browser. Restart after settings
changes. Sources, Dashboard/Explorer, details, human shortlist, Assess and combined
or `-passport.md` reports use existing workflows. Default browser acquisition is
disabled until enabled explicitly; CLI ingestion works independently.

Each download reads the entire file (3.6 MB observed; 20 MB bound), then applies
release-date lookback and record cap. Undated notices are retained for review;
`--page-size` does not apply. Caps/complete-window metadata describe selection,
not procurement coverage; lookbacks miss older open notices/amendments. Browser
capped operations are partial. CLI retains its established capped-success behavior.
Repeated imports preserve reviewer notes, decisions and payload observations.

Released plus a future deadline is provisionally open; Planned is intelligence;
Closed, Responses Received, Selections Made and Cancelled cannot become bid leads.
Selections Made is **not proof of an award**. Explicit Awarded maps to award
intelligence (not present in the verified snapshot). Unknown status/deadlines
remain uncertain. “RFI (M/WBE)” maps to AM72 small purchase, with certification
review; ordinary research RFI remains intelligence. No certification approval is
inferred. NYC timezone is an explicit assumption for floating timestamps; midnight
values retain date precision and remain uncertain on their due day.

The listing contains no descriptions, budget, full requirements or subcontracting
flags. Missing fields stay not stated and do not earn relevance points. City-issued
detail links can redirect to login; use [Browse Public RFx](https://passport.cityofnewyork.us/page.aspx/en/rfp/request_browse_public)
and search the retained EPIN manually. No authenticated requests, documents,
contracts, vendors, or cross-source merging are implemented.

File Last-Modified/ETag, SHA-256, size and retrieval time appear in source-run
provenance; a local file's upstream freshness is unknown. The portal's shared chart
refresh label was stale despite the current data-file header, so it is not used as
solicitation freshness. HTTP denial/rate limiting stops visibly without alternate
routes; manually save the official file when ordinary public access works.
See [source evidence](docs/sources.md#passport-public--milestone-7-2026-11-25) and
[Milestone 7 results](docs/milestone-7.md). The live sample produced no qualified
bids; manually check scope and eligibility before pursuing any discovery example.


## Milestone 7.1: discovery recall and scope investigation

Engine **3.2** and default profile **qtb-2026-11-25.1** expand deterministic service
vocabulary without adding a comprehensive bid score, AI or source requests.
See [the before/after evaluation](docs/milestone-7.1.md) for the 3,966-record comparison.

`evidence_completeness` is `sparse` for absent descriptions or configured portal
boilerplate, otherwise `scope_text_present`. Text presence does **not** mean scope
is complete. `investigation_priority` is independent of score and eligibility:

- `scope_check`: sparse scope with service keywords, or an ambiguous technical hint
  plus a relevant structured code. Investigate the official package manually.
- `metadata_check`: sparse scope with only codes or ambiguous hints. Lower priority;
  available through Explorer and CLI, excluded from automatic report suggestions.
- `routine`: no sparse investigation signal, or commercial purchasing evidence.

Explorer offers **Scope evidence** and **Investigation priority** filters and row
indicators; details expose code/commercial evidence. Use `status=active` for open
solicitations; PASSPort `type=presolicitation` includes Planned notices (monitor only).
Reset minimum score to find zero-scoring scope checks. Reports include a separate
bounded low-score scope-check queue; awards and closed/excluded notices cannot enter it.
Higher-scoring sparse records retain the appropriate bid/intelligence section and caveats.
None of these indicators confirms a small-team scope or subcontract availability.

Reassess explicitly after upgrading; stale results are never silently promoted:

```bash
# Back up the operational database first using SQLite backup while it may be open:
.venv/bin/python -c 'import sqlite3; s=sqlite3.connect("file:data/procurement.sqlite3?mode=ro", uri=True); d=sqlite3.connect("data/pre-7.1.sqlite3"); s.backup(d); d.close(); s.close()'
procurement-guru --db data/procurement.sqlite3 assess
procurement-guru --db data/procurement.sqlite3 list --investigation scope_check --evidence sparse --limit 30
procurement-guru --db data/procurement.sqlite3 list --min-score 60 --sort score --limit 30
procurement-guru --db data/procurement.sqlite3 report --limit 10
```

Use the same profile in CLI and web. For an existing custom profile, merge the new
vocabulary and optional rule fields into that file while preserving qualifications
and content-bound human reviews. A custom profile does not automatically inherit new
defaults. Engine/profile/content changes, UTC-day rollover and deadline transitions
invalidate saved assessments. `assess` refreshes stale/missing rows; repeating it skips
current rows. `--force` is unnecessary for this upgrade. Browser Operations → Assess →
stale/unassessed provides the same workflow. Source records and human reviews survive.
Validation for this milestone used a database copy; operational reassessment remains
a deliberate user action. Review the new candidates before developing more features.

## Milestone 7.2: World Bank procurement

`world_bank` integrates the official public procurement notices API, without an API
key. It uses the existing Sources, Refresh and Assess, Explorer, CLI and reporting
workflows. No database migration or new dependency is required. Browser refresh is
opt-in: add `[world_bank]` with `enabled = true`, `days = 30`, `limit = 100` and
`page_size = 100` to your TOML configuration and launch with `--config` as usual.
See [settings example](config/settings.example.toml) for the complete configuration.

Try it in a separate database first:

```bash
procurement-guru --db /tmp/qtb-world-bank.sqlite3 ingest --source world_bank --days 30 --limit 100
procurement-guru --db /tmp/qtb-world-bank.sqlite3 assess --source world_bank
procurement-guru --db /tmp/qtb-world-bank.sqlite3 report --source world_bank --output-dir /tmp/qtb-world-bank-reports
```

`--days` controls the inclusive publication window in UTC; `--limit` bounds records
and `--page-size` bounds requests (maximum 100). `--dry-run` validates without writes.
General procurement notices are upcoming intelligence; awards are closed partner
intelligence. Published/revised solicitations need a future deadline to appear open.
Deadline times remain date-only when their timezone is unstated. US-based contractor
eligibility, individual-versus-firm selection, local presence, language and remote
work require manual review. An open notice is not a qualified QTB lead.

Default profile `qtb-2026-11-25.2` adds focused M&E/MEL, DHIS2, digital health,
health information systems, indicator reporting, data quality and program performance
vocabulary. Custom profiles need these terms merged manually; reassess after changing
profiles. Scoring arithmetic is unchanged. Operational data was not modified during
validation. See [validation and lead review](docs/milestone-7.2.md) and
[source details](docs/sources.md#world-bank-procurement-notices).

## Milestones 7.3–7.4: UNDP procurement notices

`undp` collects the [official procurement notices listing](https://procurement-notices.undp.org/)
under a granted listing-only authorization: one bounded HTTP request per run,
standard-library HTML parsing. Detail retrieval defaults to disabled; documents
and attachments are never fetched. Listing links are validated. No API key, schema change or new dependency.
Browser refresh is opt-in: add `[undp]` with `enabled = true`, `days = 30` and
`limit = 100` to your TOML configuration and launch with `--config` as usual.

Try it in a separate database first:

```bash
procurement-guru --db /tmp/qtb-undp.sqlite3 ingest --source undp --days 30 --limit 50
procurement-guru --db /tmp/qtb-undp.sqlite3 assess --source undp
procurement-guru --db /tmp/qtb-undp.sqlite3 report --source undp --output-dir /tmp/qtb-undp-reports
```

`--days` bounds the inclusive publication window (undated rows stay for review);
`--limit` caps records. Rows keep title, procurement reference, office/country,
method, deadline and publication date; individual and corporate consulting notices
are retained with explicit warnings for missing descriptions and unverified
international/US-based/remote eligibility. Deadlines labeled `(New York time)` keep
that zone; unlabeled times stay unknown-zone dates. Legacy `notice_id` rows are
namespaced as `notice:<id>` to avoid ID collisions. An empty or changed listing
fails visibly instead of reporting zero opportunities. Publication windows and caps
can omit older open notices and amendments; status and eligibility always require
manual review. See [docs/milestone-7.3.md](docs/milestone-7.3.md) and
[source details](docs/sources.md#undp-procurement-notices).

Selective detail enrichment (Stage 2 / Milestone 7.4) reuses existing relevance and
sparse-evidence investigation signals, fetching only promising **open** notices.
It extracts Introduction/Description content, retaining listing identifiers and
metadata. Successful details carry URL, retrieval time and transport provenance in
the source payload. Listing-only refreshes and failed detail refreshes preserve
saved descriptions and human reviews; changed scope triggers existing reassessment.

**Access conditions:** the 2026-11-25 check returned HTTP 200 for `robots.txt` with
`Disallow: /`. [UNDP terms](https://www.undp.org/copyright-terms-use) describe
non-commercial automated access and restrict reuse. The project owner explicitly
confirmed authorization to continue bounded detail retrieval after reviewing these
restrictions. Details still default off; use only within that authorization. No
attachments, login, browser automation or access-control bypass is implemented.

When authorized, configure the existing `[undp]` section (browser Refresh and Assess
uses the same settings without UI changes):

```toml
[undp]
enabled = true
days = 30
limit = 100
detail_limit = 0             # Set 1–50 only within authorized access conditions.
detail_request_interval = 1  # Delay between attempts, including failures; 0–60 seconds.
detail_refresh_days = 7      # Successful-detail cache age; 1–365 days.
```

CLI overrides are `ingest --source undp --detail-limit N --detail-interval SECONDS`;
`--detail-limit 0` explicitly disables retrieval. Use a temporary `--db` first.
Dry-run can retrieve configured details but writes neither records nor cache.
Failed requests count toward the cap; failures and cache hits appear in source-run
metadata. Individual failures leave listing ingestion successful. Failed details
can be retried on the next run; successful details refresh after the configured age
or a changed reference/URL. Publication caps still limit candidates; sparse,
unknown-status notices stay for manual investigation. See
[Milestone 7.4 validation and limitations](docs/milestone-7.4.md).

Detail reads make one HTTP attempt per selected notice, with no internal retries;
all redirects are refused before following them. Listing transport is unchanged.
Parser-version changes invalidate detail caches. Retrieval/cache provenance stays
stored but is excluded from UNDP substantive assessment fingerprints; scope and
listing changes still invalidate eligibility reviews. Existing UNDP reviews made
with the previous fingerprint format require a one-time manual revalidation.

## Checkbook NYC contractor intelligence (Milestone 8)

`checkbook` imports **registered expense contracts**, separately from active bids.
Anonymous XML POST access was validated on November 25, 2026 (NYC time).
No credentials or additional dependencies are required. Configure `[checkbook]`
using [settings.example.toml](config/settings.example.toml): description (`purpose`),
agency/category/vendor codes, current-value range and registration dates. Vendor
name filtering runs locally over the bounded scan. Filters combine with AND.

```bash
# Use a separate database initially; configure purpose = "data" for targeted discovery.
procurement-guru --config config/settings.toml --db data/checkbook-demo.sqlite3 ingest --source checkbook --days 730 --limit 100 --page-size 50
procurement-guru --db data/checkbook-demo.sqlite3 assess --source checkbook
procurement-guru --db data/checkbook-demo.sqlite3 leads --format markdown --limit 10
procurement-guru --db data/checkbook-demo.sqlite3 report --source checkbook
procurement-guru --db data/checkbook-demo.sqlite3 web
```

Open **Subcontracting Leads** for contractor groups, technical evidence, contract
values versus spending, performance dates, recorded subcontract evidence, and
contract review links. Existing Explorer can filter `source=checkbook`, type award.
Sources and ingestion/report controls include Checkbook; browser refresh defaults
off. Set `[checkbook].enabled = true` to opt in to refresh after reviewing the
configuration. Explicit CLI/source ingestion works while refresh is disabled.
`--dry-run` retrieves and validates without database writes.

Contract IDs consolidate repeated transactions/amendments; observation history
retains raw evidence. The leads projection uses the highest observed amendment
version. Values are never added across transactions, parents or child contracts.
Live response columns omit vendor identifiers: exact source-name groups are
**provisional**, require identity verification, and never use fuzzy matching.
Subcontract fields describe existing arrangements, not advertised work or budget.
A contract ceiling alone does not establish funded work; check actual spending.
See [validation and limitations](docs/milestone-8.md).

## Exhaustive ingestion (nightly capability, Stage 1)

Single-source ingestion now accepts `--exhaustive`, replacing the ordinary `--limit`
with a separate `--max-records` safety ceiling (default 100,000). Explicit inclusive
`--start-date` / `--end-date` bounds define coverage; omission preserves each source's
`--days` window. `--bounded` overrides exhaustive TOML configuration. Existing bounded
CLI behavior and browser caps remain intact.

SAM additionally requires `--verified-request-budget` for exhaustive live access;
`--partition-days` supports historical scopes. A complete local NYSCR email import
is never reported as upstream refresh. UNDP listing completeness never implies
exhaustive detail or historical coverage. CLI JSON, source runs and Markdown reports
expose separate coverage states for exhaustion, partial traversal, quota exhaustion,
failures and unavailable access.

See [the implementation, source audit and recommended nightly settings](docs/nightly-ingestion.md).
Stage 2 adds the synchronous nightly batch command below. Stage 3 adds verified
systemd scheduling templates and an installer. The local production timer is enabled
for 11 p.m. New York time; deployment details are recorded below.

## Nightly batch command (Stage 2)

```bash
procurement-guru --config config/settings.toml nightly
# Or select a subset explicitly:
procurement-guru --config config/settings.toml nightly --source nyc --source passport
```

The command processes all nine registry sources (or `[nightly].sources` / repeated
`--source` overrides) sequentially under one execution lock. It uses exhaustive
traversal of each source's configured scope, preserves existing browser enabled
flags, continues after individual failures, assesses stored notices and attempts the
Markdown report. JSON results persist in Operations history. Reports include source
coverage, errors and local/stale input caveats; failed writes preserve the prior file.

SAM requires a **current UTC-dated nightly allocation**, configured with
`[nightly].sam_request_budget` and `sam_budget_date`, or supplied with
`--sam-request-budget` / `--sam-budget-date`. Prior batches' charges are subtracted;
interrupted runs retain their reservation. No quota is guessed or automatically reset.
Stage 1's per-invocation SAM budget alone does not enable nightly SAM access.

Exit `0` means successful scoped upstream refresh, assessment and report; `3` means
partial coverage/processing (including local-only refresh); `1` means overall failure.
No live ingestion or scheduling is needed to run the fixture-based tests. See the
[Stage 2 usage, quota accounting and limitations](docs/nightly-ingestion.md#stage-2--nightly-batch-orchestration).


## Nightly systemd timer (Stage 3)

The user-service/timer templates in `deploy/systemd/` run `nightly` at **11 p.m.
America/New_York**, with missed-run catch-up, journal logs, a six-hour timeout and
no automatic retries. Partial exit code 3 stays visible as a failed service state.

`scripts/install-nightly-systemd.py` renders path-specific units, validates the
runtime/configuration without ingestion, and checks syntax with systemd. `--install`
installs disabled user units; `--install --enable` is explicit activation and requires
user lingering. Private dotenv files are referenced, never sourced or copied into units.

See the [Stage 3 deployment, supervised rollout, monitoring and rollback guide](docs/nightly-ingestion.md#stage-3--systemd-scheduling-and-operations).
Fixture validation and an explicitly authorized supervised live run completed. The
local timer is enabled with user lingering. The first live run inserted 1,006 records
and updated 166 while preserving existing reviewer decisions. SAM/NYSCR remained
unavailable and World Bank coverage was partial; the report exposes those issues.
Local deployment configuration and version details are in ignored `data/nightly/`.
New deployments still require the documented installation and verification steps.

## Comprehensive opportunity exports

Use **Reports and exports** in the browser for a read-only export of stored data.
All sources, all technical scores (including zero), unknown deadlines and missing
assessments are included by default, together with award and subcontracting
intelligence. Closed solicitations require **Include historical / closed**.
**Full database** overrides selection filters and exports every stored opportunity,
including historical records and human skip/submitted decisions, without a record cap.
The Explorer's **Export current filtered Explorer results** link preserves its
selection across every page, including closed records. A shortlist link preserves
its human-review selection. Generate previews counts, UTF-8 bytes and approximate
tokens; download returns one file or a ZIP of split files with a manifest. Copy
copies the generated content; if browser clipboard permissions are unavailable,
select the preview text or download it. The daily capped shortlist remains available.

Equivalent automated commands (no browser, AI or network required):

```bash
# Default potentially actionable and award-intelligence selection; no score floor
procurement-guru export --format markdown --output-dir data/exports/daily
# Explicit complete database, including history, with full source evidence
procurement-guru export --full-database --detail detailed --format jsonl --output-dir data/exports/full
# Same filters and current-assessment score semantics as Explorer
procurement-guru export --explorer --source nyc --status open --actionability bid --min-score 0 --published-after 2026-11-01 --deadline-before 2027-01-31
# Split complete data into standalone files by source or category, optionally by size
procurement-guru export --full-database --split source --token-budget 24000 --output-dir data/exports/split
procurement-guru export --historical --split category --format jsonl
```

CLI and UI share source/type/status/actionability, publication/deadline date,
minimum technical score, and Explorer search/review/freshness/evidence filters.
CLI `--no-awards` and `--no-subcontracting` exclude those categories in normal
selection; `--explorer` uses exactly the Explorer selection instead. Omit
`--min-score` to retain unassessed/stale records. Explicit `--min-score 0`, like
Explorer, requires a **current** assessment and therefore excludes unknown scores.
Dates are inclusive source calendar dates; no precise deadline time is inferred.

Markdown starts with counts, applied filters, source freshness and coverage errors,
then deadline, relevance, sparse-evidence, award and human-review indexes and
records grouped by opportunity category. JSONL begins with an `export_metadata`
line, followed by one `opportunity` object per record. `null` / `not stated` means
missing, never a confirmed negative. Both levels retain full available scope,
assessment evidence, notes, contacts and attachment references. Compact removes
redundant source fields and assessment bookkeeping; detailed retains the normalized
record, full assessment and latest stored source payload. Checkbook records also
include published award facts and distinct historical subcontract evidence.
Technical relevance is not eligibility or a comprehensive commercial bid score.

Exports reflect a consistent SQLite read snapshot. They never acquire documents,
refresh sources, reassess, or modify opportunities/reviews. Stale assessment findings
remain labeled historical evidence; their scores are not treated as current.
All registered sources are listed for coverage, including sources with no stored
records or successful refresh. Stored data cannot establish complete market coverage.
Individual consulting categorization requires an explicit source designation;
ambiguous notices stay in the other categories for manual review.

Sizes/tokens are estimates (UTF-8 bytes divided by four), not tokenizer guarantees.
Splitting never divides or truncates a record; an indivisible record or metadata
larger than the target produces an explicit warning. Split files have per-file counts;
the manifest has overall counts, bytes, token estimates and warnings. Exports are
built in memory, so very large databases require proportionate RAM and processing
time. Existing filenames in the selected export directory are atomically replaced;
use a fresh directory per run to keep snapshots and avoid mixing old split files.
Known API credential values and credential-shaped fields/text/URL parameters are
redacted, and configuration/environment contents are never exported. Review notes
and source contacts are intentionally included: review the files before sharing
with an external AI tool. Arbitrary unlabelled confidential prose cannot be
identified automatically.

### Docker deployment

See [Docker deployment foundation](docs/docker-deployment.md) for locked Python 3.12
installs, disposable Compose runs, protected configuration and CI/GHCR releases.
Host deployment and production cutover remain separate work.

Owner-approved main publications can be deployed by a five-minute systemd timer;
see [PG-M7 installation and disable/recovery instructions](docs/automatic-deployment.md).
