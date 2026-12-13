import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from analyzer import analyze, MAX_UPLOAD
from api_probe import verify_candidates, MAX_PROBES
from stremio_manifest import ManifestError, build_report, scan_target

ROOT = Path(__file__).parent / 'public'
LOCK = threading.BoundedSemaphore(1)
VERIFY_LOCK = threading.BoundedSemaphore(1)
STREMIO_LOCK = threading.BoundedSemaphore(1)

class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data, kind='application/json; charset=utf-8'):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == '/healthz':
            return self.reply(200, b'{"ok":true}', 'application/json; charset=utf-8')
        if self.path not in ('/', '/index.html'):
            return self.reply(404, b'Not found', 'text/plain')
        self.reply(200, (ROOT / 'index.html').read_bytes(), 'text/html; charset=utf-8')

    def _read_body(self, limit):
        length = int(self.headers.get('Content-Length', '0'))
        if length <= 0 or length > limit:
            raise ValueError('Carga vacía o demasiado grande.')
        blob = self.rfile.read(length)
        if len(blob) != length:
            raise ValueError('La carga está incompleta.')
        return blob

    def _analyze(self):
        if not LOCK.acquire(blocking=False):
            return self.reply(429, json.dumps({'error': 'Hay otro análisis en curso. Intenta de nuevo.'}).encode())
        try:
            self.connection.settimeout(90)
            blob = self._read_body(MAX_UPLOAD)
            result = analyze(blob, 'archivo.apk')
            self.reply(200, json.dumps(result).encode())
        except ValueError as exc:
            self.reply(400, json.dumps({'error': str(exc)}).encode())
        except Exception:
            self.reply(400, json.dumps({'error': 'No se pudo leer el APK. Puede estar dañado o no ser compatible.'}).encode())
        finally:
            LOCK.release()

    def _verify(self):
        # Opt-in network probing of candidate APIs. Never automatic.
        if not VERIFY_LOCK.acquire(blocking=False):
            return self.reply(429, json.dumps({'error': 'Hay otra verificación en curso. Intenta de nuevo.'}).encode())
        try:
            self.connection.settimeout(120)
            payload = json.loads(self._read_body(64 * 1024).decode('utf-8'))
            urls = payload.get('urls') if isinstance(payload, dict) else None
            if not isinstance(urls, list) or not urls or not all(isinstance(u, str) for u in urls):
                raise ValueError('Envía {"urls": [...]} con las APIs candidatas a verificar.')
            if len(urls) > MAX_PROBES:
                urls = urls[:MAX_PROBES]
            self.reply(200, json.dumps(verify_candidates(urls)).encode())
        except ValueError as exc:
            self.reply(400, json.dumps({'error': str(exc)}).encode())
        except Exception:
            self.reply(400, json.dumps({'error': 'No se pudo completar la verificación.'}).encode())
        finally:
            VERIFY_LOCK.release()

    def _stremio(self):
        # Manifest generator + opt-in scan of a single domain. Bounded in module.
        if not STREMIO_LOCK.acquire(blocking=False):
            return self.reply(429, json.dumps({'error': 'Hay otro escaneo de manifest en curso. Intenta de nuevo.'}).encode())
        try:
            self.connection.settimeout(120)
            payload = json.loads(self._read_body(16 * 1024).decode('utf-8'))
            if not isinstance(payload, dict) or not isinstance(payload.get('domain'), str):
                raise ValueError('Envía {"domain": "ejemplo.com"} para generar y escanear el manifest.')
            options = payload.get('options') or {}
            data = build_report(payload['domain'], options, scan=payload.get('scan') is not False)
            self.reply(200, json.dumps(data).encode())
        except ManifestError as exc:
            self.reply(400, json.dumps({'error': str(exc)}).encode())
        except ValueError as exc:
            self.reply(400, json.dumps({'error': str(exc)}).encode())
        except Exception:
            self.reply(400, json.dumps({'error': 'No se pudo generar o escanear el manifest.'}).encode())
        finally:
            STREMIO_LOCK.release()

    def _stremio_scan(self):
        # Re-scan endpoint used by the "scan only" action of the Stremio view.
        if not STREMIO_LOCK.acquire(blocking=False):
            return self.reply(429, json.dumps({'error': 'Hay otro escaneo de manifest en curso. Intenta de nuevo.'}).encode())
        try:
            self.connection.settimeout(120)
            payload = json.loads(self._read_body(16 * 1024).decode('utf-8'))
            if not isinstance(payload, dict) or not isinstance(payload.get('domain'), str):
                raise ValueError('Envía {"domain": "ejemplo.com"} para escanear el manifest.')
            data = scan_target(payload['domain'])
            self.reply(200, json.dumps({'candidates': data['candidates'],
                                        'summary': data['summary'],
                                        'install': data['install']}).encode())
        except ManifestError as exc:
            self.reply(400, json.dumps({'error': str(exc)}).encode())
        except ValueError as exc:
            self.reply(400, json.dumps({'error': str(exc)}).encode())
        except Exception:
            self.reply(400, json.dumps({'error': 'No se pudo completar el escaneo del dominio.'}).encode())
        finally:
            STREMIO_LOCK.release()

    def do_POST(self):
        if self.path == '/api/analyze':
            return self._analyze()
        if self.path == '/api/verify':
            return self._verify()
        if self.path == '/api/stremio':
            return self._stremio()
        if self.path == '/api/stremio/scan':
            return self._stremio_scan()
        return self.reply(404, b'{}')

def main():
    # Railway (and most PaaS) inject the port through $PORT; bind 0.0.0.0 for the proxy.
    try:
        port = int(os.environ.get('PORT', '3000'))
    except ValueError:
        port = 3000
    server = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    server.daemon_threads = True
    print('APK Lens disponible en el puerto %d' % port, flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
