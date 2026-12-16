"""Public and institutional metadata APIs. No scientific measurement or full-text extraction."""
import html
import re
from datetime import date
from urllib.parse import quote
from xml.etree import ElementTree as ET
from .config import SUPPORTED_SOURCES
from .http import APIError
from .journals import normalize_issn, resolve_journal_selection

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
NCBI = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
CROSSREF = 'https://api.crossref.org'
OPENALEX = 'https://api.openalex.org'
SEMANTIC_SCHOLAR = 'https://api.semanticscholar.org/graph/v1'
SCOPUS = 'https://api.elsevier.com/content/search/scopus'
EMBASE = 'https://api.elsevier.com/content/search/embase'

SOURCE_INFO = {
    'pubmed': {
        'id': 'pubmed',
        'label': 'PubMed',
        'subtitle': 'NCBI MEDLINE & life sciences',
        'category': 'biomedical',
        'requires_key': False,
        'optional_keys': ['ncbi_api_key', 'email'],
        'default_selected': True,
    },
    'europepmc': {
        'id': 'europepmc',
        'label': 'Europe PMC',
        'subtitle': 'Biomedical articles, PMC & preprints',
        'category': 'biomedical',
        'requires_key': False,
        'optional_keys': [],
        'default_selected': True,
    },
    'crossref': {
        'id': 'crossref',
        'label': 'Crossref',
        'subtitle': 'DOI registry across publishers',
        'category': 'multidisciplinary',
        'requires_key': False,
        'optional_keys': ['email'],
        'default_selected': False,
    },
    'openalex': {
        'id': 'openalex',
        'label': 'OpenAlex',
        'subtitle': 'Open scholarly index (~250M works)',
        'category': 'biomedical',
        'requires_key': False,
        'optional_keys': ['openalex_api_key', 'email'],
        'default_selected': False,
    },
    'semanticscholar': {
        'id': 'semanticscholar',
        'label': 'Semantic Scholar',
        'subtitle': 'AI2 biomedical & scientific graph',
        'category': 'biomedical',
        'requires_key': False,
        'optional_keys': ['s2_api_key'],
        'default_selected': False,
    },
    'scopus': {
        'id': 'scopus',
        'label': 'Scopus',
        'subtitle': 'Elsevier abstract & citation index',
        'category': 'biomedical',
        'requires_key': True,
        'required_keys': ['scopus_api_key', 'elsevier_api_key'],
        'optional_keys': ['elsevier_insttoken'],
        'default_selected': False,
    },
    'embase': {
        'id': 'embase',
        'label': 'Embase',
        'subtitle': 'Elsevier biomedical & pharmacology',
        'category': 'biomedical',
        'requires_key': True,
        'required_keys': ['embase_api_key', 'elsevier_api_key'],
        'optional_keys': ['elsevier_insttoken'],
        'default_selected': False,
    },
}

ALLOWED_FILTERS = {'author', 'journal', 'article_type', 'date_from', 'date_to', 'journal_preset', 'journals'}


def _validate_filters(filters):
    if filters is not None and (not isinstance(filters, dict) or set(filters) - ALLOWED_FILTERS):
        raise ValueError('Unsupported search filters.')
    cleaned = {}
    for k, v in (filters or {}).items():
        if v is None or v == '' or v == []:
            continue
        if k in ('journal_preset', 'journals'):
            if isinstance(v, str):
                cleaned[k] = v
            elif isinstance(v, (list, tuple)) and all(isinstance(x, str) for x in v):
                cleaned[k] = list(v)
            else:
                raise ValueError(f'Search filter {k} must be text or a list of text values.')
        else:
            if not isinstance(v, str):
                raise ValueError('Search filter values must be text.')
            cleaned[k] = v
    for field in ('date_from', 'date_to'):
        if field in cleaned:
            try:
                date.fromisoformat(cleaned[field])
            except (ValueError, TypeError):
                raise ValueError('Date filters must be YYYY-MM-DD.') from None
    if cleaned.get('date_from', '') > cleaned.get('date_to', '9999-12-31'):
        raise ValueError('The start date must precede the end date.')
    if cleaned.get('journal_preset') or cleaned.get('journals'):
        resolve_journal_selection(cleaned.get('journal_preset'), cleaned.get('journals'))
    return cleaned


def _journal_targets(filters):
    preset = filters.get('journal_preset')
    journals = filters.get('journals')
    if not preset and not journals:
        return {'presets': [], 'issns': [], 'names': [], 'unmatched_names': []}
    return resolve_journal_selection(preset, journals)


