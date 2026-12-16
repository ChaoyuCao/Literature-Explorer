"""Authorized Open Access PDF retrieval, official Elsevier Full-Text API, local PDF index, and institutional access links."""
import difflib
import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from . import __version__
from .http import APIError, https_url, ssl_context
from .sources import OPENALEX, doi

UNPAYWALL = 'https://api.unpaywall.org/v2'
EPMC_PDF = 'https://europepmc.org/backend/ptpmcrender.fcgi'
ELSEVIER_ARTICLE = 'https://api.elsevier.com/content/article/doi'

INSTITUTION_PRESETS = {
    '': {
        'id': '',
        'name': 'None (Open Access & direct DOI links)',
        'library_portal': '',
        'search_url_template': '',
        'proxy_prefix': '',
        'guidance': 'Configure your university preset or proxy URL to show one-click institutional access links beside every paper.',
    },
    'xjtu': {
        'id': 'xjtu',
        'name': "Xi'an Jiaotong University (XJTU / 西安交通大学)",
        'library_portal': 'https://www.lib.xjtu.edu.cn/',
        'search_url_template': 'https://www.lib.xjtu.edu.cn/',
        'proxy_prefix': '',
        'guidance': (
            'Connect your Mac to XJTU Campus VPN (or use CARSI / XJTU WebVPN in your browser) to open subscribed '
            'Nature, Science, Cell, Elsevier, and Wiley PDFs directly. You can also paste an XJTU WebVPN / proxy '
            'URL template below, and enable the official Elsevier Full-Text API while on XJTU VPN. '
            'Please follow XJTU Library fair-use rules (电子资源合理使用规定) and avoid bulk scraping.'
        ),
    },
    'custom': {
        'id': 'custom',
        'name': 'Custom University / Hospital Library',
        'library_portal': '',
        'search_url_template': '',
        'proxy_prefix': '',
        'guidance': 'Supply your institution proxy prefix (e.g. https://proxy.university.edu/login?url={url}) or OpenURL / library search URL.',
    },
}


