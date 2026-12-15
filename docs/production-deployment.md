# Owner-run production deployment (PG-M6.1)

This engine supports **schema-preserving standard releases only**. It never restores
a database, deletes a production volume, builds production images, runs ingestion
for readiness, or changes GitHub settings. Installation/deployment belongs to the
owner; development agents have no production access.

## Admission and compatibility policy

`deploy --image IMAGE --revision REVISION` authorizes exactly that immutable digest
and full source SHA, including automatic recovery to the recorded previous image.
Only `ghcr.io/datafaust/procurement-guru@sha256:<64 lowercase hex>` is accepted.
The pulled image's OCI source/revision labels must match. Tags, another repository,
unknown revisions and local builds are rejected by the production utility.

Both images must declare the reviewed state contract
`com.queenstechbros.procurement-guru.state-contract=schema3-standard-v1` and maintenance
support `com.queenstechbros.procurement-guru.maintenance=1`. The sole legacy previous
image exception is digest `5d23648cdc0d2e353a2d71229057867e994f9f845c7f6103f6ef657e591be49a`,
revision `6ff1f40ed0456b454baadfc678c9ce79c2a7cac1`, with the expected OCI source label.
It is allowed as the recorded rollback image, not a newly selected candidate.

The contract asserts backward-compatible persisted fields, meanings, JSON formats,
review states, quota reservations, operation history and report/state layout. A
release reviewer must confirm the previous application can read and continue using
all data the candidate can write. **A schema number or successful startup alone is
insufficient.** A label is a reviewed release assertion, not a cryptographic proof
or an automated proof of semantic compatibility. Owner authorization trusts that
assertion for the specified digest. If a change cannot make it, remove/change the
contract label and use a separately designed, owner-reviewed migration procedure.
Do not leave the label unchanged on incompatible releases.

An isolated backup copy is initialized using the candidate's real `create_app()`.
The declared supported schema, `user_version`, complete `sqlite_schema` manifest,
integrity and foreign keys must remain valid at schema 3. No production state volume
is mounted in that rehearsal. This milestone supplies no migration/downgrade engine.

## Transaction and writer exclusion

The root utility takes an exclusive host flock. The installed nightly launcher takes
a shared flock for the entire Docker job, so active nightly ingestion defers
deployment (exit 75). A persistent gate blocks new scheduled starts and web POSTs.
The timer is stopped without disabling it; an active nightly service is never stopped.

A disposable helper using the previous image takes the existing
`/app/data/procurement.sqlite3.operations.lock` with a bounded wait. It holds that
same persistent inode before web shutdown, preventing even the legacy web from
starting another background job. Busy background work is left running and deployment
aborts. Web review requests drain through the existing graceful shutdown. Never
delete the operation lock file, run manual writer containers, scale web, or edit
configuration while a deployment/recovery is in progress.

With web stopped, SQLite's backup API creates a consistent snapshot. The utility
streams it into a private host file, independently checks integrity/foreign keys/
schema and records SHA-256. Configuration and release selector snapshots are private;
they can contain credentials and must never be committed or attached to tickets.

After rehearsal, the selected digest is atomically updated. The operation lock is
released so application startup recovery can run. A temporary Compose web container
has **no published ports**. Its image, revision, health, volume, integrity, schema
and GET routes are checked before replacing the public web container. Final checks
repeat against the actual web container. `/reports` is intentionally excluded due
to its documented baseline 503. No synthetic writes or live ingestion are performed.

The legacy image ignores maintenance. Bootstrap therefore relies on the operation
lock, stopping the original web, and unpublished trial containers, not on legacy
marker support. On rollback, the legacy image is validated against **current** data
before public activation. Public activation reopens legacy traffic: the short final
readiness/scheduler check window cannot make that old image honor a new HTTP gate.
No destructive database operation occurs in this window. Any committed writes are
retained. If recovery fails, the engine attempts bounded draining and shutdown;
it will not kill active background work to obtain a maintenance outage. The result
remains `recovery_required` if safe recovery cannot be established.

