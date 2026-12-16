/* Literature Explorer Research Studio Client */
'use strict';

const TOKEN = window.__STUDIO_TOKEN__ || document.querySelector('meta[name="studio-token"]')?.content || '';
const $ = (id) => document.getElementById(id);

const VIEW_META = {
  search: ['Search', 'Query biomedical databases and top-impact journals into one deduplicated report'],
  library: ['Paper Library', 'Browse, inspect abstracts, and annotate papers in your local catalogue'],
  reports: ['HTML Reports', 'Standalone offline visual explorers generated in your workspace'],
  history: ['Search History', 'Inspect database runs, resume checkpoints, or merge across sources'],
  citation: ['Citation Lab', 'Retrieve reference lists, resolve identities, build networks, and expand 1 hop'],
  settings: ['Settings & API Keys', 'Manage workspace path, Elsevier/NCBI/S2 credentials, and journal metrics'],
};

const state = {
  data: null,
  activeView: 'search',
  selectedSources: new Set(['pubmed', 'europepmc']),
  selectedPresets: new Set(),
  customJournals: [],
  papers: [],
  pdfFilter: 'all',
  checkedPapers: new Set(),
  activePaperId: null,
  historyJobs: [],
  checkedJobs: new Set(),
  reports: [],
  logVisible: false,
  theme: localStorage.getItem('lit.studio.theme') || 'system',
};

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (cls) node.className = cls;
  return node;
}

function toast(message, isError = false) {
  const box = $('toast-stack');
  const item = el('div', message, isError ? 'toast error' : 'toast');
  box.append(item);
  setTimeout(() => item.remove(), isError ? 5200 : 3200);
}

async function apiGet(path) {
  const res = await fetch(path, { cache: 'no-store' });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

async function apiPost(path, body = {}) {
  const res = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Studio-Token': TOKEN },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) {
    if (res.status === 403 && /token/i.test(data.error || '')) {
      throw new Error('Studio session expired (server restarted?) — reload this page and try again.');
    }
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

/* Theme Handling */
function applyTheme(choice) {
  state.theme = choice;
  localStorage.setItem('lit.studio.theme', choice);
  const resolved = choice === 'system'
    ? (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
    : choice;
  document.documentElement.setAttribute('data-theme', resolved);
  document.querySelectorAll('.theme-btn').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.themeChoice === choice);
  });
}

window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
  if (state.theme === 'system') applyTheme('system');
});

/* Navigation */
function setView(viewName) {
  if (!VIEW_META[viewName]) return;
  state.activeView = viewName;
  const [title, subtitle] = VIEW_META[viewName];
  $('topbar-title').textContent = title;
  $('topbar-subtitle').textContent = subtitle;
  $('view-container').classList.toggle('no-pad', viewName === 'library');
  document.querySelectorAll('.view').forEach((v) => v.classList.toggle('active', v.id === 'view-' + viewName));
  document.querySelectorAll('.nav-item').forEach((n) => n.classList.toggle('active', n.dataset.view === viewName));
  $('sidebar').classList.remove('open');

  if (viewName === 'library') loadLibrary();
  else if (viewName === 'reports') loadReports();
  else if (viewName === 'history') loadHistory();
  else if (viewName === 'citation') loadReports();
  else if (viewName === 'settings') loadConfig();
}

/* State Refresh */
async function refreshState() {
  const data = await apiGet('/api/state');
  state.data = data;
  $('sidebar-workspace').textContent = data.workspace;
  $('settings-workspace').value = data.workspace;
  if (data.pdf_dir) {
    $('settings-pdf-dir').value = data.pdf_dir;
    $('lib-pdf-dir-label').textContent = 'PDF dir: ' + data.pdf_dir;
    $('lib-pdf-dir-label').title = data.pdf_dir;
  }
  $('nav-papers-count').textContent = String(data.stats.papers || 0);
  $('nav-history-count').textContent = String(data.stats.searches || 0);
  $('metrics-inline-status').textContent = data.metrics.summary;
  $('settings-metrics-status').textContent = data.metrics.summary;
  $('analysis-resume-btn').disabled = !data.job.can_resume_analysis || data.job.busy;
  if (data.platform !== 'Darwin') {
    $('settings-pick-folder').classList.add('hidden');
    $('settings-pick-pdf-dir').classList.add('hidden');
  }
  const latest = data.job.last_report;
  $('open-latest-report-btn').disabled = !latest;
  $('open-latest-report-btn').dataset.report = latest || '';

  renderDatabases(data.sources);
  renderJournalPresets(data.journal_presets);
  updateBusyUI(data.job);
}

/* Databases Grid */
function renderDatabases(sources) {
  const grid = $('db-grid');
  grid.replaceChildren();
  for (const src of sources) {
    const selected = state.selectedSources.has(src.id);
    const card = el('button', undefined, 'db-card' + (selected ? ' selected' : ''));
    card.type = 'button';
    card.dataset.sourceId = src.id;

    const info = el('div');
    const titleRow = el('div', undefined, 'db-card-title');
    titleRow.append(el('span', src.label));
    if (src.requires_key) {
      titleRow.append(el('span', src.configured ? 'Key ready' : 'API key', 'status-pill ' + (src.configured ? 'pill-ok' : 'pill-warn')));
    } else if (src.id === 'openalex' || src.id === 'semanticscholar') {
      titleRow.append(el('span', 'Free', 'status-pill pill-neutral'));
    }
    info.append(titleRow, el('div', src.subtitle, 'db-card-sub'));

    const check = el('span', selected ? '✓' : '', 'db-check');
    card.append(info, check);
    card.addEventListener('click', () => {
      if (state.selectedSources.has(src.id)) state.selectedSources.delete(src.id);
      else state.selectedSources.add(src.id);
      renderDatabases(sources);
    });
    grid.append(card);
  }
}

