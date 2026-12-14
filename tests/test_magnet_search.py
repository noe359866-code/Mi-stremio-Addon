"""Tests del proxy del buscador de magnetos: validación de rutas y orígenes."""
import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import URLError

import magnet_search


class NormalizePathTests(unittest.TestCase):
    def test_accepts_stream_paths(self):
        self.assertEqual(magnet_search.normalize_path('stream/movie/tt15239678.json'),
                         'stream/movie/tt15239678.json')
        self.assertEqual(magnet_search.normalize_path('/stream/series/tt0903747:1:2.json'),
                         'stream/series/tt0903747:1:2.json')
        self.assertEqual(magnet_search.normalize_path('stream/anime/kitsu:1:1.json'),
                         'stream/anime/kitsu:1:1.json')

    def test_accepts_catalog_search(self):
        path = 'catalog/movie/top/search=matrix%201999.json'
        self.assertEqual(magnet_search.normalize_path(path), path)
        path = 'catalog/anime/kitsu-anime-list/search=one%20piece.json'
        self.assertEqual(magnet_search.normalize_path(path), path)

    def test_accepts_meta_paths(self):
        self.assertEqual(magnet_search.normalize_path('meta/series/tt0903747.json'),
                         'meta/series/tt0903747.json')
        self.assertEqual(magnet_search.normalize_path('meta/anime/kitsu:1.json'),
                         'meta/anime/kitsu:1.json')

    def test_rejects_traversal_and_bad_schemes(self):
        self.assertIsNone(magnet_search.normalize_path('stream/movie/../../etc/passwd.json'))
        self.assertIsNone(magnet_search.normalize_path('../meta/series/tt1.json'))
        self.assertIsNone(magnet_search.normalize_path('http://evil.example/x.json'))
        self.assertIsNone(magnet_search.normalize_path('stream/movie//tt1.json'))
        self.assertIsNone(magnet_search.normalize_path('stream\\movie\\tt1.json'))

    def test_rejects_unknown_resources_and_extensions(self):
        self.assertIsNone(magnet_search.normalize_path('admin/config.json'))
        self.assertIsNone(magnet_search.normalize_path('stream/movie/tt1.txt'))
        self.assertIsNone(magnet_search.normalize_path('stream/movie/tt1'))
        self.assertIsNone(magnet_search.normalize_path(''))
        self.assertIsNone(magnet_search.normalize_path(None))

    def test_rejects_oversized_paths(self):
        self.assertIsNone(magnet_search.normalize_path('stream/movie/' + 'a' * 500 + '.json'))


class TargetUrlTests(unittest.TestCase):
    def test_builds_url_for_known_key(self):
        url = magnet_search.target_url('torrentio', 'stream/movie/tt1.json')
        self.assertEqual(url, 'https://torrentio.strem.fun/stream/movie/tt1.json')

    def test_strips_leading_slash(self):
        url = magnet_search.target_url('peerflix', '/stream/movie/tt1.json')
        self.assertEqual(url, 'https://peerflix.mov/stream/movie/tt1.json')

    def test_rejects_unknown_key(self):
        self.assertIsNone(magnet_search.target_url('evil', 'stream/movie/tt1.json'))
        self.assertIsNone(magnet_search.target_url('', 'stream/movie/tt1.json'))

    def test_rejects_resource_not_allowed_for_key(self):
        # Peerflix solo expone stream; un intento de catalog/meta debe caerse.
        self.assertIsNone(magnet_search.target_url('peerflix', 'catalog/movie/top.json'))
        self.assertIsNone(magnet_search.target_url('cinemeta', 'stream/movie/tt1.json'))

    def test_rejects_bad_path(self):
        self.assertIsNone(magnet_search.target_url('torrentio', 'stream/movie/../secret.json'))


class ConnectOriginsTests(unittest.TestCase):
    def test_lists_origins_for_csp(self):
        origins = magnet_search.connect_origins()
        self.assertIn('https://torrentio.strem.fun', origins)
        self.assertIn('https://peerflix.mov', origins)
        self.assertIn('https://meteorfortheweebs.midnightignite.me', origins)
        self.assertIn('https://v3-cinemeta.strem.io', origins)
        self.assertNotIn('http://', origins)


class FetchJsonTests(unittest.TestCase):
    def test_parses_json_body(self):
        payload = {'streams': [{'infoHash': 'abc'}]}
        body = json.dumps(payload).encode('utf-8')
        response = MagicMock()
        response.__enter__ = lambda s: response
        response.__exit__ = lambda s, *a: False
        response.read = lambda n: body
        with patch('urllib.request.urlopen', return_value=response):
            data = magnet_search.fetch_json('https://torrentio.strem.fun/stream/movie/tt1.json')
        self.assertEqual(data['streams'][0]['infoHash'], 'abc')

    def test_network_errors_propagate(self):
        with patch('urllib.request.urlopen', side_effect=URLError('sin red')):
            with self.assertRaises(URLError):
                magnet_search.fetch_json('https://torrentio.strem.fun/stream/movie/tt1.json')


if __name__ == '__main__':
    unittest.main()
