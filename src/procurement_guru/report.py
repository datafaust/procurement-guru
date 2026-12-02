"""Evidence-first Markdown shortlist; never promotes stale assessments."""
from datetime import datetime, timezone
import html
import json
import os
import tempfile
from pathlib import Path
import re

from procurement_guru.db import SUGGESTION_EXCLUDED_STATES
from procurement_guru.assessment import BID_TYPES, DISQUALIFIED, MANUAL, stale
from procurement_guru.connectors.registry import SOCRATA_DATASETS
from procurement_guru.normalize import safe_url
from procurement_guru.config import redact_credentials


def md(value) -> str:
    value = html.escape(str(value or 'not stated'), quote=False)
    return re.sub(r'([\\`*_{\[\]()#+.!|>~-])', r'\\\1', value).replace('\n', ' ')


def render_report(db, profile, limit=10, now=None, source=None, batch=None) -> str:
    now = now or datetime.now(timezone.utc)
    rows = redact_credentials(db.all(source))
    current, unavailable = [], 0
    for row in rows:
        assessment = db.assessment(row['id'])
        if not assessment or stale(assessment, row, profile, now):
            unavailable += 1
        else:
            current.append((row, assessment))
    current.sort(key=lambda pair: (-pair[1]['technical_score'], pair[0]['id']))
    stats = redact_credentials(db.stats())
    lines = ['# Procurement opportunity shortlist', '', f'Generated: {now.isoformat()}',
             f'Business: {md(profile.data["business_name"])}; profile {md(profile.data["version"])}',
             '', '**Technical relevance only. Comprehensive bid/no-bid score: not assessed.**',
             'Future dates do not confirm availability. All leads require human verification.', '',
             f'Total stored: {len(rows)}; current assessed: {len(current)}; stale/unassessed: {unavailable}.',
             f'High relevance: {sum(a["relevance"] == "HIGH RELEVANCE" for _, a in current)}; '
             f'manual review: {sum(a["eligibility"] == MANUAL for _, a in current)}; '
             f'confirmed disqualifications: {sum(a["eligibility"] == DISQUALIFIED for _, a in current)}; '
             f'expired: {sum(a["expired"] for _, a in current)}; '
             f'insufficient information: {sum(a["relevance"] == "INSUFFICIENT INFORMATION" for _, a in current)}.',
             '', '## Data coverage and source issues', '']
    if source is None:
        if batch is None:
            saved = db.connection.execute("SELECT id,started_at,parameters,results,status,ended_at FROM operations WHERE kind='nightly' ORDER BY id DESC LIMIT 1").fetchone()
            if saved:
                batch = json.loads(saved['results'])
                # A process can exit between inserting the operation and saving initial results.
                batch.setdefault('id', saved['id'])
                batch.setdefault('started_at', saved['started_at'])
                batch.setdefault('status', saved['status'])
                batch.setdefault('sources', {})
                batch.setdefault('planned_sources', json.loads(saved['parameters']).get('sources', []))
                if saved['status'] == 'failed':
                    batch['status'] = 'failed'
                batch['ended_at'] = saved['ended_at']
        if batch:
            lines += batch_summary(redact_credentials(batch))
    for summary in stats['sources']:
        if source and summary['source'] != source:
            continue
        lines.append(f'- {md(summary["source"])}: {summary["count"]} stored; last seen {md(summary["last_seen_at"])}; latest successful ingestion {md(summary["latest_success"])}')
    if any(s['source'] == 'sam' for s in stats['sources']) and source in {None, 'sam'}:
        lines += ['- SAM coverage: latest versions only, bounded publication searches; descriptions and attachments not fetched. Missing location does not establish remote eligibility.']
        lines += [f'- Active solicitations: {sum(a["classification"] in BID_TYPES and a["status"] == "open" for _, a in current)}; '
                  f'early-stage notices: {sum(a["classification"] in {"presolicitation", "sources_sought", "RFI", "special_notice"} for _, a in current)}; '
                  f'awards: {sum(a["classification"] == "award" for _, a in current)}.']
    if any(s['source'] == 'checkbook' for s in stats['sources']) and source in {None, 'checkbook'}:
        from procurement_guru.connectors.checkbook import LIMITATIONS
        lines.append('- Checkbook coverage: ' + LIMITATIONS)
    if any(s['source'] == 'world_bank' for s in stats['sources']) and source in {None, 'world_bank'}:
        from procurement_guru.connectors.world_bank import LIMITATIONS
        lines.append('- World Bank coverage: ' + LIMITATIONS)
    if any(s['source'] == 'undp' for s in stats['sources']) and source in {None, 'undp'}:
        from procurement_guru.connectors.undp import LIMITATIONS
        lines.append('- UNDP coverage: ' + LIMITATIONS)
    if any(s['source'] == 'nyc' for s in stats['sources']) and source in {None, 'nyc'}:
        lines += ['- NYC coverage: publication lookbacks may miss amendments; API record links may lack solicitation packages; floating deadlines assume NYC time.']
    if any(s['source'] == 'nyscr' for s in stats['sources']) and source in {None, 'nyscr'}:
        lines += ['- NYSCR coverage: local email snapshots only; live email layout unverified. A successful import does not refresh portal availability or amendments. Verify the official notice manually.']
    if any(s['source'] == 'passport' for s in stats['sources']) and source in {None, 'passport'}:
        lines += ['- PASSPort coverage: official bulk snapshot or manually saved file; no detail/package acquisition. Release lookback/cap can omit older open notices and amendments. NYC timezone assumed. M/WBE method is not proof of QTB certification; registration remains unverified. Selections Made is not a confirmed award.']
    for name, dataset in SOCRATA_DATASETS.items():
        if name != 'nyc' and any(s['source'] == name for s in stats['sources']) and source in {None, name}:
            lines.append(f'- {md(name)} coverage: {md(dataset.limitations)}')
            if dataset.attribution:
                lines += ['', dataset.attribution, '']
    # Include the latest run per source, plus recent failures even after a recovery.
    runs = [dict(r) for r in db.connection.execute('SELECT * FROM source_runs WHERE id IN '
            '(SELECT max(id) FROM source_runs GROUP BY source) OR status != \'success\' ORDER BY id DESC')]
    if source:
        runs = [r for r in runs if r['source'] == source]
    if not runs:
        lines.append('No ingestion run recorded.')
    for run in runs:
        run = redact_credentials(run)
        metadata = json.loads(run['metadata'])
        detail = metadata.get('coverage_result')
        if detail:
            lines.append(f'- Coverage {md(run["source"])}: {md(detail["state"])}; scope {md(detail["scope"])}; '
                         f'traversal exhausted: {detail["traversal_exhausted"]}; upstream {md(detail["upstream"])}; '
                         f'reason {md(detail["reason"])}; mode {md(metadata.get("ingestion_mode"))}.')
            if 'details' in detail:
                lines.append(f'- UNDP detail enrichment (separate from listing coverage): {md(json.dumps(detail["details"]))}.')
        coverage = (f"publication window {metadata.get('query_start', 'not recorded')} to "
                    f"{metadata.get('query_end_exclusive', metadata.get('query_end_inclusive', 'not recorded'))} "
                    f"{'inclusive' if 'query_end_inclusive' in metadata else 'exclusive'}; "
                    f"complete window: {metadata.get('complete_window', 'not recorded')}; "
                    f"cap reached: {metadata.get('limit_reached', 'not recorded')}")
        if run['source'] == 'passport':
            lines.append(f'- PASSPort file freshness: {md(metadata.get("last_modified"))}; SHA-256 {md(metadata.get("sha256"))}; bytes {metadata.get("bytes", "not recorded")}; matched {metadata.get("matching_records", "not recorded")} / snapshot {metadata.get("snapshot_records", "not recorded")}.')
        lines.append(f'- Run {run["id"]}, {md(run["source"])}: {md(run["status"])}; '
                     f'access {md(metadata.get("access_method"))}; validation {md(metadata.get("live_validation"))}; '
                     f'ended {md(run["ended_at"])}; fetched {run["fetched"]}, inserted {run["inserted"]}, '
                     f'updated {run["updated"]}, rejected {run["rejected"]}; '
                     f'errors {md("; ".join(json.loads(run["errors"])) or "none")}; {md(coverage)}')
    if unavailable:
        lines += ['', 'Run `assess` to refresh stale/unassessed records before shortlisting.']
    sections = {'Potentially actionable solicitation leads': [], 'Needs review: deadline/status uncertain': [],
                'Market and subcontracting/partner intelligence': [], 'Award intelligence': [],
                'Sparse evidence: investigate scope (not qualified leads)': []}
    excluded_reviews = 0
    for row, a in current:
        if row['review_state'] in SUGGESTION_EXCLUDED_STATES:
            excluded_reviews += 1
            continue
        if a['technical_score'] < profile.data['thresholds']['moderate']:
            if (a.get('investigation_priority') == 'scope_check' and a['status'] != 'closed'
                    and a['eligibility'] != DISQUALIFIED and a['classification'] != 'award'):
                sections['Sparse evidence: investigate scope (not qualified leads)'].append((row, a))
            continue
        if a['classification'] == 'award':
            sections['Award intelligence'].append((row, a))
        elif a['classification'] not in BID_TYPES:
            sections['Market and subcontracting/partner intelligence'].append((row, a))
        elif a['eligibility'] != DISQUALIFIED:
            section = 'Potentially actionable solicitation leads' if a['status'] == 'open' else 'Needs review: deadline/status uncertain'
            sections[section].append((row, a))
    lines += ['', f'Human skip/submitted/won/lost records omitted from suggestions: {excluded_reviews}.']
    if not sections['Potentially actionable solicitation leads']:
        lines += ['', 'No viable open solicitation candidates at the configured relevance threshold.']
    for heading, pairs in sections.items():
        lines += ['', '## ' + heading, '']
        lines.append(f'{len(pairs)} records; showing at most {limit}.')
        if not pairs:
            lines.append('None at the configured relevance threshold.')
        for row, a in pairs[:limit]:
            terms = '; '.join(f'{g["service_area"]}: {", ".join(g["terms"])} (+{g["contribution"]})'
                              for g in a['positive_matches'])
            lines += ['', f'### {md(row["title"])} (ID {row["id"]})', '',
                      f'- Agency: {md(row["agency"])}; type: {md(a["classification"])} '
                      f'(source: {md(row["opportunity_type"])}).',
                      f'- Technical relevance: **{a["technical_score"]}/100 — {a["relevance"]}**; '
                      f'positive {a["raw_positive_score"]}, penalty {a["negative_penalty"]}.',
                      f'- Scope evidence: {md(a.get("evidence_completeness"))}; investigation: {md(a.get("investigation_priority"))}. '
                      f'Code support: {a.get("code_support", 0)}; commercial cap reduction: {a.get("commercial_score_reduction", 0)}.',
                      f'- Supporting codes: {md("; ".join(e["field"] + "=" + e["code"] for e in a.get("code_evidence", [])))}; '
                      f'investigation hints: {md(", ".join(a.get("investigation_hints", [])))}; '
                      f'commercial signals: {md(", ".join(a.get("commercial_matches", [])))}.',
                      f'- Service areas: {md(", ".join(a["service_areas"]))}.',
                      f'- Published: {md(row["published_at"])}; response deadline: {md(row["due_at"])}; '
                      f'precision: {md(row["due_precision"])}; timezone: {md(row["source_timezone"])}; status: {a["status"]}.',
                      f'- Eligibility: **{a["eligibility"]}**; detected requirements: '
                      f'{md("; ".join(e["evidence"] for e in a["eligibility_evidence"]))}.',
                      f'- Relevance evidence: {md(terms)}.',
                      f'- Concerns: {md("; ".join(a["disqualifiers"] + a["concerns"]))}.',
                      f'- Missing information: {md("; ".join(a["missing_information"]))}.',
                      f'- Source: {md(row["source"])} / {md(row["source_record_id"])}; '
                      f'retrieved {md(row["retrieved_at"])}; assessed {md(a["assessed_at"])}.',
                      f'- Source parsing caveats: {md("; ".join(json.loads(row["warnings"])))}.',
                      f'- Human review: {md(row["review_state"])}; notes: {md(row["notes"])}.',
                      f'- Next manual action: {md(row["next_action"] or a["next_action"])}.']
            if row['source'] == 'passport':
                payload = json.loads(row['source_payload'])
                lines += [f'- PASSPort: EPIN {md(row["solicitation_id"])}; RFP-ID {md(payload.get("rfp_id"))}; BPM-ID {md(payload.get("bpm_id"))}; lifecycle {md(payload.get("status"))}; method {md(payload.get("procurement_method"))}.',
                          f'- Industry {md(payload.get("industry"))}; commodity {md(payload.get("main_commodity"))}; budget, subcontracting and full eligibility requirements: not stated.',
                          '- [Browse Public RFx](https://passport.cityofnewyork.us/page.aspx/en/rfp/request_browse_public): search EPIN if the City detail link requires login.']
            if row['source'] == 'world_bank':
                payload = json.loads(row['source_payload'])
                lines += [f'- World Bank project: {md(payload.get("project_id"))}; country: {md(row["location"])}; '
                          f'notice status: {md(payload.get("notice_status"))}; method: {md(payload.get("procurement_method_name"))}; '
                          f'local deadline time (timezone unverified): {md(payload.get("submission_deadline_time"))}.']
            if row['source'] == 'sam':
                payload = json.loads(row['source_payload'])
                set_aside = ' '.join(str(v) for v in (payload.get('typeOfSetAside') or payload.get('setAsideCode'),
                                     payload.get('typeOfSetAsideDescription') or payload.get('setAside')) if v)
                attachments = payload.get('resourceLinks')
                lines += [f'- Federal metadata: NAICS {md(payload.get("naicsCode"))}; PSC {md(payload.get("classificationCode"))}; '
                          f'set-aside {md(set_aside)}; solicitation number {md(row["solicitation_id"])}.',
                          f'- Place of performance: {md(row["location"])}; remote eligibility: unverified; '
                          f'last source update: {md(payload.get("modifiedDate") or payload.get("lastModifiedDate"))}.',
                          f'- Original federal type: {md(payload.get("type"))}; base type: {md(payload.get("baseType"))}; '
                          f'description reference: {md(payload.get("description"))}.',
                          f'- Attachment references: {len(attachments) if isinstance(attachments, list) else "not stated"}; '
                          'not downloaded; inspect source details with `show`.']
                award = payload.get('award') or {}
                awardee = award.get('awardee') if isinstance(award, dict) else None
                if isinstance(awardee, dict):
                    lines.append(f'- Awardee / potential partner research: {md(awardee.get("name"))}; no subcontract availability established.')
            url = safe_url(row['notice_url'])
            lines.append(f'- [Original source](<{url.replace(chr(62), "%3E").replace(chr(60), "%3C")}>)' if url else '- Original source: not stated')
    if source in {None,'checkbook'}:
        from procurement_guru.awards import subcontracting_leads, render_leads
        lines += ['', render_leads(subcontracting_leads(db,profile,limit,now))]
    lines += ['', '## Upcoming deadlines', '']
    upcoming = sorted(((r, a) for r, a in current if a['classification'] in BID_TYPES
                       and a['status'] == 'open' and a['eligibility'] != DISQUALIFIED and a['technical_score'] >= profile.data['thresholds']['moderate']
                       and r['review_state'] not in {'skip', 'submitted', 'won', 'lost'}), key=lambda pair: pair[0]['due_at'])
    lines += [f'- ID {r["id"]}: {md(r["title"])} — {md(r["due_at"])} ({md(r["source_timezone"])}). Verify urgency manually.'
              for r, _ in upcoming[:limit]] or ['None among current relevant solicitations.']
    return '\n'.join(lines) + '\n'