/* Top-Impact Journal Presets */
function renderJournalPresets(presets) {
  const grid = $('preset-grid');
  grid.replaceChildren();
  for (const preset of presets) {
    const selected = state.selectedPresets.has(preset.id);
    const card = el('button', undefined, 'preset-card' + (selected ? ' selected' : ''));
    card.type = 'button';
    card.dataset.presetId = preset.id;
    const head = el('div', undefined, 'preset-head');
    head.append(el('span', preset.label, 'preset-name'), el('span', `${preset.journal_count} journals`, 'preset-count'));
    card.append(head, el('div', preset.subtitle, 'preset-sub'));
    card.addEventListener('click', () => {
      if (state.selectedPresets.has(preset.id)) state.selectedPresets.delete(preset.id);
      else state.selectedPresets.add(preset.id);
      renderJournalPresets(presets);
      renderJournalPreview();
    });
    grid.append(card);
  }
  renderJournalPreview();
}

function renderJournalPreview() {
  const preview = $('journal-preview');
  preview.replaceChildren();
  const presets = (state.data?.journal_presets || []).filter((p) => state.selectedPresets.has(p.id));
  if (!presets.length && !state.customJournals.length) {
    preview.classList.add('hidden');
    return;
  }
  preview.classList.remove('hidden');
  const seen = new Set();
  const included = [];
  for (const p of presets) {
    for (const j of p.journals) {
      if (!seen.has(j.name)) {
        seen.add(j.name);
        included.push(j);
      }
    }
  }
  if (included.length) {
    preview.append(el('span', `Active scope (${included.length} curated journals):`, 'status-pill pill-accent'));
    const shown = included.slice(0, 14);
    for (const j of shown) {
      preview.append(el('span', j.abbr || j.name, 'chip'));
    }
    if (included.length > shown.length) {
      preview.append(el('span', `+${included.length - shown.length} more`, 'status-pill pill-neutral'));
    }
  }
  for (const custom of state.customJournals) {
    const chip = el('span', undefined, 'chip');
    chip.append(el('span', custom));
    const rm = el('button', '×');
    rm.type = 'button';
    rm.setAttribute('aria-label', 'Remove ' + custom);
    rm.addEventListener('click', () => {
      state.customJournals = state.customJournals.filter((x) => x !== custom);
      renderJournalPreview();
    });
    chip.append(rm);
    preview.append(chip);
  }
}

/* Search Execution */
async function startSearch() {
  const query = $('search-query').value.trim();
  const sources = [...state.selectedSources];
  if (!query) { toast('Enter keywords or a database query.', true); return; }
  if (!sources.length) { toast('Select at least one database.', true); return; }
  try {
    await apiPost('/api/search', {
      query,
      sources,
      limit: $('search-limit').value.trim(),
      sort: $('search-sort').value,
      offline: $('search-offline').checked,
      retrieve_references: $('search-refs').checked,
      citation_network: $('search-network').checked,
      journal_presets: [...state.selectedPresets],
      journals: state.customJournals,
      date_from: $('filter-date-from').value.trim(),
      date_to: $('filter-date-to').value.trim(),
      author: $('filter-author').value.trim(),
      journal: $('filter-journal').value.trim(),
      article_type: $('filter-type').value.trim(),
    });
    state.logVisible = true;
    $('activity-log').classList.remove('hidden');
    $('toggle-log-btn').textContent = 'Hide log';
  } catch (err) {
    toast(err.message, true);
  }
}

