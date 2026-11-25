# Milestone 4 development report

Implemented **2026-11-25**: optional localhost browsing and manual review for QTB.
The CLI and existing source/assessment rules remain available independently of Flask.

## Assessment and implementation plan

Read AGENTS.md in full, README, Milestones 1–3 and the source register. Inspected
schema/migrations, persistence, settings/profile, CLI, normalization, source adapters,
assessment and report modules, fixtures and existing tests. Baseline: **172 passing
tests** in `.venv`; system `python` is absent and system `python3` has no pytest.
Existing project files were untracked on arrival. No commit, reset or cleanup was
performed. The existing 200-record NYC database was available.

Existing architecture uses standard-library Python, SQLite schema v2, one current
assessment per record and a separate `reviews` table (`state`, `notes`, `next_action`).
That separation already protects human decisions during imports/reassessment.
No replacement persistence layer or schema migration was warranted.

Plan executed incrementally: add browsing queries and the explorer/detail pages;
add protected human review and shortlist; add dashboard/source history; test offline,
validate on a copy of existing NYC data and in a real browser; verify packaging and
write operating documentation. Acquisition/assessment remain terminal operations.

## Delivered features

- Optional `procurement-guru [global options] web [--port PORT]` startup. Fixed
  `127.0.0.1` binding, debug/reloader disabled, consistent config/profile precedence,
  absolute database path on every page, missing-extra and missing/incompatible
  database errors. Startup validates SQLite version and JSON support.
- **Dashboard** with linked counts: stored records, active solicitations, expired
  response deadlines, unknown deadlines, current high relevance, unassessed, stale,
  current manual eligibility review, current confirmed disqualifications and human
  shortlist/pursue. Also source counts/latest attempts/successes and upcoming response
  deadlines within 14 days. Zero versus unavailable assessment findings is explained.
- **Opportunity explorer** with server-side filtering/counting/sorting/pagination.
  Title/description substring search; source, agency substring, type, minimum score,
  category, service area, eligibility, notice/deadline status, review state, freshness
  and inclusive source-local date bounds. Sort by score/publication/deadline/agency/
  last seen. Default 25 records, maximum 100. Filters survive pagination, detail
  links, review-save redirects and back links. Empty states/reset are available.
- **Details** retain source IDs, solicitation references, classification, dates and
  precision/timezones, description, parsing warnings and retrieval provenance.
  Technical score arithmetic, positive/negative matches, matched services,
  classification explanation, preliminary eligibility, linked evidence, concerns,
  exclusions, missing information and next action are visible. Stale findings are
  explicitly historical; missing assessments remain unavailable.
- **Federal metadata** shows NAICS, PSC, set-aside, performance location, publishing
  hierarchy, source activity/types/modification, description references and attachment
  references. Nothing is downloaded; missing facts are not negative findings.
- **Manual review** saves state, notes and next action in the existing table, separate
  from automated eligibility. Primary states: new, investigating, shortlisted, pursue,
  seek_subcontracting, skip. Legacy reviewing/submitted/won/lost remain supported.
  Notes limited to 10,000 characters; next action to 1,000. Saves redirect to prevent
  form resubmission. Decisions survive source changes, imports, reassessments, profile
  changes and restarts. They never submit a bid or certify eligibility.
- **Shortlist** reads explicit human shortlisted/pursue selections, with separate
  subcontracting investigation filter, notes/actions, current scores and eligibility
  caveats. Default earliest deadline; score sorting available. Expired/stale human
  selections remain visible with caveats. Automated high relevance remains separate
  in the explorer/dashboard and existing Markdown suggestion reports.
- **Sources** shows implemented/configured sources and observed source namespaces,
  API-key presence only, counts, latest success/attempt, paginated history (10 runs),
  failure/partial/rejection details, window/checkpoint metadata and known limitations.
  Includes CLI commands for refresh/assessment/reporting. No browser jobs or locks
  beyond existing short SQLite transactions are needed.
- Responsive, locally packaged CSS and Jinja templates, readable status badges,
  semantic form labels and navigation. No JavaScript, CDN or chart dependency.

## Architecture, dependencies and persistence

