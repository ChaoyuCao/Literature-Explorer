"""Local Research Studio HTTP server with native macOS WKWebView or browser shell."""
import base64
import json
import mimetypes
import os
import platform
import queue
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from .config import DEFAULTS, SECRET_KEYS, SUPPORTED_SOURCES, load_config, public_config
from .formats import import_records, read_records
from .fulltext import INSTITUTION_PRESETS, PDFStore, institutional_links, scan_and_attach_pdfs
from .gui import metric_summary, rebuild_existing, run_engine, search_arguments
from .journals import list_journal_presets
from .reports import discover_metrics
from .sources import SOURCE_INFO
from .store import Store

ASSET_DIR = Path(__file__).resolve().parent


def open_in_file_manager(path, reveal=True):
    """Reveal a folder or file in macOS Finder, or open directly in default app (e.g. Preview)."""
    target = Path(path).expanduser().resolve()
    if sys.platform == 'darwin':
        if target.is_file() and reveal:
            subprocess.Popen(['open', '-R', str(target)])
        else:
            subprocess.Popen(['open', str(target)])
    elif os.name == 'nt':
        os.startfile(target)
    else:
        opener = shutil.which('xdg-open')
        if opener:
            subprocess.Popen([opener, str(target)])
        else:
            webbrowser.open(target.as_uri())


def pick_folder_native(initial=None, prompt='Choose Literature Explorer workspace folder'):
    """Native macOS Finder folder picker via osascript when available."""
    if sys.platform == 'darwin':
        safe_prompt = str(prompt or 'Choose folder').replace('"', '\\"')
        script = f'POSIX path of (choose folder with prompt "{safe_prompt}")'
        try:
            proc = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=120)
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip().rstrip('/')
            return None
        except (OSError, subprocess.SubprocessError):
            return None
    return None