/* Library Split-Pane */
function setPdfFilter(filterVal) {
  state.pdfFilter = filterVal || 'all';
  document.querySelectorAll('.pdf-tab').forEach((btn) => {
    const active = btn.dataset.pdfStatus === state.pdfFilter;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  loadLibrary();
}

async function runPdfScan(btn) {
  const original = btn ? btn.textContent : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Scanning…';
  }
  try {
    const res = await apiPost('/api/fulltext/scan');
    const summary = `Scanned ${res.scanned} PDF(s) · ${res.matched} newly matched · ${res.already_linked} already linked · ${res.unmatched} unmatched`;
    if ($('settings-scan-result')) $('settings-scan-result').textContent = summary;
    toast(res.matched > 0 ? `Matched & attached ${res.matched} PDF(s) to your library.` : summary);
    await refreshState();
    await loadLibrary();
  } catch (err) {
    toast(err.message, true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = original;
    }
  }
}

async function loadLibrary() {
  const params = new URLSearchParams();
  if ($('lib-search').value.trim()) params.set('text', $('lib-search').value.trim());
  if ($('lib-status-filter').value) params.set('status', $('lib-status-filter').value);
  if ($('lib-tag-filter').value) params.set('tag', $('lib-tag-filter').value);
  if ($('lib-fav-filter').checked) params.set('favorite', '1');
  if (state.pdfFilter && state.pdfFilter !== 'all') params.set('pdf_status', state.pdfFilter);
  try {
    const data = await apiGet('/api/library?' + params.toString());
    state.papers = data.papers || [];
    $('lib-count-all').textContent = String(data.all_total ?? state.papers.length);
    $('lib-count-downloaded').textContent = String(data.downloaded_count ?? 0);
    $('lib-count-undownloaded').textContent = String(data.undownloaded_count ?? 0);
    if (data.pdf_dir) {
      $('lib-pdf-dir-label').textContent = 'PDF dir: ' + data.pdf_dir;
      $('lib-pdf-dir-label').title = data.pdf_dir;
    }
    const tagSel = $('lib-tag-filter');
    const prevTag = tagSel.value;
    tagSel.replaceChildren(el('option', 'All tags'));
    tagSel.firstChild.value = '';
    for (const tag of data.tags || []) {
      const opt = el('option', tag);
      opt.value = tag;
      tagSel.append(opt);
    }
    if ([...tagSel.options].some((o) => o.value === prevTag)) tagSel.value = prevTag;
    renderLibraryList();
    if (state.activePaperId) {
      const still = state.papers.find((p) => p.id === state.activePaperId);
      if (still) {
        renderInspector(still);
      } else {
        state.activePaperId = null;
        const pane = $('library-inspector');
        pane.replaceChildren();
        const empty = el('div', undefined, 'inspector-empty');
        empty.append(
          el('p', 'Select a paper to inspect', undefined),
          el('p', 'View formatted abstracts, PDF links, and edit notes, tags, or review decisions.', undefined),
        );
        pane.append(empty);
      }
    }
  } catch (err) {
    toast(err.message, true);
  }
}

function renderLibraryList() {
  const list = $('library-list');
  list.replaceChildren();
  $('lib-report-selected-btn').disabled = state.checkedPapers.size === 0;
  if (!state.papers.length) {
    const msg = state.pdfFilter === 'downloaded'
      ? 'No papers with linked PDFs match these filters yet. Click "Fetch OA PDFs" or "Scan & Match PDFs".'
      : state.pdfFilter === 'undownloaded'
        ? 'Every paper in this view already has a linked local PDF.'
        : 'No papers in this view yet. Run a search or import RIS/CSV/BibTeX bibliographies.';
    list.append(el('div', msg, 'empty-state'));
    return;
  }
  for (const paper of state.papers) {
    const row = el('div', undefined, 'paper-row' + (state.activePaperId === paper.id ? ' active' : ''));
    const checkWrap = el('div', undefined, 'paper-row-check');
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = state.checkedPapers.has(paper.id);
    cb.addEventListener('click', (e) => e.stopPropagation());
    cb.addEventListener('change', () => {
      if (cb.checked) state.checkedPapers.add(paper.id);
      else state.checkedPapers.delete(paper.id);
      $('lib-report-selected-btn').disabled = state.checkedPapers.size === 0;
    });
    checkWrap.append(cb);

    const body = el('div', undefined, 'paper-row-body');
    body.append(el('div', paper.title || '(Untitled paper)', 'paper-row-title'));
    const meta = [paper.journal || 'Unknown journal', paper.year || '—', paper.authors || ''].filter(Boolean).join(' · ');
    body.append(el('div', meta, 'paper-row-meta'));

    const tags = el('div', undefined, 'paper-row-tags');
    const lib = paper.library || {};
    const statusCls = lib.status === 'included' ? 'pill-ok' : lib.status === 'excluded' ? 'pill-danger' : lib.status === 'uncertain' ? 'pill-warn' : 'pill-neutral';
    tags.append(el('span', lib.status || 'unreviewed', 'status-pill ' + statusCls));
    if (paper.local_pdf) tags.append(el('span', 'PDF', 'status-pill pill-ok'));
    else tags.append(el('span', 'No PDF', 'status-pill pill-neutral'));
    if (lib.favorite) tags.append(el('span', '★ Favorite', 'status-pill pill-warn'));
    if (paper.citation_count !== null && paper.citation_count !== undefined) {
      tags.append(el('span', `${paper.citation_count} cites`, 'status-pill pill-neutral'));
    }
    for (const tag of (lib.tags || []).slice(0, 3)) {
      tags.append(el('span', '#' + tag, 'status-pill pill-accent'));
    }
    body.append(tags);

    row.append(checkWrap, body);
    row.addEventListener('click', () => {
      state.activePaperId = paper.id;
      renderLibraryList();
      renderInspector(paper);
    });
    list.append(row);
  }
}

function safeExternalLink(url, label) {
  try {
    const u = new URL(url);
    if (!['https:', 'http:'].includes(u.protocol)) return el('span', label);
    const a = el('a', label, 'btn btn-sm');
    a.href = u.href;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    return a;
  } catch {
    return el('span', label);
  }
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const res = String(reader.result || '');
      resolve(res.includes(',') ? res.split(',')[1] : res);
    };
    reader.onerror = () => reject(new Error('Could not read selected PDF file.'));
    reader.readAsDataURL(file);
  });
}