def search_query(provider, query, filters=None):
    """Build source-specific filters without changing the user's original query."""
    if provider not in SUPPORTED_SOURCES:
        raise ValueError(f"Unsupported provider: {provider}.")
    filters = _validate_filters(filters)
    if provider in ('crossref', 'openalex', 'semanticscholar'):
        return query
    targets = _journal_targets(filters)
    if provider in ('scopus', 'embase'):
        has_field_syntax = bool(re.search(r'\b(?:TITLE|ABS|KEY|AUTH|ISSN|SRCTITLE|DOI|PUBYEAR|DOCTYPE|JT|TI|AB)\s*[\(:]', query, re.I))
        base = query if has_field_syntax else (f'TITLE-ABS-KEY({query})' if provider == 'scopus' else f'({query})')
        clauses = [base] if filters else [base]
        if filters.get('author'):
            value = filters['author']
            if '"' in value:
                raise ValueError('Filter text cannot contain a double quote.')
            clauses.append(f'AUTH("{value}")' if provider == 'scopus' else f'"{value}":au')
        if filters.get('journal'):
            value = filters['journal']
            if '"' in value:
                raise ValueError('Filter text cannot contain a double quote.')
            clauses.append(f'SRCTITLE("{value}")' if provider == 'scopus' else f'"{value}":jt')
        if targets['issns'] or targets['unmatched_names']:
            parts = [f'ISSN({code})' for code in targets['issns']]
            for name in targets['unmatched_names']:
                parts.append(f'SRCTITLE("{name}")' if provider == 'scopus' else f'"{name}":jt')
            clauses.append('(' + ' OR '.join(parts) + ')')
        if filters.get('article_type') and filters['article_type'] != 'all':
            value = filters['article_type']
            if '"' in value:
                raise ValueError('Filter text cannot contain a double quote.')
            clauses.append(f'DOCTYPE({value})' if provider == 'scopus' else f'"{value}":it')
        if filters.get('date_from'):
            y_from = int(filters['date_from'][:4])
            clauses.append(f'PUBYEAR > {y_from - 1}' if provider == 'scopus' else f'[{filters["date_from"]}]/sd')
        if filters.get('date_to'):
            y_to = int(filters['date_to'][:4])
            clauses.append(f'PUBYEAR < {y_to + 1}' if provider == 'scopus' else f'[{y_to}]/py')
        return ' AND '.join(clauses)
    clauses = [f'({query})'] if filters else [query]
    fields = {'author': 'Author', 'journal': 'Journal', 'article_type': 'Publication Type'} if provider == 'pubmed' else {'author': 'AUTH', 'journal': 'JOURNAL', 'article_type': 'PUB_TYPE'}
    for key, field in fields.items():
        if filters.get(key):
            value = filters[key]
            if '"' in value:
                raise ValueError('Filter text cannot contain a double quote.')
            clauses.append(f'"{value}"[{field}]' if provider == 'pubmed' else f'{field}:"{value}"')
    if targets['issns'] or targets['unmatched_names']:
        parts = []
        for code in targets['issns']:
            parts.append(f'"{code}"[ISSN]' if provider == 'pubmed' else f'ISSN:"{code}"')
        for name in targets['unmatched_names']:
            parts.append(f'"{name}"[Journal]' if provider == 'pubmed' else f'JOURNAL:"{name}"')
        clauses.append('(' + ' OR '.join(parts) + ')')
    if filters.get('date_from') or filters.get('date_to'):
        start, end = filters.get('date_from', '1000-01-01'), filters.get('date_to', '3000-12-31')
        clauses.append(f'("{start}"[Date - Publication] : "{end}"[Date - Publication])' if provider == 'pubmed' else f'FIRST_PDATE:[{start} TO {end}]')
    return ' AND '.join(clauses)


def plain(value):
    return html.unescape(re.sub("<[^>]+>", "", value or "")).strip()


def doi(value):
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value or "", flags=re.I).strip().lower()


def _reconstruct_abstract(inverted_index):
    if not isinstance(inverted_index, dict) or not inverted_index:
        return ''
    positions = {}
    for word, slots in inverted_index.items():
        if isinstance(slots, list):
            for idx in slots:
                positions[idx] = word
    return ' '.join(positions[i] for i in sorted(positions))


def crossref_record(raw):
    parts = (raw.get('published') or raw.get('issued') or {}).get('date-parts', [[]])[0]
    authors = [' '.join(filter(None, [a.get('given'), a.get('family')])) or a.get('name', '') for a in raw.get('author', [])]
    return {'title': plain((raw.get('title') or [''])[0]), 'abstract': plain(raw.get('abstract')),
            'authors': '; '.join(authors), 'author_list': authors,
            'journal': plain((raw.get('container-title') or [''])[0]),
            'journal_abbreviation': plain((raw.get('short-container-title') or [''])[0]),
            'issns': raw.get('ISSN', []), 'doi': doi(raw.get('DOI')), 'pmid': '', 'pmcid': '',
            'year': str(parts[0]) if parts else '', 'publication_date': '-'.join(str(p).zfill(2) if i else str(p) for i,p in enumerate(parts)),
            'volume': raw.get('volume', ''), 'issue': raw.get('issue', ''), 'pages': raw.get('page', ''),
            'publication_types': [raw['type']] if raw.get('type') else [], 'keywords': raw.get('subject', []),
            'citation_count': raw.get('is-referenced-by-count'), 'citation_source': 'Crossref',
            'article_url': raw.get('URL') or 'https://doi.org/' + doi(raw.get('DOI')),
            'source': 'crossref', 'source_id': doi(raw.get('DOI')),
            'metadata_links': raw.get('link', []), 'relationships': raw.get('relation', {}),
            'updates': raw.get('update-to', []), 'publisher': raw.get('publisher', '')}


