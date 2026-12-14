import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from analyzer import analyze, MAX_UPLOAD
from downloader import download
from api_probe import verify_candidates, MAX_PROBES
from magnet_search import connect_origins, fetch_json, target_url
from stremio_manifest import (ManifestError, build_report, inspect_addon, probe_endpoints,
                              scan_target)

ROOT = Path(__file__).parent / 'public'
LOCK = threading.BoundedSemaphore(1)
VERIFY_LOCK = threading.BoundedSemaphore(1)
STREMIO_LOCK = threading.BoundedSemaphore(1)

# Simple in-process rate limit: N requests per window per client IP.
RATE_LIMIT = int(os.environ.get('RATE_LIMIT', '30'))
RATE_WINDOW = 60
RATE_HITS = {}
RATE_LOCK = threading.Lock()


def rate_limited(ip, limit=None):
    """Return True when the client exceeded `limit` requests in RATE_WINDOW.

    `limit` defaults to RATE_LIMIT; callers may pass a custom quota (the
    magnetos proxy allows more requests than the heavy analysis endpoints)."""
    if limit is None:
        limit = RATE_LIMIT
    if limit <= 0:
        return False
    now = time.monotonic()
    with RATE_LOCK:
        hits = [t for t in RATE_HITS.get(ip, []) if now - t < RATE_WINDOW]
        hits.append(now)
        RATE_HITS[ip] = hits
        if len(RATE_HITS) > 5000:  # keep memory bounded
            RATE_HITS.clear()
            RATE_HITS[ip] = hits
        return len(hits) > limit


