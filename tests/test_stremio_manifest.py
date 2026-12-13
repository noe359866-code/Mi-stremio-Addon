import gzip
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from stremio_manifest import (_decode_content, check_endpoint, check_manifest_content,
                              clean_extra_routes, ManifestError, build_candidates, build_content_checks,
                              build_report, probe_endpoints, suggest_endpoints,
                              check_manifest_url, default_addon_id, generate_manifest,
                              normalize_target, scan_target, validate_manifest)


class Response(io.BytesIO):
    def __init__(self, body, kind='application/json', status=200, final_url=None):
        super().__init__(body)
        self.headers = {'Content-Type': kind}
        self.status = status
        self.final_url = final_url

    def getcode(self):
        return self.status

    def geturl(self):
        return self.final_url


GOOD = {'id': 'org.example.addon', 'version': '1.0.0', 'name': 'Ejemplo',
        'resources': ['catalog', 'stream'], 'types': ['movie'],
        'catalogs': [{'type': 'movie', 'id': 'top', 'name': 'Top'}]}


class NormalizeTests(unittest.TestCase):
    def test_bare_domain(self):
        t = normalize_target('Ejemplo.com')
        self.assertEqual(t['scheme'], 'https')
        self.assertEqual(t['host'], 'ejemplo.com')
        self.assertEqual(t['url'], 'https://ejemplo.com')
        self.assertFalse(t['is_manifest'])

    def test_url_with_path(self):
        t = normalize_target('https://addon.example.com/stremio/')
        self.assertEqual(t['url'], 'https://addon.example.com/stremio')

    def test_manifest_url(self):
        t = normalize_target('https://addon.example.com/netflix/manifest.json')
        self.assertTrue(t['is_manifest'])
        self.assertEqual(build_candidates(t), ['https://addon.example.com/netflix/manifest.json'])

    def test_port_kept(self):
        t = normalize_target('http://localhost:8080')
        self.assertEqual(t['url'], 'http://localhost:8080')

    def test_rejects_bad_input(self):
        for raw in ('', '   ', 'ftp://ejemplo.com', 'https://user:pass@ejemplo.com',
                    'https://ejemplo.com/a b', 'https://-malo..com', 'https://ejemplo.com:99999'):
            with self.assertRaises(ManifestError, msg=raw):
                normalize_target(raw)


class CandidateTests(unittest.TestCase):
    def test_common_routes(self):
        urls = build_candidates(normalize_target('ejemplo.com'))
        self.assertIn('https://ejemplo.com/manifest.json', urls)
        self.assertIn('https://ejemplo.com/stremio/manifest.json', urls)
        self.assertIn('https://www.ejemplo.com/manifest.json', urls)
        self.assertEqual(len(urls), len(set(urls)))
        self.assertIn('https://ejemplo.com/config/manifest.json', urls)

    def test_bounded(self):
        urls = build_candidates(normalize_target('sub.ejemplo.com/stremio'))
        self.assertLessEqual(len(urls), 16)
        self.assertTrue(all('/stremio/' in u for u in urls))

    def test_personalized_routes_present(self):
        urls = build_candidates(normalize_target('ejemplo.com'))
        for route in ('/config/manifest.json', '/v1/manifest.json', '/user/manifest.json'):
            self.assertIn('https://ejemplo.com' + route, urls)

    def test_wide_mode_more_coverage(self):
        auto = build_candidates(normalize_target('ejemplo.com'))
        wide = build_candidates(normalize_target('ejemplo.com'), mode='wide')
        self.assertGreater(len(wide), len(auto))
        self.assertLessEqual(len(wide), 40)
        self.assertIn('https://addon.ejemplo.com/manifest.json', wide)
        self.assertIn('https://api.ejemplo.com/manifest.json', wide)
        self.assertTrue(any(u.startswith('https://ejemplo.com/stremio/') and u.endswith('/manifest.json') for u in wide))

    def test_wide_keeps_base_path(self):
        urls = build_candidates(normalize_target('ejemplo.com/mi-addon'), mode='wide')
        self.assertTrue(all('ejemplo.com/mi-addon' in u.split('://')[1].split('/manifest')[0] for u in urls if u.startswith('https://ejemplo.com')))