def epmc_record(raw):
    source, ident = raw.get("source", ""), raw.get("id", "")
    journal_info = raw.get("journalInfo", {})
    journal = journal_info.get("journal", {})
    return {
        "title": plain(raw.get("title")), "abstract": plain(raw.get("abstractText")),
        "authors": raw.get("authorString", ""), "year": str(raw.get("pubYear", "")),
        "author_list": [x.get('fullName', '') for x in raw.get('authorList', {}).get('author', []) if x.get('fullName')],
        "journal": plain(raw.get("journalTitle") or journal.get("title", "")),
        "journal_abbreviation": journal.get("medlineAbbreviation", ""),
        "issns": list(dict.fromkeys(filter(None, [journal.get("issn"), journal.get("essn")]))),
        "publication_date": raw.get("firstPublicationDate", ""),
        "volume": journal_info.get("volume", ""), "issue": journal_info.get("issue", ""),
        "pages": raw.get("pageInfo", ""),
        "citation_count": raw.get("citedByCount"),
        "citation_source": "Europe PMC",
        "keywords": raw.get("keywordList", {}).get("keyword", []),
        "mesh_terms": [x.get("descriptorName", "") for x in raw.get("meshHeadingList", {}).get("meshHeading", [])],
        "doi": doi(raw.get("doi")), "pmid": str(raw.get("pmid") or (ident if source == "MED" else "")),
        "pmcid": raw.get("pmcid", ""), "source": source, "source_id": ident,
        "is_open_access": raw.get("isOpenAccess", ""), "publication_types": raw.get("pubTypeList", {}).get("pubType", []),
        "full_text_urls": raw.get("fullTextUrlList", {}).get("fullTextUrl", []),
        "article_url": f"https://europepmc.org/article/{source}/{ident}",
    }


def pubmed_records(payload):
    root = ET.fromstring(payload)
    for article in root.findall("PubmedArticle"):
        citation = article.find("MedlineCitation")
        item = citation.find("Article")
        ids = {node.get("IdType"): node.text or "" for node in article.findall("./PubmedData/ArticleIdList/ArticleId")}
        pmid = citation.findtext("PMID", "")
        authors = []
        for author in item.findall("./AuthorList/Author"):
            authors.append(author.findtext("CollectiveName") or " ".join(filter(None, [author.findtext("LastName"), author.findtext("Initials")])))
        pub_date = item.find("./Journal/JournalIssue/PubDate")
        year = pub_date.findtext("Year", "") if pub_date is not None else ""
        if not year and pub_date is not None:
            year = (re.search(r"\d{4}", pub_date.findtext("MedlineDate", "")) or [""])[0]
        yield {
            "title": "".join(item.find("ArticleTitle").itertext()) if item.find("ArticleTitle") is not None else "",
            "abstract": "\n".join((node.get("Label", "") + ": " if node.get("Label") else "") + "".join(node.itertext()) for node in item.findall("./Abstract/AbstractText")),
            "authors": ", ".join(authors), "author_list": authors, "year": year, "journal": item.findtext("./Journal/Title", ""),
            "journal_abbreviation": item.findtext("./Journal/ISOAbbreviation", ""),
            "issns": list(dict.fromkeys(filter(None, [item.findtext("./Journal/ISSN"), citation.findtext("./MedlineJournalInfo/ISSNLinking")]))),
            "publication_date": "-".join(filter(None, [year, pub_date.findtext("Month", ""), pub_date.findtext("Day", "")])) if pub_date is not None else year,
            "volume": item.findtext("./Journal/JournalIssue/Volume", ""),
            "issue": item.findtext("./Journal/JournalIssue/Issue", ""),
            "pages": item.findtext("./Pagination/MedlinePgn", ""),
            "keywords": ["".join(n.itertext()) for n in citation.findall("./KeywordList/Keyword")],
            "mesh_terms": [n.text for n in citation.findall("./MeshHeadingList/MeshHeading/DescriptorName")],
            "article_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "doi": doi(ids.get("doi")), "pmid": pmid, "pmcid": ids.get("pmc", ""),
            "source": "MED", "source_id": pmid,
            "publication_types": [n.text for n in item.findall("./PublicationTypeList/PublicationType")],
        }


