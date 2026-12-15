#!/usr/bin/env bash
# Offline image/Compose verification only. Creates and removes its own project/state.
set -euo pipefail
cd "$(dirname "$0")/.."
export PROCUREMENT_GURU_IMAGE="${PROCUREMENT_GURU_IMAGE:-procurement-guru:local}"
export PROCUREMENT_GURU_PORT="${PROCUREMENT_GURU_PORT:-15080}"
export COMPOSE_PROJECT_NAME="pg-smoke-$$"
export PROCUREMENT_GURU_CONFIG_DIR
PROCUREMENT_GURU_CONFIG_DIR=$(mktemp -d)
cleanup() {
  docker compose down --volumes --remove-orphans
  rm -rf "$PROCUREMENT_GURU_CONFIG_DIR"
}
trap cleanup EXIT
# Synthetic public fixtures only; no production configuration or credentials.
chmod 755 "$PROCUREMENT_GURU_CONFIG_DIR"
cat > "$PROCUREMENT_GURU_CONFIG_DIR/app.env" <<'ENV'
PROCUREMENT_GURU_ALLOWED_HOSTS=serve.example.test
ENV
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
docker compose run --rm --no-deps nightly init-db
docker compose up --no-build --wait --wait-timeout 60 web
docker compose exec -T web python - <<'PY'
import json
from importlib.metadata import version
import os
import urllib.request
assert os.getuid() == 10001
from pathlib import Path
status = Path('/proc/self/status').read_text()
assert 'CapEff:\t0000000000000000' in status
assert 'NoNewPrivs:\t1' in status
try:
    Path('/app/rootfs-write-test').touch()
except OSError:
    pass
else:
    raise AssertionError('Root filesystem must be read-only')
for path in ('/healthz', '/', '/opportunities', '/reports'):
    with urllib.request.urlopen('http://127.0.0.1:5000' + path, timeout=5) as r:
        assert r.status == 200
        if path == '/healthz':
            body = json.load(r)
            assert body['status'] == 'ok' and body['version'] == version('procurement-guru')
PY
# An independent container must honor the existing web-side flock.
docker compose exec -T -d web python -c 'import time
from pathlib import Path
from procurement_guru.operations import execution_lock
lock=execution_lock("/app/data/procurement.sqlite3")
Path("/tmp/lock-held").touch()
while not Path("/tmp/release-lock").exists():
    time.sleep(0.1)
lock.close()
Path("/tmp/lock-released").touch()'
for _ in {1..20}; do
  if docker compose exec -T web test -f /tmp/lock-held; then break; fi
  sleep 0.25
done
docker compose exec -T web test -f /tmp/lock-held
docker compose run --rm --no-deps --entrypoint python nightly -c 'from procurement_guru.operations import execution_lock, Busy
try:
    execution_lock("/app/data/procurement.sqlite3")
except Busy:
    pass
else:
    raise AssertionError("Cross-container operation lock failed")'
# Release explicitly so container startup speed cannot race a fixed hold time.
docker compose exec -T web touch /tmp/release-lock
for _ in {1..20}; do
  if docker compose exec -T web test -f /tmp/lock-released; then break; fi
  sleep 0.25
done
docker compose exec -T web test -f /tmp/lock-released
# Existing nightly semantics: local snapshots succeed but freshness is partial (3).
nightly_exit=0
docker compose run --rm --no-deps nightly nightly --source passport || nightly_exit=$?
test "$nightly_exit" -eq 3
docker compose restart web
docker compose up --no-build --wait --wait-timeout 60 web
docker compose exec -T web python - <<'PY'
import http.cookiejar
import re
import time
import urllib.parse
import urllib.request
from procurement_guru.db import Database
# Exercise a real Gunicorn-triggered background operation, with no external calls.
client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
base = 'http://127.0.0.1:5000'
with client.open(base + '/operations', timeout=5) as response:
    token = re.search(rb'name="csrf" value="([^"]+)"', response.read())[1].decode()
form = urllib.parse.urlencode(dict(csrf=token, kind='assess', source='all', mode='all')).encode()
with client.open(base + '/operations', data=form, timeout=5) as response:
    assert response.status == 200
for _ in range(100):
    with Database('/app/data/procurement.sqlite3') as db:
        job = db.connection.execute('SELECT kind,status FROM operations ORDER BY id DESC LIMIT 1').fetchone()
    assert job['kind'] == 'assess'
    assert job['status'] not in ('failed', 'partial')
    if job['status'] == 'completed':
        break
    time.sleep(0.1)
else:
    raise AssertionError('Web background assessment did not complete')
with Database('/app/data/procurement.sqlite3') as db:
    assert len(db.all('passport')) == 7, 'Fixture data must survive web restart'
from pathlib import Path
assert list(Path('/app/data/reports').glob('????-??-??.md')), 'Nightly report missing'
PY

# Simulate TLS termination while reaching the real Gunicorn HTTP backend. The
# hostname comes from the disposable protected app.env, not image configuration.
docker compose exec -T web python - <<'PYTHON'
import http.client
import re
import urllib.parse

conn = http.client.HTTPConnection('127.0.0.1', 5000, timeout=5)
def request(method, path, host, *, cookie='', origin='', form=None, forwarded=None):
    headers = {'Host': host, 'Cookie': cookie}
    if origin:
        headers['Origin'] = origin
    headers.update(forwarded or {})
    if form is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    conn.request(method, path, body=urllib.parse.urlencode(form) if form is not None else None,
                 headers=headers)
    response = conn.getresponse()
    return response.status, response.headers, response.read()

host = 'serve.example.test'
for allowed in ('localhost', '127.0.0.1', host):
    assert request('GET', '/healthz', allowed)[0] == 200
for rejected in ('evil.example', 'sub.' + host):
    assert request('GET', '/healthz', rejected,
                   forwarded={'X-Forwarded-Host': host})[0] == 400
status, headers, body = request('GET', '/opportunities/1', host)
assert status == 200
cookie = headers['Set-Cookie'].split(';')[0]
token = re.search(rb'name="csrf" value="([^"]+)"', body)[1].decode()
form = dict(csrf=token, state='pursue', notes='Disposable proxy smoke test')
for origin, csrf, expected in (
    ('https://' + host, '', 400),
    ('https://' + host, 'wrong', 400),
    ('https://evil.example', token, 400),
    ('https://' + host + ':444', token, 400),
    ('https://' + host, token, 303),
):
    assert request('POST', '/opportunities/1', host, cookie=cookie, origin=origin,
                   form={**form, 'csrf': csrf})[0] == expected
conn.close()
PYTHON