class ValidateTests(unittest.TestCase):
    def test_valid_manifest(self):
        out = validate_manifest(dict(GOOD))
        self.assertTrue(out['valid'])
        self.assertEqual(out['issues'], [])

    def test_not_an_object(self):
        self.assertFalse(validate_manifest([1, 2])['valid'])

    def test_missing_required(self):
        out = validate_manifest({'id': 'x'})
        self.assertFalse(out['valid'])
        failed = {c['name'] for c in out['checks'] if c['required'] and not c['ok']}
        self.assertTrue({'version', 'name', 'resources', 'types'} <= failed)

    def test_optional_fields_not_fatal(self):
        data = dict(GOOD)
        data['idPrefixes'] = 'tt'
        out = validate_manifest(data)
        self.assertTrue(out['valid'])
        self.assertIn('idPrefixes', {c['name'] for c in out['checks'] if not c['ok']})

    def test_warnings_keep_valid(self):
        data = {**GOOD, 'types': ['movie', 'podcast'], 'resources': ['stream', 'scraper']}
        out = validate_manifest(data)
        self.assertTrue(out['valid'])
        self.assertTrue(any('no estándar' in i for i in out['issues']))

    def test_catalog_without_resource(self):
        data = {**GOOD, 'catalogs': []}
        out = validate_manifest(data)
        self.assertIn('Declaras el recurso catalog pero no hay catálogos.', out['issues'])
        out = validate_manifest({**GOOD, 'resources': ['stream']})
        self.assertIn('Hay catálogos pero el recurso catalog no está declarado.', out['issues'])


class GenerateTests(unittest.TestCase):
    def test_defaults_from_host(self):
        target = normalize_target('https://addon.example.com/stremio')
        manifest = generate_manifest(target)
        self.assertEqual(manifest['id'], 'com.example.addon')
        self.assertEqual(manifest['version'], '1.0.0')
        self.assertTrue(validate_manifest(manifest)['valid'])
        self.assertEqual(manifest['behaviorHints'], {'configurable': True})

    def test_default_addon_id(self):
        self.assertEqual(default_addon_id('tv.miempresa.com'), 'com.miempresa.tv.addon')
        self.assertEqual(default_addon_id('localhost'), 'localhost.addon')
        self.assertEqual(default_addon_id('addon.miempresa.com'), 'com.miempresa.addon')

    def test_custom_options(self):
        target = normalize_target('ejemplo.com')
        manifest = generate_manifest(target, {
            'name': 'Mi addon', 'addon_id': 'com.mi.addon', 'version': '2.3.4',
            'resources': ['catalog', 'meta', 'stream', 'subtitles'],
            'types': ['movie', 'series'], 'id_prefixes': ['tt', 'tmdb:'],
            'logo': 'https://ejemplo.com/logo.png', 'configurable': False,
        })
        self.assertEqual(manifest['resources'], ['catalog', 'meta', 'stream', 'subtitles'])
        self.assertEqual(manifest['types'], ['movie', 'series'])
        self.assertEqual(manifest['idPrefixes'], ['tt', 'tmdb:'])
        self.assertNotIn('behaviorHints', manifest)
        self.assertEqual(len(manifest['catalogs']), 2)
        self.assertTrue(validate_manifest(manifest)['valid'])

    def test_catalogs_without_catalog_resource(self):
        with self.assertRaises(ManifestError):
            generate_manifest(normalize_target('ejemplo.com'),
                              {'resources': ['stream'], 'catalogs': [{'type': 'movie', 'id': 'a', 'name': 'A'}]})

    def test_rejects_bad_options(self):
        target = normalize_target('ejemplo.com')
        for bad in ({'resources': ['inexistente']}, {'types': ['libro']}, {'version': 'uno'},
                    {'addon_id': 'con espacios'}, {'logo': 'no-es-url'},
                    {'catalogs': [{'type': 'channel', 'id': 'x', 'name': 'X'}]}):
            with self.assertRaises(ManifestError, msg=bad):
                generate_manifest(target, bad)


class DecodeTests(unittest.TestCase):
    def test_gzip(self):
        body = gzip.compress(json.dumps(GOOD).encode())
        self.assertIn(b'"id"', _decode_content(body, 'gzip'))

    def test_identity_and_garbage(self):
        self.assertEqual(_decode_content(b'{"a":1}', ''), b'{"a":1}')
        self.assertEqual(_decode_content(b'no-gzip', 'gzip'), b'no-gzip')