def openalex_record(raw):
    loc = raw.get('primary_location') or {}
    src = loc.get('source') or {}
    ids = raw.get('ids') or {}
    biblio = raw.get('biblio') or {}
    authors = []
    for authorship in raw.get('authorships') or []:
        name = (authorship.get('author') or {}).get('display_name') or authorship.get('raw_author_name') or ''
        if name:
            authors.append(name)
    pmid_raw = str(ids.get('pmid') or '')
    pmid = re.sub(r'^https?://pubmed\.ncbi\.nlm\.nih\.gov/', '', pmid_raw, flags=re.I).strip('/')
    pmcid_raw = str(ids.get('pmcid') or '')
    pmcid = re.sub(r'^https?://(?:www\.)?(?:ncbi\.nlm\.nih\.gov/pmc|pmc\.ncbi\.nlm\.nih\.gov)/articles/', '', pmcid_raw, flags=re.I).strip('/').upper()
    issns = list(dict.fromkeys(filter(None, [normalize_issn(x) for x in (src.get('issn') or [])] + ([normalize_issn(src.get('issn_l'))] if src.get('issn_l') else []))))
    pages = '-'.join(filter(None, [str(biblio.get('first_page') or ''), str(biblio.get('last_page') or '')]))
    work_id = str(raw.get('id') or '').rstrip('/').rsplit('/', 1)[-1]
    kw = [k.get('display_name', '') for k in (raw.get('keywords') or []) if k.get('display_name')]
    if not kw:
        kw = [t.get('display_name', '') for t in (raw.get('topics') or []) if t.get('display_name')]
    mesh = [m.get('descriptor_name', '') for m in (raw.get('mesh') or []) if m.get('descriptor_name')]
    oa = raw.get('open_access') or {}
    return {
        'title': plain(raw.get('display_name') or raw.get('title')),
        'abstract': plain(raw.get('abstract') or _reconstruct_abstract(raw.get('abstract_inverted_index'))),
        'authors': '; '.join(authors),
        'author_list': authors,
        'journal': plain(src.get('display_name', '')),
        'journal_abbreviation': '',
        'issns': issns,
        'doi': doi(raw.get('doi') or ids.get('doi')),
        'pmid': pmid if pmid.isdigit() else '',
        'pmcid': pmcid if re.fullmatch(r'PMC\d+', pmcid) else '',
        'year': str(raw.get('publication_year') or ''),
        'publication_date': raw.get('publication_date') or '',
        'volume': str(biblio.get('volume') or ''),
        'issue': str(biblio.get('issue') or ''),
        'pages': pages,
        'publication_types': [raw['type']] if raw.get('type') else [],
        'keywords': list(dict.fromkeys(kw)),
        'mesh_terms': list(dict.fromkeys(mesh)),
        'citation_count': raw.get('cited_by_count'),
        'citation_source': 'OpenAlex',
        'is_open_access': 'Y' if oa.get('is_oa') else ('N' if 'is_oa' in oa else ''),
        'article_url': loc.get('landing_page_url') or raw.get('doi') or raw.get('id') or '',
        'publisher': src.get('host_organization_name') or '',
        'source': 'openalex',
        'source_id': work_id,
    }


def s2_record(raw):
    ext = raw.get('externalIds') or {}
    venue_obj = raw.get('publicationVenue') or {}
    journal_obj = raw.get('journal') or {}
    authors = [a.get('name', '') for a in (raw.get('authors') or []) if a.get('name')]
    pmid = str(ext.get('PubMed') or '').strip()
    pmcid_raw = str(ext.get('PubMedCentral') or '').strip().upper()
    pmcid = (pmcid_raw if pmcid_raw.startswith('PMC') else ('PMC' + pmcid_raw if pmcid_raw.isdigit() else ''))
    issns = list(dict.fromkeys(filter(None, [normalize_issn(venue_obj.get('issn'))])))
    pub_types = [t for t in (raw.get('publicationTypes') or []) if t]
    return {
        'title': plain(raw.get('title')),
        'abstract': plain(raw.get('abstract')),
        'authors': '; '.join(authors),
        'author_list': authors,
        'journal': plain(venue_obj.get('name') or journal_obj.get('name') or raw.get('venue') or ''),
        'journal_abbreviation': '',
        'issns': issns,
        'doi': doi(ext.get('DOI')),
        'pmid': pmid if pmid.isdigit() else '',
        'pmcid': pmcid if re.fullmatch(r'PMC\d+', pmcid) else '',
        'year': str(raw.get('year') or ''),
        'publication_date': raw.get('publicationDate') or '',
        'volume': str(journal_obj.get('volume') or ''),
        'issue': '',
        'pages': str(journal_obj.get('pages') or ''),
        'publication_types': pub_types,
        'keywords': [f for f in (raw.get('fieldsOfStudy') or []) if f],
        'citation_count': raw.get('citationCount'),
        'citation_source': 'Semantic Scholar',
        'is_open_access': 'Y' if raw.get('isOpenAccess') else ('N' if raw.get('isOpenAccess') is False else ''),
        'article_url': raw.get('url') or (f"https://doi.org/{doi(ext.get('DOI'))}" if ext.get('DOI') else ''),
        'source': 'semanticscholar',
        'source_id': str(raw.get('paperId') or ''),
    }


def _elsevier_authors(raw):
    author_entries = raw.get('author')
    if isinstance(author_entries, list) and author_entries:
        names = [a.get('authname') or ' '.join(filter(None, [a.get('given-name'), a.get('surname')])) for a in author_entries if isinstance(a, dict)]
        names = [n.strip() for n in names if n and n.strip()]
        if names:
            return names
    creator = (raw.get('dc:creator') or '').strip()
    return [creator] if creator else []


