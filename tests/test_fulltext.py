import base64
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

from literature.cli import main
from literature.fulltext import (FullTextFetcher, PDFStore, institutional_links,
                                 is_valid_pdf)
from literature.studio import start_server
from test_literature import FakeHTTP

SAMPLE_PDF = b'%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n' + b'0' * 600 + b'\n%%EOF\n'


class FullTextModuleTests(unittest.TestCase):
    def test_pdf_validation_rejects_html_paywall(self):
        self.assertTrue(is_valid_pdf(SAMPLE_PDF))
        self.assertFalse(is_valid_pdf(b'<html><body>Sign in to read</body></html>' * 40))
        self.assertFalse(is_valid_pdf(b'%PDF-1.4 tiny'))

    def test_xjtu_and_custom_proxy_institutional_links(self):
        paper = {
            'id': 1,
            'title': 'Piezo1 mechanics',
            'doi': '10.1038/s41586-025-0001-1',
            'pmid': '40000001',
            'pmcid': 'PMC11223344',
        }
        links = institutional_links(paper, {
            'institution_preset': 'xjtu',
            'institution_proxy_prefix': 'https://proxy.xjtu.example/login?url={url}',
        })
        labels = [item['label'] for item in links]
        self.assertTrue(any('PMC Open Access' in lbl for lbl in labels))
        self.assertTrue(any('XJTU VPN' in lbl for lbl in labels))
        self.assertTrue(any('XJTU Library' in lbl for lbl in labels))
        proxy_link = next(item for item in links if item['kind'] == 'proxy')
        self.assertIn('proxy.xjtu.example/login?url=https%3A%2F%2Fdoi.org%2F10.1038', proxy_link['url'])

    def test_pdf_store_save_find_and_remove(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PDFStore(Path(directory) / 'pdfs')
            paper = {'id': 7, 'title': 'Cell atlas', 'authors': 'Zhang Y', 'year': '2025', 'doi': '10.1016/j.cell.2025.01', 'pmid': '41000007'}
            saved = store.save_pdf(paper, SAMPLE_PDF, source='openalex_oa', source_url='https://example.org/a.pdf')
            self.assertTrue(Path(saved['path']).is_file())
            found = store.find_local({'doi': '10.1016/j.cell.2025.01'})
            self.assertIsNotNone(found)
            self.assertEqual(found['filename'], saved['filename'])
            self.assertTrue(store.remove_pdf(7))
            self.assertIsNone(store.find_local(paper))

    def test_fetcher_oa_and_opt_in_elsevier_api(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf_store = PDFStore(Path(directory) / 'pdfs')
            oa_paper = {'id': 1, 'title': 'OA Study', 'doi': '10.1038/oa-1', 'pmcid': 'PMC12345', 'year': '2025'}
            pay_paper = {'id': 2, 'title': 'Cell Paper', 'doi': '10.1016/j.cell.2025.002', 'year': '2025'}

            fake_http = FakeHTTP([
                # OpenAlex lookup for pay_paper -> not OA
                {'best_oa_location': None, 'locations': [], 'open_access': {'is_oa': False}},
            ])
            fetcher = FullTextFetcher(
                fake_http,
                pdf_store,
                config={'institution_preset': 'xjtu', 'elsevier_api_key': 'els-key', 'elsevier_insttoken': 'inst-tok'},
            )
            calls = []

            def fake_download(url, headers=None, min_interval=0.75):
                calls.append((url, headers))
                if 'ptpmcrender' in url:
                    return 200, SAMPLE_PDF
                if 'api.elsevier.com/content/article/doi/' in url:
                    return 200, SAMPLE_PDF
                return 403, b'<html>Paywall</html>'

            with patch.object(fetcher, '_download_binary', side_effect=fake_download):
                summary = fetcher.fetch_many([oa_paper, pay_paper], use_elsevier_api=True)
            self.assertEqual(summary['downloaded'], 2)
            self.assertEqual(summary['results'][0]['source'], 'europepmc_oa')
            self.assertEqual(summary['results'][1]['source'], 'elsevier_api')
            els_headers = calls[-1][1]
            self.assertEqual(els_headers['X-ELS-APIKey'], 'els-key')
            self.assertEqual(els_headers['X-ELS-Insttoken'], 'inst-tok')

            # Second run reuses local PDFs without network calls
            summary2 = fetcher.fetch_many([oa_paper, pay_paper], use_elsevier_api=True)
            self.assertEqual(summary2['already_local'], 2)
            self.assertEqual(summary2['downloaded'], 0)

    def test_cli_fulltext_attach_and_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / 'state'
            pdf_dir = root / 'pdfs'
            ris = root / 'p.ris'
            ris.write_text('TY  - JOUR\nTI  - Local Paper\nDO  - 10.1038/local-1\nPY  - 2025\nER  - \n', encoding='utf-8')
            sample = root / 'manual.pdf'
            sample.write_bytes(SAMPLE_PDF)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(['--state', str(state), 'import', str(ris)]), 0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                code = main(['--state', str(state), 'fulltext', '--pdf-dir', str(pdf_dir), '--attach', '1', str(sample)])
            self.assertEqual(code, 0)
            attached = json.loads(buf.getvalue())
            self.assertEqual(attached['source'], 'manual_attach')

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                code = main(['--state', str(state), 'fulltext', '--pdf-dir', str(pdf_dir), '--library'])
            self.assertEqual(code, 0)
            status = json.loads(buf.getvalue())
            self.assertEqual(status['with_pdf'], 1)
            self.assertTrue(status['papers'][0]['has_pdf'])

    def test_studio_pdf_upload_serve_and_xjtu_preset(self):
        with tempfile.TemporaryDirectory() as directory:
            server, controller, url = start_server(workspace=directory, port=0)
            try:
                headers = {'Content-Type': 'application/json', 'X-Studio-Token': controller.token}
                # Configure XJTU preset
                cfg = json.loads(urlopen(Request(
                    url + '/api/config',
                    data=json.dumps({'institution_preset': 'xjtu'}).encode('utf-8'),
                    headers=headers,
                    method='POST',
                )).read().decode('utf-8'))
                self.assertEqual(cfg['institution_preset'], 'xjtu')

                # Import paper
                ris_payload = json.dumps({
                    'filename': 'paper.ris',
                    'content': 'TY  - JOUR\nTI  - XJTU PDF Test\nDO  - 10.1038/xjtu-test-1\nPY  - 2025\nER  - \n',
                }).encode('utf-8')
                imp = json.loads(urlopen(Request(url + '/api/import', data=ris_payload, headers=headers, method='POST')).read().decode('utf-8'))
                pid = imp['paper_ids'][0]

                # Attach PDF via base64 upload
                up_payload = json.dumps({
                    'filename': 'xjtu-paper.pdf',
                    'content_base64': base64.b64encode(SAMPLE_PDF).decode('ascii'),
                }).encode('utf-8')
                saved = json.loads(urlopen(Request(url + f'/api/papers/{pid}/pdf', data=up_payload, headers=headers, method='POST')).read().decode('utf-8'))
                self.assertEqual(saved['filename'], 'xjtu-paper.pdf')

                # Serve PDF bytes via /pdfs/<filename>
                served = urlopen(url + '/pdfs/' + saved['filename']).read()
                self.assertEqual(served, SAMPLE_PDF)

                # Library endpoint returns local_pdf + XJTU access links
                lib = json.loads(urlopen(url + '/api/library').read().decode('utf-8'))
                paper = lib['papers'][0]
                self.assertEqual(paper['local_pdf']['filename'], 'xjtu-paper.pdf')
                self.assertTrue(any('XJTU' in link['label'] for link in paper['access_links']))

                # Remove PDF
                rem = json.loads(urlopen(Request(url + f'/api/papers/{pid}/pdf/remove', data=b'{}', headers=headers, method='POST')).read().decode('utf-8'))
                self.assertTrue(rem['removed'])
            finally:
                server.shutdown()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
