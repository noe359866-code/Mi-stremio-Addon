"""Tests del servidor HTTP: rutas, validación de entrada y rate limit."""
import importlib
import json
import unittest
from unittest.mock import patch


class ServerTests(unittest.TestCase):
    def setUp(self):
        import server
        self.server = importlib.reload(server)

    def test_rate_limit_allows_under_quota(self):
        self.assertFalse(self.server.rate_limited('1.2.3.4'))

    def test_rate_limit_blocks_over_quota(self):
        ip = '9.9.9.9'
        for _ in range(self.server.RATE_LIMIT):
            self.assertFalse(self.server.rate_limited(ip))
        self.assertTrue(self.server.rate_limited(ip))

    def test_rate_limit_can_be_disabled(self):
        self.server.RATE_LIMIT = 0
        for _ in range(100):
            self.assertFalse(self.server.rate_limited('7.7.7.7'))

    def test_env_rate_limit(self):
        import os
        with patch.dict(os.environ, {'RATE_LIMIT': '5'}):
            mod = importlib.reload(self.server)
            self.assertEqual(mod.RATE_LIMIT, 5)
        importlib.reload(self.server)


if __name__ == '__main__':
    unittest.main()


class StremioOptInTests(unittest.TestCase):
    def test_build_report_defaults_off_in_server(self):
        import inspect
        import server
        src = inspect.getsource(server.Handler._stremio)
        self.assertIn("scan=payload.get('scan') is True", src)