def scopus_record(raw):
    authors = _elsevier_authors(raw)
    issns = list(dict.fromkeys(filter(None, [
        normalize_issn(raw.get('prism:issn')),
        normalize_issn(raw.get('prism:eIssn')),
    ])))
    cover = raw.get('prism:coverDate') or ''
    cited_raw = raw.get('citedby-count')
    cited = int(cited_raw) if str(cited_raw or '').isdigit() else None
    kw_raw = raw.get('authkeywords') or ''
    keywords = [k.strip() for k in re.split(r'\s*\|\s*', kw_raw) if k.strip()] if isinstance(kw_raw, str) else list(kw_raw)
    scopus_link = ''
    for link in raw.get('link') or []:
        if isinstance(link, dict) and link.get('@ref') == 'scopus' and link.get('@href'):
            scopus_link = link['@href']
            break
    doi_val = doi(raw.get('prism:doi'))
    pmid_val = str(raw.get('pubmed-id') or '').strip()
    eid = str(raw.get('eid') or raw.get('dc:identifier') or '').replace('SCOPUS_ID:', '')
    return {
        'title': plain(raw.get('dc:title')),
        'abstract': plain(raw.get('dc:description')),
        'authors': '; '.join(authors),
        'author_list': authors,
        'journal': plain(raw.get('prism:publicationName')),
        'journal_abbreviation': '',
        'issns': issns,
        'doi': doi_val,
        'pmid': pmid_val if pmid_val.isdigit() else '',
        'pmcid': '',
        'year': cover[:4] if len(cover) >= 4 else '',
        'publication_date': cover,
        'volume': str(raw.get('prism:volume') or ''),
        'issue': str(raw.get('prism:issueIdentifier') or ''),
        'pages': str(raw.get('prism:pageRange') or ''),
        'publication_types': [raw['subtypeDescription']] if raw.get('subtypeDescription') else ([raw['prism:aggregationType']] if raw.get('prism:aggregationType') else []),
        'keywords': keywords,
        'citation_count': cited,
        'citation_source': 'Scopus',
        'is_open_access': 'Y' if str(raw.get('openaccess') or '') == '1' else ('N' if str(raw.get('openaccess') or '') == '0' else ''),
        'article_url': scopus_link or (f'https://doi.org/{doi_val}' if doi_val else ''),
        'source': 'scopus',
        'source_id': eid,
    }


def embase_record(raw):
    authors = _elsevier_authors(raw)
    if not authors and isinstance(raw.get('authors'), list):
        authors = [str(a).strip() for a in raw['authors'] if str(a).strip()]
    issns = list(dict.fromkeys(filter(None, [
        normalize_issn(raw.get('prism:issn') or raw.get('issn')),
        normalize_issn(raw.get('prism:eIssn') or raw.get('eissn')),
    ])))
    cover = raw.get('prism:coverDate') or raw.get('publicationDate') or ''
    kw_raw = raw.get('emtree') or raw.get('authkeywords') or raw.get('keywords') or []
    if isinstance(kw_raw, str):
        keywords = [k.strip() for k in re.split(r'\s*[|;]\s*', kw_raw) if k.strip()]
    elif isinstance(kw_raw, list):
        keywords = [str(k.get('term') if isinstance(k, dict) else k).strip() for k in kw_raw if k]
    else:
        keywords = []
    doi_val = doi(raw.get('prism:doi') or raw.get('doi'))
    pmid_val = str(raw.get('pubmed-id') or raw.get('pmid') or '').strip()
    pui = str(raw.get('pui') or raw.get('eid') or raw.get('dc:identifier') or '').strip()
    embase_link = raw.get('article_url') or ''
    for link in raw.get('link') or []:
        if isinstance(link, dict) and link.get('@ref') in ('embase', 'scopus', 'self') and link.get('@href'):
            embase_link = link['@href']
            break
    return {
        'title': plain(raw.get('dc:title') or raw.get('title')),
        'abstract': plain(raw.get('dc:description') or raw.get('abstract')),
        'authors': '; '.join(authors),
        'author_list': authors,
        'journal': plain(raw.get('prism:publicationName') or raw.get('journalTitle') or raw.get('sourceTitle')),
        'journal_abbreviation': plain(raw.get('journalAbbreviation', '')),
        'issns': issns,
        'doi': doi_val,
        'pmid': pmid_val if pmid_val.isdigit() else '',
        'pmcid': '',
        'year': str(raw.get('pubYear') or (cover[:4] if len(cover) >= 4 else '')),
        'publication_date': cover,
        'volume': str(raw.get('prism:volume') or raw.get('volume') or ''),
        'issue': str(raw.get('prism:issueIdentifier') or raw.get('issue') or ''),
        'pages': str(raw.get('prism:pageRange') or raw.get('pages') or ''),
        'publication_types': [raw['subtypeDescription']] if raw.get('subtypeDescription') else ([raw['publicationType']] if raw.get('publicationType') else []),
        'keywords': list(dict.fromkeys(keywords)),
        'article_url': embase_link or (f'https://doi.org/{doi_val}' if doi_val else ''),
        'source': 'embase',
        'source_id': pui,
    }