class Handler(BaseHTTPRequestHandler):
    server_version = 'APKLens/1.2'
    sys_version = ''

    def log_message(self, fmt, *args):
        # Store no query strings or bodies; paths only.
        path = (self.path or '').split('?', 1)[0]
        print('%s %s %s' % (self.address_string(), self.command, path), flush=True)

    def reply(self, status, data, kind='application/json; charset=utf-8'):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        ancestors = "'none'"
        if os.environ.get('ARENA_PREVIEW') == '1':
            ancestors = 'https://arena.ai https://*.arena.ai'
        else:
            self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy',
                         "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; "
                         f"connect-src 'self' {connect_origins()}; "
                         f"frame-ancestors {ancestors}; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def error(self, status, message):
        return self.reply(status, json.dumps({'error': message}, ensure_ascii=False).encode('utf-8'))

    def do_GET(self):
        path = (self.path or '').split('?', 1)[0]
        if path.startswith('/api/magnets/'):
            return self._magnet_proxy(path)
        if path in ('/healthz', '/health'):
            return self.reply(200, json.dumps({
                'ok': True,
                'app': 'apk-lens',
                'version': '1.3',
                'port': int(os.environ.get('PORT', '3000') or 3000),
                'rate_limit': RATE_LIMIT,
                'public_dir': ROOT.is_dir(),
            }).encode())
        assets = {'/style.css': 'text/css; charset=utf-8', '/brand.svg': 'image/svg+xml',
                  '/inter.woff2': 'font/woff2', '/terrain.webp': 'image/webp',
                  '/licenses.txt': 'text/plain; charset=utf-8',
                  '/magnetos.css': 'text/css; charset=utf-8',
                  '/magnetos.js': 'text/javascript; charset=utf-8'}
        if path in assets:
            return self.reply(200, (ROOT / path[1:]).read_bytes(), assets[path])
        if path in ('/', '/index.html'):
            return self.reply(200, (ROOT / 'index.html').read_bytes(), 'text/html; charset=utf-8')
        if path in ('/magnetos', '/magnetos/'):
            return self.reply(200, (ROOT / 'magnetos.html').read_bytes(), 'text/html; charset=utf-8')
        return self.reply(404, b'Not found', 'text/plain; charset=utf-8')

    def _magnet_proxy(self, path):
        # GET /api/magnets/<clave>/<ruta-stremio>.json — proxy acotado a los
        # orígenes fijos de magnet_search (evita SSRF / proxy abierto).
        if rate_limited(self.client_address[0], limit=max(60, RATE_LIMIT * 3)):
            return self.error(429, 'Demasiadas peticiones seguidas. Espera un minuto e inténtalo de nuevo.')
        key, _, sub = path[len('/api/magnets/'):].partition('/')
        url = target_url(key, sub)
        if not url:
            return self.error(400, 'Origen o ruta no permitidos.')
        try:
            self.connection.settimeout(25)
            data = fetch_json(url)
        except Exception:
            return self.error(502, 'No se pudo consultar el origen. Inténtalo de nuevo.')
        self.reply(200, json.dumps(data, ensure_ascii=False).encode('utf-8'))

    def _read_body(self, limit):
        length = int(self.headers.get('Content-Length', '0') or 0)
        if length <= 0 or length > limit:
            raise ValueError('Carga vacía o demasiado grande.' if length <= 0 else 'La carga supera el límite permitido.')
        blob = self.rfile.read(length)
        if len(blob) != length:
            raise ValueError('La carga está incompleta.')
        return blob

    def _json_body(self, limit):
        try:
            raw = self._read_body(limit)
        except ValueError:
            raise
        try:
            return json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            raise ValueError('El cuerpo debe ser JSON UTF-8 válido.')

    def _analyze(self, remote=False):
        if not LOCK.acquire(blocking=False):
            return self.error(429, 'Hay otro análisis en curso. Intenta de nuevo.')
        try:
            self.connection.settimeout(90)
            if remote:
                payload = self._json_body(8192)
                url = payload.get('url') if isinstance(payload, dict) else None
                if not isinstance(url, str) or not url.strip() or len(url) > 4096:
                    raise ValueError('Se requiere una URL HTTPS pública de APK.')
                blob = download(url.strip())
            else:
                blob = self._read_body(MAX_UPLOAD)
            result = analyze(blob, 'archivo.apk')
            self.reply(200, json.dumps(result).encode())
        except ValueError as exc:
            self.error(400, str(exc))
        except Exception:
            self.error(400, 'No se pudo leer el APK. Puede estar dañado o no ser compatible.')
        finally:
            LOCK.release()

    def _verify(self):
        # Opt-in network probing of candidate APIs. Never automatic.
        if not VERIFY_LOCK.acquire(blocking=False):
            return self.error(429, 'Hay otra verificación en curso. Intenta de nuevo.')
        try:
            self.connection.settimeout(120)
            payload = self._json_body(64 * 1024)
            urls = payload.get('urls') if isinstance(payload, dict) else None
            if not isinstance(urls, list) or not urls or not all(isinstance(u, str) for u in urls):
                raise ValueError('Envía {"urls": [...]} con las APIs candidatas a verificar.')
            if len(urls) > MAX_PROBES:
                urls = urls[:MAX_PROBES]
            self.reply(200, json.dumps(verify_candidates(urls)).encode())
        except ValueError as exc:
            self.error(400, str(exc))
        except Exception:
            self.error(400, 'No se pudo completar la verificación.')
        finally:
            VERIFY_LOCK.release()

    def _stremio_payload(self):
        payload = self._json_body(16 * 1024)
        if not isinstance(payload, dict) or not isinstance(payload.get('domain'), str):
            raise ValueError('Envía {"domain": "ejemplo.com"} para generar y escanear el manifest.')
        return payload

    def _stremio(self):
        # Manifest generator + opt-in scan of a single domain. Bounded in module.
        if not STREMIO_LOCK.acquire(blocking=False):
            return self.error(429, 'Hay otro escaneo de manifest en curso. Intenta de nuevo.')
        try:
            self.connection.settimeout(120)
            payload = self._stremio_payload()
            if payload.get('inspect') is True and payload.get('scan') is True:
                data = inspect_addon(payload['domain'], payload.get('limit', 100))
                return self.reply(200, json.dumps(data).encode())
            options = payload.get('options') or {}
            if not isinstance(options, dict):
                raise ValueError('"options" debe ser un objeto.')
            extra_routes = payload.get('routes')
            mode = payload.get('mode') if payload.get('mode') in ('auto', 'wide') else 'auto'
            data = build_report(payload['domain'], options,
                                scan=payload.get('scan') is True,
                                extra_routes=extra_routes,
                                endpoints=payload.get('endpoints') is True,
                                mode=mode)
            self.reply(200, json.dumps(data).encode())
        except ManifestError as exc:
            self.error(400, str(exc))
        except ValueError as exc:
            self.error(400, str(exc))
        except Exception:
            self.error(500, 'No se pudo generar o escanear el manifest. Revisa el dominio e inténtalo de nuevo.')
        finally:
            STREMIO_LOCK.release()

    def _stremio_scan(self):
        # Re-scan endpoint used by the "scan only" action of the Stremio view.
        if not STREMIO_LOCK.acquire(blocking=False):
            return self.error(429, 'Hay otro escaneo de manifest en curso. Intenta de nuevo.')
        try:
            self.connection.settimeout(120)
            payload = self._stremio_payload()
            mode = payload.get('mode') if payload.get('mode') in ('auto', 'wide') else 'auto'
            data = scan_target(payload['domain'], extra_routes=payload.get('routes'), mode=mode)
            self.reply(200, json.dumps({'candidates': data['candidates'],
                                        'summary': data['summary'],
                                        'install': data['install']}).encode())
        except ManifestError as exc:
            self.error(400, str(exc))
        except ValueError as exc:
            self.error(400, str(exc))
        except Exception:
            self.error(500, 'No se pudo completar el escaneo del dominio.')
        finally:
            STREMIO_LOCK.release()

    def _stremio_endpoints(self):
        if not STREMIO_LOCK.acquire(blocking=False):
            return self.error(429, 'Hay otro sondeo de endpoints en curso. Intenta de nuevo.')
        try:
            self.connection.settimeout(120)
            payload = self._stremio_payload()
            manifest = payload.get('manifest')
            manifest_url = payload.get('manifest_url')
            if not isinstance(manifest, dict) or not isinstance(manifest_url, str):
                raise ValueError('Envía {"manifest_url": "...", "manifest": {...}} para sondear los endpoints.')
            data = probe_endpoints(manifest_url, manifest)
            self.reply(200, json.dumps(data).encode())
        except ManifestError as exc:
            self.error(400, str(exc))
        except ValueError as exc:
            self.error(400, str(exc))
        except Exception:
            self.error(500, 'No se pudieron sondear los endpoints del addon.')
        finally:
            STREMIO_LOCK.release()

    def do_POST(self):
        path = (self.path or '').split('?', 1)[0]
        if path not in ('/api/analyze', '/api/analyze-url', '/api/verify', '/api/stremio',
                        '/api/stremio/scan', '/api/stremio/endpoints'):
            return self.reply(404, b'{}')
        if rate_limited(self.client_address[0]):
            return self.error(429, 'Demasiadas peticiones seguidas. Espera un minuto e inténtalo de nuevo.')
        if path in ('/api/analyze', '/api/analyze-url'):
            return self._analyze(remote=path == '/api/analyze-url')
        if path == '/api/verify':
            return self._verify()
        if path == '/api/stremio':
            return self._stremio()
        if path == '/api/stremio/scan':
            return self._stremio_scan()
        return self._stremio_endpoints()


