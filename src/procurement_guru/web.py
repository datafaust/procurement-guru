"""Optional localhost Flask application. Background operations keep network acquisition outside requests."""
from dataclasses import asdict
import hmac
from importlib.metadata import version
import json
import os
import re
from pathlib import Path
import secrets
import sqlite3
import time
from urllib.parse import urlencode, parse_qsl, urlsplit

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.exceptions import HTTPException, SecurityError

from procurement_guru.config import Settings, load_environment, load_settings, redact_credentials
from procurement_guru.connectors.registry import LIVE_SOURCES, SOURCE_INFO, SOCRATA_DATASETS
from procurement_guru.db import Database, REVIEW_STATES
from procurement_guru.explorer import Explorer, parse_filters, RELEVANCE, ELIGIBILITY, SORTS, STATUS
from procurement_guru.normalize import safe_url
from procurement_guru.operations import Operations, Busy
from procurement_guru.maintenance import active as maintenance_active
from procurement_guru.profile import load_profile


def redacted(value):
    # Defense in depth for pre-existing databases as well as new sanitized imports.
    return redact_credentials(value)


def notice_link(value):
    """Never turn credentials or arbitrary URI schemes into clickable links."""
    if not isinstance(value, (str, dict)):
        return None
    try:
        url = safe_url(value)
        if url and redacted(url) == url and not any(
                key.casefold() in {'api_key', 'apikey', 'access_token', 'token'}
                for key, _ in parse_qsl(urlsplit(url).query)):
            return url
    except ValueError:
        pass
    return None


def allowed_hosts():
    """Add exact DNS hostnames only; Flask treats leading dots as wildcards."""
    hosts = ['localhost', '127.0.0.1', '[::1]']
    for entry in os.environ.get('PROCUREMENT_GURU_ALLOWED_HOSTS', '').split(','):
        host = entry.strip().lower()
        if not host:
            continue
        if len(host) > 253 or not all(
                re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                for label in host.split('.')):
            raise ValueError('PROCUREMENT_GURU_ALLOWED_HOSTS must contain explicit hostnames without schemes, ports or wildcards')
        if host not in hosts:
            hosts.append(host)
    return hosts