The scheduler's original enabled/masked and active/inactive states are preserved.
The engine does not enable, disable or unmask units. External state/configuration
changes cause recovery to stop for owner investigation. Timer restoration happens
under the gate/host lock; a persistent catch-up during that interval may be skipped
by the unit condition. There is no automatic ingestion retry or quota renewal.

## Installation proposal — owner only, not executed by development agents

Prerequisites: Ubuntu system Python 3.11+, Docker Engine/Compose plugin, local
`pg-production_state` volume, named project `pg-production`, loopback port 5000,
existing healthy web and owner registry access if GHCR is private. The root-run
utility uses root's default Docker context/config; it ignores caller environment
overrides. Confirm that context refers to the intended local daemon. Root and
Docker administrators remain trusted.

1. Record the current timer active/enabled state. Stop **only the timer**, then wait
   for the nightly service and `pg-production-nightly-job` container to finish.
   Do not stop the service: its existing `ExecStopPost` forcibly removes that job.
2. Review the implementation from this branch. Install it as a regular root-owned
   executable `/usr/local/libexec/procurement-guru-deploy`, mode 0755. Its shebang
   uses `/usr/bin/python3`, and it needs no Python packages on the host.
3. Protect `/srv/procurement-guru` and its ancestors against non-root writes.
   Preserve the supplied base Compose as `/srv/procurement-guru/compose.yaml` and
   the supplied nightly command override as `compose.override.yaml`. Both must
   be root-owned and non-group/world-writable. The override must retain
   `/run/config/nightly-settings.toml` and `/app/data/reports` arguments.
4. Create `/srv/procurement-guru/deployment` and its `transactions` subdirectory as
   root-owned mode 0700. Create `deployment/gate` as root-owned mode 0755.
   Install [compose.deployment.yaml](../deploy/production/compose.deployment.yaml)
   at `deployment/compose.deployment.yaml`, root-owned mode 0600. Do not replace
   existing containers during installation.
5. Keep configuration under `/srv/procurement-guru/config` owned by root, group
   10001, directory mode 0750 and files 0640. All descendants must be root-owned,
   non-group/world-writable regular files/directories with no symlinks. Preserve
   existing credentials and settings. The utility snapshots them privately.
6. Create root-owned mode 0600 `deployment/release.env`, with exactly these three
   lines (no shell expansion):

   ```dotenv
   PROCUREMENT_GURU_IMAGE=ghcr.io/datafaust/procurement-guru@sha256:5d23648cdc0d2e353a2d71229057867e994f9f845c7f6103f6ef657e591be49a
   PROCUREMENT_GURU_CONFIG_DIR=/srv/procurement-guru/config
   PROCUREMENT_GURU_PORT=5000
   ```

7. Install [nightly-deployment.conf](../deploy/production/nightly-deployment.conf)
   at `/etc/systemd/system/procurement-guru-nightly.service.d/deployment.conf`,
   root-owned mode 0644; protect that directory and all ancestors too. Retain the
   existing six-hour timeout, named-container cleanup and timer definition. Run
   `sudo systemctl daemon-reload`. Verify `systemctl cat`/`show` reflects the
   condition and new ExecStart. Do not run the service as an installation test.
8. Restore the timer's recorded state. Starting a persistent timer can trigger real
   catch-up ingestion; the owner chooses installation timing accordingly.
9. Run `sudo /usr/local/libexec/procurement-guru-deploy status`. It should report
   `idle` and maintenance false. Publish an approved image with the contract labels
   through existing CI before attempting the first deployment.

Production execution commands (owner supplies the approved digest and full SHA):

```bash
sudo /usr/local/libexec/procurement-guru-deploy deploy --image ghcr.io/datafaust/procurement-guru@sha256:<digest> --revision <full-sha>
sudo /usr/local/libexec/procurement-guru-deploy status
sudo /usr/local/libexec/procurement-guru-deploy recover
```