class CheckUrlTests(unittest.TestCase):
    @patch('stremio_manifest.validate_probe_url')
    @patch('stremio_manifest.build_opener')
    def test_bom_and_charset(self, opener, _validate):
        body = b'\xef\xbb\xbf' + json.dumps(GOOD).encode()
        opener.return_value.open.return_value = Response(body, 'application/json; charset=utf-8')
        r = check_manifest_url('https://ejemplo.com/manifest.json')
        self.assertTrue(r['valid'])

    @patch('stremio_manifest.validate_probe_url')
    @patch('stremio_manifest.build_opener')
    def test_gzip_response(self, opener, _validate):
        response = Response(gzip.compress(json.dumps(GOOD).encode()))
        response.headers['Content-Encoding'] = 'gzip'
        opener.return_value.open.return_value = response
        r = check_manifest_url('https://ejemplo.com/manifest.json')
        self.assertTrue(r['valid'])

    @patch('stremio_manifest.validate_probe_url')
    @patch('stremio_manifest.build_opener')
    def test_valid_remote(self, opener, _validate):
        opener.return_value.open.return_value = Response(json.dumps(GOOD).encode())
        r = check_manifest_url('https://ejemplo.com/manifest.json')
        self.assertTrue(r['valid'])
        self.assertEqual(r['verdict'], 'válida')
        self.assertEqual(r['manifest']['id'], 'org.example.addon')
        self.assertEqual(r['manifest']['catalogs'], 1)

    @patch('stremio_manifest.validate_probe_url')
    @patch('stremio_manifest.build_opener')
    def test_html_rejected(self, opener, _validate):
        opener.return_value.open.return_value = Response(b'<html>hola</html>', 'text/html')
        r = check_manifest_url('https://ejemplo.com/manifest.json')
        self.assertFalse(r['valid'])
        self.assertEqual(r['verdict'], 'no es un manifest')
        self.assertIn('HTML', r['detail'])

    @patch('stremio_manifest.validate_probe_url')
    @patch('stremio_manifest.build_opener')
    def test_json_but_not_manifest(self, opener, _validate):
        opener.return_value.open.return_value = Response(b'{"ok": true}')
        r = check_manifest_url('https://ejemplo.com/manifest.json')
        self.assertFalse(r['valid'])
        self.assertIn('no es un manifest de Stremio', r['detail'])

    @patch('stremio_manifest.validate_probe_url')
    @patch('stremio_manifest.build_opener')
    def test_http_404(self, opener, _validate):
        opener.return_value.open.side_effect = HTTPError('https://e.com/manifest.json', 404, 'no', {}, None)
        r = check_manifest_url('https://e.com/manifest.json')
        self.assertEqual(r['http_status'], 404)
        self.assertEqual(r['verdict'], 'sin respuesta')
        self.assertIn('no existe', r['detail'])

    @patch('stremio_manifest.validate_probe_url')
    @patch('stremio_manifest.build_opener')
    def test_network_error(self, opener, _validate):
        opener.return_value.open.side_effect = URLError('dns')
        r = check_manifest_url('https://e.com/manifest.json')
        self.assertEqual(r['verdict'], 'sin respuesta')

    @patch('stremio_manifest.socket' if False else 'api_probe.socket')
    def test_private_blocked(self, sock):
        sock.getaddrinfo.return_value = [(2, 1, 6, '', ('10.0.0.5', 443))]
        r = check_manifest_url('https://interno.empresa/manifest.json')
        self.assertEqual(r['verdict'], 'bloqueada')
        self.assertFalse(r['valid'])


class ScanTests(unittest.TestCase):
    def test_scan_builds_summary(self):
        replies = {
            'https://ejemplo.com/manifest.json': Response(json.dumps(GOOD).encode()),
            'https://ejemplo.com/stremio/manifest.json': Response(b'<html></html>', 'text/html'),
        }

        def fake(url):
            from stremio_manifest import _base_result
            if url in replies:
                with patch('stremio_manifest.build_opener') as opener, \
                        patch('stremio_manifest.validate_probe_url'):
                    opener.return_value.open.return_value = replies[url]
                    return check_manifest_url(url)
            result = _base_result(url)
            result.update(verdict='sin respuesta', http_status=404, detail='no existe')
            return result

        with patch('stremio_manifest.check_manifest_url', side_effect=fake):
            scan = scan_target('ejemplo.com')
        self.assertTrue(scan['summary']['valid'] >= 1)
        self.assertTrue(scan['summary']['rejected'] >= 1)
        self.assertEqual(len(scan['candidates']), len(build_candidates(normalize_target('ejemplo.com'))))
        self.assertTrue(scan['install']['stremio'].startswith('stremio://ejemplo.com/manifest.json'))
        self.assertIn('web.stremio.com', scan['install']['web'])

    def test_budget_skips_remaining(self):
        with patch('stremio_manifest.check_manifest_url',
                   return_value={'url': 'x', 'verdict': 'sin respuesta', 'valid': False}):
            with patch('stremio_manifest.time.monotonic', side_effect=[0] + [999] * 60):
                scan = scan_target('ejemplo.com', deadline_seconds=5)
        self.assertTrue(any(c['verdict'] == 'omitida' for c in scan['candidates']))


