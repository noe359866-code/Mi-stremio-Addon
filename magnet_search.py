"""Buscador de enlaces magnéticos: orígenes permitidos y proxy acotado.

Solo se permite consultar un conjunto fijo de orígenes de addons de Stremio y
proveedores de metadatos. Las rutas se validan para evitar que el proxy se
convierta en un intermediario abierto (SSRF): solo rutas de recursos Stremio
(`catalog`/`meta`/`stream`) terminadas en `.json`.
"""
import json
import re
import urllib.request
from urllib.parse import urlsplit

# Clave -> base del origen. La clave se usa en /api/magnets/<clave>/<ruta>.
ADDON_HOSTS = {
    'magnetar': 'https://7e2a912be9c9-magnetar.baby-beamup.club',
    'torrentio': 'https://torrentio.strem.fun',
    'peerflix': 'https://peerflix.mov',
    'meteor': 'https://meteorfortheweebs.midnightignite.me/stremio',
    'cinemeta': 'https://v3-cinemeta.strem.io',
    'kitsu': 'https://anime-kitsu.strem.fun',
}

# Recursos Stremio admitidos por origen (principio de mínimo privilegio).
ALLOWED_RESOURCES = {
    'magnetar': {'stream', 'catalog'},
    'torrentio': {'stream'},
    'peerflix': {'stream'},
    'meteor': {'stream'},
    'cinemeta': {'catalog', 'meta'},
    'kitsu': {'catalog', 'meta'},
}

# Rutas tipo: stream/movie/tt15239678.json · stream/series/tt0903747:1:2.json
# catalog/movie/top/search=matrix%201999.json · meta/anime/kitsu:1.json
SEGMENT = r'[A-Za-z0-9:._~%=-]+'
SAFE_PATH = re.compile(r'^(catalog|meta|stream)/(%s/)*%s\.json$' % (SEGMENT, SEGMENT))
MAX_PATH = 400
MAX_BODY = 4 * 1024 * 1024
USER_AGENT = 'APK-Lens-Magnetos/1.0'


def normalize_path(path):
    """Devuelve la ruta valida sin barra inicial, o None si se rechaza."""
    raw = (path or '').strip().lstrip('/')
    if not raw or len(raw) > MAX_PATH or not SAFE_PATH.match(raw):
        return None
    if '..' in raw or '\\' in raw or '//' in raw or '@' in raw:
        return None
    return raw


def target_url(key, path):
    """Compone la URL final o None si la clave o la ruta no estan permitidas."""
    base = ADDON_HOSTS.get(key)
    if not base:
        return None
    safe = normalize_path(path)
    if not safe or safe.split('/', 1)[0] not in ALLOWED_RESOURCES.get(key, set()):
        return None
    return base + '/' + safe


def connect_origins():
    """Origenes (esquema://host) para la directiva CSP connect-src."""
    origins = set()
    for url in ADDON_HOSTS.values():
        parts = urlsplit(url)
        origins.add('%s://%s' % (parts.scheme, parts.netloc))
    return ' '.join(sorted(origins))


def fetch_json(url, timeout=20):
    """GET de un JSON remoto con limite de tamano. Lanza URLError/ValueError."""
    request = urllib.request.Request(url, headers={
        'User-Agent': USER_AGENT,
        'Accept': 'application/json',
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(MAX_BODY + 1)
    if len(body) > MAX_BODY:
        raise ValueError('La respuesta remota supera el tamano permitido.')
    return json.loads(body.decode('utf-8'))