def create_app(settings: Settings | None = None, profile_path=None, *, config_path=None):
    if settings is None:
        settings = load_settings()
    else:
        load_environment()
    database = Path(settings.db).resolve()
    if not database.is_file():
        raise ValueError(redacted(f'Database not found: {database}. Run procurement-guru --db PATH init-db first.'))
    if sqlite3.sqlite_version_info < (3, 35, 0):
        raise ValueError('The optional web interface requires SQLite 3.35+ with JSON support.')
    # Fail at startup, with the existing schema compatibility check.
    with Database(str(database)) as db:
        db.stats()
        try:
            db.connection.execute("SELECT json_extract('{}','$.test')").fetchone()
        except sqlite3.OperationalError as exc:
            raise ValueError('The optional web interface requires SQLite JSON support.') from exc
    profile_path = profile_path or settings.profile
    load_profile(profile_path)
    operations = Operations(settings, profile_path, config_path)
    app = Flask(__name__)
    app.extensions['operations'] = operations
    app.config.update(SECRET_KEY=secrets.token_hex(32), DEBUG=False,
                      TRUSTED_HOSTS=allowed_hosts(),
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Strict',
                      MAX_CONTENT_LENGTH=65536, MAX_FORM_PARTS=20)
    app.jinja_env.filters['notice_link'] = notice_link
    app.jinja_env.filters['as_json'] = lambda value: json.dumps(value, ensure_ascii=False, indent=2)

    def render(template, **context):
        return render_template(template, **redacted(context))

    @app.get('/healthz')
    def health():
        # Liveness only: no SQLite, profile reload, session or acquisition work.
        return {'status': 'ok', 'version': version('procurement-guru'),
                'revision': os.environ.get('PROCUREMENT_GURU_REVISION', 'unknown')}

    @app.before_request
    def open_database():
        g.request_started = time.monotonic()
        if request.method not in {'GET', 'HEAD', 'OPTIONS'} and maintenance_active():
            abort(503, 'Deployment maintenance in progress. Retry after maintenance ends.')
        if request.endpoint == 'health' or isinstance(request.routing_exception, SecurityError):
            return
        if not database.is_file():
            abort(503, 'Database unavailable. Restore the selected file and restart.')
        try:
            g.db = Database(str(database))
            g.profile = load_profile(profile_path)
        except ValueError:
            abort(503, 'Database schema or business profile is incompatible. Check configuration with the CLI and restart.')
        g.explorer = Explorer(g.db, g.profile)
        if 'csrf' not in session:
            session['csrf'] = secrets.token_hex(32)
        if request.method == 'POST':
            token = request.form.get('csrf', '')
            if not token.isascii() or not hmac.compare_digest(token, session['csrf']):
                abort(400, 'Invalid or expired form token. Reload the page and try again.')
            origin = request.headers.get('Origin')
            # TLS may terminate at Serve while the backend remains HTTP. Require
            # the exact validated authority and token without trusting forwarded
            # headers. Never allow an HTTP Origin on an HTTPS backend request.
            origins = {request.host_url.rstrip('/')}
            if request.scheme == 'http':
                origins.add(f'https://{request.host}')
            if origin and origin not in origins:
                abort(400, 'Cross-origin review updates are not allowed.')

    @app.teardown_request
    def close_database(_error):
        db = g.pop('db', None)
        if db:
            db.connection.close()

    @app.after_request
    def security_headers(response):
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'none'; style-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        if request.endpoint == 'reports':
            response.headers['Content-Security-Policy'] = response.headers['Content-Security-Policy'].replace("script-src 'none'", "script-src 'self'")
        response.headers['X-Content-Type-Options'] = 'nosniff'
        # Keep same-origin form Origin headers intact; external links send no referrer.
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Frame-Options'] = 'DENY'
        return response

    @app.context_processor
    def shared_context():
        return dict(operation_defaults={name: operations.defaults(name) for name in LIVE_SOURCES},
                    live_sources=LIVE_SOURCES, source_notices=[{'name':d.name, 'text':d.attribution} for d in SOCRATA_DATASETS.values() if d.attribution],
                    database=redacted(str(database)), review_states=REVIEW_STATES,
                    revision=os.environ.get('PROCUREMENT_GURU_REVISION', '').strip() or 'unknown',
                    csrf=session.get('csrf', ''), relevance_options=RELEVANCE,
                    eligibility_options=ELIGIBILITY, sorts=list(SORTS), statuses=STATUS)

    @app.errorhandler(HTTPException)
    def http_error(error):
        if isinstance(error, SecurityError):
            # An untrusted Host prevents Flask from creating a URL adapter.
            return 'Invalid host. Use localhost or a configured allowed hostname.', 400
        return render('error.html', message=error.description, code=error.code), error.code

    def storage_error(error):
        # Fixed keys/names only: SQL, request arguments, exception text and
        # response bodies can contain credentials or imported private material.
        diagnostic = dict(event='request_storage_error',
                          route=request.url_rule.rule if request.url_rule else 'unmatched',
                          error_category='sqlite_error' if isinstance(error, sqlite3.Error) else 'filesystem_error',
                          elapsed_seconds=round(time.monotonic()-g.get('request_started', time.monotonic()), 3))
        code = getattr(error, 'sqlite_errorcode', None)
        name = getattr(error, 'sqlite_errorname', None)
        if type(code) is int:
            diagnostic['sqlite_code'] = code
        if name in {key for key in vars(sqlite3) if key.startswith('SQLITE_')}:
            diagnostic['sqlite_name'] = name
        if isinstance(error, OSError):
            diagnostic['errno'] = error.errno
        app.logger.error(json.dumps(diagnostic))
        return render('error.html', code=503,
                      message='Database or profile unavailable. Check file access, configuration and schema version in the CLI.'), 503
    app.register_error_handler(sqlite3.Error, storage_error)
    app.register_error_handler(OSError, storage_error)

    def filters():
        try:
            return parse_filters(request.args)
        except ValueError as exc:
            abort(400, str(exc))

    def list_context(f, shortlist=False):
        result = g.explorer.query(f, shortlist=shortlist)
        selected = {k: v for k, v in f.items() if v is not None and v != ''}
        selected['page'] = result['page']
        if shortlist:
            selected['selection'] = f['selection'] or 'primary'
        endpoint = 'shortlist' if shortlist else 'opportunities'
        def page_url(page):
            return url_for(endpoint, **{**selected, 'page': page})
        return dict(result=result, filters=f, options=g.explorer.options(),
                    service_options=[group['name'] for group in g.profile.data['groups']],
                    return_query=urlencode(selected),
                    previous=page_url(result['page']-1) if result['page']>1 else None,
                    following=page_url(result['page']+1) if result['page']<result['pages'] else None,
                    is_shortlist=shortlist)

    @app.get('/subcontracting-leads')
    def subcontracting_leads():
        from procurement_guru.awards import subcontracting_leads as leads, CAUTION
        return render('leads.html', groups=leads(g.db,g.profile,100), caution=CAUTION)

    @app.get('/opportunities')
    def opportunities():
        return render('opportunities.html', **list_context(filters()))

    @app.route('/opportunities/<int:row_id>', methods=['GET', 'POST'])
    def opportunity(row_id):
        row = g.db.get(row_id)
        if not row:
            abort(404, 'Opportunity not found.')
        f = filters()
        back_endpoint = 'shortlist' if request.args.get('from') == 'shortlist' else 'opportunities'
        if request.method == 'POST':
            try:
                g.db.save_review(row_id, request.form.get('state', ''), request.form.get('notes', ''),
                                 request.form.get('next_action', ''))
            except ValueError as exc:
                abort(400, str(exc))
            flash('Review saved. Human decisions remain separate from automated assessments.')
            selected = {k: v for k, v in f.items() if v is not None and v != ''}
            selected['from'] = back_endpoint
            return redirect(url_for('opportunity', row_id=row_id, **selected), code=303)
        a = g.db.assessment(row_id)
        viewed = g.explorer.describe(row, a)
        freshness = viewed['freshness']
        payload = json.loads(row['source_payload'])
        metadata = None
        if row['source'] == 'sam':
            metadata = {'NAICS': payload.get('naicsCode'), 'Product and Service Code': payload.get('classificationCode'),
                        'Set-aside code': payload.get('typeOfSetAside') or payload.get('setAsideCode'),
                        'Set-aside description': payload.get('typeOfSetAsideDescription') or payload.get('setAside'),
                        'Place of performance': payload.get('placeOfPerformance'),
                        'Federal department / office': payload.get('fullParentPathName') or row['agency'],
                        'Original notice type': payload.get('type'), 'Base type': payload.get('baseType'),
                        'Source activity': payload.get('active'),
                        'Source modification': payload.get('modifiedDate') or payload.get('lastModifiedDate'),
                        'Description reference (not fetched)': payload.get('description')}
        elif row['source'] == 'world_bank':
            metadata = {key.replace('_', ' ').title():payload.get(key) for key in (
                'id', 'project_id', 'project_name', 'project_ctry_name', 'contact_organization',
                'notice_type', 'notice_status', 'procurement_group', 'procurement_method_name',
                'submission_deadline_date', 'submission_deadline_time', 'noticedate', 'contact_web_url')}
        elif row['source'] == 'passport':
            from procurement_guru.connectors.passport import FIELDS
            metadata = {key.replace('_', ' ').title():payload.get(key) for key in FIELDS if key not in {'title','agency'}}
            metadata.update({'Description':None, 'Estimated value':None, 'Subcontracting indicator':None, 'Eligibility requirements':None})
        elif row['source'] == 'nyscr':
            metadata = {label:payload.get(key) for key,label in (
                ('category','Procurement category'), ('division','Agency division'),
                ('ad_type','Ad type'), ('procurement_type','Original procurement type'),
                ('status','Status in email (not current availability)'),
                ('eligibility_requirements','Eligibility text (unverified)'),
                ('ad_end_date','Ad end date (not response deadline)'),
                ('email_sent_at','Email sent at (not publication date)'),
                ('email_sha256','Original email SHA-256'))}
        attachments = payload.get('resourceLinks') if row['source'] == 'sam' else None
        return render('opportunity.html', row=row, assessment=a, freshness=freshness, viewed=viewed,
                      metadata=metadata, attachments=attachments if isinstance(attachments, list) else [],
                      warnings=json.loads(row['warnings']),
                      back=url_for(back_endpoint, **{k: v for k, v in f.items() if v is not None and v != ''}))

    @app.get('/shortlist')
    def shortlist():
        f = filters()
        if not request.args.get('sort'):
            f['sort'] = 'deadline'
        return render('opportunities.html', **list_context(f, shortlist=True))

    @app.get('/')
    def dashboard():
        metrics = g.explorer.metrics()
        targets = [{}, {'status': 'active'}, {'status': 'expired'}, {'status': 'missing_deadline'},
                   {'relevance': 'HIGH RELEVANCE'}, {'freshness': 'unassessed'}, {'freshness': 'stale'},
                   {'eligibility': 'REQUIRES MANUAL REVIEW'}, {'eligibility': 'CONFIRMED DISQUALIFICATION'}, None]
        cards = [{'label': label, 'value': value,
                  'url': url_for('shortlist') if target is None else url_for('opportunities', **target)}
                 for (label, value), target in zip(metrics.items(), targets)]
        upcoming = g.explorer.query(parse_filters({'status': 'upcoming', 'sort': 'deadline', 'per_page': '5'}))
        stats = g.db.stats()
        latest = []
        for source in stats['sources']:
            runs, _ = g.explorer.source_history(source['source'], per_page=1)
            latest.extend(runs)
        return render('dashboard.html', cards=cards, upcoming=upcoming, stats=stats, latest=latest,
                      jobs=operations.history(g.db))

    @app.get('/sources')
    def sources():
        f = filters()
        stats = g.db.stats()
        known = {name:dict(info) for name,info in SOURCE_INFO.items()}
        known['sam']['ready'] = ('API key configured; live validation pending in this checkout (user reports successful ingestion)'
                                 if os.environ.get('SAM_API_KEY', '').strip() else 'API key not configured; authenticated live validation pending')
        known['fixture'] = dict(description='Synthetic offline notices', ready='Ready with local fixture', limitations='Test data, never real leads.')
        for summary in stats['sources']:
            known.setdefault(summary['source'], {'description': 'Imported source', 'ready': 'Configuration not available', 'limitations': 'Not documented'})
        selected = f['source'] or 'nyc'
        if selected not in known:
            abort(400, 'Unknown source')
        for name, item in known.items():
            if name in LIVE_SOURCES:
                item['enabled'], item['readiness_reason'] = operations.ready(name)
                if not operations.source_settings(name).enabled:
                    item['ready'] = 'Disabled in configuration'
                item['settings'] = {k:v for k,v in asdict(operations.source_settings(name)).items() if k not in {'db','profile','report_dir'}}
                if name == 'sam':
                    item['settings']['profile_targeted_filters'] = g.profile.data.get('federal_discovery', {})
            summary = next((s for s in stats['sources'] if s['source'] == name), {})
            item.update(count=summary.get('count', 0), latest_success=summary.get('latest_success'))
            latest, _ = g.explorer.source_history(name, per_page=1)
            item['latest'] = latest[0] if latest else None
        history, total = g.explorer.source_history(selected, page=f['page'])
        for run in history:
            run['errors'] = json.loads(run['errors'])
            run['metadata'] = json.loads(run['metadata'])
        return render('sources.html', sources=known, selected=selected, history=history,
                      total=total, page=f['page'],
                      previous=url_for('sources', source=selected, page=f['page']-1) if f['page']>1 else None,
                      following=url_for('sources', source=selected, page=f['page']+1) if f['page']*10<total else None)

    @app.route('/operations', methods=['GET', 'POST'])
    def operation_history():
        if request.method == 'POST':
            try:
                row_id = operations.submit(request.form)
            except Busy as exc:
                return render('error.html', code=409, message=str(exc)), 409
            except ValueError as exc:
                abort(400, str(exc))
            return redirect(url_for('operation_history', job=row_id), code=303)
        return render('operations.html', jobs=operations.history(g.db), selected=request.args.get('job'))

    @app.get('/reports')
    def reports():
        from procurement_guru.export import generate
        from flask import Response
        try:
            result = generate(g.db, g.profile, request.args)
        except ValueError as exc:
            abort(400, str(exc))
        if request.args.get('download') == '1':
            if len(result['files']) == 1:
                filename, content = next(iter(result['files'].items()))
                response = Response(content, content_type='text/plain; charset=utf-8')
            else:
                from procurement_guru.export import archive
                filename = 'procurement-export.zip'
                response = Response(archive(result), content_type='application/zip')
            response.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
            return response
        from procurement_guru.export import options
        return render('reports.html', jobs=operations.history(g.db), export=result,
                      export_options=options(request.args),
                      export_sources=sorted(set(SOURCE_INFO) | set(g.explorer.options()['source'])),
                      generated=request.args.get('generate') == '1')

    @app.get('/reports/<filename>')
    def report_file(filename):
        import re
        from flask import Response
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:-(?:' + '|'.join(re.escape(n) for n in LIVE_SOURCES) + r'))?\.md', filename):
            abort(404)
        directory = Path(settings.report_dir).resolve()
        path = directory / filename
        if path.is_symlink() or path.resolve().parent != directory or not path.is_file():
            abort(404)
        content = redacted(path.read_text(encoding='utf-8'))
        response = Response(content, content_type='text/plain; charset=utf-8')
        if request.args.get('download') == '1':
            response.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response

    return app