class BuildReportTests(unittest.TestCase):
    def test_report_shape(self):
        with patch('stremio_manifest.check_manifest_url') as check:
            check.return_value = {'url': 'https://ejemplo.com/manifest.json', 'verdict': 'válida',
                                  'valid': True, 'http_status': 200, 'manifest': {}, 'issues': []}
            report = build_report('ejemplo.com', {'name': 'X'})
        self.assertEqual(report['manifest']['name'], 'X')
        self.assertTrue(report['validation']['valid'])
        self.assertIn('scan', report)
        self.assertEqual(report['install']['manifest'], 'https://ejemplo.com/manifest.json')

    def test_bad_domain_raises(self):
        with self.assertRaises(ManifestError):
            build_report('https://user:pw@ejemplo.com')


if __name__ == '__main__':
    unittest.main()


class ExtraRouteTests(unittest.TestCase):
    def test_normalizes(self):
        self.assertEqual(clean_extra_routes('stremio/manifest.json, /x.json'), ['/stremio/manifest.json', '/x.json'])

    def test_rejects(self):
        for bad in ('https://otro.com/manifest.json', '/../etc/passwd', '//evil.com/x', '/a b'):
            with self.assertRaises(ManifestError, msg=bad):
                clean_extra_routes(bad)

    def test_added_first(self):
        urls = build_candidates(normalize_target('ejemplo.com'), ['/custom/manifest.json'])
        self.assertEqual(urls[0], 'https://ejemplo.com/custom/manifest.json')
        self.assertLessEqual(len(urls), 16)

    def test_absolute_manifest_url_kept(self):
        urls = build_candidates(normalize_target('ejemplo.com'),
                                ['https://otro.com/ruta/propia/manifest.json'])
        self.assertEqual(urls[0], 'https://otro.com/ruta/propia/manifest.json')


class EndpointTests(unittest.TestCase):
    def test_suggests_only_declared(self):
        manifest = {'resources': ['catalog', 'stream'], 'types': ['movie'],
                    'catalogs': [{'type': 'movie', 'id': 'top', 'name': 'T'}]}
        urls = [e['url'] for e in suggest_endpoints('https://a.com/manifest.json', manifest)]
        self.assertIn('https://a.com/manifest.json/catalog/movie/top.json', urls)
        self.assertIn('https://a.com/manifest.json/stream/movie/tt1375666.json', urls)
        self.assertFalse(any('/meta/' in u for u in urls))
        self.assertFalse(any('/subtitles/' in u for u in urls))

    def test_catalog_ok(self):
        with patch('stremio_manifest.validate_probe_url'), patch('stremio_manifest.build_opener') as opener:
            opener.return_value.open.return_value = Response(b'{"metas":[{"id":"tt1","type":"movie"}]}')
            r = check_endpoint({'label': 'Catálogo', 'url': 'https://a.com/catalog/movie/top.json'})
        self.assertEqual(r['verdict'], 'responde')
        self.assertEqual(r['items'], 1)
        self.assertIn('tt1', r['detail'])

    def test_catalog_shape_wrong(self):
        with patch('stremio_manifest.validate_probe_url'), patch('stremio_manifest.build_opener') as opener:
            opener.return_value.open.return_value = Response(b'{"data":[]}')
            r = check_endpoint({'label': 'Catálogo', 'url': 'https://a.com/catalog/movie/top.json'})
        self.assertEqual(r['verdict'], 'forma inesperada')

    def test_probe_endpoints_bounded(self):
        with patch('stremio_manifest.check_endpoint', side_effect=lambda e: {'verdict': 'responde'}):
            out = probe_endpoints('https://a.com/manifest.json', {'resources': ['catalog', 'meta', 'stream', 'subtitles'],
                                                                  'types': ['movie'], 'catalogs': []})
        self.assertLessEqual(out['summary']['probed'], 6)
        self.assertEqual(out['summary']['ok'], out['summary']['probed'])


