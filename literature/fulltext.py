"""Authorized Open Access PDF retrieval, official Elsevier Full-Text API, local PDF index, and institutional access links."""
import hashlib
import json
import re
import time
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

    def remove_pdf(self, paper_id):
        data = self._load()
        removed = None
        kept = []
        for entry in data['entries']:
            if entry.get('paper_id') == paper_id:
                removed = entry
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
