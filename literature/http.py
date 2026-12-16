"""Small rate-limited public metadata HTTP client."""
import json
import hashlib
import os
import sqlite3
import ssl
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from . import __version__

_SYSTEM_CA_FILES = (
    '/etc/ssl/cert.pem',                    # macOS system root CAs
    '/etc/ssl/certs/ca-certificates.crt',   # Debian / Ubuntu
    '/etc/pki/tls/certs/ca-bundle.crt',     # RHEL / Fedora
    '/etc/ssl/ca-bundle.pem',               # openSUSE
)
_CACHED_SSL_CONTEXT = None


def ssl_context():
    """Return a verified SSLContext that works reliably inside frozen macOS/Windows bundles."""
    global _CACHED_SSL_CONTEXT
    if _CACHED_SSL_CONTEXT is not None:
        return _CACHED_SSL_CONTEXT
    env_cafile = os.environ.get('SSL_CERT_FILE')
    env_capath = os.environ.get('SSL_CERT_DIR')
    if (env_cafile and Path(env_cafile).is_file()) or (env_capath and Path(env_capath).is_dir()):
        _CACHED_SSL_CONTEXT = ssl.create_default_context(
            cafile=env_cafile if env_cafile and Path(env_cafile).is_file() else None,
            capath=env_capath if env_capath and Path(env_capath).is_dir() else None,
        )
        return _CACHED_SSL_CONTEXT
    try:
        import certifi
        cafile = certifi.where()
        if cafile and Path(cafile).is_file():
            _CACHED_SSL_CONTEXT = ssl.create_default_context(cafile=cafile)
            return _CACHED_SSL_CONTEXT
    except Exception:
        pass
    defaults = ssl.get_default_verify_paths()
    if (defaults.cafile and Path(defaults.cafile).is_file()) or (defaults.capath and Path(defaults.capath).is_dir()):
        _CACHED_SSL_CONTEXT = ssl.create_default_context()
        return _CACHED_SSL_CONTEXT
    for candidate in _SYSTEM_CA_FILES:
        if Path(candidate).is_file():
            _CACHED_SSL_CONTEXT = ssl.create_default_context(cafile=candidate)
            return _CACHED_SSL_CONTEXT
    _CACHED_SSL_CONTEXT = ssl.create_default_context()
    return _CACHED_SSL_CONTEXT


class APIError(RuntimeError):
    pass


