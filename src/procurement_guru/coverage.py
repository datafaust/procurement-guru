"""Coverage describes a completed traversal, never portal-wide availability."""


def finish_coverage(connector, result, stop_reason=None):
    metadata = connector.metadata
    settings = getattr(connector, 'settings', None)
    access = metadata.get('access_method', '')
    local = connector.name == 'nyscr'
    snapshot = connector.name in {'passport', 'undp'}
    scope = 'local_email_batch' if local else 'listing_snapshot' if snapshot else 'query_window'
    exhausted = bool(metadata.get('local_batch_complete') if local else
                     metadata.get('snapshot_selection_complete') if connector.name == 'undp' else
                     metadata.get('complete_window'))
    state = stop_reason or ('partial' if result['rejected'] or not exhausted else 'exhausted')
    upstream = ('unavailable' if local else 'not_refreshed' if access in {'local_bulk_file', 'local_fixture'}
                else 'unavailable' if state == 'unavailable' else 'attempted')
    coverage = dict(state=state, scope=scope, traversal_exhausted=exhausted,
                    upstream=upstream, rejected=result['rejected'],
                    reason=stop_reason or ('records_rejected' if result['rejected'] else
                        'source_exhausted' if exhausted else
                        'safety_limit' if getattr(settings, 'exhaustive', False) and metadata.get('limit_reached') else
                        'record_limit' if metadata.get('limit_reached') else 'exhaustion_not_verified'))
    if connector.name == 'undp':
        coverage['details'] = dict(requested=metadata.get('detail_requested', 0),
                                   failed=metadata.get('detail_failed', 0),
                                   exhaustive=False)
    metadata.update(ingestion_mode='exhaustive' if getattr(settings, 'exhaustive', False) else 'bounded',
                    max_records=getattr(settings, 'max_records', None), coverage_result=coverage)
    result['coverage'] = coverage
    # Preserve bounded command exit semantics. Exhaustive incomplete runs must be visible to automation.
    if getattr(settings, 'exhaustive', False) and state != 'exhausted' and result['status'] == 'success':
        result['status'] = 'partial'
    return coverage