class Sources:
    def __init__(self, http):
        self.http = http

    def stamp(self, record):
        fetched = getattr(self.http, 'response_info', {}).get('fetched_at')
        return {**record, 'provider_retrieved_at': fetched} if fetched else record

    def search_epmc(self, query, limit=None, sort="relevance", resume=None):
        # Europe PMC defaults to relevance. Date ordering uses its documented query clause.
        api_query = query if sort == "relevance" else query + " sort_date:y"
        cursor, seen, count = (resume or {}).get('cursor', '*'), set(), (resume or {}).get('count', 0)
        while True:
            page = self.http.json(EPMC + "/search", {"query": api_query, "format": "json", "resultType": "core",
                                                    "pageSize": min(100, limit - count) if limit else 100, "cursorMark": cursor})
            rows = page.get("resultList", {}).get("result", [])
            if not rows and count < int(page.get("hitCount", 0)):
                raise APIError("Europe PMC returned an empty page before all results were retrieved.")
            yield {"raw": page, "records": [epmc_record(r) for r in rows], "total": int(page.get("hitCount", 0)),
                   "checkpoint": {'cursor': page.get('nextCursorMark'), 'count': count + len(rows)},
                   'response_info': getattr(self.http, 'response_info', {})}
            count += len(rows)
            next_cursor = page.get("nextCursorMark")
            if not rows or (limit and count >= limit) or count >= int(page.get("hitCount", 0)):
                return
            if not next_cursor or next_cursor == cursor or next_cursor in seen:
                raise APIError("Europe PMC pagination ended before all reported results were retrieved.")
            seen.add(cursor)
            cursor = next_cursor

    def search_pubmed(self, query, limit=None, sort="relevance", resume=None):
        if resume and 'ids' in resume:
            ids, total = resume['ids'], resume['total']
        else:
            search = self.http.json(NCBI + "/esearch.fcgi", {"db": "pubmed", "term": query, "retmode": "json",
                                                       "retmax": min(limit or 9999, 9999), "sort": "relevance" if sort == "relevance" else "pub_date",
                                                       "tool": "mechanosensor_literature"})
            result = search["esearchresult"]
            if result.get("ERROR"):
                raise APIError(f"PubMed rejected the query: {result['ERROR']}")
            errlist = result.get("errorlist")
            if isinstance(errlist, dict):
                bad_fields = [str(f) for f in (errlist.get("fieldsnotfound") or []) if f]
                if bad_fields:
                    raise APIError(f"PubMed rejected unknown search field(s): {', '.join(bad_fields)}.")
            elif errlist:
                raise APIError("PubMed rejected the query; check its search syntax.")
            total, ids = int(result["count"]), result.get("idlist", [])
            yield {"raw": search, "records": [], "total": total,
                   'checkpoint': {'ids': ids, 'total': total, 'offset': 0},
                   'response_info': getattr(self.http, 'response_info', {})}
        if total > 9999 and (limit is None or limit > 9999):
            raise APIError("PubMed result exceeds 9,999; split by publication date or use Europe PMC.")
        expected = min(total, limit or total, 9999)
        if len(ids) != expected:
            raise APIError('PubMed returned fewer identifiers than requested; search is incomplete.')
        for start in range((resume or {}).get('offset', 0), len(ids), 100):
            batch_ids = ids[start:start+100]
            payload = self.http.get(NCBI + "/efetch.fcgi", {"db": "pubmed", "id": ",".join(ids[start:start+100]),
                                                          "retmode": "xml", "tool": "mechanosensor_literature"})
            by_id = {r["pmid"]: r for r in pubmed_records(payload)}
            if set(by_id) != set(batch_ids):
                raise APIError("PubMed metadata response omitted requested IDs; search is incomplete.")
            yield {"raw": payload.decode("utf-8"), "records": [by_id[i] for i in batch_ids], "total": total,
                   'checkpoint': {'ids': ids, 'total': total, 'offset': start + len(batch_ids)},
                   'response_info': getattr(self.http, 'response_info', {})}

    def search_crossref(self, query, limit=None, sort='relevance', resume=None, filters=None):
        filters = filters or {}
        targets = _journal_targets(filters)
        params = {'query.bibliographic': query, 'sort': 'score' if sort == 'relevance' else 'published', 'order': 'desc'}
        for key, api_key in [('author', 'query.author'), ('journal', 'query.container-title')]:
            if filters.get(key):
                params[api_key] = filters[key]
        if targets['unmatched_names'] and not filters.get('journal'):
            params['query.container-title'] = ' '.join(targets['unmatched_names'])
        selected = [f'{api}:{filters[key]}' for key,api in [('date_from', 'from-pub-date'), ('date_to', 'until-pub-date'), ('article_type', 'type')] if filters.get(key) and not (key == 'article_type' and filters[key] == 'all')]
        for code in targets['issns']:
            selected.append(f'issn:{code}')
        if selected:
            params['filter'] = ','.join(selected)
        cursor, count = (resume or {}).get('cursor', '*'), (resume or {}).get('count', 0)
        seen = {tuple(resume['last_ids'])} if resume and resume.get('last_ids') else set()
        while True:
            raw = self.http.json(CROSSREF + '/works', {**params, 'rows': min(100, limit-count) if limit else 100, 'cursor': cursor})
            message = raw['message']
            rows, total = message.get('items', []), int(message['total-results'])
            if not rows and count < total:
                raise APIError('Crossref returned an empty page before all results were retrieved.')
            signature = tuple(r.get('DOI') for r in rows)
            if signature and signature in seen:
                raise APIError('Crossref returned the same page again; search is incomplete.')
            next_cursor = message.get('next-cursor')
            yield {'raw': raw, 'records': [crossref_record(r) for r in rows], 'total': total,
                   'checkpoint': {'cursor': next_cursor or cursor, 'count': count+len(rows), 'last_ids': list(signature)},
                   'response_info': getattr(self.http, 'response_info', {})}
            count += len(rows)
            if not rows or count >= total or limit and count >= limit:
                return
            # Crossref may reuse a cursor token: detect repeated content rather than rejecting it.
            if not next_cursor:
                raise APIError('Crossref pagination did not advance; search is incomplete.')
            seen.add(signature)
            cursor = next_cursor

    def search_openalex(self, query, limit=None, sort='relevance', resume=None, filters=None):
        filters = filters or {}
        targets = _journal_targets(filters)
        params = {
            'search': query,
            'sort': 'relevance_score:desc' if sort == 'relevance' else 'publication_date:desc',
        }
        clauses = []
        if filters.get('date_from'):
            clauses.append('from_publication_date:' + filters['date_from'])
        if filters.get('date_to'):
            clauses.append('to_publication_date:' + filters['date_to'])
        if filters.get('author'):
            clauses.append('raw_author_name.search:' + filters['author'])
        if filters.get('journal'):
            clauses.append('primary_location.source.display_name.search:' + filters['journal'])
        if targets['issns']:
            clauses.append('primary_location.source.issn:' + '|'.join(targets['issns']))
        elif targets['unmatched_names']:
            clauses.append('primary_location.source.display_name.search:' + '|'.join(targets['unmatched_names']))
        if filters.get('article_type') and filters['article_type'] != 'all':
            clauses.append('type:' + filters['article_type'])
        if clauses:
            params['filter'] = ','.join(clauses)
        cursor, seen, count = (resume or {}).get('cursor', '*'), set(), (resume or {}).get('count', 0)
        while True:
            page = self.http.json(OPENALEX + '/works', {**params, 'per-page': min(100, limit - count) if limit else 100, 'cursor': cursor})
            meta = page.get('meta') or {}
            rows = page.get('results') or []
            total = int(meta.get('count', len(rows)))
            next_cursor = meta.get('next_cursor')
            yield {'raw': page, 'records': [openalex_record(r) for r in rows], 'total': total,
                   'checkpoint': {'cursor': next_cursor, 'count': count + len(rows)},
                   'response_info': getattr(self.http, 'response_info', {})}
            count += len(rows)
            if not rows or (limit and count >= limit) or count >= total:
                return
            if not next_cursor or next_cursor == cursor or next_cursor in seen:
                return
            seen.add(cursor)
            cursor = next_cursor

    def search_semanticscholar(self, query, limit=None, sort='relevance', resume=None, filters=None):
        filters = filters or {}
        targets = _journal_targets(filters)
        search_text = query
        if filters.get('author'):
            search_text = f"{search_text} {filters['author']}"
        params = {
            'query': search_text,
            'fields': 'paperId,externalIds,url,title,abstract,venue,publicationVenue,year,publicationDate,authors,citationCount,isOpenAccess,fieldsOfStudy,publicationTypes,journal',
        }
        if filters.get('date_from') or filters.get('date_to'):
            params['publicationDateOrYear'] = f"{filters.get('date_from', '')}:{filters.get('date_to', '')}"
        venues = []
        if filters.get('journal'):
            venues.append(filters['journal'])
        venues.extend(targets['names'])
        venues.extend(targets['unmatched_names'])
        if venues:
            params['venue'] = ','.join(dict.fromkeys(venues))
        if filters.get('article_type') and filters['article_type'] != 'all':
            params['publicationTypes'] = filters['article_type']
        offset = (resume or {}).get('offset', 0)
        count = (resume or {}).get('count', 0)
        cap = min(limit, 1000) if limit else 1000
        while True:
            page_limit = min(100, cap - count)
            if page_limit < 1:
                return
            page = self.http.json(SEMANTIC_SCHOLAR + '/paper/search', {**params, 'offset': offset, 'limit': page_limit})
            rows = page.get('data') or []
            total = int(page.get('total', count + len(rows)))
            next_offset = page.get('next')
            records = [s2_record(r) for r in rows]
            if sort == 'date':
                records.sort(key=lambda r: r.get('publication_date') or r.get('year') or '', reverse=True)
            yield {'raw': page, 'records': records, 'total': total,
                   'checkpoint': {'offset': next_offset if next_offset is not None else offset + len(rows), 'count': count + len(rows)},
                   'response_info': getattr(self.http, 'response_info', {})}
            count += len(rows)
            if not rows or count >= cap or count >= total or next_offset is None:
                return
            offset = int(next_offset)

    def _require_credential(self, provider, message):
        cred_fn = getattr(self.http, 'credential_for', None)
        offline = getattr(self.http, 'offline', False)
        if callable(cred_fn) and not offline and not cred_fn(provider):
            raise APIError(message)

    def search_scopus(self, query, limit=None, sort='relevance', resume=None):
        self._require_credential(
            'scopus',
            'Scopus requires an Elsevier API key. Set SCOPUS_API_KEY / ELSEVIER_API_KEY or configure it in Settings → API Keys (free developer keys available at dev.elsevier.com).',
        )
        start = (resume or {}).get('start', 0)
        count = (resume or {}).get('count', 0)
        view = 'COMPLETE' if getattr(self.http, 'elsevier_insttoken', '') else 'STANDARD'
        while True:
            page_size = min(25, limit - count) if limit else 25
            params = {
                'query': query,
                'start': start,
                'count': page_size,
                'sort': 'relevancy' if sort == 'relevance' else '-coverDate',
                'view': view,
            }
            page = self.http.json(SCOPUS, params)
            container = page.get('search-results') or {}
            total = int(container.get('opensearch:totalResults') or 0)
            entries = container.get('entry') or []
            if len(entries) == 1 and entries[0].get('error') == 'Result set was empty':
                entries = []
            records = [scopus_record(e) for e in entries if isinstance(e, dict) and not e.get('error')]
            yield {'raw': page, 'records': records, 'total': total,
                   'checkpoint': {'start': start + len(records), 'count': count + len(records)},
                   'response_info': getattr(self.http, 'response_info', {})}
            count += len(records)
            start += len(records)
            if not records or (limit and count >= limit) or count >= total:
                return

    def search_embase(self, query, limit=None, sort='relevance', resume=None):
        self._require_credential(
            'embase',
            'Embase API search requires an institutional Elsevier Embase API key & token (EMBASE_API_KEY / ELSEVIER_API_KEY and ELSEVIER_INSTTOKEN). Tip: you can also export RIS or CSV files from Embase web and import them via Paper Library → Import.',
        )
        start = (resume or {}).get('start', 0)
        count = (resume or {}).get('count', 0)
        while True:
            page_size = min(25, limit - count) if limit else 25
            params = {
                'query': query,
                'start': start,
                'count': page_size,
                'sort': 'relevancy' if sort == 'relevance' else '-coverDate',
            }
            page = self.http.json(EMBASE, params)
            container = page.get('search-results') or page
            total = int(container.get('opensearch:totalResults') or container.get('total') or 0)
            entries = container.get('entry') or container.get('results') or []
            if len(entries) == 1 and isinstance(entries[0], dict) and entries[0].get('error') == 'Result set was empty':
                entries = []
            records = [embase_record(e) for e in entries if isinstance(e, dict) and not e.get('error')]
            yield {'raw': page, 'records': records, 'total': total,
                   'checkpoint': {'start': start + len(records), 'count': count + len(records)},
                   'response_info': getattr(self.http, 'response_info', {})}
            count += len(records)
            start += len(records)
            if not records or (limit and count >= limit) or count >= total:
                return

    def lookup(self, identifier):
        identifier = identifier.strip()
        value = doi(identifier)
        if value.startswith('10.') and '/' in value:
            raw = self.http.json(CROSSREF + '/works/' + quote(value, safe=''))
            record = crossref_record(raw['message'])
            if record['doi'] != value:
                raise APIError('Crossref returned a different DOI.')
            return self.stamp(record), 'crossref'
        if identifier.upper().startswith('PMID:'):
            identifier = identifier[5:].strip()
        if identifier.isdigit():
            payload = self.http.get(NCBI + '/efetch.fcgi', {'db': 'pubmed', 'id': identifier, 'retmode': 'xml', 'tool': 'mechanosensor_literature'})
            rows = list(pubmed_records(payload))
            if len(rows) != 1 or rows[0]['pmid'] != identifier:
                raise APIError('No matching PubMed identifier found.')
            return self.stamp(rows[0]), 'pubmed'
        if re.fullmatch(r'PMC\d+', identifier, re.I):
            raw = self.http.json(EPMC + '/search', {'query': 'PMCID:' + identifier.upper(), 'format': 'json', 'resultType': 'core'})
            rows = raw.get('resultList', {}).get('result', [])
            if len(rows) != 1:
                raise APIError('No unique matching PMCID found.')
            if rows[0].get('pmcid', '').upper() != identifier.upper():
                raise APIError('Europe PMC returned a different PMCID.')
            return self.stamp(epmc_record(rows[0])), 'europepmc'
        raise ValueError('Provide a DOI, PMID (digits or PMID:digits), or PMCID.')

    def identifier_metadata(self, identifiers):
        """Europe PMC core metadata can bridge DOI, PMID, and PMCID."""
        if identifiers.get('pmid'):
            query = 'EXT_ID:' + identifiers['pmid'] + ' AND SRC:MED'
        elif identifiers.get('pmcid'):
            query = 'PMCID:' + identifiers['pmcid']
        elif identifiers.get('doi'):
            query = 'DOI:' + identifiers['doi']
        else:
            source_key = next((k for k in identifiers if k.startswith('source:')), None)
            if not source_key:
                return []
            value = str(identifiers[source_key]).replace('"', '')
            query = 'EXT_ID:"' + value + '" AND SRC:' + source_key.split(':', 1)[1]
        raw = self.http.json(EPMC + '/search', {'query': query, 'format': 'json', 'resultType': 'core', 'pageSize': 100})
        if int(raw.get('hitCount', 0)) > 100:
            raise APIError('Identifier lookup returned too many matches; review required.')
        return [self.stamp(epmc_record(r)) for r in raw.get('resultList', {}).get('result', [])]

    def bibliography_candidates(self, text):
        """Crossref relevance scores are not identity confidence probabilities."""
        raw = self.http.json(CROSSREF + '/works', {'query.bibliographic': text, 'rows': 5})
        return [self.stamp(crossref_record(r)) for r in raw.get('message', {}).get('items', [])]
