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

    def test_pdf_dir_config_library_split_and_auto_scan(self):
        from literature.fulltext import extract_pdf_metadata

        def make_pdf(title_utf16=None, title_ascii=None, xmp_title=None, xmp_doi=None):
            parts = [b'%PDF-1.7\n1 0 obj\n<< ']
            if title_utf16:
                encoded = b'\xfe\xff' + title_utf16.encode('utf-16-be')
                parts.append(b'/Title (' + encoded + b') ')
            elif title_ascii:
                parts.append(b'/Title (' + title_ascii.encode('latin-1') + b') ')
            parts.append(b'>>\nendobj\n')
            if xmp_title or xmp_doi:
                xmp = (
                    '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                    '<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/">'
                    + (f'<dc:title><rdf:Alt><rdf:li>{xmp_title}</rdf:li></rdf:Alt></dc:title>' if xmp_title else '')
                    + (f'<prism:doi>{xmp_doi}</prism:doi>' if xmp_doi else '')
                    + '</rdf:Description></rdf:RDF></x:xmpmeta>\n'
                ).encode('utf-8')
                parts.append(xmp)
            parts.append(b'\n% ' + (b'0123456789' * 60) + b'\n%%EOF\n')
            return b''.join(parts)

        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as custom_pdf_root:
            server, controller, url = start_server(workspace=directory, port=0)
            try:
                headers = {'Content-Type': 'application/json', 'X-Studio-Token': controller.token}

                # 1. Set custom PDF directory
                st = json.loads(urlopen(Request(
                    url + '/api/pdf-dir',
                    data=json.dumps({'pdf_dir': custom_pdf_root}).encode('utf-8'),
                    headers=headers,
                    method='POST',
                )).read().decode('utf-8'))
                self.assertEqual(Path(st['pdf_dir']).resolve(), Path(custom_pdf_root).resolve())
                self.assertTrue(st['pdf_dir_is_custom'])

                # 2. Import 3 papers into library
                ris_content = (
                    'TY  - JOUR\nTI  - Force-induced conformational changes in PIEZO1\nDO  - 10.1038/s41586-019-1499-2\nPY  - 2019\nER  - \n'
                    'TY  - JOUR\nTI  - PIEZO1 transduces mechanical itch in mice\nDO  - 10.1038/s41586-022-04860-5\nPY  - 2022\nER  - \n'
                    'TY  - JOUR\nTI  - Unlinked Mechanotransduction Review Article\nDO  - 10.1016/j.cell.2025.99.999\nPY  - 2025\nER  - \n'
                )
                imp = json.loads(urlopen(Request(
                    url + '/api/import',
                    data=json.dumps({'filename': 'piezo.ris', 'content': ris_content}).encode('utf-8'),
                    headers=headers,
                    method='POST',
                )).read().decode('utf-8'))
                self.assertEqual(imp['unique_papers'], 3)

                # Initially 0 downloaded, 3 undownloaded
                lib_all = json.loads(urlopen(url + '/api/library').read().decode('utf-8'))
                self.assertEqual(lib_all['all_total'], 3)
                self.assertEqual(lib_all['downloaded_count'], 0)
                self.assertEqual(lib_all['undownloaded_count'], 3)

                # 3. Drop 3 PDFs with opaque filenames into custom_pdf_root:
                #    - opaque_01.pdf has UTF-16BE /Title matching paper #2
                #    - opaque_02.pdf has XMP prism:doi matching paper #1
                #    - unrelated.pdf has a completely different title (must stay unmatched)
                p1 = Path(custom_pdf_root) / 'opaque_01.pdf'
                p1.write_bytes(make_pdf(title_utf16='PIEZO1 transduces mechanical itch in mice'))
                p2 = Path(custom_pdf_root) / 'opaque_02.pdf'
                p2.write_bytes(make_pdf(xmp_title='Force-induced conformational changes in PIEZO1', xmp_doi='10.1038/s41586-019-1499-2'))
                p3 = Path(custom_pdf_root) / 'unrelated.pdf'
                p3.write_bytes(make_pdf(title_ascii='Quantum Gravity in Ten Dimensions'))

                meta1 = extract_pdf_metadata(p1)
                self.assertEqual(meta1['title'], 'PIEZO1 transduces mechanical itch in mice')

                # 4. Run Studio /api/fulltext/scan
                scan = json.loads(urlopen(Request(
                    url + '/api/fulltext/scan',
                    data=b'{}',
                    headers=headers,
                    method='POST',
                )).read().decode('utf-8'))
                self.assertEqual(scan['scanned'], 3)
                self.assertEqual(scan['matched'], 2)
                self.assertEqual(scan['unmatched'], 1)
                self.assertEqual(scan['unmatched_items'][0]['filename'], 'unrelated.pdf')

                # 5. Verify Downloaded vs Undownloaded library split
                lib_dl = json.loads(urlopen(url + '/api/library?pdf_status=downloaded').read().decode('utf-8'))
                self.assertEqual(lib_dl['total'], 2)
                self.assertEqual(lib_dl['downloaded_count'], 2)
                self.assertEqual(lib_dl['undownloaded_count'], 1)
                self.assertTrue(all(p['local_pdf'] for p in lib_dl['papers']))

                lib_un = json.loads(urlopen(url + '/api/library?pdf_status=undownloaded').read().decode('utf-8'))
                self.assertEqual(lib_un['total'], 1)
                self.assertEqual(lib_un['papers'][0]['title'], 'Unlinked Mechanotransduction Review Article')
                self.assertIsNone(lib_un['papers'][0]['local_pdf'])

                # 6. Detaching an auto_scan link must NOT delete the original PDF file on disk
                matched_pid = lib_dl['papers'][0]['id']
                matched_fname = lib_dl['papers'][0]['local_pdf']['filename']
                urlopen(Request(url + f'/api/papers/{matched_pid}/pdf/remove', data=b'{}', headers=headers, method='POST')).read()
                self.assertTrue((Path(custom_pdf_root) / matched_fname).is_file())

                # 7. CLI fulltext --scan re-links it and --pdf-status filters accurately
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = main(['--state', str(Path(directory) / '.literature'), 'fulltext', '--library', '--scan', '--pdf-dir', custom_pdf_root])
                self.assertEqual(code, 0)
                cli_scan = json.loads(buf.getvalue())
                self.assertEqual(cli_scan['matched'], 1)
                self.assertEqual(cli_scan['already_linked'], 1)

                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = main(['--state', str(Path(directory) / '.literature'), 'fulltext', '--library', '--pdf-status', 'undownloaded', '--pdf-dir', custom_pdf_root])
                self.assertEqual(code, 0)
                cli_un = json.loads(buf.getvalue())
                self.assertEqual(cli_un['total'], 1)
                self.assertEqual(cli_un['with_pdf'], 2)
                self.assertEqual(cli_un['without_pdf'], 1)

                # 8. Reset PDF dir back to default
                st_reset = json.loads(urlopen(Request(
                    url + '/api/pdf-dir',
                    data=json.dumps({'pdf_dir': ''}).encode('utf-8'),
                    headers=headers,
                    method='POST',
                )).read().decode('utf-8'))
                self.assertFalse(st_reset['pdf_dir_is_custom'])
                self.assertEqual(Path(st_reset['pdf_dir']).resolve(), (Path(directory) / 'pdfs').resolve())
            finally:
                server.shutdown()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