function renderInspector(paper) {
  const pane = $('library-inspector');
  pane.replaceChildren();
  const lib = paper.library || { note: '', tags: [], favorite: false, status: 'unreviewed', collections: [] };

  pane.append(el('h3', paper.title || '(Untitled paper)', 'inspector-title'));
  pane.append(el('div', paper.authors || 'Authors unavailable', 'inspector-authors'));

  const badges = el('div', undefined, 'inspector-badges');
  if (paper.journal) badges.append(el('span', paper.journal, 'status-pill pill-accent'));
  if (paper.year) badges.append(el('span', String(paper.year), 'status-pill pill-neutral'));
  if (paper.citation_count !== null && paper.citation_count !== undefined) {
    badges.append(el('span', `${paper.citation_count} citations (${paper.citation_source || 'source'})`, 'status-pill pill-neutral'));
  }
  if (paper.source) badges.append(el('span', paper.source.toUpperCase(), 'status-pill pill-neutral'));
  pane.append(badges);

  // Full-Text PDF & Institutional Access section
  const ftSec = el('div', undefined, 'inspector-section');
  ftSec.append(el('h4', 'Full-Text PDF & Institutional Access'));
  const pdfActions = el('div', undefined, 'inspector-badges');
  if (paper.local_pdf) {
    const kb = Math.max(1, Math.round((paper.local_pdf.bytes || 0) / 1024));
    pdfActions.append(el('span', `PDF saved (${paper.local_pdf.source} · ${kb} KB)`, 'status-pill pill-ok'));
    const openWeb = el('a', 'Open PDF', 'btn btn-primary btn-sm');
    openWeb.href = '/pdfs/' + encodeURIComponent(paper.local_pdf.filename);
    openWeb.target = '_blank';
    openWeb.rel = 'noopener';
    pdfActions.append(openWeb);
    const previewBtn = el('button', 'Open in Preview', 'btn btn-sm');
    previewBtn.type = 'button';
    previewBtn.addEventListener('click', () => apiPost('/api/open-path', { kind: 'pdf', name: paper.local_pdf.filename, reveal: false }).catch((e) => toast(e.message, true)));
    pdfActions.append(previewBtn);
    const revealBtn = el('button', 'Reveal', 'btn btn-sm btn-ghost');
    revealBtn.type = 'button';
    revealBtn.addEventListener('click', () => apiPost('/api/open-path', { kind: 'pdf', name: paper.local_pdf.filename, reveal: true }).catch((e) => toast(e.message, true)));
    pdfActions.append(revealBtn);
    const rmBtn = el('button', 'Remove', 'btn btn-sm btn-ghost');
    rmBtn.type = 'button';
    rmBtn.addEventListener('click', async () => {
      try {
        await apiPost(`/api/papers/${paper.id}/pdf/remove`);
        toast('Removed local PDF link.');
        await loadLibrary();
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });
    pdfActions.append(rmBtn);
  } else {
    const fetchOne = el('button', 'Fetch OA PDF', 'btn btn-primary btn-sm');
    fetchOne.type = 'button';
    fetchOne.addEventListener('click', () => {
      apiPost('/api/fulltext/fetch', {
        paper_ids: [paper.id],
        use_elsevier_api: $('lib-elsevier-api').checked,
      }).then(() => {
        state.logVisible = true;
        $('activity-log').classList.remove('hidden');
        $('toggle-log-btn').textContent = 'Hide log';
      }).catch((e) => toast(e.message, true));
    });
    pdfActions.append(fetchOne);

    const attachLbl = el('label', 'Attach local PDF', 'btn btn-sm');
    attachLbl.style.cursor = 'pointer';
    const attachInput = document.createElement('input');
    attachInput.type = 'file';
    attachInput.accept = '.pdf,application/pdf';
    attachInput.className = 'hidden';
    attachInput.addEventListener('change', async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      try {
        const b64 = await fileToBase64(file);
        await apiPost(`/api/papers/${paper.id}/pdf`, { filename: file.name, content_base64: b64 });
        toast(`Attached ${file.name}`);
        await loadLibrary();
        await refreshState();
      } catch (err) {
        toast(err.message, true);
      } finally {
        e.target.value = '';
      }
    });
    attachLbl.append(attachInput);
    pdfActions.append(attachLbl);
  }
  ftSec.append(pdfActions);

  const accessLinks = paper.access_links || [];
  if (accessLinks.length) {
    const linksRow = el('div', undefined, 'inspector-badges');
    for (const item of accessLinks) {
      linksRow.append(safeExternalLink(item.url, item.label));
    }
    ftSec.append(linksRow);
  }
  pane.append(ftSec);

  // Abstract
  const absSec = el('div', undefined, 'inspector-section');
  absSec.append(el('h4', 'Abstract'));
  absSec.append(el('div', paper.abstract || 'No abstract available from metadata providers.', 'inspector-abstract'));
  pane.append(absSec);

  // Review & Annotation Editor
  const annSec = el('div', undefined, 'inspector-section');
  annSec.append(el('h4', 'Review & Annotations'));

  let chosenStatus = lib.status || 'unreviewed';
  const seg = el('div', undefined, 'segmented');
  for (const s of ['unreviewed', 'included', 'uncertain', 'excluded']) {
    const b = el('button', s[0].toUpperCase() + s.slice(1));
    b.type = 'button';
    if (chosenStatus === s) b.classList.add('active');
    b.addEventListener('click', () => {
      chosenStatus = s;
      seg.querySelectorAll('button').forEach((x) => x.classList.toggle('active', x === b));
    });
    seg.append(b);
  }
  annSec.append(seg);

  const favWrap = el('label', undefined, 'checkbox-label');
  favWrap.style.margin = '12px 0';
  const favInput = document.createElement('input');
  favInput.type = 'checkbox';
  favInput.checked = !!lib.favorite;
  favWrap.append(favInput, el('span', 'Mark as favorite'));
  annSec.append(favWrap);

  const tagsLabel = el('label', 'Tags (comma-separated)', 'field-label');
  const tagsInput = el('input', undefined, 'input');
  tagsInput.value = (lib.tags || []).join(', ');
  tagsInput.placeholder = 'e.g. key-method, cryo-em, figure-2';
  tagsInput.style.marginBottom = '10px';
  annSec.append(tagsLabel, tagsInput);

  const colLabel = el('label', 'Collections (comma-separated)', 'field-label');
  const colInput = el('input', undefined, 'input');
  colInput.value = (lib.collections || []).join(', ');
  colInput.placeholder = 'e.g. Reading List, Manuscript Intro';
  colInput.style.marginBottom = '10px';
  annSec.append(colLabel, colInput);

  const noteLabel = el('label', 'Research notes', 'field-label');
  const noteArea = el('textarea', undefined, 'textarea');
  noteArea.value = lib.note || '';
  noteArea.placeholder = 'Record key findings, methods, or caveats…';
  noteArea.style.marginBottom = '12px';
  annSec.append(noteLabel, noteArea);

  const saveBtn = el('button', 'Save annotation', 'btn btn-primary btn-sm');
  saveBtn.type = 'button';
  saveBtn.addEventListener('click', async () => {
    try {
      const updated = await apiPost(`/api/papers/${paper.id}/annotate`, {
        status: chosenStatus,
        favorite: favInput.checked,
        tags: tagsInput.value.split(',').map((x) => x.trim()).filter(Boolean),
        collections: colInput.value.split(',').map((x) => x.trim()).filter(Boolean),
        note: noteArea.value,
      });
      paper.library = updated.library;
      toast('Annotation saved to catalogue.');
      renderLibraryList();
      refreshState();
    } catch (err) {
      toast(err.message, true);
    }
  });
  annSec.append(saveBtn);
  pane.append(annSec);
}

