# PG-M7 automatic deployment — owner installation

The five-minute oneshot polls **public, read-only GitHub metadata**, with no host
GitHub token. Only the current `main` tip is eligible: the existing workflow
`.github/workflows/ci.yaml` (ID `455210231`) must have completed successfully for a
`push` on `main`. Its publish job now writes a `procurement-guru/image` commit
status containing the pushed immutable digest and exact run/attempt URL, using
only its ephemeral `GITHUB_TOKEN` (`statuses: write`, alongside existing
`packages: write`). The poller checks the bot creator, run identity, revision and
digest. A successful run without that receipt is not a release. The installed
engine still pulls/admit-checks that digest and verifies its OCI source/revision
labels and compatibility, then handles locking, backup, readiness and rollback.
No changes or automatic updates to the installed deployment engine are needed.

Owner review/approval is the merge to `main`, including the existing state-contract
assertion. Keep main merges owner-controlled; this does not configure repository
branch protection. No GitHub release objects, registry tag polling or new host
credentials are used. Unauthenticated metadata reads were verified on the public
repository; the first new receipt is produced after this workflow change merges.
GitHub documents [public workflow reads](https://docs.github.com/en/rest/actions/workflow-runs)
and [commit statuses](https://docs.github.com/en/rest/commits/statuses). Private
repositories would need a separate reviewed change with only Actions, Contents,
and Commit statuses **read** permissions; this implementation adds no token support.
Existing engine registry access remains unchanged.

## Install on qtb-server (owner only)

Use an owner-reviewed checkout containing this change. These commands have **not**
been run on production. Requires existing functioning deployment installation,
`/usr/bin/python3`, `/usr/bin/curl`, Docker and systemd. No pip packages are needed.
Do not copy this checkout over `/srv/procurement-guru` or reinstall the deployment
engine. Exact new installation files:

| Repository file | Host destination | Mode |
| --- | --- | --- |
| `scripts/auto-deploy.py` | `/usr/local/libexec/procurement-guru-auto-deploy` | root:root 0755 |
| `deploy/systemd/procurement-guru-auto-deploy.service` | `/etc/systemd/system/procurement-guru-auto-deploy.service` | root:root 0644 |
| `deploy/systemd/procurement-guru-auto-deploy.timer` | `/etc/systemd/system/procurement-guru-auto-deploy.timer` | root:root 0644 |

From that checkout, at a time with no manual deployment/configuration changes:

```bash
sudo install -o root -g root -m 0755 scripts/auto-deploy.py /usr/local/libexec/procurement-guru-auto-deploy
sudo install -o root -g root -m 0644 deploy/systemd/procurement-guru-auto-deploy.service /etc/systemd/system/
sudo install -o root -g root -m 0644 deploy/systemd/procurement-guru-auto-deploy.timer /etc/systemd/system/
sudo install -d -o root -g root -m 0700 /var/lib/procurement-guru-auto-deploy
sudo /usr/local/libexec/procurement-guru-deploy status
sudo /usr/local/libexec/procurement-guru-auto-deploy --initialize 752fb370337e84ac6ddc2013947efe246f4ad96f
sudo systemctl daemon-reload
sudo systemctl enable --now procurement-guru-auto-deploy.timer
systemctl list-timers procurement-guru-auto-deploy.timer
sudo journalctl -u procurement-guru-auto-deploy.service -n 20 --no-pager
```

Initialization verifies the selected local image revision and a terminal/idle,
maintenance-free engine; it marks the supplied current revision as processed
without deploying anything. If production has advanced, substitute its verified
current full revision. Initialization refuses to overwrite existing state. Protect
all installed files and ancestors against non-root writes. State is root-only
0700, files 0600, atomically replaced and fsynced. Do not delete/reinitialize it
on subsequent installations: it includes failed-release history.

The timer starts checks on five-minute wall-clock boundaries, with no catch-up
runs. An unchanged, missing or unpublished release does nothing. Only descendants
of both the processed baseline and currently selected revision can deploy; force
pushes to older/divergent history cannot cause automatic downgrades. The poller
refreshes tip, workflow, receipt and local selection before invoking the existing
utility with `deploy --image ...@sha256:... --revision <full-sha>`.

## Operation and recovery

Disable automatic deployment with:

```bash
sudo systemctl disable --now procurement-guru-auto-deploy.timer
```

Stopping the timer prevents future checks; let an already running service finish.
Before manual deployments, recovery or configuration changes, disable the timer
and wait until this service is inactive. The engine's existing host/operations
locks remain authoritative for ingestion and deployments. Exit 75 defers to the
next tick without recording failure. Network/API/rate-limit failures deploy
nothing and retry on a later tick; raw errors, remote text and credentials are
never logged. Normal logs are fixed one-line outcomes such as `no_release`,
`already_processed`, `deployed`, `busy`, `deployment_failed` or `suspended`.

Failed revisions are durably suppressed, including a different digest for the
same source revision. Ship a corrected main commit rather than repeatedly retrying
a failed image. A persisted pending intent after a crash/timeout is also treated
as failed on the next check, conservatively preventing repeat deployment. A
40-minute deployment timeout sends TERM for engine recovery and allows another
five minutes; no forced kill of the engine's Docker jobs is introduced. Every
network call has a 15-second total deadline, metadata size is capped at 2 MiB,
and ordinary subprocesses have 20/30-second deadlines. One local flock excludes
concurrent poller invocations. The oneshot has a 55-minute overall systemd bound.

A nonterminal/recovery-required engine state or maintenance gate latches
`suspended` before any deployment. Follow the existing
[owner recovery instructions](production-deployment.md), never remove its gate or
journal. Once engine status is terminal with maintenance false, explicitly resume:

```bash
sudo /usr/local/libexec/procurement-guru-auto-deploy --resume
sudo systemctl enable --now procurement-guru-auto-deploy.timer
```

Resume checks engine status and preserves failed-release history; it does not
deploy. An interrupted poller may require waiting for its surviving deployment
process before explicit recovery. On a fresh install, the first post-merge eligible
release (potentially this PR's merge commit) will deploy on a timer tick. Installation,
systemd execution and deployment acceptance remain owner-run; development tests
use disposable local state and mocked GitHub/utility responses only.

```bash
uv run --locked --extra web --extra dev pytest -q tests/test_auto_deploy.py tests/test_deployment.py
```