`--wait 1..600` controls the background-job drain interval; default 60 seconds.
Each Docker/systemd command has a timeout; image pull is bounded at ten minutes.
Each readiness invocation has a 180-second overall deadline, including a
90-second startup-health window, SQL validation and 15-second per-HTTP-request limits. This is a
synchronous owner invocation, not a permanent service. A future trusted trigger
can use the same interface without GitHub or production credentials in this milestone.

All production Compose operations must now use the explicit release environment,
project and three files used by the utility. Existing `.env` selectors are not
updated. Avoid ad hoc `docker compose up` using a stale `.env`, and never use
`down --volumes`. The nightly wrapper always uses the explicit release selector.

## Results, interruption and recovery

Commands emit one JSON result with allowlisted reasons, no raw subprocess output,
secrets, rendered configuration or database contents. Nightly output is suppressed;
its detailed ingestion history remains in the existing application database.

Preflight renders Compose with the `jobs` profile to validate both services; it does
not enable that profile globally for runtime commands. Preflight failures additionally
report `stage` (for example, `preflight.compose.services.nightly`) and an allowlisted
`error_category` such as `missing_field`, `invalid_json`, `command_failure` or
`validation_failed`. Raw exception messages, missing-key values, paths and subprocess
output are omitted. Operational subprocess failures also identify a fixed command
stage (for example `docker.compose.run`), exit code and elapsed time without argv
or stdout/stderr. Readiness uses a validated JSON protocol with fixed route labels,
HTTP status, elapsed seconds and distinct timeout, HTTP, startup, schema/integrity
and SQLite failure categories. `/opportunities/<id>` is a literal sanitized label.
The journal and result keep `deployment_reason`/`deployment_diagnostics` separate
from `recovery_reason`/`recovery_diagnostics`; successful checks are retained under
`readiness`. In journals, the existing `reason` field remains the original
deployment reason. Application storage errors log fixed route patterns, SQLite
names/codes or filesystem errno, never exception text, SQL or request parameters. Existing validation reasons and exit codes are preserved;
unexpected preflight errors use `preflight_failed` with exit 4. Recovery retains these
diagnostics in its result and private transaction journal if preflight fails there.

| Exit | Meaning |
|---|---|
| 0 | Deployment succeeded; or status succeeded |
| 1 | Operational command failure before a transaction was established |
| 2 | Invalid input, unsafe installation or unestablished compatibility |
| 3 | Deployment aborted/recovered, previous image validated and scheduler restored |
| 4 | Owner inspection/explicit interrupted-transaction recovery required |
| 75 | Deployment/nightly/background work busy; defer rather than interrupt |

The `nightly` internal subcommand returns the existing nightly exit code, including
3 for partial ingestion; it is reserved for the installed unit.

`deployment/transaction.json` is the atomic current journal; every transaction also
retains private configuration snapshots, backup and journal under `transactions/<id>`.
Journal/file and directory updates are fsynced. TERM/INT initiate recovery when
possible. KILL, power loss, daemon failure or a second interruption may leave a
nonterminal journal/marker. The scheduler wrapper refuses to run until explicit
`recover` completes; marker-aware web rejects mutations across restart/reboot.
`status` reads the atomic journal without waiting for an active deployment lock.

`recover` reconciles temporary containers, obtains writer exclusion and attempts the
recorded previous image against the **current** database. It checks the recorded
configuration hashes first. It never overwrites configuration snapshots or restores
a backup. If integrity/compatibility is uncertain, maintenance stays active and
exit 4 identifies the need for owner intervention. Do not delete the marker/journal
to bypass recovery. Preserve current state and the transaction directory before any
separately authorized manual database recovery; explicitly assess lost writes first.

After a completed release, selecting an older contract-compatible release through
`deploy` is a new owner-authorized deployment. The legacy baseline exception is
reserved for automatic/interrupted recovery to its recorded previous image.