/* Reports Gallery */
async function loadReports() {
  try {
    const data = await apiGet('/api/reports');
    state.reports = data.reports || [];
    $('nav-reports-count').textContent = String(state.reports.length);
    const grid = $('reports-grid');
    grid.replaceChildren();
    const citSelect = $('citation-report-select');
    citSelect.replaceChildren();
    const jsonReports = state.reports.filter((r) => r.kind === 'report' && r.has_json);
    for (const r of jsonReports) {
      const opt = el('option', `${r.name} (${r.paper_count ?? '?'} papers)`);
      opt.value = r.name;
      citSelect.append(opt);
    }
    if (!state.reports.length) {
      grid.append(el('div', 'No HTML reports generated yet. Run a search from the Search tab.', 'empty-state'));
      return;
    }
    for (const r of state.reports) {
      const card = el('div', undefined, 'report-card');
      const top = el('div', undefined, 'preset-head');
      top.append(
        el('span', r.kind === 'references' ? 'References' : (r.source || 'Report'), 'status-pill ' + (r.kind === 'references' ? 'pill-neutral' : 'pill-accent')),
        el('span', r.paper_count !== null ? `${r.paper_count} papers` : `${Math.round(r.bytes / 1024)} KB`, 'preset-count'),
      );
      card.append(top, el('div', r.name, 'report-card-title'));
      if (r.query) card.append(el('div', r.query, 'report-card-query'));
      const actions = el('div', undefined, 'report-card-actions');
      const openBtn = el('a', 'Open Explorer', 'btn btn-primary btn-sm');
      openBtn.href = '/reports/' + encodeURIComponent(r.name);
      openBtn.target = '_blank';
      openBtn.rel = 'noopener';
      actions.append(openBtn);
      const revealBtn = el('button', 'Reveal', 'btn btn-sm');
      revealBtn.type = 'button';
      revealBtn.addEventListener('click', () => apiPost('/api/open-path', { kind: 'report', name: r.name }).catch((e) => toast(e.message, true)));
      actions.append(revealBtn);
      if (r.kind === 'report' && r.has_json && state.data?.metrics?.loaded) {
        const ifBtn = el('button', 'Apply IF CSV', 'btn btn-sm');
        ifBtn.type = 'button';
        ifBtn.addEventListener('click', () => apiPost('/api/metrics/apply', { report_name: r.name }).then(() => toast('Rebuilding report with journal metrics…')).catch((e) => toast(e.message, true)));
        actions.append(ifBtn);
      }
      card.append(actions);
      grid.append(card);
    }
  } catch (err) {
    toast(err.message, true);
  }
}

/* Search History */
async function loadHistory() {
  try {
    const data = await apiGet('/api/history');
    state.historyJobs = data.jobs || [];
    const tbody = $('history-tbody');
    tbody.replaceChildren();
    if (!state.historyJobs.length) {
      const tr = el('tr');
      const td = el('td', 'No saved searches yet.', 'empty-state');
      td.colSpan = 6;
      tr.append(td);
      tbody.append(tr);
      updateHistoryButtons();
      return;
    }
    for (const job of state.historyJobs) {
      const tr = el('tr');
      const tdCb = el('td');
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = state.checkedJobs.has(job.id);
      cb.addEventListener('change', () => {
        if (cb.checked) state.checkedJobs.add(job.id);
        else state.checkedJobs.delete(job.id);
        updateHistoryButtons();
      });
      tdCb.append(cb);
      const pillCls = job.status === 'complete' ? 'pill-ok' : job.status === 'limited' ? 'pill-accent' : job.status === 'failed' ? 'pill-danger' : 'pill-warn';
      const tdStatus = el('td');
      tdStatus.append(el('span', job.status, 'status-pill ' + pillCls));
      const tdDb = el('td');
      tdDb.append(el('span', job.source, 'status-pill pill-neutral'));
      tr.append(tdCb, el('td', String(job.id)), tdDb, el('td', job.query || ''), tdStatus, el('td', `${job.retrieved ?? 0}${job.total != null ? ' / ' + job.total : ''}`));
      tbody.append(tr);
    }
    updateHistoryButtons();
  } catch (err) {
    toast(err.message, true);
  }
}

function updateHistoryButtons() {
  const ids = [...state.checkedJobs];
  $('history-merge-btn').disabled = ids.length === 0;
  const oneJob = ids.length === 1 ? state.historyJobs.find((j) => j.id === ids[0]) : null;
  $('history-resume-btn').disabled = !(oneJob && ['failed', 'interrupted', 'running'].includes(oneJob.status));
}

function updateInstitutionGuidance(presetId) {
  const presets = state.data?.institution_presets || [];
  const found = presets.find((p) => p.id === presetId);
  if (found && found.guidance) {
    $('inst-guidance').textContent = found.guidance;
  }
}

/* Settings & Config */
async function loadConfig() {
  try {
    const cfg = await apiGet('/api/config');
    $('cfg-email').value = cfg.email || '';
    $('cfg-ncbi').value = cfg.ncbi_api_key || '';
    $('cfg-elsevier').value = cfg.elsevier_api_key || '';
    $('cfg-insttoken').value = cfg.elsevier_insttoken || '';
    $('cfg-scopus').value = cfg.scopus_api_key || '';
    $('cfg-embase').value = cfg.embase_api_key || '';
    $('cfg-s2').value = cfg.s2_api_key || '';
    $('cfg-openalex').value = cfg.openalex_api_key || '';
    $('cfg-inst-preset').value = cfg.institution_preset || '';
    $('cfg-inst-name').value = cfg.institution_name || '';
    $('cfg-inst-proxy').value = cfg.institution_proxy_prefix || '';
    $('cfg-inst-search').value = cfg.institution_search_url || '';
    updateInstitutionGuidance(cfg.institution_preset || '');
  } catch (err) {
    toast(err.message, true);
  }
}

