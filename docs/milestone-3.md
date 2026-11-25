# Milestone 3 development report

Implemented **2026-11-25**. **Authenticated live validation and business evaluation
remain pending because SAM_API_KEY was unavailable.** The connector is validated
against official documentation, synthetic fixtures and mocked HTTP only.

## Delivery and preservation

Reviewed AGENTS.md, README, both previous milestone reports, source register,
connectors, configuration/profile, schema/persistence, assessments, reporting and
tests before changes. Baseline: **95 tests passed** using the existing `.venv`.
System `python` was absent and system `python3` lacked pytest; no project dependency
problem required changes. Existing files were all untracked on arrival; no git commit,
reset or cleanup was performed.

The implementation extends the existing connector protocol/pipeline with:

- SAM Opportunities v2 ingestion, bounded publication windows/results, page-index
  pagination, timeouts, retries, rate-limit handling, pacing, partial retention,
  request budget, code/type/location filters and dry runs.
- Required environment-only credentials, recursive credential redaction, no stored
  request/envelope URLs, no raw exception-body logging, and refused redirects.
- A source-shaped offline fixture command exercising the production normalizer.
- Federal identifiers, publishing hierarchy, dates, location, classification and
  supplied source URL in existing normalized columns. Remaining metadata stays in
  sanitized source payload/history, and appears in assessments/details/reports.
- Configurable targeted/broad searches, editable NAICS and optional PSC filters;
  no code-based relevance points or absent-code exclusions.
- Federal notice classification and conservative set-aside evidence. Human-verified
  nonwaivable proposal requirements still override scores; unknown facts remain review.
- Combined/source-filtered reports, separate awards, source counts/latest successful
  ingestion, coverage caveats and visible failed/partial sources, including zero-row failures.

No schema change or migration is necessary: **schema remains v2**. Existing unique
`(source, source_record_id)`/identity constraints isolate sources. Import updates
preserve reviews and changed observations. Federal metadata changes invalidate
assessments through the existing content hash. Engine version **3.0** deliberately
marks prior engine assessments stale; users run `assess` to refresh them. Current
assessment history remains replace-in-place, as before.

No runtime/build/dev dependency was added. Standard-library Python, TOML, SQLite,
argparse and urllib remain sufficient. No next-milestone feature was implemented.

## API and architectural decisions