class StudioController:
    """Thread-safe state and task runner for the Literature Explorer Studio."""

    def __init__(self, workspace=None, preferences_path=None):
        self.token = secrets.token_urlsafe(24)
        self.preferences_path = Path(preferences_path or Path.home() / 'LiteratureExplorer' / 'desktop-settings.json')
        prefs = self._read_preferences()
        initial_ws = workspace or prefs.get('workspace') or str(Path.home() / 'LiteratureExplorer')
        self.workspace = Path(initial_ws).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.metrics_path = prefs.get('metrics', '')
        self.metrics_automatic = prefs.get('metrics_automatic', not bool(self.metrics_path))
        if self.metrics_automatic or (self.metrics_path and not Path(self.metrics_path).is_file()):
            found = discover_metrics(self.workspace)
            self.metrics_path = str(found) if found else ''
            self.metrics_automatic = True

        self._lock = threading.RLock()
        self.busy = False
        self.cancel_file = None
        self.status_text = 'Ready'
        self.active_command = None
        self.logs = []
        self.analysis_counts = {}
        self.last_result = None
        self.last_report = None
        self.last_analysis_arguments = None
        self._subscribers = []
        self._discover_latest_report()

    def _read_preferences(self):
        try:
            data = json.loads(self.preferences_path.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_preferences(self):
        prefs = self._read_preferences()
        prefs.update({
            'workspace': str(self.workspace),
            'metrics': self.metrics_path,
            'metrics_automatic': self.metrics_automatic,
        })
        self.preferences_path.parent.mkdir(parents=True, exist_ok=True)
        self.preferences_path.write_text(json.dumps(prefs, indent=2), encoding='utf-8')

    @property
    def state_dir(self):
        path = self.workspace / '.literature'
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def config_path(self):
        return self.state_dir / 'literature-config.json'

    @property
    def outputs_dir(self):
        path = self.workspace / 'outputs'
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def pdfs_dir(self):
        raw_pdf_dir = ''
        if self.config_path.is_file():
            try:
                saved = json.loads(self.config_path.read_text(encoding='utf-8-sig'))
                if isinstance(saved, dict):
                    raw_pdf_dir = str(saved.get('pdf_dir') or '').strip()
            except (OSError, ValueError):
                pass
        if raw_pdf_dir and raw_pdf_dir != 'pdfs':
            cand = Path(raw_pdf_dir).expanduser()
            path = (cand if cand.is_absolute() else self.workspace / cand).resolve()
        else:
            path = (self.workspace / 'pdfs').resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def set_pdf_dir(self, path_str):
        with self._lock:
            if self.busy:
                raise ValueError('Stop the active task before changing the PDF directory.')
            cleaned = str(path_str or '').strip()
            if not cleaned:
                self.save_config_updates({'pdf_dir': 'pdfs'})
            else:
                cand = Path(cleaned).expanduser()
                target = (cand if cand.is_absolute() else self.workspace / cand).resolve()
                target.mkdir(parents=True, exist_ok=True)
                self.save_config_updates({'pdf_dir': str(target)})
            return self.state_payload()

    @property
    def pdf_store(self):
        return PDFStore(self.pdfs_dir)

    def _discover_latest_report(self):
        if not self.outputs_dir.is_dir():
            return
        htmls = sorted(self.outputs_dir.glob('*.html'), key=lambda p: p.stat().st_mtime, reverse=True)
        if htmls:
            self.last_report = htmls[0]

    def effective_config(self):
        if self.config_path.is_file():
            try:
                return load_config(str(self.config_path))
            except (OSError, ValueError):
                pass
        return load_config()

    def save_config_updates(self, updates):
        current = dict(DEFAULTS)
        if self.config_path.is_file():
            try:
                saved = json.loads(self.config_path.read_text(encoding='utf-8-sig'))
                if isinstance(saved, dict):
                    current.update({k: v for k, v in saved.items() if k in DEFAULTS})
            except (OSError, ValueError):
                pass
        for key, value in updates.items():
            if key not in DEFAULTS:
                raise ValueError(f'Unsupported config key: {key}')
            if key in SECRET_KEYS and value == '***':
                continue
            current[key] = value
        # Validate via load_config on a temp copy before writing
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / 'cfg.json'
            probe.write_text(json.dumps(current, indent=2), encoding='utf-8')
            load_config(str(probe))
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(current, indent=2), encoding='utf-8')
        if os.name != 'nt':
            try:
                os.chmod(self.config_path, 0o600)
            except OSError:
                pass
        return public_config(self.effective_config())

    def set_workspace(self, path_str):
        with self._lock:
            if self.busy:
                raise ValueError('Stop the active task before switching workspace.')
            target = Path(path_str).expanduser().resolve()
            target.mkdir(parents=True, exist_ok=True)
            self.workspace = target
            if self.metrics_automatic:
                found = discover_metrics(self.workspace)
                self.metrics_path = str(found) if found else ''
            self.last_report = None
            self._discover_latest_report()
            self._save_preferences()
            return self.state_payload()

    def _open_store(self):
        return Store(self.state_dir / 'catalog.sqlite3')

    def _metrics_info(self):
        path = (self.metrics_path or '').strip()
        if not path:
            return {'path': '', 'loaded': False, 'summary': 'No journal-metric CSV loaded.'}
        try:
            return {'path': path, 'loaded': True, 'summary': metric_summary(path)}
        except (ValueError, OSError) as exc:
            return {'path': path, 'loaded': False, 'summary': f'CSV error: {exc}'}

    def _sources_status(self):
        cfg = self.effective_config()
        out = []
        for key in SUPPORTED_SOURCES:
            info = dict(SOURCE_INFO[key])
            if info.get('requires_key'):
                info['configured'] = any(bool(cfg.get(k)) for k in info.get('required_keys', ()))
            else:
                info['configured'] = True
            info['has_optional_key'] = any(bool(cfg.get(k)) for k in info.get('optional_keys', ()))
            out.append(info)
        return out

    def state_payload(self):
        store = self._open_store()
        try:
            paper_count = store.db.execute('SELECT COUNT(*) FROM papers').fetchone()[0]
            job_count = store.db.execute("SELECT COUNT(*) FROM jobs WHERE kind='search'").fetchone()[0]
            collections = [r[0] for r in store.db.execute('SELECT name FROM collections ORDER BY name')]
            tags = [r[0] for r in store.db.execute('SELECT DISTINCT tag FROM paper_tags ORDER BY tag')]
            reviewed_count = store.db.execute("SELECT COUNT(*) FROM library_notes WHERE status != 'unreviewed'").fetchone()[0]
            favorite_count = store.db.execute('SELECT COUNT(*) FROM library_notes WHERE favorite = 1').fetchone()[0]
        finally:
            store.close()
        pdf_dir_path = self.pdfs_dir
        pdf_count = len(self.pdf_store.list_entries())
        cfg = self.effective_config()
        with self._lock:
            return {
                'version': __version__,
                'platform': platform.system(),
                'machine': platform.machine(),
                'workspace': str(self.workspace),
                'pdf_dir': str(pdf_dir_path),
                'pdf_dir_is_custom': pdf_dir_path.resolve() != (self.workspace / 'pdfs').resolve(),
                'sources': self._sources_status(),
                'journal_presets': list_journal_presets(),
                'institution_presets': list(INSTITUTION_PRESETS.values()),
                'institution': {
                    'preset': cfg.get('institution_preset', ''),
                    'name': cfg.get('institution_name', '') or INSTITUTION_PRESETS.get(cfg.get('institution_preset', ''), {}).get('name', ''),
                },
                'metrics': self._metrics_info(),
                'stats': {
                    'papers': paper_count,
                    'pdfs': pdf_count,
                    'searches': job_count,
                    'reviewed': reviewed_count,
                    'favorites': favorite_count,
                    'collections': collections,
                    'tags': tags,
                },
                'job': {
                    'busy': self.busy,
                    'command': self.active_command,
                    'status': self.status_text,
                    'logs': list(self.logs[-120:]),
                    'counts': dict(self.analysis_counts),
                    'last_result': self.last_result,
                    'last_report': self.last_report.name if self.last_report and self.last_report.is_file() else None,
                    'can_resume_analysis': bool(self.last_analysis_arguments),
                },
            }

    def list_library(self, params):
        store = self._open_store()
        cfg = self.effective_config()
        pdf_store = self.pdf_store
        try:
            year_from = int(params['year_from']) if params.get('year_from') else None
            year_to = int(params['year_to']) if params.get('year_to') else None
            papers = store.list_papers(
                text=params.get('text') or None,
                author=params.get('author') or None,
                journal=params.get('journal') or None,
                status=params.get('status') or None,
                tag=params.get('tag') or None,
                collection=params.get('collection') or None,
                favorite=str(params.get('favorite') or '').lower() in ('1', 'true', 'yes'),
                year_from=year_from,
                year_to=year_to,
            )
            for p in papers:
                p['local_pdf'] = pdf_store.find_local(p)
                p['access_links'] = institutional_links(p, cfg)
            downloaded_count = sum(1 for p in papers if p['local_pdf'])
            undownloaded_count = len(papers) - downloaded_count
            pdf_status = str(params.get('pdf_status') or '').strip().lower()
            if pdf_status == 'downloaded':
                filtered = [p for p in papers if p['local_pdf']]
            elif pdf_status == 'undownloaded':
                filtered = [p for p in papers if not p['local_pdf']]
            else:
                filtered = papers
            collections = [r[0] for r in store.db.execute('SELECT name FROM collections ORDER BY name')]
            tags = [r[0] for r in store.db.execute('SELECT DISTINCT tag FROM paper_tags ORDER BY tag')]
            return {
                'papers': filtered,
                'total': len(filtered),
                'all_total': len(papers),
                'downloaded_count': downloaded_count,
                'undownloaded_count': undownloaded_count,
                'pdf_dir': str(self.pdfs_dir),
                'collections': collections,
                'tags': tags,
            }
        finally:
            store.close()

    def scan_pdfs_dir(self):
        store = self._open_store()
        try:
            papers = store.list_papers()
            return scan_and_attach_pdfs(self.pdf_store, papers)
        finally:
            store.close()

    def get_paper(self, paper_id):
        store = self._open_store()
        cfg = self.effective_config()
        try:
            paper = store.get(int(paper_id))
            paper['library'] = store.annotation(int(paper_id))
            paper['local_pdf'] = self.pdf_store.find_local(paper)
            paper['access_links'] = institutional_links(paper, cfg)
            return paper
        finally:
            store.close()

    def attach_paper_pdf(self, paper_id, filename, b64_content):
        if not b64_content:
            raise ValueError('Select a PDF file to attach.')
        try:
            raw = base64.b64decode(b64_content, validate=True)
        except (ValueError, TypeError):
            raise ValueError('Invalid base64 PDF upload.') from None
        store = self._open_store()
        try:
            paper = store.get(int(paper_id))
        finally:
            store.close()
        return self.pdf_store.save_pdf(paper, raw, source='manual_attach', original_filename=filename or None)

    def remove_paper_pdf(self, paper_id):
        return {'removed': self.pdf_store.remove_pdf(int(paper_id))}

    def start_fulltext_fetch(self, payload):
        args = ['fulltext', '--fetch', '--pdf-dir', str(self.pdfs_dir)]
        paper_ids = [str(i) for i in (payload.get('paper_ids') or [])]
        if paper_ids:
            args.extend(['--library', '--ids', *paper_ids])
        elif payload.get('search_id'):
            args.extend(['--search-id', str(payload['search_id'])])
        else:
            args.append('--library')
        if payload.get('use_elsevier_api'):
            args.append('--use-elsevier-api')
        if payload.get('force'):
            args.append('--force')
        if payload.get('max_papers'):
            args.extend(['--max-papers', str(int(payload['max_papers']))])
        self._launch(args, offline=bool(payload.get('offline')), label='fulltext')
        return {'started': True}

    def annotate_paper(self, paper_id, payload):
        store = self._open_store()
        try:
            pid = int(paper_id)
            current = store.annotation(pid)
            desired_tags = payload.get('tags')
            add_tags, remove_tags = (), ()
            if isinstance(desired_tags, list):
                cleaned = [str(t).strip() for t in desired_tags if str(t).strip()]
                add_tags = cleaned
                remove_tags = [t for t in current['tags'] if t not in cleaned]
            updated = store.annotate(
                pid,
                note=payload.get('note') if 'note' in payload else None,
                favorite=bool(payload['favorite']) if 'favorite' in payload else None,
                status=payload.get('status') if 'status' in payload else None,
                tags=add_tags,
                remove_tags=remove_tags,
            )
            if isinstance(payload.get('collections'), list):
                desired_cols = {str(c).strip() for c in payload['collections'] if str(c).strip()}
                for col in desired_cols - set(current['collections']):
                    store.collection(col, add=[pid])
                for col in set(current['collections']) - desired_cols:
                    store.collection(col, remove=[pid])
                updated = store.annotation(pid)
            return {'id': pid, 'library': updated}
        finally:
            store.close()

    def list_history(self):
        store = self._open_store()
        try:
            rows = [dict(r) for r in store.db.execute("SELECT * FROM jobs WHERE kind='search' ORDER BY id DESC")]
            return {'jobs': rows}
        finally:
            store.close()

    def list_reports(self):
        items = []
        if self.outputs_dir.is_dir():
            for html_file in sorted(self.outputs_dir.glob('*.html'), key=lambda p: p.stat().st_mtime, reverse=True):
                stat = html_file.stat()
                is_ref = html_file.name.endswith('.references.html')
                json_file = html_file.with_suffix('.json') if not is_ref else html_file.with_name(html_file.name.replace('.references.html', '.references.json'))
                meta = {
                    'name': html_file.name,
                    'kind': 'references' if is_ref else 'report',
                    'bytes': stat.st_size,
                    'modified': datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
                    'has_json': json_file.is_file(),
                    'json_name': json_file.name if json_file.is_file() else None,
                    'paper_count': None,
                    'query': '',
                    'source': '',
                }
                if not is_ref and json_file.is_file():
                    try:
                        # Quick read for summary metadata
                        raw = json.loads(json_file.read_text(encoding='utf-8-sig'))
                        meta['paper_count'] = len(raw.get('papers', []))
                        meta['query'] = (raw.get('search') or {}).get('query', '')
                        meta['source'] = (raw.get('search') or {}).get('source', '')
                    except (OSError, ValueError):
                        pass
                items.append(meta)
        return {'reports': items}

    def import_upload(self, filename, content_text, fmt=None, collection=None):
        suffix = Path(filename or 'import.ris').suffix or '.ris'
        with tempfile.TemporaryDirectory(prefix='lit-import-') as tmp:
            temp_file = Path(tmp) / (Path(filename).name if filename else f'upload{suffix}')
            temp_file.write_text(content_text, encoding='utf-8')
            records = read_records(temp_file, fmt or None)
        store = self._open_store()
        try:
            return import_records(store, records, 'import:' + (Path(filename).name if filename else 'upload'), collection or None)
        finally:
            store.close()

    def upload_metrics_csv(self, filename, content_text):
        dest = self.state_dir / 'journal-metrics.csv'
        with tempfile.TemporaryDirectory(prefix='lit-metrics-') as tmp:
            probe = Path(tmp) / (Path(filename).name if filename else 'journal-metrics.csv')
            probe.write_text(content_text, encoding='utf-8')
            summary = metric_summary(probe)
            shutil.copy2(probe, dest)
        with self._lock:
            self.metrics_path = str(dest)
            self.metrics_automatic = False
            self._save_preferences()
        return {'path': str(dest), 'loaded': True, 'summary': summary}

    def clear_metrics_csv(self):
        with self._lock:
            self.metrics_path = ''
            self.metrics_automatic = False
            self._save_preferences()
        return self._metrics_info()

    def _emit(self, event_type, data):
        packet = {'type': event_type, 'data': data, 'ts': datetime.now(timezone.utc).isoformat()}
        dead = []
        for q in list(self._subscribers):
            try:
                q.put_nowait(packet)
            except queue.Full:
                dead.append(q)
        for q in dead:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def subscribe(self):
        q = queue.Queue(maxsize=256)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q):
        if q in self._subscribers:
            self._subscribers.remove(q)

    def _output_path(self, prefix):
        return self.outputs_dir / f"{prefix}-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"

    def _metric_args(self):
        if self.metrics_path and Path(self.metrics_path).is_file():
            metric_summary(self.metrics_path)
            return ['--journal-metrics', self.metrics_path]
        return ['--no-journal-metrics']

    def start_search(self, payload):
        query = str(payload.get('query') or '')
        sources = payload.get('sources') or []
        limit = str(payload.get('limit') if payload.get('limit') is not None else '')
        sort = str(payload.get('sort') or 'relevance')
        filters = {}
        for key in ('date_from', 'date_to', 'author', 'journal', 'article_type'):
            val = str(payload.get(key) or '').strip()
            if val:
                filters[key] = val
        presets = [str(p).strip() for p in (payload.get('journal_presets') or []) if str(p).strip()]
        if presets:
            filters['journal_preset'] = presets
        custom_journals = [str(j).strip() for j in (payload.get('journals') or []) if str(j).strip()]
        if custom_journals:
            filters['journals'] = custom_journals
        output = self._output_path('search')
        args = search_arguments(
            query, sources, limit, sort, filters, output,
            self.metrics_path,
            bool(payload.get('retrieve_references')),
            bool(payload.get('citation_network')),
        )
        if payload.get('retrieve_references') or payload.get('citation_network'):
            self.last_analysis_arguments = [
                'references', '--report', str(output),
                '--output', str(output.with_name(output.stem + '-analysis.json')),
                '--references-output', str(output.with_suffix('.references.json')),
                *self._metric_args(),
            ]
            if payload.get('citation_network'):
                self.last_analysis_arguments.append('--citation-network')
        self._launch(args, offline=bool(payload.get('offline')), label='search')
        return {'started': True, 'output': output.name}

    def start_history_action(self, action, payload):
        if action == 'merge':
            ids = [str(i) for i in (payload.get('search_ids') or [])]
            if not ids:
                raise ValueError('Select one or more searches to merge.')
            args = ['merge', '--search-ids', *ids, '--output', str(self._output_path('merged-history')), *self._metric_args()]
            self._launch(args, offline=bool(payload.get('offline')), label='merge')
        elif action == 'resume':
            sid = str(payload.get('search_id') or '')
            if not sid:
                raise ValueError('Select one interrupted or failed search to resume.')
            args = ['resume', sid, '--output', str(self._output_path('resumed')), *self._metric_args()]
            self._launch(args, offline=bool(payload.get('offline')), label='resume')
        elif action == 'report-selection':
            ids = [str(i) for i in (payload.get('paper_ids') or [])]
            if not ids:
                raise ValueError('Select one or more papers first.')
            args = ['visualize', '--library', '--ids', *ids, '--output', str(self._output_path('selected-papers')), *self._metric_args()]
            self._launch(args, offline=bool(payload.get('offline')), label='visualize')
        else:
            raise ValueError('Unknown history action.')
        return {'started': True}

    def start_analysis(self, action, payload):
        seed_mode = payload.get('seed_mode', 'latest')
        if seed_mode == 'library':
            ids = [str(i) for i in (payload.get('paper_ids') or [])]
            if not ids:
                raise ValueError('Select seed papers from your library first.')
            seed_args = ['--library', '--ids', *ids]
        elif seed_mode == 'searches':
            ids = [str(i) for i in (payload.get('search_ids') or [])]
            if not ids:
                raise ValueError('Select seed searches from your history first.')
            seed_args = ['--search-ids', *ids]
        else:
            report_name = payload.get('report_name')
            if report_name:
                target = (self.outputs_dir / Path(report_name).name).with_suffix('.json')
            elif self.last_report:
                target = self.last_report.with_suffix('.json')
            else:
                raise ValueError('Run a search or choose an existing JSON report first.')
            if not target.is_file():
                raise ValueError('Selected report JSON file does not exist.')
            seed_args = ['--report', str(target)]

        if action == 'references':
            args = ['references', *seed_args, '--output', str(self._output_path('references')), *self._metric_args()]
            if payload.get('citation_network'):
                args.append('--citation-network')
            self.last_analysis_arguments = args
            self._launch(args, offline=bool(payload.get('offline')), label='references')
        elif action == 'resolve':
            ref_name = payload.get('references_file') or (self.last_result or {}).get('references')
            if not ref_name:
                raise ValueError('Retrieve reference lists first or specify a .references.json file.')
            ref_path = Path(ref_name)
            if not ref_path.is_absolute():
                ref_path = self.outputs_dir / ref_path.name
            args = ['resolve-references', *seed_args, '--references-file', str(ref_path),
                    '--output', str(self._output_path('resolved-references')), *self._metric_args()]
            if payload.get('citation_network'):
                args.append('--citation-network')
            self.last_analysis_arguments = args
            self._launch(args, offline=bool(payload.get('offline')), label='resolve-references')
        elif action == 'discover':
            limit = int(payload.get('limit') or 100)
            if limit < 1:
                raise ValueError('Discovery limit must be positive.')
            direction = payload.get('direction') or 'references'
            args = ['discover', *seed_args, '--direction', direction, '--limit', str(limit),
                    '--output', str(self._output_path('discovery')), *self._metric_args()]
            self.last_analysis_arguments = args
            self._launch(args, offline=bool(payload.get('offline')), label='discover')
        elif action == 'resume':
            if not self.last_analysis_arguments:
                raise ValueError('No previous citation analysis or discovery run to resume.')
            self._launch(self.last_analysis_arguments, offline=bool(payload.get('offline')), label='resume-analysis')
        else:
            raise ValueError('Unknown analysis action.')
        return {'started': True}

    def apply_metrics_to_report(self, report_name):
        if not self.metrics_path or not Path(self.metrics_path).is_file():
            raise ValueError('Upload or select a journal-metric CSV first.')
        target = (self.outputs_dir / Path(report_name).name).with_suffix('.json')
        if not target.is_file():
            raise ValueError('Selected JSON report does not exist.')
        output = self._output_path('report-with-if')
        self._launch(['apply-metrics', '--output', str(output)], report_file=target, label='apply-metrics')
        return {'started': True}

    def cancel_active(self):
        with self._lock:
            if self.busy and self.cancel_file:
                self.cancel_file.touch()
                self.status_text = 'Stopping after current request…'
                self._emit('status', {'status': self.status_text})
                return {'cancelling': True}
            return {'cancelling': False}

    def _launch(self, args, offline=False, report_file=None, label='task'):
        with self._lock:
            if self.busy:
                raise ValueError('Another search or analysis is already running.')
            self.busy = True
            self.active_command = label
            self.status_text = f'Running {label}…'
            self.logs = [f'Starting {label}…']
            self.analysis_counts = {}
            self.cancel_file = self.state_dir / ('studio-cancel-' + datetime.now().strftime('%Y%m%d%H%M%S%f'))
        self._emit('started', {'command': label, 'status': self.status_text})
        events = queue.Queue()

        def worker():
            if report_file:
                rebuild_existing(report_file, args[args.index('--output') + 1], events, self.metrics_path or None)
            else:
                global_args = ['--state', str(self.state_dir)]
                if self.config_path.is_file():
                    global_args.extend(['--config', str(self.config_path)])
                if offline:
                    global_args.append('--offline')
                run_engine([*global_args, *args], str(self.workspace), events, self.cancel_file)

        def pump():
            t = threading.Thread(target=worker, daemon=True)
            t.start()
            while True:
                event = events.get()
                kind = event[0]
                if kind == 'progress':
                    with self._lock:
                        self.logs.append(event[1])
                    self._emit('progress', {'message': event[1]})
                elif kind == 'counts':
                    with self._lock:
                        self.analysis_counts[event[1]['stage']] = event[1]
                    self._emit('counts', event[1])
                else:
                    with self._lock:
                        self.busy = False
                        self.active_command = None
                        if self.cancel_file:
                            self.cancel_file.unlink(missing_ok=True)
                        if kind == 'error':
                            self.status_text = 'Failed: ' + event[1]
                            self.logs.append('Error: ' + event[1])
                            payload = {'ok': False, 'code': 1, 'error': event[1]}
                        else:
                            _, code, result, details = event
                            self.last_result = result
                            if isinstance(result, dict) and result.get('dashboard'):
                                self.last_report = Path(result['dashboard'])
                            self.status_text = (
                                'Completed' if code == 0
                                else 'Stopped — partial results saved' if code == 130
                                else 'Completed with warnings'
                            )
                            if details:
                                self.logs.append(details)
                            payload = {
                                'ok': code == 0,
                                'code': code,
                                'result': result,
                                'details': details,
                                'status': self.status_text,
                                'report_name': self.last_report.name if self.last_report and self.last_report.is_file() else None,
                            }
                    self._emit('done', payload)
                    break

        threading.Thread(target=pump, daemon=True).start()