/* Live SSE & Activity Dock */
function updateBusyUI(job) {
  const busy = !!job.busy;
  $('run-search-btn').disabled = busy;
  $('cancel-job-btn').classList.toggle('hidden', !busy);
  $('activity-dot').className = 'status-dot' + (busy ? ' busy' : job.status === 'Completed' ? ' ok' : '');
  $('activity-text').textContent = job.status || 'Ready';
  if (Array.isArray(job.logs)) {
    $('activity-log').textContent = job.logs.join('\n');
    $('activity-log').scrollTop = $('activity-log').scrollHeight;
  }
}

function renderStageProgress(counts) {
  const wrap = $('stage-progress-wrap');
  wrap.classList.remove('hidden');
  const id = 'stage-' + counts.stage;
  let row = $(id);
  if (!row) {
    row = el('div');
    row.id = id;
    row.style.marginBottom = '6px';
    row.append(el('div', '', 'field-hint'), el('div', undefined, 'progress-track'));
    row.lastChild.append(el('div', undefined, 'progress-fill'));
    wrap.append(row);
  }
  const max = Math.max(1, counts.total || 0);
  const val = counts.total ? counts.completed : 1;
  const pct = Math.min(100, Math.round((100 * val) / max));
  row.firstChild.textContent = `${counts.stage}: ${counts.completed}/${counts.total} (${pct}%)`;
  row.lastChild.firstChild.style.width = pct + '%';
}

function connectEvents() {
  const es = new EventSource('/api/events');
  es.addEventListener('started', (e) => {
    const d = JSON.parse(e.data);
    $('stage-progress-wrap').replaceChildren();
    $('stage-progress-wrap').classList.add('hidden');
    updateBusyUI({ busy: true, status: d.status, logs: [`Starting ${d.command}…`] });
  });
  es.addEventListener('progress', (e) => {
    const d = JSON.parse(e.data);
    const log = $('activity-log');
    log.textContent = (log.textContent ? log.textContent + '\n' : '') + d.message;
    log.scrollTop = log.scrollHeight;
    $('activity-text').textContent = d.message;
  });
  es.addEventListener('counts', (e) => {
    renderStageProgress(JSON.parse(e.data));
  });
  es.addEventListener('status', (e) => {
    const d = JSON.parse(e.data);
    $('activity-text').textContent = d.status;
  });
  es.addEventListener('done', async (e) => {
    const d = JSON.parse(e.data);
    updateBusyUI({ busy: false, status: d.status || (d.ok ? 'Completed' : 'Finished with issues') });
    if (d.error) toast(d.error, true);
    else if (d.report_name) toast(`Report ready: ${d.report_name}`);
    else toast(d.status || 'Task finished.');
    await refreshState();
    await loadReports();
    if (state.activeView === 'library') loadLibrary();
    if (state.activeView === 'history') loadHistory();
  });
}

/* Command Palette */
function commandItems() {
  const items = [
    { label: 'Go to Search', sub: 'Navigation', action: () => setView('search') },
    { label: 'Go to Paper Library', sub: 'Navigation', action: () => setView('library') },
    { label: 'Go to HTML Reports', sub: 'Navigation', action: () => setView('reports') },
    { label: 'Go to Search History', sub: 'Navigation', action: () => setView('history') },
    { label: 'Go to Citation Lab', sub: 'Navigation', action: () => setView('citation') },
    { label: 'Go to Settings & API Keys', sub: 'Navigation', action: () => setView('settings') },
    { label: 'Library: Show Downloaded Papers (with PDF)', sub: 'Paper Library', action: () => { setView('library'); setPdfFilter('downloaded'); } },
    { label: 'Library: Show Undownloaded Papers (no PDF)', sub: 'Paper Library', action: () => { setView('library'); setPdfFilter('undownloaded'); } },
    { label: 'Scan & Match PDFs in Folder', sub: 'Full-Text PDFs', action: () => { setView('library'); runPdfScan($('lib-scan-pdfs-btn')); } },
    { label: 'Theme: Light', sub: 'Appearance', action: () => applyTheme('light') },
    { label: 'Theme: Dark', sub: 'Appearance', action: () => applyTheme('dark') },
    { label: 'Theme: System Auto', sub: 'Appearance', action: () => applyTheme('system') },
  ];
  for (const p of state.data?.journal_presets || []) {
    items.push({
      label: `Toggle Journal Preset: ${p.label}`,
      sub: p.subtitle,
      action: () => {
        setView('search');
        if (state.selectedPresets.has(p.id)) state.selectedPresets.delete(p.id);
        else state.selectedPresets.add(p.id);
        renderJournalPresets(state.data.journal_presets);
      },
    });
  }
  return items;
}

function openCmd() {
  $('cmd-backdrop').classList.add('open');
  $('cmd-input').value = '';
  renderCmdResults('');
  $('cmd-input').focus();
}

function closeCmd() {
  $('cmd-backdrop').classList.remove('open');
}

function renderCmdResults(q) {
  const box = $('cmd-results');
  box.replaceChildren();
  const term = q.trim().toLowerCase();
  const matches = commandItems().filter((i) => !term || (i.label + ' ' + i.sub).toLowerCase().includes(term));
  for (const item of matches) {
    const btn = el('button', undefined, 'cmd-item');
    btn.type = 'button';
    btn.append(el('span', item.label), el('span', item.sub, 'cmd-item-sub'));
    btn.addEventListener('click', () => {
      closeCmd();
      item.action();
    });
    box.append(btn);
  }
}

