"""Trusted source registration shared by CLI, operations and browser controls."""
from procurement_guru.connectors.nyc_city_record import NYC_DATASET, NYCConnector
from procurement_guru.connectors.socrata import SocrataConnector, SocrataDataset

# Required application attribution from the County's open-data terms, section 5.
MONTGOMERY_ATTRIBUTION = '''The data made available here has been modified for use from its original source, which is Montgomery County, Maryland ("the County"). THE COUNTY MAKES NO REPRESENTATIONS OR WARRANTIES AS TO THE COMPLETENESS, ACCURACY, OR TIMELINESS OF ANY DATA. THE COUNTY EXPRESSLY DISCLAIMS ALL WARRANTIES, WHETHER EXPRESS OR IMPLIED, INCLUDING ANY IMPLIED WARRANTIES OF MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
THE COUNTY MAKES NO REPRESENTATION OR WARRANTY AS TO THE WEBISTE OR APPLICATION USING DATA DRAWN FROM DATA.MONTGOMERYCOUNTYMD.GOV OR FOR THE USEFULNESS OR INTEGRITY OF THE WEB SITE OR APPLICATION. The data is subject to change and possible deletion, temporarily or permanently. It is understood that the information contained in the web feed is being used at one's own risk.'''

DELAWARE = SocrataDataset(
    name='delaware', domain='data.delaware.gov', dataset_id='2hnj-zwix',
    id_field='contractnumber', published_field='opendate',
    fields={'title':'contracttitle', 'agency':'agencycode', 'solicitation_id':'contractnumber',
            'notice_url':'bidurl', 'due_at':'deadlinedate'},
    token_env='DELAWARE_SOCRATA_APP_TOKEN', validated_on='2026-11-25',
    limitations='Weekly informational open-bid snapshot, not complete/current availability. Agency is a source code. Title-only scope; verify at supplied bid URL. Publication lookback can omit older open bids; disappearance is not closure.')
MONTGOMERY = SocrataDataset(
    name='montgomery', domain='data.montgomerycountymd.gov', dataset_id='eeq6-nnwe',
    id_field='number', published_field='issuancedate',
    fields={'title':'description', 'agency':'department', 'solicitation_id':'number', 'due_at':'closingdate'},
    type_field='type', types={'rfp':'RFP', 'ifb':'IFB', 'informal':'solicitation', 'reoi':'administrative'},
    status_field='status', open_values=('active',), closed_values=('closed',),
    cancellation_field='cancelledpostponed', token_env='MONTGOMERY_SOCRATA_APP_TOKEN', validated_on='2026-11-25',
    limitations='Daily active/closed solicitation feed; cancellation/postponement overrides Active. Midnight dates lack exact times. Title-only scope; API record links are not packages. Local reserve, work geography and eligibility need review; lookbacks miss older changes.',
    attribution=MONTGOMERY_ATTRIBUTION)

SOCRATA_DATASETS = {d.name:d for d in (NYC_DATASET, DELAWARE, MONTGOMERY)}
SOURCE_INFO = {name:dict(description=f'{name} — official SODA structured API',
                          ready='Ready; token optional', limitations=d.limitations,
                          endpoint=d.endpoint, dataset=d.dataset_url,
                          schema_validated_on=d.validated_on, attribution=d.attribution,
                          credential=f'optional {d.token_env} (fallback SOCRATA_APP_TOKEN)',
                          access='official SODA 2 JSON API') for name,d in SOCRATA_DATASETS.items()}
SOURCE_INFO['nyc']['description'] = 'NYC City Record — official SODA structured API'
SOURCE_INFO['delaware']['description'] = 'Delaware Open Bids — official SODA structured API'
SOURCE_INFO['montgomery']['description'] = 'Montgomery County Solicitations — official SODA structured API'
SOURCE_INFO['sam'] = dict(description='SAM.gov — official Opportunities v2 API',
    ready='Requires SAM_API_KEY; live validation pending in this checkout (user reports successful ingestion)',
    limitations='Latest versions only; role-based quotas. Descriptions and attachments not fetched. No missing location implies remote eligibility.',
    access='official Opportunities v2 JSON API', endpoint='https://api.sam.gov/opportunities/v2/search',
    documentation='https://open.gsa.gov/api/get-opportunities-public-api/',
    credential='required SAM_API_KEY environment variable', live_validation='pending')
# Preserve established NYC/SAM ordering; additional sources default disabled for browser refresh.
SOURCE_INFO['nyscr'] = dict(description='NYS Contract Reporter — local email import',
    ready='Manual .eml input required; live email format unverified',
    limitations='No portal acquisition. Alert snapshots cannot confirm current availability. Representative email needed to validate parser; unsupported formats rejected. Website bulk automation prohibited by terms.',
    access='local .eml files only; no mailbox authentication',
    documentation='https://www.nyscr.ny.gov/Home/Contracts',
    credential='No credentials consumed; manually register and configure daily e-Alerts',
    live_validation='blocked pending representative user-received email')
