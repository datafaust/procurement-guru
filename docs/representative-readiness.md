# Representative Explorer and readiness verification

The production observations identified CPU-heavy duplicate derivation and a
five-second dashboard timeout. They did **not** identify the cause of the
intermittent opportunities HTTP 503. This change does not claim to resolve an
unidentified SQLite/filesystem error.

## Implementation and compatibility

- Explorer derives compact JSON once per selected opportunity per request. It
  reuses the derived facts across count/page and dashboard queries. The cache is
  only an instance dictionary; it contains no raw payloads or descriptions.
- Stored source, agency, text, review and date predicates precede derivation.
  Derived status, eligibility and freshness still use the existing rules and a
  fixed request time/profile. Sorting remains SQLite ordering, including nulls,
  deadline `julianday`, case-insensitive agencies and ID tie-breakers.
- One compact ordered ID result supplies totals and page boundaries. Raw fields
  are fetched only for the selected page or complete export. Full unfiltered
  score ordering still requires O(N) derivation; this is not a persistent cache.
- Read savepoints keep derivation and page fetch consistent across concurrent
  commits and nest inside the existing export snapshot. They write no main or
  temporary tables. Connection writes/external commits invalidate reused facts.
- No persistent schema, migration, assessment, review or state-contract change.
  Schema remains 3; read-only export tests still require zero SQL changes.
- Readiness retains image/mount/health, revision, schema, integrity, foreign-key
  and essential GET checks. Each HTTP request allows 15 seconds. A 180-second
  deadline bounds the whole invocation, including the 90-second startup-health
  window, Docker commands and SQL work. SQLite progress interruption and the
  outer subprocess deadline bound work that cannot use the HTTP timeout.
- Probe stdout is a validated fixed JSON protocol. It records fixed stages and
  route labels, elapsed seconds, HTTP status and failure categories. Exception
  strings, response bodies, SQL, argv and arbitrary subprocess output are omitted.
  An invalid/truncated success protocol cannot silently skip required checks.
- Deployment and recovery reasons/diagnostics remain separate, including after
  an unsuccessful explicit recovery. Application SQLite/filesystem 503 handlers
  log sanitized route patterns, SQLite error names/codes and errno for diagnosis.

## Workload and reproduction

`scripts/representative-workload.py` generates 10,000 synthetic opportunities:
36,739,402 payload bytes and 13,550,000 description bytes. There are 20 agencies,
two synthetic source names, varied dates and procurement types, current/stale/
missing assessments and human shortlist/partner decisions. Notices use example.org
URLs. No production records, credentials or contacts are used. The generator
refuses a nonempty opportunities database.

The frozen `tests/fixtures/explorer_baseline.py` comes from f24244b. Before/after
benchmarks run that Explorer and the candidate Explorer against the same synthetic
database, profile, request time, Python dependencies and container limits.
Measurements are single observations, not latency guarantees or load-test percentiles.
Dashboard benchmark measures metrics plus upcoming-query work; route timings also
include application setup, statistics/history and rendering.

```bash
# Existing approved local baseline build, never a production registry publication:
git archive 6ff1f40 | docker build --build-arg REVISION=6ff1f40ed0456b454baadfc678c9ce79c2a7cac1 -t procurement-guru:m6-baseline -
docker build --build-arg REVISION=1111111111111111111111111111111111111111 -t procurement-guru:m6-candidate .
uv run --locked --extra web --extra dev python scripts/smoke-deployment.py
uv run --locked --extra web --extra dev python scripts/smoke-deployment.py --resources proposed --performance-only
```

Both harness variants use random disposable projects/volumes, unpublished web
containers, a read-only root filesystem, UID/GID 10001, dropped capabilities,
no-new-privileges and 128 PIDs. Default web/trial limits match current production:
1 CPU, 512 MiB RAM and 64 MiB tmpfs. The proposed variant changes only those limits
to 2 CPUs, 1 GiB RAM and 256 MiB tmpfs. Guard/rehearsal helpers retain the production
implementation's separate mount/limit behavior. No host systemd units are changed.

## Measured results

Docker benchmark candidate, current production-equivalent limits (1 CPU / 512 MiB / 64 MiB):

| Explorer workload | Before wall seconds | After wall seconds | Before/after derivations |
| --- | ---: | ---: | ---: |
| Default list | 4.9359 | 2.4210 | 20,000 / 10,000 |
| Shortlist | 4.9169 | 0.0269 | 20,000 / 100 |
| Dashboard metrics + upcoming | 7.1467 | 2.0933 | 30,000 / 10,000 |
| Source + agency filter | 4.7663 | 0.1456 | 20,000 / 500 |

Default-list process CPU dropped from 3.9255 to 1.7897 seconds; dashboard query
CPU dropped from 5.8663 to 1.7823 seconds. List and dashboard wall time improved
by approximately 51% and 71%, respectively, without increasing resource limits.

Actual baseline/candidate HTTP readiness on the same 10,000-row workload:

| Route | Baseline seconds | Candidate seconds |
| --- | ---: | ---: |
| `/` | 7.694 | 2.402 |
| `/opportunities` | 4.755 | 2.038 |
| `/shortlist` | 4.737 | 0.046 |
| `/operations` | 0.016 | 0.017 |
| `/opportunities/<id>` | 0.027 | 0.028 |

