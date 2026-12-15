# Docker deployment foundation

Use Docker Engine and the Compose plugin. No scheduler or automatic host deployment
is installed by this change. Keep the existing host service and its checkout separate.

The image runs Python 3.12, Gunicorn with **one gthread worker / four threads**, and
no preloading or worker recycling. This preserves the in-process background threads
and database-adjacent `flock` used by the existing web and nightly operations. SQLite,
its sidecars, the operation lock, quota reservations and reports share `/app/data`.
Use a local Docker volume, not a network filesystem. Do not scale the web service.
Stopping/replacing the container can interrupt an ingestion thread; existing recovery
marks unfinished work failed on startup. Wait for Operations to finish before updating.

`GET /healthz` returns status, package version and build source revision. It performs
no database access, profile reload, session update or ingestion. This is liveness,
not database/source readiness; normal startup still checks the schema and profile.

## Dependencies and tests

Install uv 0.13.5 in an isolated tool environment, then:

```bash
uv sync --locked --extra web --extra dev --python 3.12
uv run --locked --extra web --extra dev pytest -q -ra
```

`uv.lock` records exact dependency versions and distribution hashes from
`pyproject.toml`. `.python-version` selects 3.12 without removing the existing
package's Python 3.11 support. The setuptools build backend is also pinned.
Tests use temporary state, an empty dotenv file, mocked connectors and blocked
socket connections. No credentials or live acquisition are needed. Tests requiring
`systemd-analyze` skip when it is absent. The runtime image omits pytest and uv.
Update intentionally with `uv lock --upgrade`, rerun tests and rebuild; update the
pinned Python/uv image digests separately when taking security updates.

## Disposable local run (no live ingestion)

From this checkout, choose an unused loopback port and a fresh project name:

```bash
export COMPOSE_PROJECT_NAME=pg-disposable
export PROCUREMENT_GURU_PORT=15080
export PROCUREMENT_GURU_IMAGE=procurement-guru:local
export PROCUREMENT_GURU_REVISION="$(git rev-parse HEAD)"
export PROCUREMENT_GURU_CONFIG_DIR="$(mktemp -d)"
# These files contain no secrets. Real configuration must use protected permissions.
chmod 755 "$PROCUREMENT_GURU_CONFIG_DIR"
touch "$PROCUREMENT_GURU_CONFIG_DIR/app.env"
cp tests/fixtures/passport_sample.js "$PROCUREMENT_GURU_CONFIG_DIR/passport_sample.js"
cat > "$PROCUREMENT_GURU_CONFIG_DIR/settings.toml" <<'TOML'
[assessment]
report_dir = "/app/data/reports"
[nightly]
sources = ["passport"]
[passport]
start_date = "2026-11-01"
end_date = "2026-11-30"
bulk_file = "/run/config/passport_sample.js"
TOML
chmod 644 "$PROCUREMENT_GURU_CONFIG_DIR/"*
docker compose config --quiet
docker compose build
docker compose run --rm --no-deps nightly init-db
docker compose up --no-build --wait web
# This is a temporary container using only a local public fixture.
docker compose run --rm --no-deps nightly nightly --source passport || test "$?" -eq 3
curl --fail http://127.0.0.1:15080/healthz
```

The local snapshot intentionally returns exit 3 (partial: upstream freshness is
unverified); seven fixture records and the report are still persisted.
Open `http://localhost:15080`. To forward from another workstation, use
`ssh -N -L 15080:127.0.0.1:15080 YOUR_HOST`, then the same localhost URL. Host
validation defaults to localhost, 127.0.0.1 and ::1. Additional hostnames require
the explicit configuration below.

Remove **only this disposable project's** state when finished:

```bash
docker compose down --volumes --remove-orphans
rm -rf "$PROCUREMENT_GURU_CONFIG_DIR"
```

For repeatable CI-style verification after building the image:

```bash
PROCUREMENT_GURU_IMAGE=procurement-guru:local scripts/smoke-docker.sh
```

The smoke test creates its own project and removes its own containers, network,
volume and synthetic configuration on exit. It checks web routes, health, nonroot
execution, cross-container operation locking, fixture-only nightly ingestion, a web-triggered background assessment and
data persistence through a web restart. Override `PROCUREMENT_GURU_PORT` if needed.