def batch_summary(batch):
    lines = ['', '### Nightly batch summary', '',
             f'Batch {batch["id"]}; ingestion/assessment outcome: **{md(batch["status"])}**; '
             f'started {md(batch["started_at"])}; ended {md(batch.get("ended_at"))}.',
             'Completion and report-write errors are recorded in the CLI JSON and Operations history.', '',
             '| Source | Import | Coverage | Upstream | Fetched / inserted / updated / rejected |',
             '| --- | --- | --- | --- | --- |']
    for name, result in batch['sources'].items():
        coverage = result.get('coverage', {})
        lines.append(f'| {md(name)} | {md(result["status"])} | {md(coverage.get("state"))} | '
                     f'{md(coverage.get("upstream"))} | {result["fetched"]} / {result["inserted"]} / '
                     f'{result["updated"]} / {result["rejected"]} |')
    missing = [name for name in batch.get('planned_sources', []) if name not in batch['sources']]
    if missing:
        lines += ['', 'Sources not completed: ' + md(', '.join(missing)) + '.']
    lines.append('')
    for name, result in batch['sources'].items():
        for error in result.get('errors', []):
            lines.append(f'- {md(name)}: {md(error)}')
    budget = batch.get('sam_budget')
    if budget:
        lines += ['', f'SAM budget ({md(budget["date"])} UTC): daily allocation {budget["daily_allocation"]}; '
                  f'previously charged {budget["previously_charged"]}; reserved {budget["reserved"]}; '
                  f'charged this batch {budget["charged"]}; uncertain usage {budget["uncertain"]}.']
    lines += [f'- {md(message)}' for message in [*batch.get('warnings', []), *batch.get('errors', [])]]
    if batch.get('error'):
        lines.append('- ' + md(batch['error']))
    return lines + ['']


def write_report(db, profile, directory: str, limit=10, source=None, batch=None) -> Path:
    now = datetime.now(timezone.utc)
    path = Path(directory) / (now.date().isoformat() + (f'-{source}' if source else '') + '.md')
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError('Report target is a symbolic link')
    content = render_report(db, profile, limit, now, source, batch)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path