def main():
    # Railway (and most PaaS) inject the port through $PORT; bind 0.0.0.0 for the proxy.
    raw_port = os.environ.get('PORT', '3000')
    try:
        port = int(raw_port)
    except ValueError:
        print('PORT=%r no es un número; usando 3000.' % raw_port, flush=True)
        port = 3000
    if not (0 < port < 65536):
        print('PORT=%r fuera de rango; usando 3000.' % raw_port, flush=True)
        port = 3000
    print('APK Lens arrancando · puerto=%d · PORT=%r · public=%s · rate_limit=%d'
          % (port, raw_port, ROOT.is_dir(), RATE_LIMIT), flush=True)
    if not (ROOT / 'index.html').is_file():
        print('AVISO: falta public/index.html; la raíz responderá 404.', flush=True)
    try:
        server = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    except OSError as exc:
        # Typical cause: binding to 127.0.0.1 or a port already in use (bad start command).
        print('ERROR: no se pudo escuchar en 0.0.0.0:%d (%s). Revisa PORT y que no haya otro proceso.'
              % (port, exc), flush=True)
        raise SystemExit(1)
    server.daemon_threads = True
    print('APK Lens escuchando en 0.0.0.0:%d · healthcheck en /healthz' % port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('Parando por SIGINT.', flush=True)


if __name__ == '__main__':
    main()
