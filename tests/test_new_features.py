import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from literature.analysis import merge_searches
from literature.cli import main, parser
from literature.collector import Collector
from literature.config import DEFAULTS, load_config, public_config
from literature.formats import import_records, read_records
from literature.gui import engine_command, search_arguments
from literature.http import APIError, HTTP
from literature.journals import list_journal_presets, preset_journals, resolve_journal_selection
from literature.sources import (Sources, embase_record, openalex_record,
                                s2_record, scopus_record, search_query)
from literature.store import Store
from literature.studio import start_server
from scripts.generate_icon import render_icon_png
from test_literature import FakeHTTP


class JournalPresetTests(unittest.TestCase):
    def test_presets_cover_cns_nature_science_cell_clinical(self):
        presets = {p['id']: p for p in list_journal_presets()}
        self.assertTrue({'cns', 'nature', 'science', 'cell', 'clinical', 'top-biomedical'} <= set(presets))
        cns_names = [j['name'] for j in preset_journals('cns')]
        self.assertEqual(cns_names, ['Nature', 'Science', 'Cell'])
        nature_names = [j['name'] for j in preset_journals('nature')]
        self.assertIn('Nature Methods', nature_names)
        self.assertIn('Nature Medicine', nature_names)
        self.assertIn('Nature Biotechnology', nature_names)
        clinical_names = [j['name'] for j in preset_journals('clinical')]
        self.assertIn('New England Journal of Medicine', clinical_names)
        self.assertIn('The Lancet', clinical_names)

    def test_resolve_abbreviations_and_issns(self):
        resolved = resolve_journal_selection(preset='cns', journals=['Nat.Methods', 'NEJM', '2041-1723', 'Custom Bio Journal'])
        self.assertIn('0028-0836', resolved['issns'])  # Nature
        self.assertIn('1548-7091', resolved['issns'])  # Nature Methods
        self.assertIn('0028-4793', resolved['issns'])  # NEJM
        self.assertIn('2041-1723', resolved['issns'])  # Nature Communications
        self.assertEqual(resolved['unmatched_names'], ['Custom Bio Journal'])

    def test_invalid_preset_rejected(self):
        with self.assertRaises(ValueError):
            resolve_journal_selection(preset='nonexistent')

    def test_provider_query_builders_with_presets(self):
        pm = search_query('pubmed', 'CRISPR', {'journal_preset': ['cns']})
        self.assertIn('"0028-0836"[ISSN]', pm)
        self.assertIn('"0036-8075"[ISSN]', pm)
        self.assertIn('"0092-8674"[ISSN]', pm)

        epmc = search_query('europepmc', 'CRISPR', {'journals': ['Nat. Methods']})
        self.assertIn('ISSN:"1548-7091"', epmc)

        sc = search_query('scopus', 'CRISPR', {'journal_preset': 'cns', 'date_from': '2022-01-01'})
        self.assertIn('TITLE-ABS-KEY(CRISPR)', sc)
        self.assertIn('ISSN(0028-0836)', sc)
        self.assertIn('PUBYEAR > 2021', sc)

        em = search_query('embase', 'CRISPR', {'journals': ['Nat. Methods']})
        self.assertIn('ISSN(1548-7091)', em)


class NewDatabaseConnectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'catalog.sqlite3')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_openalex_search_and_abstract_reconstruction(self):
        payload = {
            'meta': {'count': 1, 'next_cursor': None},
            'results': [{
                'id': 'https://openalex.org/W12345',
                'display_name': 'Spatial profiling in Nature Methods',
                'abstract_inverted_index': {'Spatial': [0], 'omics': [1], 'reveals': [2], 'niches.': [3]},
                'publication_year': 2025,
                'publication_date': '2025-05-01',
                'doi': 'https://doi.org/10.1038/s41592-025-00001-x',
                'ids': {'pmid': 'https://pubmed.ncbi.nlm.nih.gov/39990001', 'pmcid': 'https://www.ncbi.nlm.nih.gov/pmc/articles/PMC9990001'},
                'primary_location': {'landing_page_url': 'https://nature.com/articles/1', 'source': {'display_name': 'Nature Methods', 'issn': ['1548-7091'], 'host_organization_name': 'Springer Nature'}},
                'authorships': [{'author': {'display_name': 'Ada Lovelace'}}],
                'cited_by_count': 42,
                'keywords': [{'display_name': 'Spatial transcriptomics'}],
                'mesh': [{'descriptor_name': 'Gene Expression Profiling'}],
                'open_access': {'is_oa': True},
                'type': 'article',
                'biblio': {'volume': '22', 'issue': '5', 'first_page': '100', 'last_page': '112'},
            }],
        }
        fake = FakeHTTP([payload])
        res = Collector(self.store, Sources(fake)).search('openalex', 'spatial', limit=5, filters={'journal_preset': ['nature']})
        self.assertEqual(res['status'], 'complete')
        self.assertIn('primary_location.source.issn:', fake.calls[0][1]['filter'])
        paper = self.store.search_export(res['job_id'])['papers'][0]
        self.assertEqual(paper['abstract'], 'Spatial omics reveals niches.')
        self.assertEqual(paper['pmid'], '39990001')
        self.assertEqual(paper['pmcid'], 'PMC9990001')
        self.assertEqual(paper['citation_count'], 42)
        self.assertEqual(paper['citation_source'], 'OpenAlex')

    def test_semanticscholar_search(self):
        payload = {
            'total': 1,
            'data': [{
                'paperId': 'abc123',
                'title': 'Cell atlas of mechanosensors',
                'abstract': 'Single-cell survey.',
                'year': 2024,
                'publicationDate': '2024-11-10',
                'authors': [{'name': 'Jane Doe'}],
                'publicationVenue': {'name': 'Cell', 'issn': '0092-8674'},
                'externalIds': {'DOI': '10.1016/j.cell.2024.01.001', 'PubMed': '38880001', 'PubMedCentral': '11002233'},
                'citationCount': 19,
                'isOpenAccess': False,
                'fieldsOfStudy': ['Biology'],
                'publicationTypes': ['JournalArticle'],
                'url': 'https://www.semanticscholar.org/paper/abc123',
            }],
        }
        fake = FakeHTTP([payload])
        res = Collector(self.store, Sources(fake)).search('semanticscholar', 'mechanosensors', limit=5, filters={'journal_preset': ['cns']})
        self.assertEqual(res['status'], 'complete')
        self.assertIn('Nature', fake.calls[0][1]['venue'])
        paper = self.store.search_export(res['job_id'])['papers'][0]
        self.assertEqual(paper['pmcid'], 'PMC11002233')
        self.assertEqual(paper['citation_source'], 'Semantic Scholar')

    def test_scopus_and_embase_parsing_and_missing_key_guard(self):
        scopus_payload = {
            'search-results': {
                'opensearch:totalResults': '1',
                'entry': [{
                    'dc:title': 'Piezo1 mechanics in endothelium',
                    'dc:description': 'Shear stress activates Piezo1.',
                    'dc:creator': 'Smith J.',
                    'prism:publicationName': 'Nature',
                    'prism:issn': '00280836',
                    'prism:eIssn': '14764687',
                    'prism:doi': '10.1038/s41586-025-11111-1',
                    'pubmed-id': '40001111',
                    'prism:coverDate': '2025-03-15',
                    'citedby-count': '88',
                    'authkeywords': 'Piezo1 | Mechanotransduction',
                    'eid': '2-s2.0-85123456789',
                    'subtypeDescription': 'Article',
                    'link': [{'@ref': 'scopus', '@href': 'https://www.scopus.com/inward/record.uri?eid=2-s2.0-85123456789'}],
                }],
            },
        }
        embase_payload = {
            'search-results': {
                'opensearch:totalResults': '1',
                'entry': [{
                    'dc:title': 'Piezo1 mechanics in endothelium',
                    'dc:description': 'Embase detailed pharmacological summary.',
                    'dc:creator': 'Smith J.',
                    'prism:publicationName': 'Nature',
                    'prism:issn': '0028-0836',
                    'prism:doi': '10.1038/s41586-025-11111-1',
                    'pubmed-id': '40001111',
                    'prism:coverDate': '2025-03-15',
                    'emtree': ['mechanoreceptor', 'piezo1 channel'],
                    'pui': 'L2025123456',
                }],
            },
        }
        fake = FakeHTTP([scopus_payload, embase_payload])
        collector = Collector(self.store, Sources(fake))
        collector.search_many(['scopus', 'embase'], 'Piezo1', limit=5)
        merged = merge_searches(self.store, collector.multi_search_ids, 'Piezo1')
        self.assertEqual(len(merged['papers']), 1)
        self.assertEqual(merged['merge']['duplicates_removed'], 1)
        self.assertEqual(merged['papers'][0]['issns'], ['0028-0836', '1476-4687'])
        self.assertEqual(merged['papers'][0]['citation_count'], 88)

        # Real HTTP without Elsevier API keys raises helpful error before network call
        real_http = HTTP()
        try:
            with self.assertRaises(APIError) as sc_err:
                next(Sources(real_http).search_scopus('Piezo1'))
            self.assertIn('ELSEVIER_API_KEY', str(sc_err.exception))
            with self.assertRaises(APIError) as em_err:
                next(Sources(real_http).search_embase('Piezo1'))
            self.assertIn('EMBASE_API_KEY', str(em_err.exception))
        finally:
            real_http.close()

    def test_pubmed_empty_errorlist_and_ssl_context(self):
        from literature.http import ssl_context
        import ssl as _ssl
        self.assertIsInstance(ssl_context(), _ssl.SSLContext)

        # PubMed returns empty lists inside errorlist on valid multi-clause queries; must NOT reject.
        esearch = {
            'esearchresult': {
                'count': '1',
                'idlist': ['39991234'],
                'errorlist': {'phrasesnotfound': [], 'fieldsnotfound': []},
            }
        }
        efetch = (
            b'<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>39991234</PMID>'
            b'<Article><Journal><Title>Nature</Title><JournalIssue><PubDate><Year>2025</Year></PubDate></JournalIssue></Journal>'
            b'<ArticleTitle>Piezo1 gating mechanics</ArticleTitle></Article></MedlineCitation></PubmedArticle></PubmedArticleSet>'
        )
        class PubMedFakeHTTP(FakeHTTP):
            def get(self, url, params=None, headers=None):
                return self.json(url, params)

        fake = PubMedFakeHTTP([esearch, efetch])
        res = Collector(self.store, Sources(fake)).search('pubmed', 'PIEZO1[tiab]', limit=5)
        self.assertEqual(res['status'], 'complete')
        self.assertEqual(res['retrieved_records'], 1)

        # Non-empty fieldsnotfound IS a real syntax error and must raise APIError.
        bad_esearch = {
            'esearchresult': {
                'count': '0',
                'idlist': [],
                'errorlist': {'phrasesnotfound': [], 'fieldsnotfound': ['badfield']},
            }
        }
        with self.assertRaisesRegex(APIError, 'badfield'):
            list(Sources(PubMedFakeHTTP([bad_esearch])).search_pubmed('PIEZO1[badfield]'))