def is_valid_pdf(data):
    """Verify binary payload is a real PDF document (reject HTML paywalls or bot pages)."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 512:
        return False
    return b'%PDF-' in data[:1024]


def _slug(value, max_len=48):
    cleaned = re.sub(r'[^A-Za-z0-9]+', '-', str(value or '')).strip('-')
    return (cleaned[:max_len].rstrip('-') or 'paper')


def pdf_filename(paper):
    year = re.sub(r'\D', '', str(paper.get('year') or ''))[:4] or 'nd'
    authors = paper.get('author_list') or ([paper.get('authors', '')] if paper.get('authors') else [])
    first_author = _slug((authors[0] if authors else 'unknown').split(',')[0].split()[-1], 20)
    title_slug = _slug(paper.get('title') or paper.get('doi') or paper.get('pmid') or 'article', 44)
    pid = paper.get('id')
    suffix = f'_id{pid}' if pid is not None else ''
    return f'{year}_{first_author}_{title_slug}{suffix}.pdf'


def institutional_links(paper, config=None):
    """Build transparent, browser-openable access links for a paper (no credential scraping)."""
    cfg = config or {}
    preset_id = str(cfg.get('institution_preset') or '').strip().lower()
    preset = INSTITUTION_PRESETS.get(preset_id, INSTITUTION_PRESETS[''])
    inst_name = str(cfg.get('institution_name') or '').strip() or (preset['name'] if preset_id else '')
    proxy_prefix = str(cfg.get('institution_proxy_prefix') or '').strip() or preset.get('proxy_prefix', '')
    search_tpl = str(cfg.get('institution_search_url') or '').strip() or preset.get('search_url_template', '')

    doi_val = doi(paper.get('doi'))
    pmid_val = str(paper.get('pmid') or '').strip()
    pmcid_val = str(paper.get('pmcid') or '').strip().upper()
    title_val = str(paper.get('title') or '').strip()
    article_url = str(paper.get('article_url') or '').strip()
    target_url = f'https://doi.org/{doi_val}' if doi_val else (article_url if article_url.startswith(('https://', 'http://')) else '')

    links = []
    if pmcid_val and re.fullmatch(r'PMC\d+', pmcid_val):
        links.append({
            'kind': 'pmc_oa',
            'label': f'PMC Open Access ({pmcid_val})',
            'url': f'https://pmc.ncbi.nlm.nih.gov/articles/{pmcid_val}/',
        })
    if target_url:
        vpn_label = 'Open Publisher (XJTU VPN / DOI)' if preset_id == 'xjtu' else ('Open Publisher (DOI)' if doi_val else 'Open Publisher')
        links.append({
            'kind': 'publisher',
            'label': vpn_label,
            'url': target_url,
        })
    if proxy_prefix and target_url:
        if '{url}' in proxy_prefix or '{doi}' in proxy_prefix:
            proxied = proxy_prefix.replace('{url}', quote(target_url, safe='')).replace('{doi}', quote(doi_val, safe=''))
        else:
            proxied = proxy_prefix + target_url
        if proxied.startswith(('https://', 'http://')):
            links.append({
                'kind': 'proxy',
                'label': f'Open via {inst_name or "Institution Proxy"}',
                'url': proxied,
            })
    if search_tpl:
        q = doi_val or title_val or pmid_val
        if '{query}' in search_tpl or '{doi}' in search_tpl or '{title}' in search_tpl:
            resolved = (search_tpl
                        .replace('{query}', quote(q, safe=''))
                        .replace('{doi}', quote(doi_val, safe=''))
                        .replace('{title}', quote(title_val, safe='')))
        else:
            resolved = search_tpl
        if resolved.startswith(('https://', 'http://')):
            lib_label = 'XJTU Library (思源探索)' if preset_id == 'xjtu' else f'{inst_name or "Institution"} Library'
            links.append({
                'kind': 'library',
                'label': lib_label,
                'url': resolved,
            })
    if pmid_val and pmid_val.isdigit():
        links.append({
            'kind': 'pubmed',
            'label': f'PubMed ({pmid_val})',
            'url': f'https://pubmed.ncbi.nlm.nih.gov/{pmid_val}/',
        })
    return links


class PDFStore:
    """Workspace-local PDF directory and manifest.json (keeps catalog.sqlite3 schema untouched)."""

    def __init__(self, pdf_dir):
        self.dir = Path(pdf_dir).expanduser().resolve()
        self.manifest_path = self.dir / 'manifest.json'

    def _load(self):
        if not self.manifest_path.is_file():
            return {'schema_version': 1, 'entries': []}
        try:
            data = json.loads(self.manifest_path.read_text(encoding='utf-8'))
            if isinstance(data, dict) and isinstance(data.get('entries'), list):
                return data
        except (OSError, ValueError):
            pass
        return {'schema_version': 1, 'entries': []}

    def _save(self, data):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.manifest_path.with_name('manifest.json.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(self.manifest_path)

    def list_entries(self):
        data = self._load()
        valid = []
        for entry in data['entries']:
            path = self.dir / entry.get('filename', '')
            if entry.get('filename') and path.is_file():
                valid.append({**entry, 'path': str(path)})
        return valid

    def find_local(self, paper):
        pid = paper.get('id')
        doi_val = doi(paper.get('doi'))
        pmid_val = str(paper.get('pmid') or '').strip()
        pmcid_val = str(paper.get('pmcid') or '').strip().upper()
        for entry in self.list_entries():
            if pid is not None and entry.get('paper_id') == pid:
                return entry
            if doi_val and entry.get('doi') == doi_val:
                return entry
            if pmid_val and entry.get('pmid') == pmid_val:
                return entry
            if pmcid_val and entry.get('pmcid') == pmcid_val:
                return entry
        return None

    def save_pdf(self, paper, payload, source, source_url='', original_filename=None):
        if not is_valid_pdf(payload):
            raise ValueError('The file is not a valid PDF document (missing %PDF- header).')
        self.dir.mkdir(parents=True, exist_ok=True)
        if original_filename:
            safe_base = re.sub(r'[^A-Za-z0-9._-]+', '_', Path(original_filename).name)
            if not safe_base.lower().endswith('.pdf'):
                safe_base += '.pdf'
            fname = safe_base
        else:
            fname = pdf_filename(paper)
        target = self.dir / fname
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() != hashlib.sha256(payload).hexdigest():
            stem = target.stem
            fname = f'{stem}_{hashlib.sha256(payload).hexdigest()[:8]}.pdf'
            target = self.dir / fname
        tmp = target.with_name(target.name + '.tmp')
        tmp.write_bytes(payload)
        tmp.replace(target)

        digest = hashlib.sha256(payload).hexdigest()
        record = {
            'paper_id': paper.get('id'),
            'doi': doi(paper.get('doi')),
            'pmid': str(paper.get('pmid') or '').strip(),
            'pmcid': str(paper.get('pmcid') or '').strip().upper(),
            'title': str(paper.get('title') or ''),
            'filename': fname,
            'source': source,
            'source_url': source_url,
            'sha256': digest,
            'bytes': len(payload),
            'saved_at': datetime.now(timezone.utc).isoformat(),
        }
        data = self._load()
        data['entries'] = [
            e for e in data['entries']
            if not (
                (record['paper_id'] is not None and e.get('paper_id') == record['paper_id'])
                or (record['doi'] and e.get('doi') == record['doi'])
            )
        ]
        data['entries'].append(record)
        self._save(data)
        return {**record, 'path': str(target)}

    def link_existing_pdf(self, paper, pdf_path, source='auto_scan', match_reason='', extracted_title=''):
        """Link an existing PDF already inside self.dir to a paper record in-place (no copy/rename)."""
        target = Path(pdf_path).expanduser().resolve()
        root = self.dir.resolve()
        if target.parent != root or not target.is_file():
            raise ValueError('PDF file must exist directly inside the configured PDF directory.')
        payload = target.read_bytes()
        if not is_valid_pdf(payload):
            raise ValueError('The file is not a valid PDF document (missing %PDF- header).')
        digest = hashlib.sha256(payload).hexdigest()
        record = {
            'paper_id': paper.get('id'),
            'doi': doi(paper.get('doi')),
            'pmid': str(paper.get('pmid') or '').strip(),
            'pmcid': str(paper.get('pmcid') or '').strip().upper(),
            'title': str(paper.get('title') or ''),
            'filename': target.name,
            'source': source,
            'source_url': '',
            'match_reason': match_reason,
            'extracted_title': extracted_title,
            'sha256': digest,
            'bytes': len(payload),
            'saved_at': datetime.now(timezone.utc).isoformat(),
        }
        data = self._load()
        data['entries'] = [
            e for e in data['entries']
            if not (
                (record['paper_id'] is not None and e.get('paper_id') == record['paper_id'])
                or (record['doi'] and e.get('doi') == record['doi'])
                or (e.get('filename') == target.name)
            )
        ]
        data['entries'].append(record)
        self._save(data)
        return {**record, 'path': str(target)}

    def remove_pdf(self, paper_id):
        data = self._load()
        removed = None
        kept = []
        for entry in data['entries']:
            if entry.get('paper_id') == paper_id:
                removed = entry
                if entry.get('source') != 'auto_scan':
                    path = self.dir / entry.get('filename', '')
                    if path.is_file():
                        path.unlink(missing_ok=True)
            else:
                kept.append(entry)
        data['entries'] = kept
        self._save(data)
        return removed is not None


class FullTextFetcher:
    """Polite, policy-compliant OA PDF + optional official Elsevier Full-Text API retriever."""

    def __init__(self, http, pdf_store, config=None, progress=None, timeout=35):
        self.http = http
        self.pdf_store = pdf_store
        self.config = config or {}
        self.progress = progress
        self.timeout = timeout
        self._last_host_hit = {}

    def _download_binary(self, url, headers=None, min_interval=0.75):
        https_url(url)
        host = urlsplit(url).hostname
        elapsed = time.monotonic() - self._last_host_hit.get(host, 0)
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        self._last_host_hit[host] = time.monotonic()
        req_headers = {
            'User-Agent': 'mechanosensor-literature/' + __version__,
            'Accept': 'application/pdf,application/octet-stream;q=0.9,*/*;q=0.8',
            **(headers or {}),
        }
        req = Request(url, headers=req_headers)
        try:
            with urlopen(req, timeout=self.timeout, context=ssl_context()) as resp:
                data = resp.read(50 * 1024 * 1024 + 1)
                if len(data) > 50 * 1024 * 1024:
                    raise APIError('PDF exceeds 50 MB safety cap.')
                return resp.status, data
        except HTTPError as exc:
            return exc.code, b''
        except (URLError, TimeoutError, OSError):
            return 0, b''

    def _try_pdf_url(self, paper, url, source, headers=None):
        if not url or not str(url).startswith('https://'):
            return None
        status, data = self._download_binary(url, headers=headers)
        if status == 200 and is_valid_pdf(data):
            return self.pdf_store.save_pdf(paper, data, source=source, source_url=url)
        return None

    def _oa_candidates_from_openalex(self, doi_val):
        try:
            raw = self.http.json(OPENALEX + '/works/' + quote('https://doi.org/' + doi_val, safe=''))
        except (APIError, ValueError, OSError):
            return []
        urls = []
        best = raw.get('best_oa_location') or {}
        if best.get('pdf_url'):
            urls.append(('openalex_oa', best['pdf_url']))
        for loc in raw.get('locations') or []:
            if isinstance(loc, dict) and loc.get('is_oa') and loc.get('pdf_url'):
                urls.append(('openalex_oa', loc['pdf_url']))
        oa_url = (raw.get('open_access') or {}).get('oa_url')
        if oa_url and str(oa_url).lower().endswith('.pdf'):
            urls.append(('openalex_oa', oa_url))
        return urls

    def _oa_candidates_from_unpaywall(self, doi_val):
        email = str(self.config.get('email') or '').strip()
        if not email:
            return []
        try:
            raw = self.http.json(UNPAYWALL + '/' + quote(doi_val, safe=''), {'email': email})
        except (APIError, ValueError, OSError):
            return []
        urls = []
        best = raw.get('best_oa_location') or {}
        if best.get('url_for_pdf'):
            urls.append(('unpaywall_oa', best['url_for_pdf']))
        for loc in raw.get('oa_locations') or []:
            if isinstance(loc, dict) and loc.get('url_for_pdf'):
                urls.append(('unpaywall_oa', loc['url_for_pdf']))
        return urls

    def fetch_paper(self, paper, use_elsevier_api=False, force=False):
        if not force:
            existing = self.pdf_store.find_local(paper)
            if existing:
                return {
                    'paper_id': paper.get('id'),
                    'title': paper.get('title', ''),
                    'status': 'already_local',
                    'source': existing['source'],
                    'filename': existing['filename'],
                    'path': existing['path'],
                    'links': institutional_links(paper, self.config),
                }

        if getattr(self.http, 'offline', False):
            return {
                'paper_id': paper.get('id'),
                'title': paper.get('title', ''),
                'status': 'offline_skipped',
                'reason': 'Offline mode enabled; no local PDF found.',
                'links': institutional_links(paper, self.config),
            }

        direct_candidates = []
        pmcid_val = str(paper.get('pmcid') or '').strip().upper()
        if pmcid_val and re.fullmatch(r'PMC\d+', pmcid_val):
            direct_candidates.append(('europepmc_oa', f'{EPMC_PDF}?accid={pmcid_val}&blobtype=pdf'))
        for item in paper.get('full_text_urls') or []:
            if isinstance(item, dict) and str(item.get('documentStyle', '')).lower() == 'pdf' and str(item.get('url', '')).startswith('https://'):
                direct_candidates.append(('europepmc_oa', item['url']))

        seen_urls = set()
        for source, url in direct_candidates:
            if url in seen_urls:
                continue
            seen_urls.add(url)
            saved = self._try_pdf_url(paper, url, source)
            if saved:
                return {
                    'paper_id': paper.get('id'),
                    'title': paper.get('title', ''),
                    'status': 'downloaded',
                    'source': saved['source'],
                    'filename': saved['filename'],
                    'path': saved['path'],
                    'bytes': saved['bytes'],
                    'links': institutional_links(paper, self.config),
                }

        doi_val = doi(paper.get('doi'))
        api_candidates = []
        if doi_val:
            api_candidates.extend(self._oa_candidates_from_openalex(doi_val))
            api_candidates.extend(self._oa_candidates_from_unpaywall(doi_val))

        for source, url in api_candidates:
            if url in seen_urls:
                continue
            seen_urls.add(url)
            saved = self._try_pdf_url(paper, url, source)
            if saved:
                return {
                    'paper_id': paper.get('id'),
                    'title': paper.get('title', ''),
                    'status': 'downloaded',
                    'source': saved['source'],
                    'filename': saved['filename'],
                    'path': saved['path'],
                    'bytes': saved['bytes'],
                    'links': institutional_links(paper, self.config),
                }

        elsevier_note = ''
        if use_elsevier_api and doi_val:
            els_key = str(self.config.get('elsevier_api_key') or self.config.get('scopus_api_key') or '').strip()
            if els_key:
                headers = {'X-ELS-APIKey': els_key, 'Accept': 'application/pdf'}
                inst = str(self.config.get('elsevier_insttoken') or '').strip()
                if inst:
                    headers['X-ELS-Insttoken'] = inst
                url = f"{ELSEVIER_ARTICLE}/{quote(doi_val, safe='')}?httpAccept=application/pdf"
                status, data = self._download_binary(url, headers=headers, min_interval=0.8)
                if status == 200 and is_valid_pdf(data):
                    saved = self.pdf_store.save_pdf(paper, data, source='elsevier_api', source_url=url)
                    return {
                        'paper_id': paper.get('id'),
                        'title': paper.get('title', ''),
                        'status': 'downloaded',
                        'source': saved['source'],
                        'filename': saved['filename'],
                        'path': saved['path'],
                        'bytes': saved['bytes'],
                        'links': institutional_links(paper, self.config),
                    }
                if status in (401, 403):
                    elsevier_note = ' Elsevier API returned HTTP ' + str(status) + ' (connect to XJTU VPN or configure Elsevier Insttoken).'
            else:
                elsevier_note = ' Elsevier API key not configured.'

        return {
            'paper_id': paper.get('id'),
            'title': paper.get('title', ''),
            'status': 'paywalled_or_unavailable',
            'reason': 'No Open Access PDF available.' + elsevier_note + ' Open via XJTU VPN / institutional link and attach the PDF locally.',
            'links': institutional_links(paper, self.config),
        }

    def fetch_many(self, papers, use_elsevier_api=False, force=False, max_papers=None):
        subset = list(papers[:max_papers]) if max_papers else list(papers)
        results = []
        downloaded = 0
        already_local = 0
        unavailable = 0
        for idx, paper in enumerate(subset, 1):
            if self.progress:
                self.progress(f'Full-text {idx}/{len(subset)}: checking paper #{paper.get("id")} ({paper.get("journal") or "unknown journal"})…')
            item = self.fetch_paper(paper, use_elsevier_api=use_elsevier_api, force=force)
            results.append(item)
            if item['status'] == 'downloaded':
                downloaded += 1
            elif item['status'] == 'already_local':
                already_local += 1
            else:
                unavailable += 1
            if self.progress:
                self.progress(
                    f'Full-text {idx}/{len(subset)}: {downloaded} downloaded · {already_local} already local · {unavailable} paywalled/unavailable.'
                )
        return {
            'requested': len(subset),
            'downloaded': downloaded,
            'already_local': already_local,
            'paywalled_or_unavailable': unavailable,
            'pdf_dir': str(self.pdf_store.dir),
            'results': results,
        }


_DOI_RE = re.compile(r'10\.\d{4,9}/[^\s<>"{}|\\^\[\]`()]+')
_PMCID_RE = re.compile(r'\bPMC\d{5,9}\b', re.IGNORECASE)
_PDF_TITLE_RE = re.compile(rb'/Title\s*(\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]+>)')
_PDF_SUBJ_KEY_RE = re.compile(rb'/(?:Subject|Keywords|URI)\s*(\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]+>)')
_XMP_RE = re.compile(rb'<x:xmpmeta\b.*?</x:xmpmeta>', re.DOTALL)
_STREAM_RE = re.compile(rb'stream\r?\n(.*?)\r?\nendstream', re.DOTALL)
_HTML_TAG_RE = re.compile(r'<[^>]+>')
_STOPWORDS = frozenset({
    'a', 'an', 'and', 'are', 'as', 'at', 'by', 'for', 'from', 'in', 'into',
    'is', 'of', 'on', 'or', 'that', 'the', 'to', 'via', 'with',
})
_JUNK_TITLE_RE = re.compile(
    r'^(?:untitled|document|microsoft\s+word|powerpoint|adobe|arxiv|figure\s*\d|'
    r'extended\s+data\s+fig|supplementary\s+(?:fig|table|info|data)|table\s*\d|'
    r'references?|acknowledgements?|methods?|abstract|introduction|results|discussion|'
    r'[\w.-]+\.(?:pdf|docx?|eps|ai|indd|tex|ps))$',
    re.IGNORECASE,
)


def _decode_pdf_bytes(raw_bytes):
    if not raw_bytes:
        return ''
    if raw_bytes.startswith(b'\xfe\xff'):
        text = raw_bytes[2:].decode('utf-16-be', errors='ignore')
    elif raw_bytes.startswith(b'\xff\xfe'):
        text = raw_bytes[2:].decode('utf-16-le', errors='ignore')
    else:
        try:
            text = raw_bytes.decode('utf-8')
        except UnicodeDecodeError:
            text = raw_bytes.decode('latin-1', errors='ignore')
    return re.sub(r'\s+', ' ', text.replace('\x00', '')).strip()


def _decode_pdf_string(token):
    if not token:
        return ''
    if token.startswith(b'<') and token.endswith(b'>'):
        hex_str = re.sub(rb'\s+', b'', token[1:-1])
        if len(hex_str) % 2 == 1:
            hex_str += b'0'
        try:
            return _decode_pdf_bytes(bytes.fromhex(hex_str.decode('ascii')))
        except (ValueError, UnicodeDecodeError):
            return ''
    if token.startswith(b'(') and token.endswith(b')'):
        inner = token[1:-1]
        out = bytearray()
        i = 0
        n = len(inner)
        esc_map = {ord('n'): 10, ord('r'): 13, ord('t'): 9, ord('b'): 8, ord('f'): 12,
                   ord('('): ord('('), ord(')'): ord(')'), ord('\\'): ord('\\')}
        while i < n:
            ch = inner[i]
            if ch == ord('\\') and i + 1 < n:
                nxt = inner[i + 1]
                if nxt in esc_map:
                    out.append(esc_map[nxt])
                    i += 2
                elif nxt in (10, 13):
                    i += 2
                    if nxt == 13 and i < n and inner[i] == 10:
                        i += 1
                elif ord('0') <= nxt <= ord('7'):
                    oct_digits = inner[i + 1:i + 4]
                    m = re.match(rb'[0-7]{1,3}', oct_digits)
                    if m:
                        out.append(int(m.group(0), 8) & 0xFF)
                        i += 1 + len(m.group(0))
                    else:
                        i += 2
                else:
                    out.append(nxt)
                    i += 2
            else:
                out.append(ch)
                i += 1
        return _decode_pdf_bytes(bytes(out))
    return ''


def _clean_doi_candidate(raw):
    text = str(raw or '').strip()
    text = re.sub(r'^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)', '', text, flags=re.IGNORECASE)
    text = text.rstrip('.,;:\'")]}').strip()
    for suffix in ('/pdf', '/full', '/abstract', '/epdf'):
        if text.lower().endswith(suffix):
            text = text[:-len(suffix)]
    return doi(text)


def _normalize_title(text):
    cleaned = _HTML_TAG_RE.sub(' ', str(text or ''))
    cleaned = re.sub(r'[^a-z0-9]+', ' ', cleaned.lower()).strip()
    return cleaned


def _title_words(norm_title):
    return {w for w in norm_title.split() if len(w) > 1 and w not in _STOPWORDS}


def _is_plausible_title(text):
    t = re.sub(r'\s+', ' ', str(text or '')).strip()
    if len(t) < 10 or len(t) > 420:
        return False
    if _JUNK_TITLE_RE.match(t):
        return False
    norm = _normalize_title(t)
    if len(norm.split()) < 2:
        return False
    return True


def _extract_xmp_fields(raw_pdf):
    titles, dois = [], []
    for match in _XMP_RE.finditer(raw_pdf):
        packet = match.group(0)
        if b'application/postscript' in packet or b'Adobe Illustrator' in packet:
            continue
        try:
            root = ET.fromstring(packet.decode('utf-8', errors='ignore'))
        except ET.ParseError:
            continue
        for elem in root.iter():
            tag = elem.tag.split('}')[-1].lower()
            if tag == 'title':
                parts = [t.strip() for t in elem.itertext() if t and t.strip()]
                candidate = re.sub(r'\s+', ' ', ' '.join(parts)).strip()
                if _is_plausible_title(candidate) and candidate not in titles:
                    titles.append(candidate)
            elif tag in ('doi', 'identifier'):
                val = ''.join(elem.itertext()).strip()
                for m in _DOI_RE.findall(val):
                    c = _clean_doi_candidate(m)
                    if c and c not in dois:
                        dois.append(c)
        # Also catch attribute-encoded prism:doi="..."
        for elem in root.iter():
            for attr_k, attr_v in elem.attrib.items():
                if attr_k.split('}')[-1].lower() in ('doi', 'identifier'):
                    for m in _DOI_RE.findall(attr_v):
                        c = _clean_doi_candidate(m)
                        if c and c not in dois:
                            dois.append(c)
    return titles, dois


def _extract_stream_clues(raw_pdf, max_streams=45):
    titles, dois, text_chunks = [], [], []
    inspected = 0
    for m in _STREAM_RE.finditer(raw_pdf):
        if inspected >= max_streams:
            break
        chunk = m.group(1)
        if len(chunk) < 20 or len(chunk) > 262144:
            continue
        # Only try decompressing plausible zlib headers
        if chunk[:1] != b'\x78':
            continue
        try:
            data = zlib.decompress(chunk)
        except zlib.error:
            continue
        inspected += 1
        # Check for compressed /ObjStm metadata (/Title, /Subject, etc.)
        if b'/Title' in data:
            for tm in _PDF_TITLE_RE.finditer(data):
                t = _decode_pdf_string(tm.group(1))
                if _is_plausible_title(t) and t not in titles:
                    titles.append(t)
        for dm in _DOI_RE.findall(data.decode('latin-1', errors='ignore')):
            c = _clean_doi_candidate(dm)
            if c and c not in dois:
                dois.append(c)
        # Collect printable text from early content streams (page 1 clues)
        if len(text_chunks) < 12 and (b'Tj' in data or b'TJ' in data):
            parts = []
            for sm in re.finditer(rb'\(([^()\\]{2,120})\)', data):
                s = _decode_pdf_bytes(sm.group(1))
                if s and sum(ch.isalnum() or ch.isspace() for ch in s) >= len(s) * 0.75:
                    parts.append(s)
            if parts:
                text_chunks.append(' '.join(parts))
    return titles, dois, ' '.join(text_chunks)[:6000]


def extract_pdf_metadata(pdf_path):
    """Extract title candidates, DOIs, PMCIDs, PMIDs, and first-page text clues from a PDF using stdlib only."""
    path = Path(pdf_path)
    raw = path.read_bytes()
    if not is_valid_pdf(raw):
        raise ValueError(f'{path.name} is not a valid PDF document.')

    titles, dois, pmcids, pmids = [], [], [], []
    seen_titles = set()

    def add_title(val):
        t = re.sub(r'\s+', ' ', str(val or '')).strip()
        key = _normalize_title(t)
        if key and key not in seen_titles and _is_plausible_title(t):
            seen_titles.add(key)
            titles.append(t)

    def add_doi(val):
        c = _clean_doi_candidate(val)
        if c and c not in dois:
            dois.append(c)

    # 1. XMP metadata packets (highest structured fidelity for publisher PDFs)
    xmp_titles, xmp_dois = _extract_xmp_fields(raw)
    for t in xmp_titles:
        add_title(t)
    for d in xmp_dois:
        add_doi(d)

    # 2. PDF Document Info /Title, /Subject, /Keywords, /URI
    for m in _PDF_TITLE_RE.finditer(raw):
        add_title(_decode_pdf_string(m.group(1)))
    for m in _PDF_SUBJ_KEY_RE.finditer(raw):
        decoded = _decode_pdf_string(m.group(1))
        for dm in _DOI_RE.findall(decoded):
            add_doi(dm)
        for pm in _PMCID_RE.findall(decoded):
            up = pm.upper()
            if up not in pmcids:
                pmcids.append(up)

    # 3. Raw PDF DOIs & PMCIDs (e.g. link annotations)
    raw_head = raw[:512 * 1024] + (raw[-256 * 1024:] if len(raw) > 512 * 1024 else b'')
    head_text = raw_head.decode('latin-1', errors='ignore')
    for dm in _DOI_RE.findall(head_text):
        add_doi(dm)
    for pm in _PMCID_RE.findall(head_text):
        up = pm.upper()
        if up not in pmcids:
            pmcids.append(up)

    # 4. Decompressed FlateDecode streams (ObjStm + page 1 text)
    stream_titles, stream_dois, first_page_text = _extract_stream_clues(raw)
    for t in stream_titles:
        add_title(t)
    for d in stream_dois:
        add_doi(d)
    for pm in _PMCID_RE.findall(first_page_text):
        up = pm.upper()
        if up not in pmcids:
            pmcids.append(up)

    # 5. Filename clues (PMCID, explicit PMID, DOI, or human-readable title stem)
    stem = path.stem
    for pm in _PMCID_RE.findall(stem):
        up = pm.upper()
        if up not in pmcids:
            pmcids.append(up)
    pmid_match = re.search(r'(?:^|[^0-9])pmid[_ -]?(\d{6,9})(?:[^0-9]|$)', stem, re.IGNORECASE)
    if pmid_match:
        pmids.append(pmid_match.group(1))
    elif re.fullmatch(r'\d{7,9}', stem):
        pmids.append(stem)
    for dm in _DOI_RE.findall(stem.replace('_', '/')):
        add_doi(dm)
    cleaned_stem = re.sub(r'^\d{4}_[A-Za-z-]+_', '', stem)
    cleaned_stem = re.sub(r'_id\d+$', '', cleaned_stem)
    cleaned_stem = re.sub(r'[_-]+', ' ', cleaned_stem).strip()
    if _is_plausible_title(cleaned_stem):
        add_title(cleaned_stem)

    return {
        'filename': path.name,
        'title': titles[0] if titles else '',
        'titles': titles,
        'dois': dois,
        'pmcids': pmcids,
        'pmids': pmids,
        'filename_stem': stem,
        'first_page_text': first_page_text,
    }


def _match_pdf_to_paper(meta, candidates_by_doi, candidates_by_suffix, candidates_by_pmcid,
                        candidates_by_pmid, title_index, claimed_ids):
    # 1. Exact DOI match
    for d in meta['dois']:
        paper = candidates_by_doi.get(d)
        if paper and paper['id'] not in claimed_ids:
            return paper, 'doi'

    # 2. Exact PMCID match
    for pmc in meta['pmcids']:
        paper = candidates_by_pmcid.get(pmc)
        if paper and paper['id'] not in claimed_ids:
            return paper, 'pmcid'

    # 3. Exact PMID match
    for pmid in meta['pmids']:
        paper = candidates_by_pmid.get(pmid)
        if paper and paper['id'] not in claimed_ids:
            return paper, 'pmid'

    # 4. Unique DOI article suffix in filename (e.g. s41586-022-04860-5.pdf)
    stem_low = meta['filename_stem'].lower()
    for suffix, paper in candidates_by_suffix.items():
        if paper['id'] not in claimed_ids and suffix in stem_low:
            return paper, 'doi_filename'

    # 5. Exact normalized title match
    extracted_norms = [_normalize_title(t) for t in meta['titles'] if _normalize_title(t)]
    for ext_norm in extracted_norms:
        for paper, p_norm, _ in title_index:
            if paper['id'] in claimed_ids:
                continue
            if ext_norm == p_norm:
                return paper, 'title_exact'

    # 6. High-confidence fuzzy / token title match
    best_paper, best_score, best_reason = None, 0.0, ''
    for ext_norm in extracted_norms:
        ext_words = _title_words(ext_norm)
        for paper, p_norm, p_words in title_index:
            if paper['id'] in claimed_ids:
                continue
            if len(p_norm) >= 24 and (p_norm in ext_norm or (len(ext_norm) >= 24 and ext_norm in p_norm)):
                score = 0.94
                if score > best_score:
                    best_paper, best_score, best_reason = paper, score, 'title_substring'
                continue
            ratio = difflib.SequenceMatcher(None, ext_norm, p_norm).ratio()
            overlap = (len(ext_words & p_words) / max(1, len(p_words))) if len(p_words) >= 4 else 0.0
            score = max(ratio, overlap if len(ext_words & p_words) >= 4 and len(ext_words) <= len(p_words) * 2 else 0.0)
            if score >= 0.86 and score > best_score:
                best_paper, best_score, best_reason = paper, score, 'title_fuzzy'
    if best_paper:
        return best_paper, best_reason

    # 7. Exact normalized paper title present in decompressed page-1 text
    page_norm = _normalize_title(meta.get('first_page_text', ''))
    if page_norm:
        for paper, p_norm, p_words in title_index:
            if paper['id'] in claimed_ids:
                continue
            if len(p_norm) >= 28 and len(p_words) >= 4 and p_norm in page_norm:
                return paper, 'title_page_text'

    return None, ''


def scan_and_attach_pdfs(pdf_store, papers):
    """Scan pdf_store.dir for unlinked PDFs, extract title/DOI metadata, and attach matches to library records."""
    pdf_store.dir.mkdir(parents=True, exist_ok=True)
    existing_entries = pdf_store.list_entries()
    linked_filenames = {e.get('filename') for e in existing_entries if e.get('filename')}
    claimed_ids = {e.get('paper_id') for e in existing_entries if e.get('paper_id') is not None}

    candidates_by_doi = {}
    suffix_counts = {}
    suffix_map = {}
    candidates_by_pmcid = {}
    candidates_by_pmid = {}
    title_index = []

    for paper in papers:
        pid = paper.get('id')
        if pid is None or pid in claimed_ids:
            continue
        d = doi(paper.get('doi'))
        if d:
            candidates_by_doi[d] = paper
            if '/' in d:
                suf = d.split('/', 1)[1].lower()
                if len(suf) >= 8:
                    suffix_counts[suf] = suffix_counts.get(suf, 0) + 1
                    suffix_map[suf] = paper
        pmc = str(paper.get('pmcid') or '').strip().upper()
        if pmc:
            candidates_by_pmcid[pmc] = paper
        pmid = str(paper.get('pmid') or '').strip()
        if pmid:
            candidates_by_pmid[pmid] = paper
        p_norm = _normalize_title(paper.get('title'))
        if p_norm:
            title_index.append((paper, p_norm, _title_words(p_norm)))

    candidates_by_suffix = {s: p for s, p in suffix_map.items() if suffix_counts.get(s) == 1}

    pdf_files = sorted(
        p for p in pdf_store.dir.iterdir()
        if p.is_file() and p.suffix.lower() == '.pdf' and not p.name.startswith('.')
    )

    already_linked = 0
    matched_items = []
    unmatched_items = []

    for pdf_path in pdf_files:
        if pdf_path.name in linked_filenames:
            already_linked += 1
            continue
        try:
            meta = extract_pdf_metadata(pdf_path)
        except (ValueError, OSError) as exc:
            unmatched_items.append({
                'filename': pdf_path.name,
                'extracted_title': '',
                'extracted_doi': '',
                'reason': str(exc),
            })
            continue
        paper, reason = _match_pdf_to_paper(
            meta,
            candidates_by_doi,
            candidates_by_suffix,
            candidates_by_pmcid,
            candidates_by_pmid,
            title_index,
            claimed_ids,
        )
        if paper:
            saved = pdf_store.link_existing_pdf(
                paper,
                pdf_path,
                source='auto_scan',
                match_reason=reason,
                extracted_title=meta['title'],
            )
            claimed_ids.add(paper['id'])
            linked_filenames.add(pdf_path.name)
            matched_items.append({
                'filename': pdf_path.name,
                'paper_id': paper['id'],
                'paper_title': paper.get('title', ''),
                'extracted_title': meta['title'],
                'match_by': reason,
                'bytes': saved['bytes'],
            })
        else:
            unmatched_items.append({
                'filename': pdf_path.name,
                'extracted_title': meta['title'],
                'extracted_doi': meta['dois'][0] if meta['dois'] else '',
                'reason': 'No matching paper found in local library.',
            })

    return {
        'pdf_dir': str(pdf_store.dir),
        'scanned': len(pdf_files),
        'already_linked': already_linked,
        'matched': len(matched_items),
        'unmatched': len(unmatched_items),
        'matched_items': matched_items,
        'unmatched_items': unmatched_items,
    }