class LatencyTests(unittest.TestCase):
    @patch('stremio_manifest.validate_probe_url')
    @patch('stremio_manifest.build_opener')
    def test_latency_and_redirect(self, opener, _validate):
        opener.return_value.open.return_value = Response(b'{"a":1}', final_url='http://ejemplo.com/manifest.json')
        r = check_manifest_url('https://ejemplo.com/manifest.json')
        self.assertIn('latency_ms', r)
        self.assertEqual(r['final_url'], 'http://ejemplo.com/manifest.json')
        self.assertTrue(any('sin cifrar' in i for i in r['issues']))


class BuildReportTests2(unittest.TestCase):
    def test_endpoints_included_only_when_found(self):
        with patch('stremio_manifest.check_manifest_url') as check, \
                patch('stremio_manifest.probe_endpoints') as probe:
            check.return_value = {'url': 'https://e.com/manifest.json', 'verdict': 'válida', 'valid': True,
                                  'http_status': 200, 'manifest': {'name': 'X'}, 'issues': [],
                                  'manifest_obj': {'resources': ['catalog'], 'types': ['movie'], 'catalogs': []}}
            probe.return_value = {'results': [{'label': 'Catálogo'}], 'summary': {'probed': 1, 'ok': 1, 'note': 'n'}}
            r = build_report('e.com', {}, scan=True, endpoints=True)
        self.assertIn('endpoints', r)
        probe.assert_called_once()

    def test_endpoints_absent_when_no_valid_manifest(self):
        with patch('stremio_manifest.check_manifest_url') as check:
            check.return_value = {'url': 'https://e.com/manifest.json', 'verdict': 'sin respuesta',
                                  'valid': False, 'http_status': 404, 'manifest': None, 'issues': []}
            r = build_report('e.com', {}, scan=True, endpoints=True)
        self.assertNotIn('endpoints', r)


class ContentProbeTests(unittest.TestCase):
    def _manifest(self):
        return {'resources': ['catalog', 'stream'], 'types': ['movie'],
                'catalogs': [{'type': 'movie', 'id': 'top', 'name': 'Top'}]}

    def test_checks_built(self):
        checks = build_content_checks('https://a.com/manifest.json', self._manifest())
        kinds = {c['kind'] for c in checks}
        self.assertEqual(kinds, {'catalog', 'stream'})
        self.assertTrue(any(c.get('optional') for c in checks if c['kind'] == 'stream'))

    def test_no_catalog_no_checks(self):
        self.assertEqual(build_content_checks('https://a.com/manifest.json',
                                              {'resources': ['meta'], 'types': ['movie'], 'catalogs': []}), [])

    def test_catalog_with_items(self):
        with patch('stremio_manifest.validate_probe_url'), patch('stremio_manifest.build_opener') as op:
            op.return_value.open.return_value = Response(b'{"metas":[{"id":"tt1","name":"Pelicula"}]}')
            out = check_manifest_content('https://a.com/manifest.json', {'resources': ['catalog'],
                                                                        'types': ['movie'],
                                                                        'catalogs': [{'type': 'movie', 'id': 'top', 'name': 'T'}]})
        catalog = out['checks'][0]
        self.assertTrue(catalog['content'])
        self.assertEqual(catalog['verdict'], 'con contenido')
        self.assertIn('Pelicula', catalog['detail'])
        self.assertEqual(out['summary']['with_content'], 1)

    def test_catalog_empty_is_reported(self):
        with patch('stremio_manifest.validate_probe_url'), patch('stremio_manifest.build_opener') as op:
            op.return_value.open.return_value = Response(b'{"metas":[]}')
            out = check_manifest_content('https://a.com/manifest.json', {'resources': ['catalog'],
                                                                        'types': ['movie'],
                                                                        'catalogs': [{'type': 'movie', 'id': 'top', 'name': 'T'}]})
        catalog = out['checks'][0]
        self.assertFalse(catalog['content'])
        self.assertEqual(catalog['verdict'], 'vacío')
        self.assertEqual(out['summary']['with_content'], 0)
        self.assertTrue(out['summary']['used'])

    def test_catalog_wrong_shape(self):
        with patch('stremio_manifest.validate_probe_url'), patch('stremio_manifest.build_opener') as op:
            op.return_value.open.return_value = Response(b'{"data":[]}')
            out = check_manifest_content('https://a.com/manifest.json', {'resources': ['catalog'],
                                                                        'types': ['movie'],
                                                                        'catalogs': [{'type': 'movie', 'id': 'top', 'name': 'T'}]})
        self.assertEqual(out['checks'][0]['verdict'], 'sin contenido')

    def test_scan_marks_empty_manifest(self):
        manifest = dict(GOOD)
        with patch('stremio_manifest.check_manifest_url') as check, \
                patch('stremio_manifest.check_manifest_content') as content:
            check.return_value = {'url': 'https://e.com/manifest.json', 'valid': True, 'verdict': 'válida',
                                  'http_status': 200, 'manifest_obj': manifest, 'issues': []}
            content.return_value = {'checks': [], 'summary': {'used': True, 'with_content': 0,
                                                              'high_confidence': True, 'note': 'n'}}
            scan = scan_target('e.com')
        self.assertEqual(scan['summary']['empty_manifests'], 16)
        content.assert_called()

    def test_content_failure_does_not_break_scan(self):
        with patch('stremio_manifest.check_manifest_url') as check, \
                patch('stremio_manifest.check_manifest_content', side_effect=OSError('boom')):
            check.return_value = {'url': 'https://e.com/manifest.json', 'valid': True, 'verdict': 'válida',
                                  'http_status': 200, 'manifest_obj': GOOD, 'issues': []}
            scan = scan_target('e.com')
        self.assertEqual(scan['summary']['valid'], 16)
        self.assertFalse(scan['candidates'][0]['content']['summary']['used'])