/* Wire Events */
function bindUI() {
  document.querySelectorAll('.nav-item').forEach((btn) => btn.addEventListener('click', () => setView(btn.dataset.view)));
  document.querySelectorAll('.theme-btn').forEach((btn) => btn.addEventListener('click', () => applyTheme(btn.dataset.themeChoice)));
  $('mobile-menu-btn').addEventListener('click', () => $('sidebar').classList.toggle('open'));

  $('open-cmd').addEventListener('click', openCmd);
  $('cmd-backdrop').addEventListener('click', (e) => { if (e.target === $('cmd-backdrop')) closeCmd(); });
  $('cmd-input').addEventListener('input', (e) => renderCmdResults(e.target.value));
  document.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openCmd(); }
    else if (e.key === 'Escape') closeCmd();
    else if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && state.activeView === 'search') { e.preventDefault(); startSearch(); }
  });

  $('run-search-btn').addEventListener('click', startSearch);
  $('goto-keys-btn').addEventListener('click', () => setView('settings'));
  $('clear-presets-btn').addEventListener('click', () => {
    state.selectedPresets.clear();
    state.customJournals = [];
    if (state.data) renderJournalPresets(state.data.journal_presets);
  });
  $('add-custom-journal-btn').addEventListener('click', () => {
    const val = $('custom-journal-input').value.trim();
    if (!val) return;
    if (!state.customJournals.includes(val)) state.customJournals.push(val);
    $('custom-journal-input').value = '';
    renderJournalPreview();
  });
  $('custom-journal-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); $('add-custom-journal-btn').click(); }
  });

  $('toggle-filters-btn').addEventListener('click', () => {
    const hidden = $('advanced-filters').classList.toggle('hidden');
    $('toggle-filters-btn').textContent = hidden ? 'Show filters' : 'Hide filters';
  });

  $('load-query-file').addEventListener('change', async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    $('search-query').value = await file.text();
    e.target.value = '';
    toast(`Loaded query from ${file.name}`);
  });

  $('open-latest-report-btn').addEventListener('click', () => {
    const name = $('open-latest-report-btn').dataset.report;
    if (name) window.open('/reports/' + encodeURIComponent(name), '_blank', 'noopener');
  });

  const revealWs = () => apiPost('/api/open-path', { kind: 'workspace' }).catch((e) => toast(e.message, true));
  $('reveal-workspace-btn').addEventListener('click', revealWs);
  $('topbar-finder-btn').addEventListener('click', revealWs);

  // Library filters & import
  let libTimer = null;
  $('lib-search').addEventListener('input', () => { clearTimeout(libTimer); libTimer = setTimeout(loadLibrary, 180); });
  $('lib-status-filter').addEventListener('change', loadLibrary);
  $('lib-tag-filter').addEventListener('change', loadLibrary);
  $('lib-fav-filter').addEventListener('change', loadLibrary);
  document.querySelectorAll('.pdf-tab').forEach((btn) => {
    btn.addEventListener('click', () => setPdfFilter(btn.dataset.pdfStatus));
  });
  $('lib-scan-pdfs-btn').addEventListener('click', () => runPdfScan($('lib-scan-pdfs-btn')));
  $('lib-change-pdf-dir-btn').addEventListener('click', () => {
    setView('settings');
    $('settings-pdf-dir').focus();
  });
  $('lib-report-selected-btn').addEventListener('click', () => {
    apiPost('/api/library/report', { paper_ids: [...state.checkedPapers] }).catch((e) => toast(e.message, true));
  });
  $('lib-fetch-pdfs-btn').addEventListener('click', () => {
    const ids = state.checkedPapers.size ? [...state.checkedPapers] : state.papers.map((p) => p.id);
    if (!ids.length) { toast('No papers to fetch PDFs for.', true); return; }
    apiPost('/api/fulltext/fetch', {
      paper_ids: ids,
      use_elsevier_api: $('lib-elsevier-api').checked,
    }).then(() => {
      state.logVisible = true;
      $('activity-log').classList.remove('hidden');
      $('toggle-log-btn').textContent = 'Hide log';
    }).catch((e) => toast(e.message, true));
  });
  $('lib-open-pdfs-dir-btn').addEventListener('click', () => {
    apiPost('/api/open-path', { kind: 'pdfs', reveal: false }).catch((e) => toast(e.message, true));
  });
  $('import-bib-file').addEventListener('change', async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const content = await file.text();
      const res = await apiPost('/api/import', { filename: file.name, content });
      toast(`Imported ${res.unique_papers} unique papers from ${file.name}`);
      await refreshState();
      await loadLibrary();
    } catch (err) {
      toast(err.message, true);
    } finally {
      e.target.value = '';
    }
  });

  // Reports & History
  $('refresh-reports-btn').addEventListener('click', loadReports);
  $('history-refresh-btn').addEventListener('click', loadHistory);
  $('history-merge-btn').addEventListener('click', () => {
    apiPost('/api/history/merge', { search_ids: [...state.checkedJobs] }).catch((e) => toast(e.message, true));
  });
  $('history-resume-btn').addEventListener('click', () => {
    const [sid] = [...state.checkedJobs];
    if (sid) apiPost('/api/history/resume', { search_id: sid }).catch((e) => toast(e.message, true));
  });

  // Citation Lab
  $('citation-seed-mode').addEventListener('change', () => {
    $('citation-report-wrap').classList.toggle('hidden', $('citation-seed-mode').value !== 'latest');
  });
  const citPayload = () => ({
    seed_mode: $('citation-seed-mode').value,
    report_name: $('citation-report-select').value,
    paper_ids: [...state.checkedPapers],
    search_ids: [...state.checkedJobs],
    citation_network: $('citation-build-net').checked,
    offline: $('citation-offline').checked,
  });
  $('btn-retrieve-refs').addEventListener('click', () => apiPost('/api/analysis/references', citPayload()).catch((e) => toast(e.message, true)));
  $('btn-resolve-refs').addEventListener('click', () => apiPost('/api/analysis/resolve', citPayload()).catch((e) => toast(e.message, true)));
  $('btn-discover').addEventListener('click', () => apiPost('/api/analysis/discover', {
    ...citPayload(),
    direction: $('discover-direction').value,
    limit: Number($('discover-limit').value) || 100,
  }).catch((e) => toast(e.message, true)));
  $('analysis-resume-btn').addEventListener('click', () => apiPost('/api/analysis/resume', { offline: $('citation-offline').checked }).catch((e) => toast(e.message, true)));

  // Settings
  $('settings-pick-folder').addEventListener('click', async () => {
    try {
      const res = await apiPost('/api/pick-folder', { kind: 'workspace' });
      if (res.picked) { toast('Workspace switched to ' + res.picked); await refreshState(); await loadReports(); }
    } catch (err) { toast(err.message, true); }
  });
  $('settings-save-workspace').addEventListener('click', async () => {
    try {
      await apiPost('/api/workspace', { workspace: $('settings-workspace').value.trim() });
      toast('Workspace updated.');
      await refreshState();
      await loadReports();
    } catch (err) { toast(err.message, true); }
  });
  $('settings-pick-pdf-dir').addEventListener('click', async () => {
    try {
      const res = await apiPost('/api/pick-folder', { kind: 'pdf_dir' });
      if (res.picked) {
        toast('PDF directory set to ' + res.picked);
        await refreshState();
        if (state.activeView === 'library') await loadLibrary();
      }
    } catch (err) { toast(err.message, true); }
  });
  $('settings-save-pdf-dir').addEventListener('click', async () => {
    try {
      await apiPost('/api/pdf-dir', { pdf_dir: $('settings-pdf-dir').value.trim() });
      toast('PDF directory updated.');
      await refreshState();
      if (state.activeView === 'library') await loadLibrary();
    } catch (err) { toast(err.message, true); }
  });
  $('settings-reset-pdf-dir').addEventListener('click', async () => {
    try {
      await apiPost('/api/pdf-dir', { pdf_dir: '' });
      toast('Reset PDF directory to default workspace folder.');
      await refreshState();
      if (state.activeView === 'library') await loadLibrary();
    } catch (err) { toast(err.message, true); }
  });
  $('settings-scan-pdfs').addEventListener('click', () => runPdfScan($('settings-scan-pdfs')));
  $('cfg-inst-preset').addEventListener('change', (e) => {
    const val = e.target.value;
    updateInstitutionGuidance(val);
    if (val === 'xjtu' && !$('cfg-inst-name').value.trim()) {
      $('cfg-inst-name').value = "Xi'an Jiaotong University (XJTU)";
    }
    if (val === 'xjtu' && !$('cfg-inst-search').value.trim()) {
      $('cfg-inst-search').value = 'https://www.lib.xjtu.edu.cn/';
    }
  });
  $('save-inst-btn').addEventListener('click', async () => {
    try {
      await apiPost('/api/config', {
        institution_preset: $('cfg-inst-preset').value,
        institution_name: $('cfg-inst-name').value.trim(),
        institution_proxy_prefix: $('cfg-inst-proxy').value.trim(),
        institution_search_url: $('cfg-inst-search').value.trim(),
      });
      toast('Institutional access settings saved.');
      await refreshState();
      if (state.activeView === 'library') await loadLibrary();
    } catch (err) { toast(err.message, true); }
  });
  $('save-config-btn').addEventListener('click', async () => {
    try {
      await apiPost('/api/config', {
        email: $('cfg-email').value.trim(),
        ncbi_api_key: $('cfg-ncbi').value.trim(),
        elsevier_api_key: $('cfg-elsevier').value.trim(),
        elsevier_insttoken: $('cfg-insttoken').value.trim(),
        scopus_api_key: $('cfg-scopus').value.trim(),
        embase_api_key: $('cfg-embase').value.trim(),
        s2_api_key: $('cfg-s2').value.trim(),
        openalex_api_key: $('cfg-openalex').value.trim(),
      });
      toast('API credentials saved securely to local workspace.');
      await refreshState();
    } catch (err) { toast(err.message, true); }
  });
  $('upload-metrics-csv').addEventListener('change', async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const res = await apiPost('/api/metrics/upload', { filename: file.name, content: await file.text() });
      toast(res.summary);
      await refreshState();
    } catch (err) { toast(err.message, true); }
    finally { e.target.value = ''; }
  });
  $('clear-metrics-btn').addEventListener('click', async () => {
    await apiPost('/api/metrics/clear');
    toast('Cleared journal-metric CSV.');
    await refreshState();
  });

  // Activity dock
  $('toggle-log-btn').addEventListener('click', () => {
    state.logVisible = !state.logVisible;
    $('activity-log').classList.toggle('hidden', !state.logVisible);
    $('toggle-log-btn').textContent = state.logVisible ? 'Hide log' : 'Show log';
  });
  $('cancel-job-btn').addEventListener('click', () => apiPost('/api/cancel').catch((e) => toast(e.message, true)));
}

/* Boot */
(async function init() {
  applyTheme(state.theme);
  bindUI();
  connectEvents();
  try {
    await refreshState();
    await loadReports();
  } catch (err) {
    toast('Unable to reach Studio backend: ' + err.message, true);
  }
})();