class EmbaseScopusImportAndConfigTests(unittest.TestCase):
    def test_embase_ris_and_csv_import(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ris = root / 'embase.ris'
            ris.write_text(
                'TY  - JOUR\n'
                'T1  - Embase pharmacodynamics study\n'
                'AU  - Lin, M.\n'
                'JF  - Nature Medicine\n'
                'JA  - Nat. Med.\n'
                'PY  - 2025\n'
                'DI  - 10.1038/s41591-025-0001-1\n'
                'SN  - 1546-170X (electronic)\n'
                'PM  - 41000001\n'
                'DB  - Embase\n'
                'AN  - 2025001122\n'
                'KW  - drug mechanism\n'
                'ER  - \n',
                encoding='utf-8',
            )
            records = read_records(ris)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]['doi'], '10.1038/s41591-025-0001-1')
            self.assertEqual(records[0]['pmid'], '41000001')
            self.assertEqual(records[0]['issns'], ['1546-170X'])
            self.assertEqual(records[0]['source'], 'embase')

            csv_file = root / 'scopus.csv'
            csv_file.write_text(
                'Title,Authors,Source title,Year,DOI,ISSN,Cited by,Author Keywords,PubMed ID,EID\n'
                '"Scopus trial","Chen A.; Park B.","The Lancet",2024,"10.1016/S0140-6736(24)00001-1","01406736",55,"cardiology; trial",39000002,2-s2.0-111\n',
                encoding='utf-8',
            )
            csv_records = read_records(csv_file)
            self.assertEqual(csv_records[0]['journal'], 'The Lancet')
            self.assertEqual(csv_records[0]['citation_count'], 55)
            self.assertEqual(csv_records[0]['source'], 'scopus')
            self.assertEqual(csv_records[0]['pmid'], '39000002')

    def test_config_secrets_redaction_and_cli_commands(self):
        with patch.dict(os.environ, {'ELSEVIER_API_KEY': 'secret-els', 'S2_API_KEY': 'secret-s2'}):
            cfg = load_config()
            self.assertEqual(cfg['elsevier_api_key'], 'secret-els')
            pub = public_config(cfg)
            self.assertEqual(pub['elsevier_api_key'], '***')
            self.assertEqual(pub['s2_api_key'], '***')

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(['journals', '--preset', 'cns'])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed['journal_count'], 3)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(['sources'])
        self.assertEqual(code, 0)
        sources = {s['id']: s for s in json.loads(buf.getvalue())['sources']}
        self.assertIn('scopus', sources)
        self.assertIn('embase', sources)
        self.assertIn('openalex', sources)

    def test_search_arguments_with_presets_and_icon_generator(self):
        args = search_arguments(
            'CRISPR',
            ['pubmed', 'openalex'],
            '20',
            'relevance',
            {'journal_preset': ['cns', 'nature'], 'journals': ['NEJM']},
            'out.json',
        )
        self.assertIn('--journal-preset', args)
        self.assertIn('--journals', args)
        with tempfile.TemporaryDirectory() as directory:
            png = Path(directory) / 'icon.png'
            render_icon_png(64, png)
            self.assertTrue(png.read_bytes().startswith(b'\x89PNG\r\n\x1a\n'))


