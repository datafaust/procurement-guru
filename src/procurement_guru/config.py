import os
from dataclasses import dataclass
from pathlib import Path
import tomllib

from dotenv import find_dotenv, load_dotenv


def load_environment() -> None:
    """Load one dotenv file without overriding the launching process environment."""
    explicit = os.environ.get('PROCUREMENT_GURU_ENV_FILE')
    try:
        if explicit:
            path = Path(explicit).expanduser()
            if not path.is_file():
                raise ValueError('Configured environment file is missing or not a file')
        else:
            discovered = find_dotenv(usecwd=True)
            path = Path(discovered) if discovered else None
            if path is None:
                # Editable/source installs can find their checkout from any cwd.
                checkout = Path(__file__).resolve().parents[2]
                if (checkout / 'src/procurement_guru/config.py').resolve() == Path(__file__).resolve():
                    candidate = checkout / '.env'
                    if candidate.is_file():
                        path = candidate
        if path is not None:
            # No shell evaluation or variable expansion into other settings.
            load_dotenv(path, override=False, interpolate=False, encoding='utf-8')
    except (OSError, UnicodeError):
        raise ValueError('Cannot read environment file; check access and UTF-8 encoding') from None


def redact_credentials(value):
    """Apply the existing recursive sanitizer to all configured API credentials."""
    from procurement_guru.connectors.sam_gov import sanitize
    value = sanitize(value)
    from procurement_guru.connectors.registry import SOCRATA_DATASETS
    for name in {'SAM_API_KEY', 'SOCRATA_APP_TOKEN', *[d.token_env for d in SOCRATA_DATASETS.values()]}:
        value = sanitize(value, os.environ.get(name, '').strip())
    return value


@dataclass(frozen=True)
class Settings:
    db: str = 'data/procurement.sqlite3'
    profile: str | None = None
    report_dir: str = 'data/reports'
    enabled: bool = True
    days: int = 30
    exhaustive: bool = False
    max_records: int = 100_000  # Hard scan ceiling, also in exhaustive mode.
    start_date: str | None = None  # Inclusive source-calendar publication date.
    end_date: str | None = None    # Inclusive; defaults to source-calendar today.
    partition_days: int | None = None  # SAM only; non-overlapping windows.
    limit: int = 100
    page_size: int = 100
    timeout: float = 30.0
    retries: int = 2
    request_interval: float = 0.25

    def __post_init__(self):
        from datetime import date
        if type(self.exhaustive) is not bool:
            raise ValueError('exhaustive must be boolean')
        if type(self.max_records) is not int or self.max_records < 1:
            raise ValueError('max_records must be a positive integer')
        for value in (self.start_date, self.end_date):
            if value is not None:
                if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                    raise ValueError('scope dates must use YYYY-MM-DD')
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError('scope date range is reversed')
        if self.partition_days is not None and (type(self.partition_days) is not int or not 1 <= self.partition_days <= 365):
            raise ValueError('partition_days must be between 1 and 365')
        if self.partition_days is not None and not isinstance(self, SAMSettings):
            raise ValueError('historical partitions are currently supported for SAM only')
        if type(self.enabled) is not bool:
            raise ValueError('enabled must be boolean')
        for key in ('days', 'limit', 'page_size'):
            if type(getattr(self, key)) is not int or getattr(self, key) < 1:
                raise ValueError(f'{key} must be a positive integer')
        if self.page_size > 1000:
            raise ValueError('page_size must be <= 1000')
        if type(self.retries) is not int or not 0 <= self.retries <= 5:
            raise ValueError('retries must be between 0 and 5')
        import math
        if not math.isfinite(self.timeout) or not 0 < self.timeout <= 120:
            raise ValueError('timeout must be finite and between 0 and 120 seconds')
        if not math.isfinite(self.request_interval) or self.request_interval < 0:
            raise ValueError('request_interval must be finite and nonnegative')


    @property
    def record_limit(self):
        return self.max_records if self.exhaustive else self.limit


@dataclass(frozen=True)
class CheckbookSettings(Settings):
    enabled: bool = False
    registration_after: str | None = None
    registration_before: str | None = None
    agency_code: str | None = None
    purpose: str | None = None
    industry: str | None = None
    expense_category: str | None = None
    vendor_code: str | None = None
    vendor_name: str | None = None  # Local substring filter; bounded API scan still applies.
    min_value: str | None = None
    max_value: str | None = None

    def __post_init__(self):
        super().__post_init__()
        from datetime import date
        from decimal import Decimal, InvalidOperation
        for key, length in [('agency_code',4),('purpose',100),('industry',2),
                            ('expense_category',4),('vendor_code',20),('vendor_name',200)]:
            value = getattr(self,key)
            if value is not None and (not isinstance(value,str) or not value.strip() or len(value)>length):
                raise ValueError(f'invalid Checkbook {key}')
        for key in ('registration_after','registration_before'):
            value = getattr(self,key)
            if value is not None:
                date.fromisoformat(value)
        amounts = []
        for key in ('min_value','max_value'):
            value = getattr(self,key)
            try:
                number = Decimal(str(value)) if value is not None else None
                if number is not None and (not number.is_finite() or number < 0 or len(str(value))>18):
                    raise ValueError(f'invalid Checkbook {key}')
                amounts.append(number)
            except InvalidOperation:
                raise ValueError(f'invalid Checkbook {key}') from None
        if all(a is not None for a in amounts) and amounts[0] > amounts[1]:
            raise ValueError('Checkbook value range is reversed')


@dataclass(frozen=True)
class PASSPortSettings(Settings):
    enabled: bool = False
    bulk_file: str | None = None

    def __post_init__(self):
        super().__post_init__()
        if self.bulk_file is not None and (not isinstance(self.bulk_file, str) or not self.bulk_file.strip()):
            raise ValueError('PASSPort bulk_file must be a nonempty local path')