### Existing manually restarted transaction — owner recovery runbook

For transaction `7a46e3492f0d477daf6659963ef2cfff`, the reported manual restart
does not complete the journal. No production state has been inspected by the
release reviewer. The supported reconciliation is the updated utility's `recover`
command, using the recorded previous image and **current database**, followed by
verification of a terminal journal. Do this before attempting another deployment.
The journal format from 3655e5d/f24244b is supported; missing readiness/diagnostic
fields are optional and are populated during recovery. Historical failure reasons
remain historical evidence, even after a successful recovery.

1. Privately record `status`, the current journal's ID/phase, recorded previous
   image/revision, scheduler state and configuration hashes. Confirm the ID above,
   a nonterminal phase, and the expected original running image. Preserve the
   marker, current journal, transaction directory and verified original backup.
   Do not publish configuration snapshots or raw journal contents.
2. Verify the actual scheduler state before changing it: inspect
   `systemctl cat procurement-guru-nightly.service` and `systemctl show` for its
   `ExecStart`/`ActiveState`, and the timer's `ActiveState`/`UnitFileState`.
   Inspect whether `deployment.conf` is active or was renamed/removed to restore
   the original launcher. Record these observations privately. Stop only
   `procurement-guru-nightly.timer`; let any running nightly service and
   `pg-production-nightly-job` container finish. Prevent manual service starts
   during recovery. Do not stop the service or forcibly remove its job container.
3. Replace only `scripts/deploy-production.py` at
   `/usr/local/libexec/procurement-guru-deploy` (regular root-owned file, 0755).
   If the drop-in was disabled, restore the unchanged
   `deploy/production/nightly-deployment.conf` at
   `/etc/systemd/system/procurement-guru-nightly.service.d/deployment.conf`
   (root-owned, 0644), preserving its protected ancestors. Remove any duplicate
   local disabling override only after owner inspection. Run
   `sudo systemctl daemon-reload` and verify the effective condition and
   `/usr/local/libexec/procurement-guru-deploy nightly` ExecStart. Do not start
   the nightly service as a test. A missing launcher causes recovery preflight
   to fail; recovery failure handling can drain and stop web, so resolve this
   prerequisite first.
4. Keep installed `compose.yaml`, `compose.override.yaml`,
   `deployment/compose.deployment.yaml`, configuration, and resource limits
   unchanged. Compare them privately against journal hashes. Keep both recorded
   images locally available with matching identities/contract labels. The updated
   utility checks the candidate metadata too when `touched` is true. Reconcile
   any changed timer enablement with the recorded state through explicit owner
   investigation; the utility does not enable/disable/unmask units. Do not edit
   journal hashes or scheduler fields to bypass checks.
5. Arrange a maintenance window with no manual writers or configuration edits.
   Preserve a separate, consistent backup of **current** state under writer
   exclusion using SQLite's backup API or an equivalent WAL-safe procedure if
   additional recovery protection is needed. A plain copy of a live SQLite file
   is insufficient. Retain the original verified backup as evidence; neither
   backup is restored by this procedure.
6. Run `sudo /usr/local/libexec/procurement-guru-deploy recover`. It takes the host
   lock, reinstates the gate, stops the timer, obtains the existing operation
   lock, drains web, selects the recorded previous image, validates it in an
   unpublished trial against current data, activates it and repeats readiness.
   It then restores the journal's recorded timer state and clears maintenance.
   This may restart the original image even though it is already serving.
7. Expect exit **3**, `phase=rolled_back` when `touched=true` (or `aborted` for
   an untouched transaction), and the same transaction ID. Check `status` for
   that terminal phase and maintenance false. Privately verify image/revision,
   application health/read routes, important post-restart writes, and timer
   active/enabled state against the recorded journal. Verify the deployment-aware
   launcher remains effective. Timer restoration can skip a persistent catch-up
   under the gate; arrange any ingestion catch-up separately. Retain the completed
   journal and backups. Exit **4** / `recovery_required` is a stop for investigation;
   retain all evidence and use sanitized diagnostics. Do not remove the marker or
   journal, restore the old backup, or attempt a new deployment to clear it.