Use `https://api.sam.gov/opportunities/v2/search`, authenticated by `SAM_API_KEY`
as SAM's required HTTPS `api_key` query parameter. Account/public API access is
separate from company vendor registration and eligibility. Setup, exact filters,
request limits, official references and field mappings are in [sources.md](sources.md)
and [README](../README.md#samgov-and-multi-source-discovery-milestone-3).

Pagination uses page indices 0, 1, 2 with a fixed page size; the last page may
contain additional rows that are not selected after the total cap. Multiple NAICS
and PSC values produce union queries, intersecting the two filter dimensions;
queries share the total result and request budgets. In-run duplicate IDs are
suppressed. Pipeline `fetched` counts selected records, including rejected records;
metadata `records_received` counts rows in validated HTTP pages before deduplication
and final-page truncation; `duplicates_skipped` counts duplicates actually examined.
Raw received rows can therefore exceed the selected-record cap. These counters do
not claim the number of records available across all of SAM.

Source run metadata records filters, publication window, next page/query, caps,
coverage and successful search-page call count. Quota budgets apply to search-page
calls; retries add HTTP calls. A numeric universal daily quota is not asserted:
the official API page makes quotas role-dependent. Check the account's actual
allowance. The configured cap is not a guarantee against daily quota exhaustion.

Descriptions are commonly authenticated API references. Fetching 100 descriptions
could add 100 calls, consuming a limited quota. This milestone retains references
and flags missing scope, without fetching descriptions or documents. Title evidence
supports initial triage but cannot establish scope, eligibility or bid feasibility.
A high relevance score with no description is still incomplete evidence.

Timestamp offsets are preserved; floating federal response times are unknown rather
than assigned a guessed zone. Publication times without offsets retain calendar date
precision. Date-only federal deadlines are uncertain within one day of the date.
Current source types outrank original base types; awards, inactive notices, cancellation,
intent-to-award, presolicitation, special notices, RFIs and amendments cannot become
active bid actions solely from a title acronym or future deadline.

Federal set-asides map to explicit named qualification facts. Small-business status
is never assumed from QTB's size or an SBA designation. Even a configured `not_met`
fact needs notice-specific evidence of applicability, non-waivability and proposal
timing to establish a mandatory exclusion. Other eligibility checks remain human
review tasks, not invented requirement scores. All nontechnical criterion scores
and the comprehensive bid score remain null.

The prior milestone's recall issues (digitization, forecasting, reseller maintenance)
remain limitations. No speculative keyword expansion was made without new lead
review evidence. NAICS 541690 is valid scientific/technical consulting but Census
places computer consulting under 541512; it is omitted from the default target.
DA01/application labor and R617/electronic records are optional PSC examples; codes
remain editable and the default target leaves PSC/geography unrestricted for recall.

## Files created or modified

Created:

- `src/procurement_guru/connectors/sam_gov.py`: transport, normalization, classification,
  sanitization, production and source-shaped fixture connectors.
- `tests/test_sam.py`, `tests/fixtures/sam_sample.json`: offline federal/multi-source tests.
- `docs/milestone-3.md`: this development/evaluation report.

Modified:

- `config.py`, `profile.py`, `default_profile.toml`, `config/settings.example.toml`,
  `.env.example`: validated federal transport/discovery preferences and environment setup.
- `normalize.py`, `models.py`, `assessment.py`: federal types, source closure/timezone
  handling, set-aside evidence and staleness version.
- `db.py`: source statistics/latest-success queries only; no storage/schema changes.
- `cli.py`, `report.py`: federal ingestion/options, source-filtered reports and metadata.
- `README.md`, `docs/sources.md`: workflows, official research, limitations and troubleshooting.

## Automated and local workflow validation

**172 automated tests pass** (95 baseline + 77 new parameterized cases). All tests
are offline and require no actual API key. Coverage includes settings/validation,
request construction, fixed-size page indices, publication dates, empty/malformed
responses, retries/rate limits, credential-safe errors/payloads, partial imports,
code filtering/deduplication, status/classification, set-asides, missing scope/dates,
source isolation, review preservation, payload history, staleness, reports and CLI.
Existing migration, NYC and assessment tests remain passing. Source/test compilation
also succeeded. The final wheel was installed into a clean virtual environment with
`--no-index --no-deps`; an offline ingest → assess → report workflow passed from
`/tmp`, verifying the packaged profile and connector without the repository on the
import path.

The installed CLI was exercised against ignored `data/milestone-3-offline.sqlite3`:
five synthetic federal notices inserted; rerun inserted zero and reported five
unchanged. Four canonical fixtures coexisted, producing nine stored records and
nine observations. Assess/list/report/stats succeeded. Combined and SAM-specific
reports were written under ignored `data/milestone-3-reports/` with distinct filenames.
Separate integration tests exercise actual NYC and SAM adapters against one database,
including deliberately identical cross-source IDs and preserved reviewer notes.

These are software verification results, **not federal discovery results**. No actual
SAM opportunities, qualified bids, relevant primes or subcontracting leads have
been established. No agency was contacted and no proposal was drafted/submitted.

## Pending live discovery experiments — exact local procedure

Activate the installed environment, obtain a public API key in SAM Account Details,
and set it without putting the value in shell history:

```bash
source .venv/bin/activate
read -rsp 'SAM API key: ' SAM_API_KEY; echo
export SAM_API_KEY
procurement-guru sources
```

Check the account's request allowance first. The default ten-page budget is per
run, not per day. A dry run also consumes requests; it is optional before experiments.
Keep the two samples in separate, initially absent databases to preserve comparison:

```bash
# A: targeted NAICS/type preferences; optional NY place-of-performance restriction.
procurement-guru --db data/sam-targeted.sqlite3 ingest --source sam --targeted --state NY --days 30 --limit 200 --page-size 100
procurement-guru --db data/sam-targeted.sqlite3 assess --source sam
procurement-guru --db data/sam-targeted.sqlite3 report --source sam --output-dir data/experiments/targeted --limit 20
procurement-guru --db data/sam-targeted.sqlite3 stats

# B: independent broader publication sample without code/type/geographic filters.
procurement-guru --db data/sam-broad.sqlite3 ingest --source sam --broad --days 30 --limit 100 --page-size 100
procurement-guru --db data/sam-broad.sqlite3 assess --source sam
procurement-guru --db data/sam-broad.sqlite3 report --source sam --output-dir data/experiments/broad --limit 20
procurement-guru --db data/sam-broad.sqlite3 stats
```

A NY-only sample misses remote and missing-location opportunities. Remove `--state NY`
for a nationwide targeted sample if the local yield is low; record that change.
To explore a particular PSC instead, add `--psc DA01` or `--psc R617`, recognizing
that this intersects the NAICS search and consumes extra queries. Use the packaged
profile as a template for editable `ptypes`/`naics`/`psc`/`state`/`zip` preferences.
Do not label capped, shifted-page or error-interrupted samples complete. Query-order
bias can give the first NAICS most of a capped sample; inspect the stored filters
and coverage before drawing conclusions. Reruns preserve unique records but are
not new independent samples. No API ordering or representativeness guarantee is claimed.

Summarize current assessments without inferring suitability:

```bash
python - <<'PY'
from collections import Counter
from procurement_guru.assessment import BID_TYPES, MANUAL, DISQUALIFIED, stale
from procurement_guru.db import Database
from procurement_guru.profile import load_profile

profile = load_profile()
for name in ('targeted', 'broad'):
    with Database(f'data/sam-{name}.sqlite3') as db:
        rows = db.all('sam')
        current = []
        for row in rows:
            a = db.assessment(row['id'])
            if a and not stale(a, row, profile):
                current.append((row, a))
        stats = db.stats()
        counts = Counter(a['classification'] for _, a in current)
        print(name, 'unique:', len(rows), 'types:', dict(counts))
        print('active solicitations:', sum(a['classification'] in BID_TYPES and a['status']=='open' for _, a in current),
              'high relevance:', sum(a['relevance']=='HIGH RELEVANCE' for _, a in current),
              'manual review:', sum(a['eligibility']==MANUAL for _, a in current),
              'confirmed exclusions:', sum(a['eligibility']==DISQUALIFIED for _, a in current),
              'insufficient relevance evidence:', sum(a['relevance']=='INSUFFICIENT INFORMATION' for _, a in current),
              'missing descriptions:', sum(not r['description'] for r, _ in current))
        print('recent runs:', stats['recent_runs'])
        print('Small-team feasibility, qualified leads, subcontract suitability: require human review')
PY
```

Inspect approximately 25 notices across the two samples: ten high/moderate candidates,
five ambiguous/no-description records, five zero-signal records to investigate
misses, and five early-stage/award records. Adjust groups to available results.
Use `list --source sam --sort score --limit 30`, `list --relevance insufficient`,
`list --type sources_sought`, `list --type award`, then `show ID` with the respective
`--db` path. Open original primary links manually; do not infer terms from references.
Record per notice: genuine service niche, current status, deadline/zone, source
scope evidence, size/team demands, set-aside, registration/timing, vehicle/clearance,
company past performance, missing package requirements and a concrete next action.
Count potentially feasible small-business work and plausible subcontract niches only
after that review; retain unresolved cases as unknown. Record false positives and
possible false negatives separately. No qualified-bid label without supporting terms.

For a combined operational database, run each source independently:

```bash
procurement-guru ingest --source nyc --days 30 --limit 200
procurement-guru ingest --source sam --targeted --days 14 --limit 100
procurement-guru assess
procurement-guru report --limit 20
procurement-guru report --source sam --limit 10
procurement-guru list --source sam --min-score 60 --sort score
```

There is no all-sources batch command. Independent commands allow a failed source
to be retried without corrupting or blocking the other's successful records.

## Business usefulness and comparison with NYC

| Measure | Prior NYC sample (Milestone 2) | SAM targeted / broad |
| --- | --- | --- |
| Imported unique notices | 200, capped | Not measured: credentials unavailable |
| High technical relevance | 2 | Not measured |
| Relevant open solicitation candidates | 1, scope uncertain | Not measured |
| Manual-review assessments | 185 | Not measured |
| Deadline exclusions | 15 | Not measured |
| Insufficient relevance evidence | 54 | Not measured |
| Manual notice reviews | 25 purposeful examples | Pending 20–30 |
| Qualified QTB bids | None established | None established |

NYC observations above are from the previous documented evaluation, not a new live
run or a matched experiment. Its Facility Maintenance Information System RFP had
plausible software/reporting scope but possible enterprise-scale constraints; the
SNAP consulting award provided partner/demand intelligence. These are historical
review examples, not newly validated current leads.

Hypotheses to test: federal codes and publishing/set-aside metadata may improve
technical discovery and visibility into future demand; awardees may help identify
teaming partners. Federal restrictions may also make prime work less attainable.
Description references can be less useful for automatic scope screening than NYC's
inline descriptions. Neither richer metadata nor a high score demonstrates a
higher proportion of realistically winnable work. No federal conversion/yield estimate
or superiority claim is supported until both samples and human reviews exist.

## Known limitations and recommended next milestone

Live endpoint/schema/filter behavior, account quotas, actual pagination, public
UI links and all business results remain unverified locally. Official docs contain
older examples; representative live records must confirm these interpretations.
Published-date searches miss old amended notices; latest-version results do not
provide full change history; archived/cancelled coverage is incomplete. Code union
queries can be biased by the global cap. Description/package omissions prevent
comprehensive eligibility, scale, budget and past-performance assessment. Geographic
filters may hide remote work; no remote inference is made. Unsupported notice
families remain unknown. There is no automatic cross-source merging, resume guarantee,
review-editing CLI or comprehensive bid scoring. Historical assessments are replaced
and interrupted runs may remain running, as in Milestone 2.

Recommended next milestone: **complete the credentialed experiments and human lead
review before adding features**. Record viable technical niches, qualification gaps,
prime/subcontract path and time to a useful action. Only then choose whether bounded
description retrieval, cited requirement review or amendment awareness has the best
business return. No AI, attachment/PDF processing, other portal, dashboard, scheduler,
email, proposal automation or federal registration workflow is included here.