@dataclass(frozen=True)
class NYSCRSettings(Settings):
    enabled: bool = False
    inbox_dir: str | None = None

    def __post_init__(self):
        super().__post_init__()
        if self.start_date or self.end_date:
            raise ValueError('NYSCR local email processing has no date-window filter')
        if self.inbox_dir is not None and (not isinstance(self.inbox_dir, str) or not self.inbox_dir.strip()):
            raise ValueError('NYSCR inbox_dir must be a nonempty local path')


@dataclass(frozen=True)
class UNDPSettings(Settings):
    enabled: bool = False
    detail_limit: int = 0
    detail_request_interval: float = 1.0
    detail_refresh_days: int = 7

    def __post_init__(self):
        super().__post_init__()
        if type(self.detail_limit) is not int or not 0 <= self.detail_limit <= 50:
            raise ValueError('UNDP detail_limit must be between 0 and 50')
        if type(self.detail_refresh_days) is not int or not 1 <= self.detail_refresh_days <= 365:
            raise ValueError('UNDP detail_refresh_days must be between 1 and 365')
        import math
        if not math.isfinite(self.detail_request_interval) or not 0 <= self.detail_request_interval <= 60:
            raise ValueError('UNDP detail_request_interval must be finite and between 0 and 60 seconds')


@dataclass(frozen=True)
class SAMSettings(Settings):
    max_requests: int = 10
    verified_request_budget: int | None = None
    ptypes: tuple[str, ...] = ()
    naics: tuple[str, ...] = ()
    psc: tuple[str, ...] = ()
    state: str | None = None
    zip: str | None = None

    def __post_init__(self):
        super().__post_init__()
        import re
        if type(self.max_requests) is not int or not 1 <= self.max_requests <= 100:
            raise ValueError('SAM max_requests must be between 1 and 100')
        if self.verified_request_budget is not None and (type(self.verified_request_budget) is not int or self.verified_request_budget < 1):
            raise ValueError('verified_request_budget must be a positive remaining request allowance')
        if self.days > 365 and not (self.exhaustive and self.partition_days):
            raise ValueError('SAM days must be <= 365')
        for key, pattern in [('ptypes', r'[uparsogki]'), ('naics', r'\d{6}'), ('psc', r'[A-Z0-9]{1,4}')]:
            values = getattr(self, key)
            if not isinstance(values, (list, tuple)) or any(not isinstance(v, str) or not re.fullmatch(pattern, v) for v in values):
                raise ValueError(f'invalid SAM {key} filters')
        if self.state is not None and (not isinstance(self.state, str) or not re.fullmatch(r'[A-Z]{2}', self.state)):
            raise ValueError('SAM state must be a two-letter code')
        if self.zip is not None and (not isinstance(self.zip, str) or not re.fullmatch(r'\d{5}', self.zip)):
            raise ValueError('SAM zip must be five digits')


def load_settings(path: str | None = None, *, source: str | None = 'nyc') -> Settings:
    load_environment()
    path = path or os.environ.get('PROCUREMENT_GURU_CONFIG')
    data = tomllib.loads(Path(path).read_text()) if path else {}
    options = dict(data.get(source, {})) if source is not None else {}
    if source == 'world_bank':
        options.setdefault('enabled', False)
    if source == 'undp':
        options.setdefault('enabled', False)
    from procurement_guru.connectors.registry import SOCRATA_DATASETS
    if source in SOCRATA_DATASETS:
        options.setdefault('enabled', SOCRATA_DATASETS[source].enabled_by_default)
    cls = CheckbookSettings if source == 'checkbook' else SAMSettings if source == 'sam' else NYSCRSettings if source == 'nyscr' else PASSPortSettings if source == 'passport' else UNDPSettings if source == 'undp' else Settings
    return cls(db=os.environ.get('PROCUREMENT_GURU_DB') or
                    data.get('database', {}).get('path', Settings.db),
                    profile=os.environ.get('PROCUREMENT_GURU_PROFILE') or data.get('assessment', {}).get('profile'),
                    report_dir=data.get('assessment', {}).get('report_dir', Settings.report_dir), **options)


@dataclass(frozen=True)
class NightlySettings:
    # Explicit nightly selection is independent of browser enabled flags.
    sources: tuple[str, ...] | None = None
    sam_request_budget: int | None = None
    sam_budget_date: str | None = None

    def __post_init__(self):
        from datetime import date
        from procurement_guru.connectors.registry import LIVE_SOURCES
        if self.sources is not None:
            if (not isinstance(self.sources, (tuple, list)) or not self.sources
                    or any(not isinstance(name, str) or name not in LIVE_SOURCES for name in self.sources)
                    or len(set(self.sources)) != len(self.sources)):
                raise ValueError('nightly sources must be a nonempty, unique list of registered sources')
        if self.sam_request_budget is not None and (type(self.sam_request_budget) is not int or self.sam_request_budget < 1):
            raise ValueError('nightly sam_request_budget must be a positive verified daily allocation')
        if self.sam_budget_date is not None:
            if not isinstance(self.sam_budget_date, str) or date.fromisoformat(self.sam_budget_date).isoformat() != self.sam_budget_date:
                raise ValueError('nightly sam_budget_date must use YYYY-MM-DD (UTC)')


def load_nightly_settings(path: str | None = None) -> NightlySettings:
    load_environment()
    path = path or os.environ.get('PROCUREMENT_GURU_CONFIG')
    data = tomllib.loads(Path(path).read_text()) if path else {}
    return NightlySettings(**data.get('nightly', {}))
