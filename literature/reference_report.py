"""Self-contained reference browsing, separate from the main paper explorer."""
import json
from pathlib import Path
from .references import reference_summary

TEMPLATE = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Literature Explorer · References</title><style>
:root{--font:-apple-system,BlinkMacSystemFont,"SF Pro Text","SF Pro Display",system-ui,sans-serif;--mono:"SF Mono",ui-monospace,Menlo,monospace;--bg:#f4f5f7;--surface:#ffffff;--subtle:#f7f8fa;--ink:#0f172a;--secondary:#475569;--muted:#64748b;--line:rgba(15,23,42,.09);--line-strong:rgba(15,23,42,.16);--accent:#0b7a85;--accent-soft:rgba(11,122,133,.10);--accent-ink:#fff}
:root[data-theme="dark"]{--bg:#131519;--surface:#1b1f26;--subtle:#15181e;--ink:#f1f5f9;--secondary:#cbd5e1;--muted:#8b95a5;--line:rgba(255,255,255,.09);--line-strong:rgba(255,255,255,.16);--accent:#26b7c6;--accent-soft:rgba(38,183,198,.15);--accent-ink:#071b1f}
*{box-sizing:border-box}body{font:14px/1.55 var(--font);color:var(--ink);background:var(--bg);margin:0;-webkit-font-smoothing:antialiased}
.topbar{position:sticky;top:0;z-index:10;background:color-mix(in srgb,var(--surface) 88%,transparent);backdrop-filter:blur(16px);border-bottom:1px solid var(--line)}
.topbar-inner{max-width:1320px;margin:auto;padding:12px 20px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.eyebrow{font-size:11px;font-weight:650;letter-spacing:.07em;text-transform:uppercase;color:var(--accent)}
main{max-width:1320px;margin:20px auto 40px;padding:0 20px}
h1{font-size:26px;font-weight:700;letter-spacing:-.03em;margin:0 0 8px}h2{font-size:15.5px;font-weight:650;margin:0 0 12px}
section{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin:16px 0;box-shadow:0 1px 2px rgba(15,23,42,.04)}
.controls{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end;margin-bottom:12px}
label{display:flex;flex-direction:column;gap:4px;font-size:12px;font-weight:600;color:var(--secondary)}
table{border-collapse:collapse;width:100%;font-size:13px}td,th{text-align:left;vertical-align:top;border-bottom:1px solid var(--line);padding:10px 12px}
th{font-size:11.5px;font-weight:650;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);background:var(--subtle)}
button,input,select{font:inherit;font-size:13px;padding:7.5px 10px;border-radius:8px;border:1px solid var(--line-strong);background:var(--surface);color:var(--ink)}
button{cursor:pointer;font-weight:500}button:hover:not(:disabled){background:var(--subtle)}button:disabled{opacity:.45;cursor:not-allowed}
input{min-width:0;width:260px;max-width:100%}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
summary{cursor:pointer;color:var(--accent);font-weight:600;font-size:12.5px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-family:var(--mono);font-size:11.5px;background:var(--subtle);border:1px solid var(--line);padding:10px;border-radius:8px}
.scroll{overflow-x:auto;border:1px solid var(--line);border-radius:10px}.muted{color:var(--muted);font-size:12.5px}
@media(max-width:720px){main{padding:0 14px}section{padding:14px}input,select{width:100%}.controls label{flex:1 1 100%}}
</style></head><body>
<header class="topbar"><div class="topbar-inner"><span class="eyebrow">Literature Explorer · Reference Browser</span><button id="theme-toggle" type="button">Dark mode</button></div></header>
<main>
<h1>References and cited publications</h1><p id="context" class="muted"></p>
<p class="muted">Provider observations preserve original evidence. Publication counts consolidate compatible identifiers; further identifier bridging may reduce them. Retrieval completion does not establish bibliography completeness. Article-to-itself links await review and are excluded from expansion and network degrees.</p>
<section><h2>Coverage</h2><div id="coverage"></div><details style="margin-top:10px"><summary>Provider retrieval and pagination</summary><div id="providers" class="scroll" style="margin-top:8px"></div></details></section>
<section><h2>Browse referenced publications</h2>
<div class="controls">
<label>Seed paper <select id="seed"><option value="">All selected papers</option></select></label>
<label>Search <input id="query" placeholder="Title, author, DOI, PMID or journal"></label>
<label>Library <select id="membership"><option value="">All</option><option value="existing">Already in library</option><option value="external">Outside library</option></select></label>
<button id="export-publications" type="button">Export publication JSON</button><button id="export-evidence" type="button">Export original observations</button>
</div>
<p id="count" class="muted"></p><div id="publications" class="scroll"></div><button id="more" type="button" style="margin-top:10px">Show 100 more</button></section>
<section><h2>Unresolved observations and matches for review</h2><p class="muted">No candidate below is silently accepted as a publication identity.</p><div id="review" class="scroll"></div><button id="more-review" type="button" style="margin-top:10px">Show 100 more</button></section>
<section><h2>Citation relationships</h2><p class="muted">Repeated observations support one citation edge. Self-links are flagged separately; same-author citations to other publications remain valid.</p><div id="relationships" class="scroll"></div></section>
</main>
<script type="application/json" id="data">__DATA__</script><script>
'use strict';
(function(){const k='literature.report.theme',b=document.getElementById('theme-toggle');function a(m){const r=m||(window.matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light');document.documentElement.setAttribute('data-theme',r);b.textContent=r==='dark'?'Light mode':'Dark mode';}let s='';try{s=localStorage.getItem(k)||'';}catch{}a(s);b.addEventListener('click',()=>{const n=document.documentElement.getAttribute('data-theme')==='dark'?'light':'dark';try{localStorage.setItem(k,n);}catch{}a(n);});})();
const data=JSON.parse(document.getElementById('data').textContent), $=id=>document.getElementById(id);
let limit=100,reviewLimit=100;
function node(tag,text){const e=document.createElement(tag);if(text!==undefined)e.textContent=String(text??'Unavailable');return e;}
function download(name,packet){const url=URL.createObjectURL(new Blob([JSON.stringify(packet,null,2)],{type:'application/json'}));const a=node('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
function table(target,headers,rows){target.replaceChildren();const t=node('table'),h=node('tr');headers.forEach(v=>h.append(node('th',v)));t.append(h);for(const row of rows){const tr=node('tr');for(const value of row){const td=node('td');td.append(value instanceof Node?value:node('span',value));tr.append(td);}t.append(tr);}target.append(t);}
function details(label,packet){const d=node('details');d.append(node('summary',label),node('pre',JSON.stringify(packet,null,2)));return d;}
function observations(){return data.observations.filter(o=>!$('seed').value||String(o.seed_paper_id)===$('seed').value);}
function selected(){const ids=new Set(observations().map(o=>o.publication_id));const q=$('query').value.toLowerCase();return data.publications.filter(p=>ids.has(p.id)&&(!$('membership').value||p.in_library===($('membership').value==='existing'))&&JSON.stringify([p.title,p.authors,p.journal,p.identifiers]).toLowerCase().includes(q));}
$('context').textContent=JSON.stringify(data.search_context);for(const p of data.seeds){const o=node('option',p.paper_id+' · '+(p.title||'Title unavailable'));o.value=p.paper_id;$('seed').append(o);}
function draw(){const pubs=selected(),pubIds=new Set(pubs.map(p=>p.id)),obs=observations(),seedIds=new Set(obs.map(o=>o.seed_paper_id));
 const count=data.coverage;$('coverage').textContent=`Requested ${count.papers_requested}; processed ${count.papers_processed}. Raw observations ${count.raw_observations}; resolved distinct referenced identities ${count.resolved_distinct_publications}; unresolved ${count.unresolved_observations}; ambiguous ${count.ambiguous_matches}; review candidates ${count.review_required_observations}; conflicts ${count.conflicting_observations}. Citation edges ${count.distinct_citation_edges}; flagged self-links ${count.flagged_self_links}. Retrieval: ${count.retrieval_status}; resolution: ${count.resolution_status}; bibliography completeness: unknown.`;
 $('count').textContent=`${pubs.length} referenced publication identities · showing ${Math.min(limit,pubs.length)}. Metadata unavailable from providers is shown explicitly.`;
 table($('publications'),['Publication','Authors / journal / year','Identifiers and links','Evidence'],pubs.slice(0,limit).map(p=>{const title=node('div',p.title||'Title unavailable');if(p.abstract)title.append(details('Abstract',p.abstract));const links=node('div');Object.entries(p.identifiers).forEach(([k,v])=>links.append(node('p',k+': '+v)));Object.entries(p.links).forEach(([k,url])=>{if(url){const a=node('a',k+' ');a.href=url;a.target='_blank';a.rel='noopener noreferrer';links.append(a);}});return[title,[p.authors||'Authors unavailable',p.journal||'Journal unavailable',p.year||'Year unavailable'].join(' · '),links,details((p.in_library?'In library':'Outside library')+' · '+p.observation_ids.length+' observations',{publication:p,observations:obs.filter(o=>o.publication_id===p.id)})];}));
 const review=obs.filter(o=>o.resolution_status!=='resolved');table($('review'),['Seed / provider / position','Citation','Status / review evidence'],review.slice(0,reviewLimit).map(o=>[o.seed_paper_id+' / '+o.provider+' / '+o.position,o.raw_citation_text||o.metadata.title||'Citation text unavailable',details(o.resolution_status,o)]));
 const rel=data.relationships.filter(r=>r.seed_paper_ids.some(id=>seedIds.has(id)));table($('relationships'),['Citing identity','Cited identity','Status / evidence'],rel.slice(0,100).map(r=>[r.citing,r.cited,details(r.status+' · '+r.providers.join(', '),r)]));
 $('more').disabled=limit>=pubs.length;$('more-review').disabled=reviewLimit>=review.length;
 table($('providers'),['Paper','Provider','Outcome','Reported','Retrieved observations','Pagination / next page'],data.providers.filter(p=>!$('seed').value||String(p.paper_id)===$('seed').value).map(p=>[p.paper_id,p.provider,p.status,p.reported_count,p.raw_observations,(p.pagination_status||'Unknown')+' / '+(p.next_page??'None')]));}
for(const id of ['seed','query','membership'])$(id).addEventListener('input',()=>{limit=reviewLimit=100;draw();});
$('more').onclick=()=>{limit+=100;draw();};$('more-review').onclick=()=>{reviewLimit+=100;draw();};
$('export-publications').onclick=()=>download('referenced-publications.json',{schema_version:2,kind:'referenced_publications',search_context:data.search_context,search_provenance:data.search_provenance,coverage:data.coverage,selection_note:'Coverage describes the original analysis; publications reflect the current filters.',publications:selected()});
$('export-evidence').onclick=()=>download('reference-observations.json',{schema_version:2,search_context:data.search_context,observations:observations()});draw();
</script></body></html>'''


def write_reference_report(document, path):
    packet = {k: document[k] for k in ('observations', 'publications', 'relationships', 'coverage', 'search_context', 'search_provenance')}
    packet['providers'] = reference_summary(document)['provider_outcomes']
    packet['seeds'] = [{k: e.get(k) for k in ('paper_id', 'title', 'status')} for e in document['papers']]
    data = json.dumps(packet, ensure_ascii=False).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    Path(path).write_text(TEMPLATE.replace('__DATA__', data), encoding='utf-8')