`explorer.py` is the query/service layer. It registers a request-local SQLite function
that calls existing `classify`, `status` and `stale` rules using a consistent request
clock. SQLite handles predicates, counts, ordering and LIMIT/OFFSET; only a page of
rows is sent to the browser. Derived classification/status do not depend on whether
an old assessment is current. Score/relevance/service/eligibility filters use current
assessments only; unavailable scores sort last. Details can show historical findings
with a warning. No assessment is silently written during browsing.

The service uses SQLite JSON functions and materialized CTEs (SQLite **3.35+**, JSON
support required). Requests scan/materialize derived facts on the server. This is
appropriate for the current small local database, not a claim of large-corpus query
performance. There is no browser-wide preload, ORM, cache invalidation framework,
background service, or duplicated business scoring in routes/templates.

`web.py` is an optional Flask factory with request-scoped database connections,
profile loading, validation, routes and rendering. Flask is imported lazily from
the CLI web branch, keeping ordinary CLI use dependency-free. Profile files are
re-read per request so changes become stale immediately.

**New direct optional runtime dependency:** `Flask>=3.1,<4` in `[web]`. Flask brings
Jinja2, Werkzeug, MarkupSafe, itsdangerous, Click and Blinker. Tested Flask **3.1.3**
and Werkzeug **3.1.9**, Python **3.12.3**. Existing pytest/setuptools declarations
are unchanged. A temporary local Playwright installation and installed Google Chrome
were used for browser verification; neither is an application/test dependency.
Security behavior follows the [Flask security documentation](https://flask.palletsprojects.com/en/stable/web-security/).

**Database remains schema v2.** No migration or data rewrite was added. The existing
v1→v2 migration remains supported and tested through web startup. Review writes use
parameterized SQL/upsert in `Database.save_review`; imports/assessment writes remain
unchanged. There is one current review, with last save winning, no revision history.
Existing Markdown reporting is preserved rather than repurposed as a UI data store.

## Files created or modified

Created:

- `src/procurement_guru/explorer.py`: browsing queries, metrics, filter validation,
  derived presentation facts and source history.
- `src/procurement_guru/web.py`: optional factory, routes, protected forms, safe links,
  response headers and redacted rendering.
- `src/procurement_guru/templates/`: `base.html`, `macros.html`, `dashboard.html`,
  `opportunities.html`, `opportunity.html`, `sources.html`, `error.html`.
- `src/procurement_guru/static/app.css`: responsive local stylesheet.
- `tests/test_web.py`: offline web/service/CLI/persistence/security tests.
- `docs/milestone-4.md`: this report.

Modified: `db.py` (review status vocabulary/save method), `cli.py` (lazy web command),
`pyproject.toml` (optional extra and packaged assets), `README.md` (installation,
operation, semantics, workflow, security, troubleshooting).

AGENTS.md remains unchanged: its initial MVP restrictions are historical scope;
this requested milestone adds the optional interface after that baseline. No source
connector, endpoint, live-validation claim or source-register entry changed. Generated
validation databases, screenshots, wheels, scripts and environments remain gitignored
under `data/`. No credentials or live raw records were added to repository files.

## Automated and installation validation

**227 tests pass: 172 baseline + 55 new offline web cases.** No test requires live
procurement APIs or credentials. New coverage includes startup/schema/SQLite checks,
all page routes and local assets, dashboard metrics, filters and combinations,
sorting/pagination, missing metadata, stale findings, details, human updates and
shortlist partitions, restart persistence, preservation across source/profile/assessment
changes, source readiness/history/errors, redaction, unsafe text/links, CSRF/Origin/Host
validation, request limits, invalid inputs, database removal and CLI compatibility.

Compilation and whitespace validation completed. Built a non-editable wheel and
installed it into a clean venv, running from `/tmp`:

1. With **no Flask/dependencies**, database init → fixture import → assess → list
   succeeded. The web command failed clearly with the optional-extra installation
   instruction; core commands continued to work.
2. Installing the wheel's `[web]` extra made dashboard, explorer, details, shortlist,
   sources and packaged CSS work outside the checkout. This verifies installed
   templates/assets rather than relying on editable source lookup.

## Real-data and browser validation

Used SQLite backup from a read-only connection to copy `data/milestone-2.sqlite3`
to ignored `data/milestone-4-validation.sqlite3`: **200 opportunities and 200 reviews**.
Only the copy was reassessed or edited. The original file's SHA-256 was unchanged
at the end. No live ingestion was necessary and no stored user data was destroyed.

Launched the actual CLI server on `127.0.0.1:5054` and used Google Chrome through
Playwright to verify:

1. Dashboard renders the 200-record database.
2. Explorer browses records; technical score ≥65 yields two current notices.
3. The Facility Maintenance Information System detail shows technical arithmetic,
   matched terms, manual eligibility review and missing information. The other
   high-score record is an **award**, clearly labeled partner intelligence/closed.
4. The official NYC API record link opens in a separate tab and returns JSON. This
   remains a primary record link, not a verified complete solicitation package.
5. Reviewer notes/next action save with a **Shortlisted** decision; success is shown
   and the entry appears on the shortlist with its notes.
6. A fresh server process retains the decision and notes; the shortlist retrieves it.
7. Sources displays ingestion/readiness limitations; desktop and 390px mobile layouts
   render with no page overflow or browser script errors. Table scrolling is local.

Browser testing caught an interaction between an initial no-referrer policy and
Chrome's `Origin: null` on form POSTs. The final `same-origin` referrer policy preserves
same-origin form Origin validation while suppressing referrers to external sites;
external links also use `noreferrer`. The full save/restart workflow then passed.
Local screenshots and validation summaries are under ignored `data/milestone-4-*`.

These are UI/persistence checks, **not a new qualification of procurement leads**.
The sample remains capped historical source data. No live federal records or federal
findings are claimed. SAM API credentials were unavailable; synthetic SAM fixtures
validate federal metadata display and key-readiness/redaction behavior only.
Authenticated SAM validation remains pending.

## Operation and reviewer workflow

```bash
source .venv/bin/activate
python -m pip install -e '.[web,dev]'
procurement-guru --db data/procurement.sqlite3 init-db
procurement-guru --db data/procurement.sqlite3 web
# Or browse the existing NYC database on a different port:
procurement-guru --db data/milestone-2.sqlite3 web --port 5001
```

Visit `http://127.0.0.1:5000` (or chosen port). Pages: `/` Dashboard,
`/opportunities` Explorer, `/opportunities/ID` Detail/review, `/shortlist`, `/sources`.
Use global `--profile`/`--config` before `web` when needed. Data acquisition remains:

```bash
procurement-guru --db data/procurement.sqlite3 ingest --source nyc --days 30 --limit 200
procurement-guru --db data/procurement.sqlite3 assess
```

Browse/filter → open a notice → read explanations/caveats → inspect official terms →
save notes/next action → choose Investigating, Shortlisted, Pursue or Seek subcontracting
as appropriate → revisit the shortlist. Human selection does not override eligibility
findings. Refresh assessments with the same profile after ingestion or a new UTC day.

## Security and known limitations

Local single-user use only, fixed localhost binding, no authentication/public exposure.
Debug is disabled. Jinja autoescaping, HTTP(S)-only safe external links, credential
redaction/credential-link refusal, strict Host validation, CSRF tokens with
constant-time comparison, Origin checks, strict SameSite/HttpOnly session cookies,
request/text/filter bounds, parameterized SQL, no-store responses, CSP and anti-framing
headers protect the local browsing/review workflow. No arbitrary file inputs,
automatic content download/execution, agency communication or browser job execution.
The ephemeral signing secret invalidates forms after restart; reload before saving.
Network/public deployment would require additional security and is out of scope.

Remaining limitations: no browser ingestion/assessment jobs; no multi-user conflict
resolution/review audit trail; bounded substring search rather than a full-text engine;
server scans for derived facts; current assessments replace prior ones; conservative
daily staleness; existing source gaps in amendments/cancellation/scope/attachments;
SAM authenticated live validation pending. Technical relevance is not a comprehensive
bid/no-bid score, and human shortlisting cannot establish contractual eligibility.
No AI, document analysis, proposals, new connector, auth, deployment, scheduler,
notifications or next-milestone implementation was added.

## Recommended next milestone

Pause feature work and use this interface to review 20–30 real notices. Record
current/eligible/technically relevant leads, plausible prime/subcontract paths and
concrete next actions. Complete a bounded authenticated SAM experiment if credentials
become available. Select the next change from observed review friction and lead yield
(e.g. cited mandatory-requirement review or amendment awareness), not feature novelty.
