#!/usr/bin/env python3
"""Synthetic scale fixture and reproducible Explorer benchmark; no live sources."""
import argparse
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import time

from procurement_guru.assessment import assess
from procurement_guru.db import Database
from procurement_guru.explorer import Explorer, parse_filters
from procurement_guru.normalize import normalize_record
from procurement_guru.profile import load_profile


def seed(path, count=10000):
    now = datetime.now(timezone.utc)
    profile = load_profile()
    with Database(str(path)) as db:
        if db.connection.execute('SELECT count(*) FROM opportunities').fetchone()[0]:
            raise ValueError('Synthetic fixture requires an empty database')
        for i in range(count):
            kind = ('RFP', 'RFQ', 'award', 'RFI')[i % 4]
            due = None if i % 11 == 0 else (now + timedelta(days=(i % 45) - 10)).date().isoformat()
            scope = ('Python SQL API integration and data engineering. ' if i % 3 else
                     'Hardware supply and installation. ')
            raw = dict(source_record_id=str(i + 1), title=f'Synthetic project {i + 1} {kind}',
                       agency=f'Agency {i % 20:02d}', description=(scope * 40)[:1355],
                       notice_url=f'https://example.org/synthetic/{i + 1}',
                       published_at=(now - timedelta(days=i % 30)).date().isoformat(),
                       due_at=due, opportunity_type=kind,
                       public_scope_detail=('Published synthetic deliverables and acceptance criteria. ' * 40)[:2050])
            row = asdict(normalize_record(raw, 'fixture' if i % 2 else 'synthetic', now.isoformat()))
            row.update(first_seen_at=now.isoformat(), last_seen_at=now.isoformat())
            columns = ','.join(row)
            db.connection.execute(f'INSERT INTO opportunities({columns}) VALUES ({",".join("?" for _ in row)})', tuple(row.values()))
            db.connection.execute('INSERT INTO reviews(opportunity_id,state) VALUES (?,?)',
                                  (i + 1, 'shortlisted' if i % 101 == 0 else 'seek_subcontracting' if i % 103 == 0 else 'new'))
            if i % 7:
                a = assess(db.get(i + 1), profile, now)
                if i % 13 == 0:
                    a['engine_version'] = 'synthetic-old-engine'
                keys = ('assessed_at', 'engine_version', 'profile_fingerprint', 'content_fingerprint',
                        'technical_score', 'relevance', 'eligibility', 'classification')
                db.connection.execute('INSERT INTO assessments(opportunity_id,' + ','.join(keys) +
                    ',assessment_json) VALUES (' + ','.join('?' for _ in range(len(keys)+2)) + ')',
                    (i + 1, *(a[k] for k in keys), json.dumps(a)))
        db.connection.execute("UPDATE reviews SET notes='Synthetic reviewer decision',next_action='Read synthetic package' WHERE opportunity_id=1")
        db.connection.commit()
        sizes = db.connection.execute('SELECT count(*),sum(length(source_payload)),sum(length(description)) FROM opportunities').fetchone()
        return dict(zip(('opportunities', 'payload_bytes', 'description_bytes'), sizes))


def benchmark(path, reference=None):
    if reference is not None:
        from types import ModuleType
        baseline = ModuleType('baseline')
        exec(compile(reference, '<frozen-explorer>', 'exec'), baseline.__dict__)
    else:
        spec = importlib.util.spec_from_file_location('baseline', Path(__file__).resolve().parents[1] / 'tests/fixtures/explorer_baseline.py')
        baseline = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(baseline)
    profile, now = load_profile(), datetime.now(timezone.utc)
    for name, cls in (('before', baseline.Explorer), ('after', Explorer)):
        for workload in ('list', 'shortlist', 'dashboard', 'filtered'):
            with Database(str(path)) as db:
                explorer = cls(db, profile, now)
                original, calls = explorer.describe, [0]
                def describe(*args):
                    calls[0] += 1
                    return original(*args)
                explorer.describe = describe
                wall, cpu = time.perf_counter(), time.process_time()
                try:
                    if workload == 'dashboard':
                        explorer.metrics()
                        result = explorer.query(parse_filters({'status': 'upcoming', 'sort': 'deadline', 'per_page': '5'}))
                    else:
                        result = explorer.query(parse_filters({'source': 'fixture', 'agency': 'Agency 01'} if workload == 'filtered' else {}), shortlist=workload == 'shortlist')
                    output = {'total': result['total'], 'returned': len(result['rows'])}
                except Exception as e:
                    output = {'error': type(e).__name__, 'sqlite_name': getattr(e, 'sqlite_errorname', None)}
                print(json.dumps(dict(version=name, workload=workload, wall_seconds=round(time.perf_counter()-wall, 4), cpu_seconds=round(time.process_time()-cpu, 4), derived_calls=calls[0], **output)), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('seed', 'benchmark'))
    parser.add_argument('database', type=Path)
    parser.add_argument('--count', type=int, default=10000)
    args = parser.parse_args()
    if args.command == 'seed':
        print(json.dumps(seed(args.database, args.count)))
    else:
        benchmark(args.database)
