"""Bounded public bulk-file reads; never execute downloaded JavaScript."""
import hashlib
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from procurement_guru.connectors.base import ConnectorError, QuotaExhausted, UpstreamUnavailable

MAX_BYTES = 20_000_000


def read_bulk(settings, url, path=None, *, opener=urlopen, sleep=time.sleep):
    metadata = {'access_method': 'local_bulk_file' if path else 'official_public_bulk_file',
                'upstream_url': url, 'last_modified': None, 'etag': None}
    if path:
        target = Path(path).expanduser()
        if target.is_symlink() or not target.is_file() or target.stat().st_size > MAX_BYTES:
            raise ConnectorError('Bulk file missing, unsafe or exceeds 20 MB')
        with target.open('rb') as stream:
            payload = stream.read(MAX_BYTES + 1)
    else:
        for attempt in range(settings.retries + 1):
            try:
                request = Request(url, headers={'User-Agent':'procurement-guru/0.1 (local discovery)'})
                with opener(request, timeout=settings.timeout) as response:
                    payload = response.read(MAX_BYTES + 1)
                    metadata.update(last_modified=response.headers.get('Last-Modified'), etag=response.headers.get('ETag'))
                break
            except HTTPError as exc:
                if exc.code in {401, 403}:
                    raise UpstreamUnavailable(f'bulk HTTP {exc.code} access denied; no bypass attempted') from None
                if exc.code == 429:
                    raise QuotaExhausted('Bulk download HTTP 429; no retry attempted') from None
                # Never retry access denial or rate limiting; no alternate network routes.
                if exc.code not in {500, 502, 503, 504} or attempt == settings.retries or exc.headers.get('Retry-After'):
                    raise ConnectorError(f'Bulk download HTTP {exc.code}; retry later or import a manually saved file') from None
            except (URLError, TimeoutError, OSError):
                if attempt == settings.retries:
                    raise ConnectorError('Bulk download transport failure; retry later or import a manually saved file') from None
            sleep(2 ** attempt)
    if len(payload) > MAX_BYTES:
        raise ConnectorError('Bulk file exceeds 20 MB')
    metadata.update(bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest())
    return payload, metadata


def assigned_json(payload, variable):
    """Only a named assignment of JSON arrays is accepted; no eval/JS runtime.

    The observed City file contains literal tabs inside strings, hence strict=False.
    All trailing content still must match the wrapper exactly.
    """
    try:
        text = payload.decode('utf-8-sig')
        match = re.fullmatch(r'\s*var\s+' + re.escape(variable) + r'\s*=\s*(\[.*\])\s*;?\s*', text, re.S)
        if not match:
            raise ValueError('unexpected wrapper')
        rows = json.loads(match[1], strict=False)
        if not isinstance(rows, list):
            raise ValueError('expected array')
        return rows
    except (ValueError, UnicodeError, RecursionError):
        raise ConnectorError('Unsupported bulk schema/wrapper; file was not executed') from None