def https_url(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Use an HTTPS URL without embedded credentials.")
    return url


class HTTP:
    def __init__(self, timeout=30, retries=2, cache_dir=None, cache_ttl=86400, offline=False,
                 email='', ncbi_api_key='', progress=None, elsevier_api_key='', elsevier_insttoken='',
                 scopus_api_key='', embase_api_key='', s2_api_key='', openalex_api_key=''):
        self.timeout, self.retries = timeout, retries
        self.last_request = {}
        self.rate_intervals = {}
        self.cache_ttl, self.offline = cache_ttl, offline
        self.email, self.ncbi_api_key, self.progress = email, ncbi_api_key, progress
        self.elsevier_api_key = elsevier_api_key
        self.elsevier_insttoken = elsevier_insttoken
        self.scopus_api_key = scopus_api_key
        self.embase_api_key = embase_api_key
        self.s2_api_key = s2_api_key
        self.openalex_api_key = openalex_api_key
        self.cache = None
        self.response_info = {}
        self.stats = {'network_requests': 0, 'cache_hits': 0, 'retries': 0}
        if cache_dir:
            Path(cache_dir).mkdir(parents=True, exist_ok=True)
            self.cache = sqlite3.connect(Path(cache_dir) / 'metadata-cache.sqlite3')
            self.cache.execute('CREATE TABLE IF NOT EXISTS responses(key TEXT PRIMARY KEY, fetched REAL, body BLOB)')

    def close(self):
        if self.cache:
            self.cache.close()

    def cache_info(self, clear=False):
        if not self.cache:
            return {'entries': 0}
        if clear:
            with self.cache:
                self.cache.execute('DELETE FROM responses')
        row = self.cache.execute('SELECT COUNT(*),COALESCE(SUM(LENGTH(body)),0) FROM responses').fetchone()
        return {'entries': row[0], 'bytes': row[1], 'ttl_seconds': self.cache_ttl}

    def credential_for(self, provider):
        if provider == 'scopus':
            return self.scopus_api_key or self.elsevier_api_key
        if provider == 'embase':
            return self.embase_api_key or self.elsevier_api_key
        if provider == 'semanticscholar':
            return self.s2_api_key
        if provider == 'openalex':
            return self.openalex_api_key
        if provider == 'pubmed':
            return self.ncbi_api_key
        return ''

    def get(self, url, params=None, headers=None):
        https_url(url)
        params = dict(params or {})
        extra_headers = dict(headers or {})
        host = urlsplit(url).hostname
        path = urlsplit(url).path
        cache_params = dict(params)
        if host == 'eutils.ncbi.nlm.nih.gov':
            if self.email:
                params['email'] = self.email
            if self.ncbi_api_key:
                params['api_key'] = self.ncbi_api_key
        elif host == 'api.crossref.org' and self.email:
            params['mailto'] = self.email
        elif host == 'api.openalex.org':
            if self.email:
                params['mailto'] = self.email
            if self.openalex_api_key:
                params['api_key'] = self.openalex_api_key
        elif host == 'api.semanticscholar.org':
            if self.s2_api_key and 'x-api-key' not in extra_headers:
                extra_headers['x-api-key'] = self.s2_api_key
        elif host == 'api.elsevier.com':
            extra_headers.setdefault('Accept', 'application/json')
            if 'X-ELS-APIKey' not in extra_headers:
                key = self.embase_api_key or self.elsevier_api_key if '/embase' in path else self.scopus_api_key or self.elsevier_api_key
                if key:
                    extra_headers['X-ELS-APIKey'] = key
            if self.elsevier_insttoken and 'X-ELS-Insttoken' not in extra_headers:
                extra_headers['X-ELS-Insttoken'] = self.elsevier_insttoken
        target = url + (("&" if '?' in url else "?") + urlencode(sorted(params.items())) if params else "")
        cache_target = url + (("&" if '?' in url else "?") + urlencode(sorted(cache_params.items())) if cache_params else "")
        key = hashlib.sha256(cache_target.encode()).hexdigest()
        cached = self.cache.execute('SELECT fetched,body FROM responses WHERE key=?', (key,)).fetchone() if self.cache else None
        if cached and (self.offline or time.time() - cached[0] <= self.cache_ttl):
            self.stats['cache_hits'] += 1
            self.response_info = {'cached': True, 'fetched_at': datetime.fromtimestamp(cached[0], timezone.utc).isoformat()}
            return bytes(cached[1])
        if self.offline:
            raise APIError('Offline mode: this metadata request is not in the cache.')
        request_kind = 'list' if host == 'api.crossref.org' and not re.search(r'/works/[^/]+', path) else 'single'
        rate_key = (host, request_kind)
        # Polite per-host rate limits.
        if host == 'api.crossref.org' and request_kind == 'list' and not self.email:
            base_interval = 1.05
        elif host == 'api.semanticscholar.org':
            base_interval = 1.05
        elif host == 'api.elsevier.com':
            base_interval = 0.55
        elif host == 'api.openalex.org':
            base_interval = 0.15
        else:
            base_interval = 0.36
        req_headers = {"User-Agent": "mechanosensor-literature/" + __version__, **extra_headers}
        for attempt in range(self.retries + 1):
            # Under the unauthenticated NCBI limit of three requests per second.
            time.sleep(max(0, max(base_interval, self.rate_intervals.get(rate_key, 0)) - (time.monotonic() - self.last_request.get(host, 0))))
            self.last_request[host] = time.monotonic()
            try:
                request = Request(target, headers=req_headers)
                self.stats['network_requests'] += 1
                with urlopen(request, timeout=self.timeout, context=ssl_context()) as response:
                    body = response.read()
                    resp_headers = getattr(response, 'headers', {})
                    try:
                        limit = float(resp_headers.get('x-rate-limit-limit', 0))
                        interval = float(str(resp_headers.get('x-rate-limit-interval', '')).removesuffix('s'))
                        if limit > 0 and interval > 0:
                            self.rate_intervals[rate_key] = interval / limit * 1.05
                    except (ValueError, TypeError):
                        pass
                fetched = time.time()
                if self.cache:
                    with self.cache:
                        self.cache.execute('INSERT OR REPLACE INTO responses VALUES(?,?,?)', (key, fetched, body))
                self.response_info = {'cached': False, 'fetched_at': datetime.fromtimestamp(fetched, timezone.utc).isoformat()}
                return body
            except HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or attempt == self.retries:
                    if exc.code in (401, 403) and host == 'api.elsevier.com':
                        raise APIError(f"HTTP {exc.code} from {host}: check your Elsevier API key / institutional token entitlement.") from None
                    raise APIError(f"HTTP {exc.code} from {host}") from None
                retry = exc.headers.get("Retry-After", "")
                delay = 2 ** attempt
                if retry.isdigit():
                    delay = min(float(retry), 30)
                elif retry:
                    try:
                        delay = min(max(0, parsedate_to_datetime(retry).timestamp() - time.time()), 30)
                    except (ValueError, TypeError):
                        pass
                self.stats['retries'] += 1
                if self.progress:
                    self.progress(f'Retrying metadata request to {host} after HTTP {exc.code}.')
                time.sleep(delay)
            except (URLError, TimeoutError) as exc:
                if attempt == self.retries:
                    reason = str(getattr(exc, 'reason', exc) or '').strip()
                    suffix = f": {reason[:180]}" if reason else ""
                    raise APIError(f"Connection failed or timed out at {host}{suffix}") from None
                self.stats['retries'] += 1
                if self.progress:
                    self.progress(f'Retrying metadata connection to {host}.')
                time.sleep(2 ** attempt)

    def json(self, url, params=None, headers=None):
        try:
            return json.loads(self.get(url, params, headers=headers))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise APIError(f'Invalid JSON metadata response from {urlsplit(url).hostname}.') from None
