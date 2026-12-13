import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from stremio_manifest import inspect_addon, ManifestError


URL = 'https://addon.example/config/manifest.json'


class InspectTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {'type': 'movie', 'id': 'top', 'name': 'Top'}
        self.manifest = {'id': 'example.addon', 'name': 'Example', 'version': '2.4.8',
                         'types': ['movie'], 'resources': [{'name': 'catalog'}],
                         'catalogs': [self.catalog]}
        for name in ['validate_probe_url', '_fetch', '_fetch_endpoint']:
            mock = patch('stremio_manifest.' + name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self._fetch.side_effect = lambda url: (200, 'application/json', json.dumps(self.manifest).encode(), url)
        self._fetch_endpoint.return_value = (200, 'application/json', b'{"metas":[]}', URL)

    def test_markdown_and_declared_options(self):
        self.catalog['extra'] = [{'name': 'genre', 'options': ['A B', 'A B', 'C/D']}]
        rows = inspect_addon(f'[{URL}]({URL})')['candidates']
        self._fetch.assert_called_once_with(URL)
        self.assertEqual(rows[0]['manifest']['version'], '2.4.8')
        self.assertEqual([r['url'] for r in rows[1:]], [
            'https://addon.example/config/catalog/movie/top' + suffix
            for suffix in ['.json', '/genre=A%20B.json', '/genre=C%2FD.json']])
        self.assertEqual(rows[1]['verdict'], 'vacío')

    def test_limit(self):
        self.catalog['extra'] = [{'name': 'genre', 'options': [str(i) for i in range(110)]}]
        for limit in (1, 7, 100):
            self.assertEqual(inspect_addon(URL, limit)['generated'], limit)
        for limit in (0, True, 101, 2.5, '10'):
            with self.assertRaises(ManifestError):
                inspect_addon(URL, limit)

    def test_forbidden_manifest(self):
        self._fetch.side_effect = HTTPError(URL, 403, 'Forbidden', {}, None)
        row, = inspect_addon(URL)['candidates']
        self.assertEqual(row['http_status'], 403)
        self.assertIsNone(row['manifest'])
        self._fetch_endpoint.assert_not_called()

    def test_no_guessed_search_or_paths(self):
        self.catalog['extra'] = [{'name': 'search', 'isRequired': True}]
        self.manifest['catalogs'].extend([{'type': 'movie', 'id': '../x'}, {'type': 'movie', 'id': '..'}])
        self.assertEqual(inspect_addon(URL)['generated'], 0)
        self._fetch_endpoint.assert_not_called()

    def test_rate_limit_stops_next_batch(self):
        self.catalog['extra'] = [{'name': 'genre', 'options': list('abcdefg')}]
        self._fetch_endpoint.side_effect = HTTPError(URL, 429, 'Limited', {}, None)
        rows = inspect_addon(URL)['candidates']
        self.assertEqual(self._fetch_endpoint.call_count, 4)
        self.assertEqual(rows[1]['http_status'], 429)
        self.assertEqual(rows[-1]['verdict'], 'omitida')

    def test_public_json_query_sent_but_not_reported(self):
        url = 'https://example.org/v1/data?country=NI'
        self._fetch.side_effect = None
        self._fetch.return_value = (200, 'application/json', b'{"version":"2.3.4","key":"private"}', url)
        row, = inspect_addon(url + '#fragment')['candidates']
        self._fetch.assert_called_once_with(url)
        self.assertEqual(row['kind'], 'JSON')
        self.assertEqual(row['version'], '2.3.4')
        self.assertNotIn('country', str(row))
        self.assertNotIn('private', str(row))
        self._fetch_endpoint.assert_not_called()

    def test_formats_are_not_manifests(self):
        self._fetch.side_effect = None
        for path, mime, content, kind in [
            ('watch.m3u8', 'text/plain', b'#EXTM3U', 'Playlist HLS'),
            ('movie.mp4', 'video/mp4', b'video', 'V\u00eddeo'),
            ('view.html', 'text/html', b'<html>', 'HTML'),
            ('movies', 'application/json', b'[1,2,3]', 'JSON'),
            ('app', 'application/vnd.android.package-archive', b'PK', 'APK')]:
            url = 'https://example.org/' + path
            self._fetch.return_value = (200, mime, content, url)
            row, = inspect_addon(url)['candidates']
            self.assertEqual(row['kind'], kind)
            self.assertFalse(row['valid'])
            self.assertEqual(row['url'], url)
        self._fetch_endpoint.assert_not_called()

    def test_html_installation_page(self):
        root = 'https://addon.example/config'
        self._fetch.side_effect = [(200, 'text/html', b'<html>', root),
                                   (200, 'application/json', json.dumps(self.manifest).encode(), URL)]
        page, manifest, catalog = inspect_addon(root)['candidates']
        self.assertEqual(page['kind'], 'HTML')
        self.assertTrue(manifest['valid'])
        self.assertEqual(catalog['url'], root + '/catalog/movie/top.json')

    def test_link_formats(self):
        from stremio_manifest import inspection_url
        self.assertEqual(inspection_url('stremio://addon.example/config/manifest.json'), URL)
        self.assertEqual(inspection_url('https://addon.example/config/configure/'), URL)
        self.assertEqual(inspection_url('https://web.stremio.com/#/addons?addon=https%3A%2F%2Faddon.example%2Fconfig%2Fmanifest.json'), URL)
        self.assertEqual(inspection_url('addon.example'), 'https://addon.example/manifest.json')
        self.assertEqual(inspection_url('https://example.org/'), 'https://example.org/')
        self.assertEqual(inspection_url('example.org/niño'), 'https://example.org/ni%C3%B1o')
        for invalid in ('ftp://example.org/data', 'https://name:pass@example.org'):
            with self.assertRaises(ManifestError):
                inspection_url(invalid)
