"""Small argparse CLI. JSON output is inspectable and script-friendly."""
import argparse
from dataclasses import replace
import json
import logging
import sqlite3
import sys

from procurement_guru.config import load_settings, redact_credentials
from procurement_guru.connectors.fixture import FixtureConnector
from procurement_guru.connectors.sam_gov import SAMConnector, SAMFixtureConnector, ENDPOINT as SAM_ENDPOINT, DOCUMENTATION as SAM_DOCS
from procurement_guru.connectors.nyc_city_record import DATASET_URL, ENDPOINT, NYCConnector
from procurement_guru.connectors.registry import LIVE_SOURCES, SOURCE_INFO, create_connector
from procurement_guru.db import Database, SCHEMA_VERSION
from procurement_guru.profile import load_profile
from procurement_guru.assessment import assess, stale, ELIGIBLE, MANUAL, DISQUALIFIED
from procurement_guru.report import write_report
from datetime import date
from procurement_guru.models import status
from procurement_guru.pipeline import ingest
from procurement_guru.operations import assess_pending, execution_lock


def positive(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError('must be a positive integer')
    return number


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description='Local procurement discovery for Queens Tech Bros LLC')
    root.add_argument('--db', help='SQLite path (default: config/env or data/procurement.sqlite3)')
    root.add_argument('--config', help='TOML configuration file')
    root.add_argument('--profile', help='Business profile TOML; default is packaged QTB profile')
    root.add_argument('--verbose', action='store_true')
    commands = root.add_subparsers(dest='command', required=True)
    commands.add_parser('init-db', help='Initialize/version-check the database')
    commands.add_parser('sources', help='List implemented sources and access methods')
    command = commands.add_parser('nightly', help='Sequential exhaustive ingestion, assessment and report (no scheduler)')
    command.add_argument('--source', action='append', choices=LIVE_SOURCES,
                         help='Explicit subset; repeat for multiple sources (default: nightly config or all nine)')
    command.add_argument('--sam-request-budget', type=positive, help='Verified daily allocation shared by nightly reruns')
    command.add_argument('--sam-budget-date', type=iso_date, help='UTC date of the verified SAM daily allocation')
    command.add_argument('--output-dir')
    command.add_argument('--limit', type=positive, default=10, help='Maximum entries per report section')
    command = commands.add_parser('ingest', help='Import source records within a declared scope')
    selection = command.add_mutually_exclusive_group(required=True)
    selection.add_argument('--source', choices=LIVE_SOURCES)
    selection.add_argument('--fixture', help='Canonical local JSON fixture array')
    selection.add_argument('--sam-fixture', help='Synthetic SAM JSON array (SAM source namespace)')
    command.add_argument('--bulk-file', help='Manually saved official PASSPort rfxData.js; requires --source passport')
    command.add_argument('--eml', help='Local .eml file or folder; requires --source nyscr')
    command.add_argument('--targeted', action='store_true', help='Use federal discovery codes from the business profile')
    command.add_argument('--broad', action='store_true', help='Clear all configured federal filters')
    command.add_argument('--ptype', action='append', help='SAM type code; repeat for multiple types')
    command.add_argument('--naics', action='append', help='SAM six-digit NAICS; repeat for union queries')
    command.add_argument('--psc', action='append', help='SAM PSC; repeat for union queries')
    command.add_argument('--state', help='SAM place-of-performance state code')
    command.add_argument('--zip', help='SAM place-of-performance ZIP')
    command.add_argument('--limit', type=positive)
    mode = command.add_mutually_exclusive_group()
    mode.add_argument('--bounded', action='store_false', dest='exhaustive')
    mode.add_argument('--exhaustive', action='store_true', default=None,
                         help='Traverse the entire scope, subject to safety/quota limits')
    command.set_defaults(exhaustive=None)
    command.add_argument('--max-records', type=positive, help='Exhaustive scan safety ceiling')
    command.add_argument('--start-date', help='Inclusive source-calendar YYYY-MM-DD')
    command.add_argument('--end-date', help='Inclusive source-calendar YYYY-MM-DD')
    command.add_argument('--partition-days', type=positive, help='SAM historical partition size, at most 365')
    command.add_argument('--verified-request-budget', type=positive,
                         help='SAM: verified remaining allowance allocated to this invocation')
    command.add_argument('--days', type=positive)
    command.add_argument('--page-size', type=positive)
    command.add_argument('--detail-limit', type=int, help='UNDP: bounded authorized detail-page retrieval')
    command.add_argument('--detail-interval', type=float, help='UNDP: seconds between authorized detail requests')
    command.add_argument('--dry-run', action='store_true', help='Retrieve and validate without writing a database')
    command = commands.add_parser('list', help='List notices (status is not an eligibility decision)')
    command.add_argument('--limit', type=positive, default=20)
    command.add_argument('--search', help='Search title and description')
    command.add_argument('--source')
    command.add_argument('--min-score', type=score_value)
    command.add_argument('--evidence', choices=['sparse', 'scope_text_present'])
    command.add_argument('--investigation', choices=['scope_check', 'metadata_check', 'routine'])
    command.add_argument('--relevance', choices=['high', 'moderate', 'low', 'irrelevant', 'insufficient'])
    command.add_argument('--eligibility', choices=['eligible', 'review', 'disqualified'])
    command.add_argument('--type', type=notice_type)
    command.add_argument('--agency', help='Case-insensitive agency substring')
    command.add_argument('--deadline-before', type=iso_date, help='Inclusive YYYY-MM-DD (source local date)')
    command.add_argument('--deadline-after', type=iso_date, help='Inclusive YYYY-MM-DD (source local date)')
    command.add_argument('--sort', choices=['published', 'score'], default='published')
    command = commands.add_parser('assess', help='Assess/reassess stored records using the current profile')
    command.add_argument('--source')
    command.add_argument('--force', action='store_true', help='Replace even current assessments')
    command = commands.add_parser('report', help='Write a dated Markdown shortlist from current assessments')
    command.add_argument('--limit', type=positive, default=10, help='Maximum entries per report section')
    command.add_argument('--output-dir')
    command.add_argument('--source', choices=[*LIVE_SOURCES, 'fixture'])
    command = commands.add_parser('export', help='Read-only uncapped opportunity export for independent analysis')
    command.add_argument('--format', choices=['markdown', 'jsonl'], default='markdown')
    command.add_argument('--detail', choices=['compact', 'detailed'], default='compact')
    command.add_argument('--output-dir', default='data/exports')
    command.add_argument('--full-database', action='store_true', help='Override selection filters; include all stored records')
    command.add_argument('--historical', action='store_true')
    command.add_argument('--no-awards', action='store_false', dest='awards', default=True)
    command.add_argument('--no-subcontracting', action='store_false', dest='subcontracting', default=True)
    command.add_argument('--explorer', action='store_true', help='Export exact Explorer selection, including closed records')
    command.add_argument('--split', choices=['none', 'source', 'category'], default='none')
    command.add_argument('--token-budget', type=positive)
    for name in ('source', 'search', 'agency', 'type', 'status', 'actionability', 'relevance',
                 'eligibility', 'review', 'freshness', 'service', 'evidence', 'investigation', 'selection', 'sort'):
        command.add_argument('--' + name)
    command.add_argument('--min-score', type=score_value)
    for name in ('published-after', 'published-before', 'deadline-after', 'deadline-before', 'imported-after'):
        command.add_argument('--' + name, type=iso_date)
    command = commands.add_parser('leads', help='Group technically aligned award contractor prospects')
    command.add_argument('--limit', type=positive, default=20)
    command.add_argument('--format', choices=['json','markdown'], default='json')
    command = commands.add_parser('show', help='Show normalized notice, raw source evidence and human review')
    command.add_argument('id', type=positive)
    commands.add_parser('stats', help='Show counts, freshness and the ten latest source runs')
    command = commands.add_parser('web', help='Browse and review locally (requires .[web])')
    command.add_argument('--port', type=positive, default=5000)
    return root