class LinkInputTests(unittest.TestCase):
    def test_any_tld(self):
        for raw, host in (('mi-addon.beapup', 'mi-addon.beapup'),
                          ('https://pelis.cc', 'pelis.cc'),
                          ('addon.xyz/stremio', 'addon.xyz'),
                          ('sub.dominio.travel/manifest.json', 'sub.dominio.travel')):
            t = normalize_target(raw)
            self.assertEqual(t['host'], host)

    def test_stremio_scheme(self):
        t = normalize_target('stremio://a.xyz/manifest.json')
        self.assertEqual(t['url'], 'https://a.xyz/manifest.json')
        self.assertTrue(t['is_manifest'])

    def test_web_stremio_install_link(self):
        raw = 'https://web.stremio.com/#/addons?addon=https%3A%2F%2Fx.cc%2Fmanifest.json'
        self.assertEqual(normalize_target(raw)['url'], 'https://x.cc/manifest.json')

    def test_noise_trimmed(self):
        self.assertEqual(normalize_target('`mi-addon.beapup`')['host'], 'mi-addon.beapup')
        self.assertEqual(normalize_target('  https://a.co/  ')['host'], 'a.co')
        with self.assertRaises(ManifestError):
            normalize_target('https://a.co algo mas')

    def test_generate_never_scans_by_default(self):
        with patch('stremio_manifest.scan_target') as scan:
            r = build_report('mi-addon.beapup')
        scan.assert_not_called()
        self.assertEqual(r['scan']['candidates'], [])
        self.assertEqual(r['scan']['summary']['probed'], 0)
        self.assertIn('Escanear', r['scan']['summary']['note'])

    def test_generate_scans_only_on_request(self):
        with patch('stremio_manifest.scan_target') as scan:
            scan.return_value = {'candidates': [], 'summary': {'probed': 0},
                                 'install': {}}
            build_report('mi-addon.beapup', scan=True)
        scan.assert_called_once()


class DnsTests(unittest.TestCase):
    def test_unresolvable_domain_is_not_blocked(self):
        from api_probe import ResolveError
        with patch('stremio_manifest.validate_probe_url', side_effect=ResolveError('No se pudo resolver el host.')):
            r = check_manifest_url('https://mi-addon.beapup/manifest.json')
        self.assertEqual(r['verdict'], 'sin respuesta')
        self.assertIn('no resuelve', r['detail'])

    def test_private_target_still_blocked(self):
        from api_probe import ProbeError
        with patch('stremio_manifest.validate_probe_url',
                   side_effect=ProbeError('Destino interno o privado: no se verifica (protección SSRF).')):
            r = check_manifest_url('https://interno.empresa/manifest.json')
        self.assertEqual(r['verdict'], 'bloqueada')