class StudioServerTests(unittest.TestCase):
    def test_studio_api_lifecycle_and_csrf_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            server, controller, url = start_server(workspace=directory, port=0)
            try:
                html = urlopen(url + '/').read().decode('utf-8')
                self.assertIn('Literature Explorer', html)
                self.assertIn(f'window.__STUDIO_TOKEN__ = {json.dumps(controller.token)};', html)
                self.assertIn(f'<meta name="studio-token" content="{controller.token}">', html)
                self.assertNotIn('__STUDIO_TOKEN_JSON__', html)
                self.assertNotIn('__STUDIO_TOKEN_VALUE__', html)

                state = json.loads(urlopen(url + '/api/state').read().decode('utf-8'))
                self.assertEqual(len(state['sources']), 7)
                self.assertGreaterEqual(len(state['journal_presets']), 6)

                # POST without token must be rejected
                req = Request(url + '/api/config', data=b'{"email":"a@b.org"}', headers={'Content-Type': 'application/json'}, method='POST')
                with self.assertRaises(HTTPError) as err:
                    urlopen(req)
                self.assertEqual(err.exception.code, 403)

                # Valid import + library + annotation via Studio API
                headers = {'Content-Type': 'application/json', 'X-Studio-Token': controller.token}
                ris_payload = json.dumps({
                    'filename': 'embase.ris',
                    'content': 'TY  - JOUR\nTI  - Studio imported study\nAU  - Curie, M.\nJO  - Nature\nPY  - 2025\nDO  - 10.1038/studio-test-1\nER  - \n',
                }).encode('utf-8')
                imported = json.loads(urlopen(Request(url + '/api/import', data=ris_payload, headers=headers, method='POST')).read().decode('utf-8'))
                self.assertEqual(imported['unique_papers'], 1)
                pid = imported['paper_ids'][0]

                ann_payload = json.dumps({'status': 'included', 'favorite': True, 'tags': ['landmark'], 'note': 'Great methods'}).encode('utf-8')
                annotated = json.loads(urlopen(Request(url + f'/api/papers/{pid}/annotate', data=ann_payload, headers=headers, method='POST')).read().decode('utf-8'))
                self.assertEqual(annotated['library']['status'], 'included')
                self.assertTrue(annotated['library']['favorite'])
                self.assertEqual(annotated['library']['tags'], ['landmark'])

                lib = json.loads(urlopen(url + '/api/library?status=included').read().decode('utf-8'))
                self.assertEqual(lib['total'], 1)
                self.assertEqual(lib['papers'][0]['title'], 'Studio imported study')

                # Save API config and verify redaction
                cfg_payload = json.dumps({'email': 'lab@example.org', 'elsevier_api_key': 'test-key-123'}).encode('utf-8')
                saved_cfg = json.loads(urlopen(Request(url + '/api/config', data=cfg_payload, headers=headers, method='POST')).read().decode('utf-8'))
                self.assertEqual(saved_cfg['email'], 'lab@example.org')
                self.assertEqual(saved_cfg['elsevier_api_key'], '***')
            finally:
                server.shutdown()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