## Protected runtime configuration

`PROCUREMENT_GURU_CONFIG_DIR` must be an absolute path to an existing external
directory containing `settings.toml` and `app.env` (the latter may be empty).
It is mounted read-only, never copied into the image. Provision directory/file access
for container UID/GID **10001:10001**, for example mode 0750 on the directory and
0640 on files, with group 10001. Do not make real credentials world-readable.
Provisioning production permissions and migrating state are a separate milestone.
Compose fails if the directory variable is missing; the app fails if required files
are missing. Credentials are read as dotenv data by the application, not interpolated
by Compose or executed by a shell.

For Tailscale Serve, add this line to the protected external `app.env` before a
planned web container restart (the setting is read at startup):

```dotenv
PROCUREMENT_GURU_ALLOWED_HOSTS=qtb-server.tail62897c.ts.net
```

Use comma-separated explicit DNS hostnames; whitespace and empty entries are
ignored. Localhost defaults remain enabled. Schemes, ports, leading dots and
wildcards are rejected at startup; subdomains require their own entries. No
Compose changes are needed. This permits a hostname, not user authentication;
retain the loopback port binding and existing Tailscale access controls.

Serve must preserve the original Host. Forms retain session CSRF tokens and exact
Origin host/port matching. An HTTPS Origin for that same authority is also accepted
on the HTTP backend connection, allowing TLS termination without trusting
`Forwarded`/`X-Forwarded-*` headers or adding ProxyFix. An HTTP Origin on an HTTPS
backend request is rejected. Gunicorn's existing proxy trust settings are unchanged;
do not set `forwarded-allow-ips=*`. The disposable smoke test simulates Serve's
HTTP backend requests with an external Host and HTTPS Origin; it does not access
a running Serve instance or change Tailscale configuration.

Use absolute **container paths** in TOML: reports at `/app/data/reports`, an optional
profile at `/run/config/profile.toml`, and manually supplied inputs under `/app/data`
or `/run/config`. The database path is fixed by Compose to
`/app/data/procurement.sqlite3`; dotenv cannot override that environment setting.
Start from `config/settings.example.toml` when preparing real source settings, and
verify the nightly source selection and SAM budget/date before running anything live.
The default packaged QTB profile is available when no custom profile is configured.

Ordinary commands for a future approved deployment are `docker compose up -d --wait
--no-build web` and `docker compose run --rm --no-deps nightly`. The latter performs
real acquisition unless configured with local inputs as above. Scheduling it, image
updates, backups/restores and production cutover are intentionally deferred. A busy
operation or failed/partial nightly run keeps its existing nonzero exit status.
Never use `down --volumes` on persistent deployment state.

Compose uses its default project network, publishes only loopback, runs both services
as nonroot, drops all capabilities, sets no-new-privileges, makes the root filesystem
read-only with temporary `/tmp`, and bounds logs (3 × 10 MiB per container), memory
(512 MiB), CPU (1) and process count (128). Web restarts unless stopped; nightly has
no restart policy or published ports and runs only on request. Health failure alone
does not restart a live process. Resource limits are starting points to measure during
real workloads; exhaustive jobs may need more memory.

## CI and releases

`.github/workflows/ci.yaml` tests PRs and pushes to main on Python 3.12, builds the
image, and runs the disposable Compose smoke test. Main builds transfer that exact
validated image as a short-lived artifact to a separate publishing job; no rebuild
after validation. PRs never authenticate to GHCR or receive package-write permission.
Actions are pinned to commit SHAs. Validation has `contents: read`; publishing has
only `packages: write`, using the repository's `GITHUB_TOKEN`.

Successful main builds publish `ghcr.io/datafaust/procurement-guru:sha-<full-source-sha>`.
The job summary records the source SHA, tag and registry digest. For reproducible
runtime selection set `PROCUREMENT_GURU_IMAGE=ghcr.io/datafaust/procurement-guru@sha256:<digest>`,
then `docker compose pull web nightly`. Private images require an authorized registry
login. No repository/package permissions are changed here; first publication and
package access still need verification on GitHub. No host automatically pulls or deploys.