SOURCE_INFO['passport'] = dict(description='PASSPort Public — official solicitation bulk file',
    ready='Public download; no vendor registration or API key required. Optional configured local bulk file.',
    limitations='Snapshot, no description/budget/subcontracting/full eligibility text. Only Released may accept responses; selections are not confirmed awards. Verify NYC timezone assumption and current package. Lookback/cap may miss older open notices/amendments.',
    endpoint='https://a0333-passportpublic.nyc.gov/dataJs/rfxData.js',
    documentation='https://a0333-passportpublic.nyc.gov/datainfo.html',
    schema_validated_on='2026-11-25', access='official public bulk data file; no JS execution',
    credential='none; QTB vendor registration remains pending', live_validation='successful 2026-11-25')
from procurement_guru.connectors.world_bank import ENDPOINT as WB_ENDPOINT, DOCUMENTATION as WB_DOCS, LIMITATIONS as WB_LIMITATIONS, VALIDATED_ON as WB_VALIDATED
SOURCE_INFO['world_bank'] = dict(description='World Bank — official procurement notices API',
    ready='Ready; public API, no key required', limitations=WB_LIMITATIONS, endpoint=WB_ENDPOINT,
    documentation=WB_DOCS, schema_validated_on=WB_VALIDATED, access='official public JSON API',
    credential='none; notice-specific eligibility remains unverified', live_validation=f'successful {WB_VALIDATED}')
from procurement_guru.connectors.undp import ENDPOINT as UNDP_ENDPOINT, LIMITATIONS as UNDP_LIMITATIONS, VALIDATED_ON as UNDP_VALIDATED
SOURCE_INFO['undp'] = dict(description='UNDP — authorized procurement notices listing HTML',
    ready='Ready; authorized listing snapshot; details opt-in, no key required', limitations=UNDP_LIMITATIONS,
    endpoint=UNDP_ENDPOINT, schema_validated_on=UNDP_VALIDATED,
    access='authorized public listing HTML; optional bounded detail reads; no redirects or documents for details',
    credential='none; eligibility remains unverified', live_validation=f'successful {UNDP_VALIDATED}')
from procurement_guru.connectors.checkbook import ENDPOINT as CB_ENDPOINT, DOCUMENTATION as CB_DOCS, LIMITATIONS as CB_LIMITATIONS
SOURCE_INFO['checkbook'] = dict(description='Checkbook NYC — registered expense contract intelligence',
    ready='Ready; anonymous XML POST; disabled by default', limitations=CB_LIMITATIONS, endpoint=CB_ENDPOINT,
    documentation=CB_DOCS, schema_validated_on='2026-11-25', access='official XML POST API',
    credential='none', live_validation='successful 2026-11-25')
LIVE_SOURCES = ('nyc', 'sam', *[n for n in SOCRATA_DATASETS if n != 'nyc'], 'nyscr', 'passport', 'world_bank', 'undp', 'checkbook')


# Optional subclass factories preserve source-specific normalization/injection.
SOCRATA_CONNECTORS = {'nyc': NYCConnector}


def create_connector(name, settings):
    if name == 'checkbook':
        from procurement_guru.connectors.checkbook import CheckbookConnector
        return CheckbookConnector(settings)
    if name == 'undp':
        from procurement_guru.connectors.undp import UNDPConnector
        return UNDPConnector(settings)
    if name == 'world_bank':
        from procurement_guru.connectors.world_bank import WorldBankConnector
        return WorldBankConnector(settings)
    if name == 'passport':
        from procurement_guru.connectors.passport import PASSPortConnector
        return PASSPortConnector(settings)
    if name == 'nyscr':
        from procurement_guru.connectors.nyscr import NYSCRConnector
        return NYSCRConnector(settings)
    if name in SOCRATA_CONNECTORS:
        return SOCRATA_CONNECTORS[name](settings)
    if name == 'sam':
        from procurement_guru.connectors.sam_gov import SAMConnector
        return SAMConnector(settings)
    return SocrataConnector(settings, SOCRATA_DATASETS[name])


def source_availability(row):
    if row.get('source') == 'world_bank':
        import json
        from procurement_guru.connectors.world_bank import availability
        return availability(json.loads(row['source_payload']))
    if row.get('source') == 'passport':
        import json
        from procurement_guru.connectors.passport import availability
        return availability(json.loads(row['source_payload']))
    if row.get('source') == 'nyscr':
        import json
        from procurement_guru.connectors.nyscr import availability
        return availability(json.loads(row['source_payload']))
    dataset = SOCRATA_DATASETS.get(row.get('source'))
    if dataset and (dataset.status_field or dataset.cancellation_field):
        import json
        return dataset.availability(json.loads(row['source_payload']))
    return None
