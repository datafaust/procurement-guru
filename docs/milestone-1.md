# Milestone 1 development report

Completed: **2026-11-25**. Scope: foundational ingestion and CLI inspection.

## Repository assessment and scope decisions

The initial repository contained only the user-provided `AGENTS.md`, which was
read in full before implementation. There was no code, packaging, dependency
configuration, or existing data model to preserve. `AGENTS.md` was left unchanged.

The requested milestone limits assessments to future architecture and asks for
ingestion/inspection. Accordingly, the broader AGENTS.md P0 scoring/reporting
slice is deferred to the next milestone; this completion does not claim the full
P0 MVP. No architecture, operating-cost, or business-objective change was needed.

## Delivered behavior

- Installable Python 3.11+ package, isolated venv workflow, console command, module
  entry point, optional TOML configuration, environment overrides and diagnostics.
- SQLite versioned initialization, parameterized CRUD/upserts, source-specific
  stable identity keys, conservative fallback fingerprints and publication index.
- Normalized titles, agencies, identifiers, source links, descriptions, publication
  dates, deadlines, deadline precision, timezone assumptions and parsing warnings.
- Original source payload, UTC first/last/retrieval timestamps, and a changed-payload
  observation history. Separate review storage survives imports and updates.
- Connector protocol, canonical synthetic fixture adapter and verified NYC SODA
  adapter. The pipeline does not depend on source-specific field mappings.
- Bounded publication windows, ordered pagination, request timeout, bounded retries,
  429/Retry-After handling, page pacing, response size limits, malformed record
  isolation and source-run success/partial/failure accounting.
- Read-time open/closed/unknown calculation, date-only handling, and separation of
  awards/market research from bid actions. No inferred eligibility or budgets.
- CLI: `init-db`, `sources`, `ingest`, `list`, `show`, `stats`, plus non-writing dry
  runs, search and volume limits. JSON stdout, diagnostics stderr and documented
  exit codes.

## Files created

| Paths | Responsibility |
| --- | --- |
| `pyproject.toml`, `.gitignore`, `.env.example` | Packaging, dev dependency, generated/private file exclusions, environment names. |
| `README.md`, `config/settings.example.toml` | Installation, commands, configuration, semantics, limitations. |
| `docs/sources.md`, `docs/milestone-1.md` | Source verification, field mapping, policies, live results and this report. |
| `src/procurement_guru/__init__.py`, `__main__.py`, `cli.py` | Package and CLI entry points, inspection workflows. |
| `src/procurement_guru/config.py`, `models.py`, `normalize.py` | Validated settings, immutable canonical model, normalization and date/status handling. |
| `src/procurement_guru/db.py`, `pipeline.py` | Versioned SQLite persistence, record isolation, upserts and run accounting. |
| `src/procurement_guru/connectors/__init__.py`, `base.py`, `fixture.py`, `nyc_city_record.py` | Connector contract, offline adapter, live NYC adapter. |
| `tests/test_foundation.py`, `test_nyc.py`, `test_cli.py` | Offline automated validation. |
| `tests/fixtures/sample.json`, `nyc_sample.json` | Small synthetic canonical and source-shaped records. |

Local `.venv/`, clean-install validation environment, SQLite databases and live
validation payloads are gitignored. No credentials were written or committed.
No git commit was made.

## Architectural decisions and dependencies

Use the standard library (`argparse`, `urllib`, `sqlite3`, `tomllib`, `zoneinfo`,
`dataclasses`, `logging`) to minimize installation and maintenance costs. There are
**zero third-party runtime dependencies**. Pytest (`>=8,<10`) is the only direct
dev dependency, justified by the requested test framework; setuptools (`>=68`)
is the build backend.

Each source adapter maps source fields to a common immutable model. Generic
pipeline code persists each valid record independently, retaining earlier pages
if a later request fails. SQLite stores normalized columns for inspection and
keeps raw source evidence separately from human review data. Changed payloads
append observations; unchanged imports only refresh normalized fields and last
seen/retrieval times. This supports future analysis without implementing an
assessment framework now.

`PRAGMA user_version=1` establishes a migration boundary. Unknown schema versions
are refused. No ORM, cloud service or always-running process is introduced.
Cross-source matching is deferred; distinct source identities preserve provenance.

## Validation results

- **40 automated tests passed** on Python 3.12.3. Tests use fixtures/mocked HTTP,
  with no live network or credential dependency.
- Verified editable installation with dev dependencies and console invocation.
- Verified non-editable installation into a separate clean venv with no pytest or
  runtime dependency requirements, database initialization and fixture ingestion.
- Verified compilation of source modules and checked whitespace.
- Live NYC API validation succeeded without a token on 2026-11-25. The first capped
  import fetched/inserted 12 records over three pages. Exact rerun returned 12
  unchanged, zero inserted, zero updated, and no errors/rejections.
- A subsequent 25-record import inserted 13 more, retained 12 unchanged, and left
  25 opportunities/25 changed-payload observations. The sample included 16 awards,
  four RFPs, one bid and four conservatively unknown types.
- CLI listing/show/stats worked against real persisted notices. A real RFP's
  `due_date` normalized to a timezone-aware value with an assumption warning.
  Fetching its API fallback URL independently returned the matching source ID.
- Capped imports explicitly report incomplete-window metadata. None of the live
  records is presented as a qualified QTB lead.

See [sources.md](sources.md) for the endpoint, exact source mapping, policy links
and tested live notice. Runtime databases remain local under ignored `data/`.

## Example commands

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
procurement-guru init-db
procurement-guru sources
procurement-guru --db data/demo.sqlite3 ingest --fixture tests/fixtures/sample.json
procurement-guru ingest --source nyc --days 7 --limit 25 --page-size 10
procurement-guru list --search 'data' --limit 10
procurement-guru show 1
procurement-guru stats
procurement-guru ingest --source nyc --limit 5 --dry-run
pytest -q
```

## Limitations and next milestone

This milestone cannot rank opportunities or determine whether QTB can bid. It does
not parse documents, evaluate mandatory requirements, infer financial value, edit
reviews via CLI or generate a shortlist. Many source records lack document links;
API record links preserve evidence but are not solicitation packages. Floating
response timestamps require an explicitly disclosed NYC timezone assumption.

The publication lookback can miss older amended notices. Pagination is not a
snapshot, and the recorded offset is diagnostic rather than an automatic resume
contract. Rerun a bounded window after failures. Missing-ID identity changes may
produce a new record. Interrupted processes may leave runs marked `running`.
Detailed source limitations are in the README and source register.

Recommended next milestone: manually inspect a small sample, then implement a
verified QTB profile, transparent relevance/eligibility rules and a dated Markdown
shortlist separating actionable bids, unresolved requirements and partner
intelligence. Add the documented scoring and eligibility tests at that point.
After the first useful report, pause feature development and measure lead quality.
This next milestone was **not implemented** here.