def display(row: dict) -> dict:
    state, action = status(row)
    return {**row, 'warnings': json.loads(row['warnings']),
            'status': state, 'actionability': action}


def emit(value):
    print(json.dumps(redact_credentials(value), indent=2, ensure_ascii=False))


def iso_date(value):
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise argparse.ArgumentTypeError('expected YYYY-MM-DD') from exc


def score_value(value):
    number = int(value)
    if not 0 <= number <= 100:
        raise argparse.ArgumentTypeError('score must be between 0 and 100')
    return number


def notice_type(value):
    mapping = {'rfp': 'RFP', 'rfq': 'RFQ', 'rfi': 'RFI', 'ifb': 'IFB',
               **{k: k for k in ('small_purchase', 'sources_sought', 'subcontract', 'award',
                                  'amendment', 'administrative', 'unknown', 'solicitation', 'combined_synopsis',
                                  'presolicitation', 'special_notice', 'intent_to_award', 'cancelled')}}
    if value.casefold() not in mapping:
        raise argparse.ArgumentTypeError('unknown notice type')
    return mapping[value.casefold()]


def filter_rows(db, profile, args):
    relevance = {'high': 'HIGH RELEVANCE', 'moderate': 'MODERATE RELEVANCE', 'low': 'LOW RELEVANCE',
                 'irrelevant': 'IRRELEVANT', 'insufficient': 'INSUFFICIENT INFORMATION'}
    eligibility = {'eligible': ELIGIBLE, 'review': MANUAL, 'disqualified': DISQUALIFIED}
    output = []
    for row in db.all(args.source):
        if args.search and args.search.casefold() not in (row['title'] + ' ' + row['description']).casefold():
            continue
        if args.agency and args.agency.casefold() not in (row['agency'] or '').casefold():
            continue
        if args.deadline_before and (not row['due_at'] or row['due_at'][:10] > args.deadline_before):
            continue
        if args.deadline_after and (not row['due_at'] or row['due_at'][:10] < args.deadline_after):
            continue
        a = db.assessment(row['id'])
        is_stale = stale(a, row, profile) if a else None
        current = a if a and not is_stale else None
        if any((args.min_score is not None, args.relevance, args.eligibility, args.type, args.evidence,
                args.investigation, args.sort == 'score')) and not current:
            continue
        if args.evidence and current['evidence_completeness'] != args.evidence:
            continue
        if args.investigation and current['investigation_priority'] != args.investigation:
            continue
        if args.min_score is not None and current['technical_score'] < args.min_score:
            continue
        if args.relevance and current['relevance'] != relevance[args.relevance]:
            continue
        if args.eligibility and current['eligibility'] != eligibility[args.eligibility]:
            continue
        if args.type and current['classification'] != args.type:
            continue
        viewed = display(row)
        if current:
            viewed.update(status=current['status'], actionability=current['actionability'])
        output.append({key: value for key, value in viewed.items() if key in {
            'id', 'source', 'source_record_id', 'title', 'agency', 'notice_url', 'solicitation_id',
            'opportunity_type', 'due_at', 'due_precision', 'source_timezone', 'status', 'actionability',
            'last_seen_at', 'warnings', 'published_at', 'review_state'}} | {
                'assessment_stale': is_stale, 'technical_score': current['technical_score'] if current else None,
                'relevance': current['relevance'] if current else None,
                'evidence_completeness': current['evidence_completeness'] if current else None,
                'investigation_priority': current['investigation_priority'] if current else None,
                'eligibility': current['eligibility'] if current else None,
                'classification': current['classification'] if current else None})
    if args.sort == 'score':
        output.sort(key=lambda r: (-r['technical_score'], r['id']))
    else:
        output.sort(key=lambda r: (r['published_at'] or '', r['id']), reverse=True)
    return output[:args.limit]


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format='%(asctime)s level=%(levelname)s logger=%(name)s message=%(message)s')
    operation_lock = None
    try:
        ingest_source = ('sam' if args.sam_fixture else args.source or 'nyc') if args.command == 'ingest' else 'nyc'
        settings = load_settings(args.config, source=None if args.command == 'nightly' else ingest_source)
        if args.profile:
            settings = replace(settings, profile=args.profile)
        if args.db:
            settings = replace(settings, db=args.db)
        if args.command == 'nightly':
            from procurement_guru.nightly import run_nightly
            result = run_nightly(settings, args.config, sources=args.source,
                sam_request_budget=args.sam_request_budget, sam_budget_date=args.sam_budget_date,
                output_dir=args.output_dir, report_limit=args.limit)
            emit(result)
            return {'success':0, 'partial':3, 'failed':1}[result['status']]
        if args.command == 'web':
            if args.port > 65535:
                raise ValueError('port must be between 1 and 65535')
            try:
                from procurement_guru.web import create_app
            except ImportError as exc:
                raise ValueError('Web dependencies missing. Install with: pip install -e ".[web]"') from exc
            app = create_app(settings, args.profile or settings.profile, config_path=args.config)
            app.run(host='127.0.0.1', port=args.port, debug=False, use_reloader=False)
            return 0
        if args.command == 'sources':
            emit([{'name':name, **SOURCE_INFO[name]} for name in LIVE_SOURCES] +
                 [{'name':'fixture', 'access':'--fixture PATH (synthetic canonical JSON)'}])
            return 0
        if args.command in {'ingest','assess','report','init-db'} and not getattr(args, 'dry_run', False) and settings.db != ':memory:':
            operation_lock = execution_lock(settings.db)
        if args.command == 'ingest':
            if args.bulk_file and args.source != 'passport':
                raise ValueError('--bulk-file requires --source passport')
            if ingest_source == 'passport' and args.page_size is not None:
                raise ValueError('PASSPort downloads one bounded bulk file; --page-size does not apply')
            if args.eml and (args.source != 'nyscr' or args.fixture or args.sam_fixture):
                raise ValueError('--eml requires --source nyscr')
            if ingest_source == 'nyscr' and (args.days is not None or args.page_size is not None):
                raise ValueError('NYSCR local email imports use --limit; --days and --page-size do not apply')
            if ingest_source == 'undp' and args.page_size is not None:
                raise ValueError('UNDP downloads one listing; --page-size does not apply')
            overrides = {key: getattr(args, key) for key in ('days', 'limit', 'page_size', 'detail_limit', 'exhaustive', 'max_records', 'start_date', 'end_date', 'partition_days')
                         if getattr(args, key) is not None}
            if args.detail_interval is not None:
                overrides['detail_request_interval'] = args.detail_interval
            if args.detail_limit is not None and ingest_source != 'undp':
                raise ValueError('--detail-limit requires --source undp')
            if args.detail_interval is not None and ingest_source != 'undp':
                raise ValueError('--detail-interval requires --source undp')
            if args.verified_request_budget is not None:
                if ingest_source != 'sam':
                    raise ValueError('--verified-request-budget requires --source sam')
                overrides['verified_request_budget'] = args.verified_request_budget
            if args.fixture and any(getattr(args, key) is not None for key in
                    ('exhaustive', 'max_records', 'start_date', 'end_date', 'partition_days')):
                raise ValueError('Canonical fixtures use --limit; use source-shaped fixtures for exhaustive validation')
            settings = replace(settings, **overrides)
            federal_flags = args.targeted or args.broad or any(getattr(args, k) for k in ('ptype', 'naics', 'psc', 'state', 'zip'))
            if federal_flags and ingest_source != 'sam':
                raise ValueError('Federal query options require --source sam or --sam-fixture')
            if args.targeted and args.broad:
                raise ValueError('--targeted and --broad cannot be combined')
            if ingest_source == 'sam':
                filters = {}
                if args.broad:
                    filters.update(ptypes=(), naics=(), psc=(), state=None, zip=None)
                elif args.targeted:
                    profile = load_profile(args.profile or settings.profile)
                    filters.update(profile.data.get('federal_discovery', {}))
                for flag, key in [('ptype', 'ptypes'), ('naics', 'naics'), ('psc', 'psc'), ('state', 'state'), ('zip', 'zip')]:
                    if getattr(args, flag) is not None:
                        filters[key] = getattr(args, flag)
                settings = replace(settings, **filters)
                connector = SAMFixtureConnector(args.sam_fixture, settings) if args.sam_fixture else SAMConnector(settings)
            elif ingest_source == 'passport':
                from procurement_guru.connectors.passport import PASSPortConnector
                connector = PASSPortConnector(settings, path=args.bulk_file)
            elif ingest_source == 'nyscr':
                from procurement_guru.connectors.nyscr import NYSCRConnector
                connector = NYSCRConnector(settings, path=args.eml)
            else:
                connector = FixtureConnector(args.fixture, settings.limit) if args.fixture else (NYCConnector(settings) if ingest_source == 'nyc' else create_connector(ingest_source, settings))
            if args.dry_run:
                result = ingest(None, connector, dry_run=True)
            else:
                with Database(settings.db) as db:
                    result = ingest(db, connector)
            emit({**result, 'source_metadata': connector.metadata})
            return {'success': 0, 'partial': 3, 'failed': 1}[result['status']]
        with Database(settings.db) as db:
            if args.command == 'init-db':
                emit({'database': settings.db, 'schema_version': SCHEMA_VERSION})
            elif args.command == 'list':
                profile = load_profile(args.profile or settings.profile)
                rows = filter_rows(db, profile, args)
                emit(rows)
            elif args.command == 'assess':
                profile = load_profile(args.profile or settings.profile)
                result = assess_pending(db, profile, mode='all' if args.force else 'pending', source=args.source)
                emit({**result, 'profile_fingerprint': profile.fingerprint})
            elif args.command == 'report':
                profile = load_profile(args.profile or settings.profile)
                path = write_report(db, profile, args.output_dir or settings.report_dir, args.limit, source=args.source)
                emit({'report': str(path)})
            elif args.command == 'export':
                from procurement_guru.export import generate, write_export
                values = {k: ('1' if v else '0') if isinstance(v, bool) else str(v)
                          for k, v in vars(args).items() if v is not None}
                result = generate(db, load_profile(args.profile or settings.profile), values)
                paths = write_export(result, args.output_dir)
                emit({**{k: v for k, v in result.items() if k != 'files'}, 'paths': paths})
            elif args.command == 'leads':
                from procurement_guru.awards import subcontracting_leads, render_leads, CAUTION
                groups = subcontracting_leads(db,load_profile(args.profile or settings.profile),args.limit)
                if args.format == 'markdown':
                    print(redact_credentials(render_leads(groups)))
                else:
                    emit({'caution':CAUTION,'contractors':groups})
            elif args.command == 'show':
                row = db.get(args.id)
                if row is None:
                    print(f'Opportunity {args.id} not found', file=sys.stderr)
                    return 4
                profile = load_profile(args.profile or settings.profile)
                a = db.assessment(row['id'])
                row['assessment'] = a
                row['assessment_stale'] = stale(a, row, profile) if a else None
                row = display(row)
                if a and not row['assessment_stale']:
                    row.update(status=a['status'], actionability=a['actionability'])
                row['source_payload'] = json.loads(row['source_payload'])
                emit(row)
            elif args.command == 'stats':
                emit(db.stats())
        return 0
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        logging.getLogger(__name__).error('%s', redact_credentials(str(exc)))
        return 1
    finally:
        if operation_lock is not None:
            operation_lock.close()


if __name__ == '__main__':
    raise SystemExit(main())