The application correction is delivered later through an approved immutable image,
not by copying Python modules onto production. No Compose/resource replacement is
required for this corrective release. The optional web resource example is not
part of installation. Recovery of the old transaction does not require deploying
the corrected application first.

Backups have no automatic pruning. The owner must monitor free space and establish
a protected retention/off-host backup policy. These local transaction backups do
not protect against host/disk loss. The root-only current journal and private
configuration files should not be shared as diagnostic attachments.

## Disposable verification

Offline tests:

```bash
uv run --locked --extra web --extra dev pytest -q
```

Local Docker smoke (no host systemd changes, registry publication or ingestion):

```bash
git archive 6ff1f40 | docker build --build-arg REVISION=6ff1f40ed0456b454baadfc678c9ce79c2a7cac1 -t procurement-guru:m6-baseline -
docker build --build-arg REVISION=1111111111111111111111111111111111111111 -t procurement-guru:m6-candidate .
python3 scripts/smoke-deployment.py
```

The harness uses random `pg-deploy-smoke-*` projects, 10,000 synthetic opportunities
by default (about 36.7 MB payloads / 13.6 MB descriptions),
unpublished web containers, real backups/rehearsal/readiness and legacy rollback.
It maps authorized test identities to local images and simulates scheduler state;
production permission checks and GHCR admission are covered separately by unit
tests. Web/trial resource limits match current production: 1 CPU, 512 MiB RAM,
64 MiB tmpfs, 128 PIDs and a read-only root filesystem. Use `--resources proposed`
to evaluate 2 CPUs, 1 GiB RAM and 256 MiB tmpfs separately. The synthetic Compose
still omits published ports and real systemd/root-installation checks. It removes only its own temporary containers/volume. Real systemd integration,
root installation, registry pulls and Tailscale behavior still require owner-run
acceptance on the intended host; no production execution is claimed here.

Original f24244b implementation verification on 2026-12-15: **666 offline tests passed**. The disposable Docker
harness passed legacy bootstrap/deployment, readiness-failure rollback preserving a
committed candidate write, schema-changing candidate rejection, and failed-startup
rollback. Its containers and volumes were removed. No production access, privileged
host installation, live ingestion, GitHub changes or production deployment occurred.


## Explorer performance verification

See [representative-readiness.md](representative-readiness.md) for measurements,
limitations and the resource decision. No schema migration or persisted cache is
introduced. An Explorer retains compact derived facts only for its request, using
its fixed profile/time. Stored-field predicates run before derivation; count/page
reuse one ordered compact ID result. Dashboard metrics and upcoming rows reuse
derived facts. Raw descriptions/payloads are not materialized for sorting/counts.
A fresh request recomputes freshness; observed connection writes or external commits
invalidate reuse. Complete exports still return all selected fields and preserve
their existing read snapshot.

Reproduce offline semantic and deployment diagnostics regressions:

```bash
uv run --locked --extra web --extra dev pytest -q tests/test_explorer_scale.py tests/test_web.py tests/test_export.py tests/test_discovery_relevance.py tests/test_deployment.py
```

Reproduce the synthetic standalone benchmark in a fresh local database:

```bash
uv run --locked --extra web python scripts/representative-workload.py seed data/scale.sqlite3
uv run --locked --extra web python scripts/representative-workload.py benchmark data/scale.sqlite3
```

The frozen pre-change Explorer under `tests/fixtures/explorer_baseline.py` is a
semantic/performance oracle, never imported by production application code. The
Docker harness reports timings using both implementations inside the same limited
candidate container, then exercises deployment, real HTTP failure rollback,
schema rejection, failed startup and explicit interrupted-replacement recovery.