def make_handler(controller):
    class StudioHandler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, format, *args):
            return

        def _send(self, status, body, content_type='application/json; charset=utf-8'):
            if isinstance(body, str):
                raw = body.encode('utf-8')
            elif isinstance(body, (dict, list)):
                raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8')
            else:
                raw = body
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self):
            length = int(self.headers.get('Content-Length') or 0)
            if length > 25 * 1024 * 1024:
                raise ValueError('Request payload is too large (max 25 MB).')
            raw = self.rfile.read(length) if length else b'{}'
            return json.loads(raw.decode('utf-8'))

        def _check_token(self):
            supplied = self.headers.get('X-Studio-Token', '')
            if not secrets.compare_digest(supplied, controller.token):
                self._send(HTTPStatus.FORBIDDEN, {'error': 'Invalid studio session token.'})
                return False
            return True

        def do_GET(self):
            parsed = urlsplit(self.path)
            path = parsed.path
            query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            try:
                if path == '/' or path == '/index.html':
                    html_text = (ASSET_DIR / 'studio.html').read_text(encoding='utf-8')
                    html_text = (
                        html_text
                        .replace('__STUDIO_TOKEN_JSON__', json.dumps(controller.token))
                        .replace('__STUDIO_TOKEN_VALUE__', controller.token)
                        .replace('__APP_VERSION__', __version__)
                    )
                    self._send(HTTPStatus.OK, html_text, 'text/html; charset=utf-8')
                elif path == '/studio.css':
                    self._send(HTTPStatus.OK, (ASSET_DIR / 'studio.css').read_bytes(), 'text/css; charset=utf-8')
                elif path == '/studio.js':
                    self._send(HTTPStatus.OK, (ASSET_DIR / 'studio.js').read_bytes(), 'application/javascript; charset=utf-8')
                elif path == '/favicon.ico':
                    self._send(HTTPStatus.NO_CONTENT, b'', 'image/x-icon')
                elif path == '/api/state':
                    self._send(HTTPStatus.OK, controller.state_payload())
                elif path == '/api/config':
                    self._send(HTTPStatus.OK, public_config(controller.effective_config()))
                elif path == '/api/library':
                    self._send(HTTPStatus.OK, controller.list_library(query))
                elif path.startswith('/api/papers/'):
                    pid = path.split('/')[3]
                    self._send(HTTPStatus.OK, controller.get_paper(pid))
                elif path == '/api/history':
                    self._send(HTTPStatus.OK, controller.list_history())
                elif path == '/api/reports':
                    self._send(HTTPStatus.OK, controller.list_reports())
                elif path == '/api/events':
                    self._serve_sse()
                elif path.startswith('/reports/'):
                    name = Path(unquote(path[len('/reports/'):])).name
                    target = (controller.outputs_dir / name).resolve()
                    if target.parent != controller.outputs_dir.resolve() or not target.is_file():
                        self._send(HTTPStatus.NOT_FOUND, {'error': 'Report not found.'})
                        return
                    mime = mimetypes.guess_type(target.name)[0] or 'application/octet-stream'
                    self._send(HTTPStatus.OK, target.read_bytes(), mime + ('; charset=utf-8' if mime.startswith('text/') or mime == 'application/json' else ''))
                elif path.startswith('/pdfs/'):
                    name = Path(unquote(path[len('/pdfs/'):])).name
                    target = (controller.pdfs_dir / name).resolve()
                    if target.parent != controller.pdfs_dir.resolve() or not target.is_file():
                        self._send(HTTPStatus.NOT_FOUND, {'error': 'PDF not found.'})
                        return
                    self._send(HTTPStatus.OK, target.read_bytes(), 'application/pdf')
                else:
                    self._send(HTTPStatus.NOT_FOUND, {'error': 'Not found.'})
            except (ValueError, KeyError, OSError) as exc:
                self._send(HTTPStatus.BAD_REQUEST, {'error': str(exc)})

        def _serve_sse(self):
            self.send_response(HTTPStatus.OK)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Connection', 'keep-alive')
            self.end_headers()
            sub = controller.subscribe()
            try:
                self.wfile.write(b': connected\n\n')
                self.wfile.flush()
                while True:
                    try:
                        event = sub.get(timeout=15)
                        payload = f"event: {event['type']}\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
                        self.wfile.write(payload.encode('utf-8'))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b': keepalive\n\n')
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                controller.unsubscribe(sub)

        def do_POST(self):
            if not self._check_token():
                return
            path = urlsplit(self.path).path
            try:
                body = self._read_json()
                if path == '/api/search':
                    self._send(HTTPStatus.OK, controller.start_search(body))
                elif path == '/api/cancel':
                    self._send(HTTPStatus.OK, controller.cancel_active())
                elif path == '/api/config':
                    self._send(HTTPStatus.OK, controller.save_config_updates(body))
                elif path == '/api/workspace':
                    self._send(HTTPStatus.OK, controller.set_workspace(body.get('workspace', '')))
                elif path == '/api/pdf-dir':
                    self._send(HTTPStatus.OK, controller.set_pdf_dir(body.get('pdf_dir', '')))
                elif path == '/api/pick-folder':
                    kind = body.get('kind', 'workspace')
                    if kind == 'pdf_dir':
                        picked = pick_folder_native(controller.pdfs_dir, prompt='Choose PDF folder')
                        if picked:
                            self._send(HTTPStatus.OK, {'picked': picked, 'state': controller.set_pdf_dir(picked)})
                        else:
                            self._send(HTTPStatus.OK, {'picked': None})
                    else:
                        picked = pick_folder_native(controller.workspace, prompt='Choose Literature Explorer workspace folder')
                        if picked:
                            self._send(HTTPStatus.OK, {'picked': picked, 'state': controller.set_workspace(picked)})
                        else:
                            self._send(HTTPStatus.OK, {'picked': None})
                elif path == '/api/open-path':
                    kind = body.get('kind', 'workspace')
                    reveal = bool(body.get('reveal', True))
                    if kind == 'report' and body.get('name'):
                        target = controller.outputs_dir / Path(body['name']).name
                    elif kind == 'pdf' and body.get('name'):
                        target = controller.pdfs_dir / Path(body['name']).name
                    elif kind == 'pdfs':
                        target = controller.pdfs_dir
                    else:
                        target = controller.workspace
                    open_in_file_manager(target, reveal=reveal)
                    self._send(HTTPStatus.OK, {'opened': str(target)})
                elif path.startswith('/api/papers/') and path.endswith('/annotate'):
                    pid = path.split('/')[3]
                    self._send(HTTPStatus.OK, controller.annotate_paper(pid, body))
                elif path.startswith('/api/papers/') and path.endswith('/pdf'):
                    pid = path.split('/')[3]
                    self._send(HTTPStatus.OK, controller.attach_paper_pdf(pid, body.get('filename'), body.get('content_base64')))
                elif path.startswith('/api/papers/') and path.endswith('/pdf/remove'):
                    pid = path.split('/')[3]
                    self._send(HTTPStatus.OK, controller.remove_paper_pdf(pid))
                elif path == '/api/fulltext/fetch':
                    self._send(HTTPStatus.OK, controller.start_fulltext_fetch(body))
                elif path == '/api/fulltext/scan':
                    self._send(HTTPStatus.OK, controller.scan_pdfs_dir())
                elif path == '/api/import':
                    res = controller.import_upload(body.get('filename', 'import.ris'), body.get('content', ''),
                                                   body.get('format'), body.get('collection'))
                    self._send(HTTPStatus.OK, res)
                elif path == '/api/history/merge':
                    self._send(HTTPStatus.OK, controller.start_history_action('merge', body))
                elif path == '/api/history/resume':
                    self._send(HTTPStatus.OK, controller.start_history_action('resume', body))
                elif path == '/api/library/report':
                    self._send(HTTPStatus.OK, controller.start_history_action('report-selection', body))
                elif path == '/api/analysis/references':
                    self._send(HTTPStatus.OK, controller.start_analysis('references', body))
                elif path == '/api/analysis/resolve':
                    self._send(HTTPStatus.OK, controller.start_analysis('resolve', body))
                elif path == '/api/analysis/discover':
                    self._send(HTTPStatus.OK, controller.start_analysis('discover', body))
                elif path == '/api/analysis/resume':
                    self._send(HTTPStatus.OK, controller.start_analysis('resume', body))
                elif path == '/api/metrics/upload':
                    self._send(HTTPStatus.OK, controller.upload_metrics_csv(body.get('filename', 'journal-metrics.csv'), body.get('content', '')))
                elif path == '/api/metrics/apply':
                    self._send(HTTPStatus.OK, controller.apply_metrics_to_report(body.get('report_name', '')))
                elif path == '/api/metrics/clear':
                    self._send(HTTPStatus.OK, controller.clear_metrics_csv())
                else:
                    self._send(HTTPStatus.NOT_FOUND, {'error': 'Unknown API endpoint.'})
            except (ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
                self._send(HTTPStatus.BAD_REQUEST, {'error': str(exc)})

    return StudioHandler


def start_server(workspace=None, port=0):
    controller = StudioController(workspace=workspace)
    server = ThreadingHTTPServer(('127.0.0.1', int(port)), make_handler(controller))
    actual_port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, controller, f'http://127.0.0.1:{actual_port}'


def launch_studio(workspace=None, port=0, use_browser=False, open_ui=True):
    server, controller, url = start_server(workspace=workspace, port=port)
    print(f'Literature Explorer Studio {__version__} running at {url}', flush=True)
    try:
        if open_ui and not use_browser:
            try:
                import webview
                webview.create_window(
                    f'Literature Explorer',
                    url,
                    width=1380,
                    height=880,
                    min_size=(960, 660),
                    text_select=True,
                )
                webview.start()
                return
            except ImportError:
                pass
        if open_ui:
            webbrowser.open(url)
        stop_event = threading.Event()
        def _stop(*_):
            stop_event.set()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _stop)
            except (ValueError, OSError):
                pass
        print('Press Ctrl+C to stop Literature Explorer Studio.', flush=True)
        while not stop_event.is_set():
            stop_event.wait(0.5)
    finally:
        server.shutdown()
        server.server_close()