All returned 200. This reproduces a dashboard duration beyond the old five-second
limit on synthetic data, without claiming recovery of the lost production stderr.
Health/revision, schema, integrity and foreign-key checks also passed.

Separate proposed-resource run (2 CPUs / 1 GiB / 256 MiB), same benchmark image:

| Explorer workload | Before seconds | After seconds |
| --- | ---: | ---: |
| Default list | 4.1551 | 1.6515 |
| Shortlist | 4.4380 | 0.0289 |
| Dashboard metrics + upcoming | 5.8000 | 1.7417 |
| Source + agency filter | 3.7678 | 0.1354 |

The proposed-resource run passed deployment and route readiness, including a
1.778-second candidate dashboard response. These are single observations on the
same workstation, not a controlled capacity study; the two disposable projects
ran concurrently. Each before/after pair used one container and its own database.
Docker inspection confirmed both sets of effective CPU, memory and tmpfs limits.
During current-limit candidate verification, memory peak was 155,967,488 bytes
(about 149 MiB), with zero memory-limit/OOM events. CPU quota throttling was visible.

Focused offline regressions: **210 passed** in 85.13 seconds. They cover the frozen
reference's filtering, sorts, page boundaries, complete exports, eligibility and
freshness semantics, read-only behavior, concurrent commits, protocol validation,
SQLite/HTTP/timeout/integrity categories, malformed imported JSON and secret-output suppression. Existing
web/export/discovery and deployment tests are included; the whole unrelated suite
was not rerun.

The full current-limit Docker harness exercises successful deployment, injected
real HTTP-error rollback with a preserved committed write, schema-changing
candidate rejection, failed-startup rollback and explicit recovery after an
interrupted replacement with no original web container. It asserts 10,000
opportunities, schema 3, human review state/notes and preservation-table values
through these scenarios. The proposed-resource run uses `--performance-only`.
A final targeted image check also verifies a valid list route and sanitized 503s
for both invalid JSON and a wrong JSON container type under current resource
limits. Moving derivation out of SQLite UDFs retains their former safe error
boundary.

All temporary containers and volumes are removed by the harness's `finally` block.

Example real injected HTTP failure, reduced to the relevant sanitized fields:

```json
{"stage":"readiness.route","error_category":"http_error","route":"/opportunities","http_status":404,"exit_code":1}
```

Full diagnostics also contain elapsed seconds and the checks completed before the
failure. Unit tests separately exercise HTTP timeouts, SQLite names/codes,
integrity failure, startup exit and deadline exhaustion without printing secrets.

## Resource decision

The installed/base Compose resource limits remain unchanged. The candidate passes
with current limits; no production memory exhaustion was observed. A second CPU
can provide quota headroom for concurrent activity, but it does not make the
single-threaded Python derivation parallel. Larger RAM/tmpfs allowances may provide
concurrency/temporary-storage headroom; neither is an established fix for the
unexplained production 503.

`deploy/production/compose.web-resources.example.yaml` is a separate, optional,
web-only proposal. It is **not** loaded automatically. Its tmpfs uses `!override`
to replace rather than append the existing mount. A Compose-rendering regression
checks that nightly limits remain unchanged. An owner would need to review and
merge the web keys into the installed override, preserving the nightly command.
Do not introduce an ad hoc fourth production file that the deployment utility
would fail to validate or snapshot.

## Remaining limits

- Synthetic data matches record count and text volume, not every production data
  distribution, malformed source field or concurrency pattern.
- Tests do not establish the historical HTTP 503 cause. New structured logs make
  a future caught SQLite error actionable without exposing SQL or secrets.
- Docker harness scheduler/admission/ownership are simulated. Installed root
  permissions, systemd, GHCR pulls, production Compose overrides and Tailscale are
  not end-to-end acceptance-tested here. Existing real Compose preflight tests
  and permission/admission unit checks remain separate.
- No production access, deployment, merge or registry publication occurred.


## Changed files

| File | Purpose |
| --- | --- |
| `src/procurement_guru/explorer.py` | Compact request facts, early stored predicates, consistent read snapshot and page fetch |
| `src/procurement_guru/web.py` | Sanitized caught SQLite/filesystem error diagnostics |
| `scripts/deploy-production.py` | Bounded readiness protocol, command stages and separate deployment/recovery diagnostics |
| `scripts/smoke-deployment.py` | Representative limited-container deployment/recovery verification |
| `scripts/representative-workload.py` | Synthetic generator and reproducible before/after benchmark |
| `tests/fixtures/explorer_baseline.py` | Frozen pre-change semantic/performance reference |
| `tests/test_explorer_scale.py` | Filter/sort/freshness/export/read-only/concurrent-commit equivalence |
| `tests/test_deployment.py` | Failure categories, protocol validation, reason preservation and resource merge checks |
| `tests/test_web.py` | Safe SQLite/filesystem logging regression |
| `deploy/production/compose.web-resources.example.yaml` | Separate optional web resource proposal; not auto-installed |
| `docs/production-deployment.md` | Updated readiness/diagnostics and reproduction contract |
| `docs/representative-readiness.md` | Findings, measurements, validation and limitations |
