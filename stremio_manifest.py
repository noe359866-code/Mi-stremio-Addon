"""Generador y escáner de manifiestos de addon de Stremio.

Dos funciones, sin dependencias externas:

  * ``generate_manifest()`` construye un ``manifest.json`` de Stremio para un
    addon que se alojará en un dominio concreto (id, versión, recursos, tipos,
    catálogos, prefijos de id, behaviorHints…).
  * ``scan_target()`` pega un dominio (o una URL de manifest) y sondea las rutas
    habituales (``/manifest.json``, ``/stremio/manifest.json``…) para decir
    cuáles responden como manifest **válido** y cuáles son **rechazadas**.

Reglas de red, iguales que en ``api_probe``:
  * Solo se ejecuta cuando el usuario lo pide (botón de la web).
  * Protección SSRF: se bloquean destinos privados/reservados y URLs con
    usuario/contraseña.
  * Acotado: máximo de URLs, timeout por petición, presupuesto total y tamaño
    de respuesta. Nunca se sigue a otros esquemas ni se desactiva TLS.

Un 200 no demuestra que el addon funcione: el escaneo es de disponibilidad y
forma del manifest, no una auditoría del protocolo ni una autorización de uso.
"""
import gzip
import json
import re
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, build_opener
from urllib.error import HTTPError, URLError

from api_probe import classify_body, ProbeError, ResolveError, _ProbeRedirects, validate_probe_url

MAX_CANDIDATES = 16
WIDE_CANDIDATES = 40
MAX_EXTRA_ROUTES = 8
PARALLEL = 8
PER_TIMEOUT = 8
TOTAL_BUDGET = 70
MAX_BODY = 256 * 1024
UA = 'APK-Lens-StremioManifest/1.2'

# Common manifest locations. Many addons only expose a custom path, so we try a
# broad default set plus an optional "wide" search across typical route prefixes.
COMMON_ROUTES = (
    '/manifest.json',
    '/stremio/manifest.json',
    '/addon/manifest.json',
    '/api/manifest.json',
    '/manifest',
    '/v1/manifest.json',
    '/v2/manifest.json',
    '/addon/manifest',
    '/config/manifest.json',
    '/configure/manifest.json',
    '/user/manifest.json',
    '/u/manifest.json',
    '/me/manifest.json',
    '/stremio/v1/manifest.json',
    '/stremio/addon/manifest.json',
)
WIDE_ROUTES = (
    '/manifest',
    '/config/manifest.json',
    '/configure/manifest.json',
    '/user/manifest.json',
    '/u/manifest.json',
    '/me/manifest.json',
    '/v1/manifest.json',
    '/v2/manifest.json',
    '/v3/manifest.json',
    '/api/v1/manifest.json',
    '/stremio/v1/manifest.json',
    '/stremio/manifest',
    '/stremio/config/manifest.json',
    '/addon/manifest.json',
    '/addon/v1/manifest.json',
    '/catalog/manifest.json',
    '/meta/manifest.json',
    '/stream/manifest.json',
    '/api/manifest',
    '/api/addon/manifest.json',
    '/manifest.json/',
)
WIDE_PREFIXES = ('/stremio', '/addon', '/api', '/v1', '/config', '/configure', '/user', '/u', '/me')

RESOURCES = ('catalog', 'meta', 'stream', 'subtitles', 'addon_catalog')
TYPES = ('movie', 'series', 'channel', 'tv')
CATALOG_ID_RE = re.compile(r'^[A-Za-z0-9_.:-]{1,64}$')
ID_RE = re.compile(r'^[A-Za-z0-9_.:-]{1,120}$')
VERSION_RE = re.compile(r'^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$')
HOST_RE = re.compile(r'^(?=.{1,253}$)(?!-)[a-z0-9-]{1,63}(?:\.(?!-)[a-z0-9-]{1,63})*$')


class ManifestError(ValueError):
    """Entrada del usuario no válida (dominio, opciones, etc.)."""


# --------------------------------------------------------------------------
# Normalización del dominio
# --------------------------------------------------------------------------

STREMIO_SCHEMES = ('stremio',)


def _strip_input(text):
    """Limpia lo que el usuario pega: enlaces de instalación, markdown, espacios."""
    text = (text or '').strip().strip('`"\'')
    if text.startswith('<') and text.endswith('>'):
        text = text[1:-1]
    text = text.split()[0] if text.split() else text  # "url texto extra" → url
    return text.strip()


def normalize_target(raw):
    """Acepta solo un enlace o dominio, de cualquier TLD.

    Entiende ``ejemplo.com``, ``mi-addon.beapup``, ``https://x.cc/stremio``,
    ``stremio://x.com/manifest.json`` y enlaces pegados desde Stremio
    (``https://web.stremio.com/#/addons?addon=…``). No valida el TLD contra una
    lista: usa el formato del host, así que sirve cualquier extensión.
    """
    original = (raw or '').strip().strip('`"\'')
    markdown = re.fullmatch(r'\[[^\]]*\]\(([^\s]+)\)', original)
    if markdown:
        original = markdown.group(1)
    text = _strip_input(original)
    if not text:
        raise ManifestError('Pega un enlace o un dominio, por ejemplo mi-addon.beapup')
    if len(text) > 500:
        raise ManifestError('El enlace es demasiado largo.')
    # "url y algo de texto": se queda la URL. Si lo que sigue parece parte de la
    # propia URL (lleva ruta), se rechaza en vez de adivinar.
    pieces = [part for part in original.replace(chr(9), " ").replace(chr(10), " ").split(" ") if part]
    if len(pieces) > 1:
        raise ManifestError('El enlace contiene espacios o saltos de línea; quita lo que sobra.')
    text = pieces[0] if pieces else text
    if any(ord(ch) < 32 for ch in text):
        raise ManifestError('El enlace contiene caracteres de control.')
    # Enlaces que genera Stremio Web: #/addons?addon=https%3A%2F%2F…
    if 'addon=' in text and 'web.stremio.com' in text:
        from urllib.parse import parse_qs
        found = re.search(r'[?&#]addon=([^&\s]+)', text)
        if not found:
            raise ManifestError('Ese enlace de Stremio Web no incluye la URL del addon.')
        text = parse_qs('addon=' + found.group(1)).get('addon', [found.group(1)])[0]
    if text.lower().startswith('stremio://'):
        text = 'https://' + text[len('stremio://'):]
    elif '://' not in text:
        text = 'https://' + text
    parts = urlsplit(text)
    if parts.scheme not in ('http', 'https'):
        raise ManifestError('Solo se admiten enlaces http, https o stremio://.')
    if parts.username or parts.password:
        raise ManifestError('No incluyas usuario ni contraseña en el enlace.')
    host = (parts.hostname or '').lower().strip('.')
    if not host or not HOST_RE.match(host):
        raise ManifestError('El enlace no tiene un host válido (sin rutas raras ni caracteres especiales).')
    try:
        port = parts.port
    except ValueError:
        raise ManifestError('El puerto del enlace no es válido.')
    netloc = host if port is None else '%s:%d' % (host, port)
    path = (parts.path or '').rstrip('/')
    if path and not re.match(r'^[A-Za-z0-9._~%!$&()*+,;=:@/-]{1,200}$', path):
        raise ManifestError('La ruta del enlace contiene caracteres no admitidos.')
    is_manifest = path.lower().endswith('.json')
    base = '%s://%s%s' % (parts.scheme, netloc, path)
    segments = [seg for seg in path.split('/') if seg]
    return {'input': raw.strip(), 'scheme': parts.scheme, 'host': host,
            'netloc': netloc, 'path': path, 'url': base, 'is_manifest': is_manifest,
            'segments': segments, 'tld': host.rsplit('.', 1)[-1] if '.' in host else ''}


def manifest_url_for(target):
    """URL del manifest para un destino: la dada si ya es un .json."""
    return target['url'] if target['is_manifest'] else target['url'] + '/manifest.json'


# --------------------------------------------------------------------------
# Rutas candidatas
# --------------------------------------------------------------------------

ROUTE_RE = re.compile(r'^/[A-Za-z0-9._~%/:-]{0,120}$')


def clean_extra_routes(routes, limit=MAX_EXTRA_ROUTES, allow_absolute=False):
    """Normaliza rutas: 'config/manifest.json' → '/config/manifest.json'.

    Con ``allow_absolute`` acepta también URLs de manifest completas (se validan
    como cualquier destino y cuentan como rutas personalizadas).
    """
    if routes is None:
        return []
    if isinstance(routes, str):
        routes = re.split(r'[\n,]+', routes)
    if not isinstance(routes, (list, tuple)):
        raise ManifestError('Las rutas personalizadas deben ser una lista de textos.')
    cleaned = []
    for raw in routes:
        route = str(raw).strip()
        if not route:
            continue
        if '://' in route or route.startswith('//'):
            if not allow_absolute:
                raise ManifestError('Las rutas personalizadas no llevan dominio: usa solo la ruta, p. ej. /config/manifest.json.')
            try:
                url = normalize_manifest_url(route)
            except ManifestError as exc:
                raise ManifestError('URL personalizada no válida: %s' % exc)
            if url not in cleaned:
                cleaned.append(url)
        else:
            if not route.startswith('/'):
                route = '/' + route
            if '..' in route or not ROUTE_RE.match(route):
                raise ManifestError('Ruta personalizada no válida: %s' % route[:60])
            if route not in cleaned:
                cleaned.append(route)
        if len(cleaned) >= limit:
            break
    return cleaned


def normalize_manifest_url(raw):
    """Valida una URL absoluta http(s) de manifest (para pegar una ruta propia)."""
    text = (raw or '').strip()
    parts = urlsplit(text if '://' in text else 'https://' + text)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise ManifestError('URL no válida: usa http(s) y un host.')
    if parts.username or parts.password:
        raise ManifestError('No incluyas usuario ni contraseña en la URL.')
    host = parts.hostname.lower().strip('.')
    if not HOST_RE.match(host):
        raise ManifestError('El host de la URL no es válido.')
    try:
        port = parts.port
    except ValueError:
        raise ManifestError('El puerto de la URL no es válido.')
    netloc = host if port is None else '%s:%d' % (host, port)
    path = (parts.path or '').rstrip('/') or '/manifest.json'
    if '..' in path or not ROUTE_RE.match(path):
        raise ManifestError('La ruta de la URL no es válida.')
    return '%s://%s%s' % (parts.scheme, netloc, path)


def build_candidates(target, extra_routes=None, mode='auto'):
    """URLs de manifest a sondear, acotadas y sin duplicados.

    ``mode``:
      * ``auto``: rutas comunes bajo la base dada (por defecto).
      * ``wide``: además, prefijos habituales (/stremio, /addon, /v1…) y
        subdominios addon/api/stremio. Más peticiones, más cobertura.
    """
    if target['is_manifest']:
        return [target['url']]
    mode = 'wide' if str(mode).lower() == 'wide' else 'auto'
    scheme, netloc, path = target['scheme'], target['netloc'], target['path']
    limit = WIDE_CANDIDATES if mode == 'wide' else MAX_CANDIDATES
    urls = []
    # Explicit routes win, including full manifest URLs on other paths/hosts.
    for route in clean_extra_routes(extra_routes, allow_absolute=True):
        if '://' in route:
            urls.append(route)
        else:
            urls.append('%s://%s%s%s' % (scheme, netloc, path, route))
    host = target['host']
    bases = [path]
    for base in bases:
        for route in COMMON_ROUTES:
            urls.append('%s://%s%s%s' % (scheme, netloc, base, route))
    # Alternate entry points: www, subdomains and http, before the wide sweep.
    if not host.startswith('www.') and '.' in host:
        for route in ('/manifest.json', '/stremio/manifest.json'):
            urls.append('https://www.%s%s%s' % (host, path, route))
    if mode == 'wide' and not path:
        for sub in ('addon', 'api', 'stremio'):
            if sub not in host.split('.'):
                for route in ('/manifest.json', '/stremio/manifest.json'):
                    urls.append('https://%s.%s%s%s' % (sub, host, path, route))
    if scheme == 'https':
        urls.append('http://%s%s/manifest.json' % (netloc, path))
    # Wide sweep: custom paths under typical prefixes.
    if mode == 'wide' and not path:
        for prefix in WIDE_PREFIXES:
            for route in WIDE_ROUTES:
                if route.startswith(prefix + '/'):
                    continue
                urls.append('%s://%s%s%s' % (scheme, netloc, prefix, route))
    seen, unique = set(), []
    for url in urls:
        if url not in seen:
            seen.add(url)
            unique.append(url)
    return unique[:limit]


# --------------------------------------------------------------------------
# Validación de un manifest
# --------------------------------------------------------------------------

def _resource_name(item):
    if isinstance(item, str):
        return item
    if isinstance(item, dict) and isinstance(item.get('name'), str):
        return item['name']
    return None


def validate_manifest(data):
    """Comprueba la forma de un manifest. Devuelve checks, issues y veredicto."""
    checks, issues = [], []

    def check(name, ok, detail='', hard=True):
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail, 'required': hard})
        return ok

    if not check('Objeto JSON', isinstance(data, dict), 'el manifest debe ser un objeto JSON'):
        return {'valid': False, 'checks': checks, 'issues': issues}

    addon_id = data.get('id')
    ok_id = isinstance(addon_id, str) and bool(ID_RE.match(addon_id))
    check('id', ok_id, 'texto sin espacios, p. ej. com.ejemplo.addon')
    if not ok_id and isinstance(addon_id, str) and addon_id:
        issues.append('El id contiene espacios o caracteres no habituales.')

    version = data.get('version')
    ok_version = isinstance(version, str) and bool(VERSION_RE.match(version))
    check('version', ok_version, 'formato semántico, p. ej. 1.0.0')

    name = data.get('name')
    check('name', isinstance(name, str) and bool(name.strip()), 'nombre visible del addon')

    resources = data.get('resources')
    ok_res = isinstance(resources, list) and bool(resources) and all(_resource_name(r) for r in resources)
    check('resources', ok_res, 'lista no vacía de "catalog", "meta", "stream", "subtitles"…')
    if ok_res:
        unknown = sorted({_resource_name(r) for r in resources} - set(RESOURCES))
        if unknown:
            issues.append('Recursos no estándar: ' + ', '.join(unknown) + '. Stremio puede rechazarlos.')

    types = data.get('types')
    ok_types = isinstance(types, list) and bool(types) and all(isinstance(t, str) for t in types)
    check('types', ok_types, 'lista no vacía de "movie", "series", "channel" o "tv"')
    if ok_types:
        unknown = sorted(set(types) - set(TYPES))
        if unknown:
            issues.append('Tipos no estándar: ' + ', '.join(unknown) + '. Usa movie, series, channel o tv.')

    catalogs = data.get('catalogs')
    ok_catalogs = isinstance(catalogs, list)
    has_catalog_resource = bool(ok_res and 'catalog' in {_resource_name(r) for r in resources or []})
    check('catalogs', ok_catalogs, 'lista (puede estar vacía si no hay recurso catalog)', hard=has_catalog_resource)
    if ok_catalogs and catalogs and not has_catalog_resource:
        issues.append('Hay catálogos pero el recurso catalog no está declarado.')
    if ok_catalogs:
        for index, catalog in enumerate(catalogs[:20]):
            label = 'catálogo #%d' % (index + 1)
            if not isinstance(catalog, dict):
                issues.append(label + ': debe ser un objeto.')
                continue
            if not isinstance(catalog.get('id'), str) or not CATALOG_ID_RE.match(catalog.get('id', '')):
                issues.append(label + ': falta un "id" válido.')
            if not isinstance(catalog.get('name'), str) or not catalog.get('name', '').strip():
                issues.append(label + ': falta "name".')
            if ok_types and catalog.get('type') not in (types or []):
                issues.append(label + ': su "type" no está en types.')
        if has_catalog_resource and not catalogs:
            issues.append('Declaras el recurso catalog pero no hay catálogos.')

    prefixes = data.get('idPrefixes')
    ok_prefixes = prefixes is None or (isinstance(prefixes, list) and all(isinstance(p, str) for p in prefixes))
    check('idPrefixes', ok_prefixes, 'opcional: lista de prefijos, p. ej. ["tt"]', hard=False)

    for field in ('logo', 'background'):
        value = data.get(field)
        if value is None:
            continue
        absolute = isinstance(value, str) and urlsplit(value).scheme in ('http', 'https') and bool(urlsplit(value).hostname)
        check(field, absolute, 'opcional: URL absoluta http(s)', hard=False)
        if not absolute:
            issues.append('%s debe ser una URL absoluta http(s).' % field)

    hard_ok = all(c['ok'] for c in checks if c['required'])
    valid = hard_ok
    return {'valid': valid, 'checks': checks, 'issues': issues}


def _manifest_summary(data):
    """Campos reconocibles de un manifest remoto; nunca el cuerpo completo."""
    def clean(value, limit=120):
        return value if isinstance(value, str) else ('' if value is None else str(value))

    raw_resources = data.get('resources')
    resources = [_resource_name(x) for x in raw_resources if _resource_name(x)] if isinstance(raw_resources, list) else []
    types = data.get('types') if isinstance(data.get('types'), list) else []
    catalogs = data.get('catalogs') if isinstance(data.get('catalogs'), list) else []
    return {
        'id': clean(data.get('id')),
        'name': clean(data.get('name')),
        'version': clean(data.get('version')),
        'types': [t for t in types if isinstance(t, str)][:8],
        'resources': resources[:8],
        'catalogs': len(catalogs),
    }


# --------------------------------------------------------------------------
# Sondeo de una URL
# --------------------------------------------------------------------------

def _decode_content(body, encoding):
    """Descomprime gzip/deflate con límite; devuelve el cuerpo como UTF-8-ish bytes."""
    encoding = (encoding or '').lower().strip()
    if not body or encoding in ('', 'identity'):
        return body
    try:
        if encoding in ('gzip', 'x-gzip'):
            body = gzip.decompress(body[:MAX_BODY])
        elif encoding == 'deflate':
            try:
                body = zlib.decompress(body)
            except zlib.error:
                body = zlib.decompress(body, -zlib.MAX_WBITS)
    except (OSError, EOFError, zlib.error):
        return body
    return body[:MAX_BODY]


def _fetch(url):
    request = Request(url, headers={
        'User-Agent': UA,
        'Accept': 'application/json, */*;q=0.8',
        'Accept-Encoding': 'gzip, deflate',
        'Connection': 'close',
    })
    opener = build_opener(_ProbeRedirects())
    with opener.open(request, timeout=PER_TIMEOUT) as response:
        status = getattr(response, 'status', None) or response.getcode()
        content_type = response.headers.get('Content-Type', '') or ''
        chunks, total = [], 0
        reader = getattr(response, 'read1', response.read)
        while total < MAX_BODY:
            chunk = reader(min(65536, MAX_BODY - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        body = _decode_content(b''.join(chunks), response.headers.get('Content-Encoding', ''))
        return status, content_type, body, response.geturl()


def _base_result(url):
    return {'url': url, 'verdict': 'sin respuesta', 'http_status': None,
            'content_type': '', 'detail': '', 'valid': False, 'manifest': None, 'issues': []}


def check_manifest_url(url, *, inspect=False):
    """Sondea una URL y clasifica si responde como manifest de Stremio (con latencia)."""
    started = time.monotonic()
    result = _check(url, inspect=inspect)
    result['latency_ms'] = max(0, int((time.monotonic() - started) * 1000))
    return result


def _check(url, *, inspect=False):
    result = _base_result(url)
    if '[oculto]' in url:
        result.update(verdict='bloqueada', detail='Ruta redactada; no se puede sondear.')
        return result
    try:
        validate_probe_url(url)
    except ResolveError as exc:
        result.update(verdict='sin respuesta',
                      detail='El dominio no resuelve por DNS: %s' % exc)
        return result
    except ProbeError as exc:
        result.update(verdict='bloqueada', detail=str(exc))
        return result
    try:
        status, content_type, body, final_url = _fetch(url)
    except HTTPError as exc:
        result['http_status'] = exc.code
        result['detail'] = {401: 'requiere autenticación', 403: 'acceso denegado',
                            404: 'no existe', 410: 'eliminado',
                            429: 'limitado (rate limit)'}.get(exc.code, 'error HTTP del servidor')
        return result
    except (URLError, TimeoutError, OSError):
        result['detail'] = 'timeout, DNS o TLS; no se desactiva la verificación HTTPS.'
        return result
    except ValueError:
        result['detail'] = 'respuesta o URL con formato no válido.'
        return result

    result['http_status'] = status
    result['content_type'] = content_type
    if final_url and final_url != url:
        result['final_url'] = final_url
        if final_url.startswith('http://') and url.startswith('https://'):
            result['issues'] = ['Redirige de HTTPS a HTTP: la descarga del manifest queda sin cifrar.']
    if not 200 <= status < 300:
        result['detail'] = 'el servidor no devolvió el manifest (HTTP %s).' % status
        return result

    head = body[:4096].lstrip(b'\xef\xbb\xbf \t\r\n')
    stripped = body.lstrip(b'\xef\xbb\xbf \t\r\n')
    looks_json = 'json' in content_type.lower() or stripped.startswith((b'{', b'['))
    if inspect and not looks_json:
        kind, description = classify_body(content_type, body)
        if 'application/vnd.android.package-archive' in content_type.lower():
            kind, description = 'APK', 'Paquete Android según el servidor. Puedes analizarlo en la pestaña APK.'
        result.update(kind=kind, verdict=kind, detail=description or content_type or 'Tipo desconocido')
        return result
    if not looks_json:
        result['verdict'] = 'no es un manifest'
        result['detail'] = ('responde HTML (posible página web o login)' if b'<html' in head.lower()
                            or 'html' in content_type.lower()
                            else 'contenido no JSON (%s)' % (content_type or 'sin tipo'))
        return result
    try:
        data = json.loads(stripped.decode('utf-8', 'replace'), strict=False)
    except (ValueError, RecursionError):
        if inspect:
            result.update(kind='JSON ilegible', verdict='JSON ilegible', detail='JSON incompleto o no válido en la muestra de 256 KB.')
            return result
        result['verdict'] = 'no es un manifest'
        result['detail'] = 'el cuerpo dice ser JSON pero no se puede leer.'
        return result
    if inspect:
        result['kind'] = 'JSON'
    if inspect and not isinstance(data, dict):
        detail = f'Lista de {len(data)} elementos' if isinstance(data, list) else 'Valor JSON'
        result.update(verdict='JSON', detail=detail)
        return result
    if not isinstance(data, dict):
        result['verdict'] = 'no es un manifest'
        result['detail'] = 'el JSON es una lista, no un objeto manifest.'
        return result

    validation = validate_manifest(data)
    if inspect and not validation['valid']:
        # Un JSON arbitrario no debe aparecer íntegro en el informe.
        detail = f'Objeto de {len(data)} campos. No es un manifest válido.'
        version = data.get('version')
        if isinstance(version, str) and len(version) <= 40 and VERSION_RE.fullmatch(version):
            result['version'] = version
        if 'resources' in data or 'catalogs' in data:
            missing = [c['name'] for c in validation['checks'] if c['required'] and not c['ok']]
            detail += ' Revisa: ' + ', '.join(missing) + '.'
        result.update(verdict='JSON', detail=detail)
        return result
    result['valid'] = validation['valid']
    result['issues'] = list(result.get('issues') or []) + validation['issues']
    result['checks'] = validation['checks']
    result['manifest'] = _manifest_summary(data)
    result['manifest_obj'] = data
    if validation['valid']:
        result['verdict'] = 'válida con avisos' if validation['issues'] else 'válida'
        result['detail'] = 'manifest de Stremio reconocido.'
    else:
        missing = [c['name'] for c in validation['checks'] if c['required'] and not c['ok']]
        result['verdict'] = 'no es un manifest'
        result['detail'] = 'JSON válido pero no es un manifest de Stremio (falta o falla: %s).' % ', '.join(missing)
    return result


# --------------------------------------------------------------------------
# Sondeo de endpoints del addon (opt-in, ligado a un manifest válido)
# --------------------------------------------------------------------------

PROBES_PER_RESOURCE = 1
MAX_ENDPOINTS = 6
STREAM_TIMEOUT = 10


def _endpoint_url(manifest_url, path):
    return manifest_url.rstrip('/') + path


def suggest_endpoints(manifest_url, manifest):
    """Adivina endpoints mínimos según el manifest. No inventa ids ajenos: usa 'tt1375666'."""
    base = manifest_url.rstrip('/')
    resources = [r for r in (_resource_name(x) for x in manifest.get('resources') or []) if r]
    types = [t for t in manifest.get('types') or [] if isinstance(t, str)]
    catalogs = [c for c in manifest.get('catalogs') or [] if isinstance(c, dict)]
    out = []
    if 'catalog' in resources and catalogs and types:
        cat = catalogs[0]
        ctype = cat.get('type') if cat.get('type') in types else types[0]
        cid = cat.get('id') if isinstance(cat.get('id'), str) and cat.get('id') else 'top'
        out.append({'label': 'Catálogo', 'url': _endpoint_url(base, '/catalog/%s/%s.json' % (ctype, cid))})
    if 'meta' in resources and types:
        kind = 'series' if 'series' in types and 'movie' not in types else 'movie'
        out.append({'label': 'Meta', 'url': _endpoint_url(base, '/meta/%s/tt1375666.json' % kind)})
    if 'stream' in resources and types:
        kind = 'series' if 'series' in types and 'movie' not in types else 'movie'
        out.append({'label': 'Stream', 'url': _endpoint_url(base, '/stream/%s/tt1375666.json' % kind)})
    if 'subtitles' in resources and types:
        out.append({'label': 'Subtítulos', 'url': _endpoint_url(base, '/subtitles/movie/tt1375666/video.json')})
    if 'addon_catalog' in resources:
        out.append({'label': 'addon_catalog', 'url': _endpoint_url(base, '/addon_catalog.json')})
    return out[:MAX_ENDPOINTS]


def check_endpoint(entry):
    """Sondea un endpoint y valida la forma de la respuesta. Sin credenciales."""
    result = {'label': entry.get('label', ''), 'url': entry['url'], 'verdict': 'sin respuesta',
              'http_status': None, 'detail': '', 'latency_ms': None, 'items': None, 'keys': []}
    started = time.monotonic()
    try:
        validate_probe_url(entry['url'])
    except ResolveError as exc:
        result.update(verdict='sin respuesta', detail='Dominio sin DNS: %s' % exc)
        return result
    except ProbeError as exc:
        result.update(verdict='bloqueada', detail=str(exc))
        return result
    try:
        status, content_type, body, _final = _fetch_endpoint(entry['url'])
    except HTTPError as exc:
        result['http_status'] = exc.code
        result['detail'] = {401: 'requiere autenticación', 403: 'acceso denegado', 404: 'no existe',
                            429: 'rate limit'}.get(exc.code, 'error HTTP del servidor')
        return result
    except (URLError, TimeoutError, OSError):
        result['detail'] = 'timeout, DNS o TLS'
        return result
    except ValueError:
        result['detail'] = 'respuesta o URL con formato no válido'
        return result
    finally:
        if result['latency_ms'] is None:
            result['latency_ms'] = max(0, int((time.monotonic() - started) * 1000))

    result['http_status'] = status
    if not 200 <= status < 300:
        result['detail'] = 'el servidor respondió HTTP %s' % status
        return result
    try:
        data = json.loads(body.lstrip(b'\xef\xbb\xbf \t\r\n').decode('utf-8', 'replace'), strict=False)
    except ValueError:
        result.update(verdict='respuesta no JSON', detail='responde %s, no JSON' % (content_type or 'sin tipo'))
        return result
    if not isinstance(data, dict):
        result.update(verdict='respuesta no JSON', detail='el JSON no es un objeto')
        return result

    keys = sorted(data.keys())[:12]
    result['keys'] = keys
    if result['label'] == 'Catálogo':
        metas = data.get('metas')
        if isinstance(metas, list):
            result['items'] = len(metas)
            first = metas[0] if metas and isinstance(metas[0], dict) else None
            result['verdict'] = 'responde'
            result['detail'] = 'catálogo con %d elemento(s)%s' % (
                len(metas), (' · primer id: %s' % str(first.get('id'))[:40]) if first else '')
        else:
            result['verdict'] = 'forma inesperada'
            result['detail'] = 'no trae la clave "metas" que devuelve /catalog'
    elif result['label'] == 'Stream':
        streams = data.get('streams')
        result['verdict'] = 'responde' if isinstance(streams, list) else 'forma inesperada'
        result['items'] = len(streams) if isinstance(streams, list) else None
        result['detail'] = ('%d stream(s)' % len(streams)) if isinstance(streams, list) else 'no trae "streams"'
    else:
        result['verdict'] = 'responde'
        result['detail'] = 'JSON con claves: ' + (', '.join(keys) or 'ninguna')
    return result


def _fetch_endpoint(url):
    request = Request(url, headers={
        'User-Agent': UA, 'Accept': 'application/json, */*;q=0.8',
        'Accept-Encoding': 'gzip, deflate', 'Connection': 'close',
    })
    opener = build_opener(_ProbeRedirects())
    with opener.open(request, timeout=STREAM_TIMEOUT) as response:
        status = getattr(response, 'status', None) or response.getcode()
        content_type = response.headers.get('Content-Type', '') or ''
        chunks, total = [], 0
        reader = getattr(response, 'read1', response.read)
        while total < MAX_BODY:
            chunk = reader(min(65536, MAX_BODY - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        body = _decode_content(b''.join(chunks), response.headers.get('Content-Encoding', ''))
        return status, content_type, body, response.geturl()


def probe_endpoints(manifest_url, manifest):
    """Sondea los endpoints sugeridos en paralelo. Devuelve resultados y resumen."""
    entries = suggest_endpoints(manifest_url, manifest)
    if not entries:
        return {'results': [], 'summary': {'probed': 0, 'ok': 0,
                                           'note': 'El manifest no declara recursos con endpoint consultable.'}}
    with ThreadPoolExecutor(max_workers=min(PARALLEL, len(entries))) as pool:
        results = list(pool.map(check_endpoint, entries))
    return {'results': results, 'summary': {
        'probed': len(results),
        'ok': sum(r['verdict'] == 'responde' for r in results),
        'note': ('Sondeo de endpoints con ids de ejemplo (tt1375666). No se envían credenciales. '
                 'Una respuesta 200 no prueba que los datos sean correctos ni autoriza su uso.'),
    }}


# --------------------------------------------------------------------------
# ¿El manifest da contenido? (comprobación sobre manifests que responden 200)
# --------------------------------------------------------------------------

CONTENT_TIMEOUT = 10
CONTENT_MAX = 6


def _catalog_entry(manifest):
    """Primer catálogo usable (tipo e id válidos) del manifest."""
    types = [t for t in manifest.get('types') or [] if isinstance(t, str)]
    for cat in manifest.get('catalogs') or []:
        if not isinstance(cat, dict):
            continue
        ctype = cat.get('type') if cat.get('type') in types else (types[0] if types else None)
        cid = cat.get('id')
        if isinstance(cid, str) and cid and ctype:
            return ctype, cid
    return None


def build_content_checks(manifest_url, manifest):
    """Endpoints concretos para decidir si el manifest devuelve contenido."""
    base = manifest_url.rstrip('/')
    resources = [r for r in (_resource_name(x) for x in manifest.get('resources') or []) if r]
    types = [t for t in manifest.get('types') or [] if isinstance(t, str)]
    checks = []
    entry = _catalog_entry(manifest)
    if 'catalog' in resources and entry:
        ctype, cid = entry
        checks.append({'kind': 'catalog', 'label': 'Catálogo %s/%s' % (ctype, cid),
                       'url': '%s/catalog/%s/%s.json' % (base, ctype, cid)})
    if 'stream' in resources and types:
        kind = 'series' if 'series' in types and 'movie' not in types else 'movie'
        checks.append({'kind': 'stream', 'label': 'Stream de ejemplo', 'optional': True,
                       'url': '%s/stream/%s/tt1375666.json' % (base, kind)})
    return checks[:CONTENT_MAX]


def _content_result(check):
    result = {'kind': check['kind'], 'label': check['label'], 'url': check['url'],
              'optional': bool(check.get('optional')), 'verdict': 'sin respuesta',
              'http_status': None, 'items': None, 'content': False, 'detail': '', 'latency_ms': None}
    started = time.monotonic()
    try:
        validate_probe_url(check['url'])
    except ResolveError as exc:
        result.update(verdict='sin respuesta', detail='Dominio sin DNS: %s' % exc)
        return result
    except ProbeError as exc:
        result.update(verdict='bloqueada', detail=str(exc))
        return result
    try:
        status, content_type, body, _final = _fetch_endpoint(check['url'])
    except HTTPError as exc:
        result['http_status'] = exc.code
        result['verdict'] = 'error HTTP'
        result['detail'] = {401: 'requiere autenticación', 403: 'acceso denegado', 404: 'no existe',
                            429: 'rate limit'}.get(exc.code, 'error HTTP %s' % exc.code)
        return result
    except (URLError, TimeoutError, OSError):
        result['detail'] = 'timeout, DNS o TLS'
        return result
    except ValueError:
        result['detail'] = 'respuesta o URL con formato no válido'
        return result
    finally:
        result['latency_ms'] = max(0, int((time.monotonic() - started) * 1000))
    result['http_status'] = status
    if not 200 <= status < 300:
        result['verdict'] = 'error HTTP'
        result['detail'] = 'el servidor respondió HTTP %s' % status
        return result
    try:
        data = json.loads(body.lstrip(b'\xef\xbb\xbf \t\r\n').decode('utf-8', 'replace'), strict=False)
    except ValueError:
        result.update(verdict='respuesta no JSON', detail='responde %s, no JSON' % (content_type or 'sin tipo'))
        return result
    if not isinstance(data, dict):
        result.update(verdict='respuesta no JSON', detail='el JSON no es un objeto')
        return result
    if check['kind'] == 'catalog':
        metas = data.get('metas')
        if not isinstance(metas, list):
            result.update(verdict='sin contenido', detail='no trae "metas"; no devuelve catálogo')
            return result
        result['items'] = len(metas)
        if not metas:
            result.update(verdict='vacío',
                          detail='responde 200 pero devuelve 0 elementos (metas: [])')
            return result
        first = metas[0] if isinstance(metas[0], dict) else {}
        result.update(verdict='con contenido', content=True,
                      detail='%d elemento(s) · primero: %s' % (
                          len(metas), str(first.get('name') or first.get('id') or '?')[:48]))
        return result
    streams = data.get('streams')
    if not isinstance(streams, list):
        result.update(verdict='sin contenido', detail='no trae "streams"')
        return result
    result['items'] = len(streams)
    if not streams:
        result.update(verdict='vacío', detail='0 streams para el id de ejemplo')
        return result
    result.update(verdict='con contenido', content=True, detail='%d stream(s) disponibles' % len(streams))
    return result


MAX_CATALOG_URLS = 100


def catalog_variants(url, manifest, limit):
    """Rutas del protocolo publicadas por el addon, sin adivinar configuraciones."""
    if not any(_resource_name(r) == 'catalog' for r in manifest['resources']):
        return []
    base = url.rsplit('/', 1)[0]
    checks = {}
    for cat in manifest.get('catalogs', []):
        if not isinstance(cat, dict):
            continue
        kind, cid = cat.get('type'), cat.get('id')
        if not all(isinstance(s, str) and s not in ('.', '..') and CATALOG_ID_RE.fullmatch(s)
                   for s in (kind, cid)) or kind not in manifest['types']:
            continue
        path = f'{base}/catalog/{kind}/{cid}'
        extras = cat.get('extra', [])
        if not isinstance(extras, list) or not all(isinstance(e, dict) for e in extras):
            continue
        required = [e for e in extras if e.get('isRequired')]
        if len(required) > 1:
            continue
        if not required:
            checks[path + '.json'] = cid
            if len(checks) >= limit:
                break
        for extra in required or extras:
            name, options = extra.get('name'), extra.get('options')
            if not isinstance(name, str) or not re.fullmatch(r'[\w-]{1,40}', name) or not isinstance(options, list):
                continue
            for value in options:
                if not isinstance(value, str) or not 0 < len(value) <= 120:
                    continue
                route = f'{path}/{quote(name)}={quote(value, safe="")}.json'
                checks[route] = f'{cid} · {name}: {value}'
                if len(checks) >= limit:
                    break
            if len(checks) >= limit:
                break
        if len(checks) >= limit:
            break
    return [{'url': route, 'kind': 'catalog', 'label': label} for route, label in checks.items()]


def inspection_url(raw):
    """Preserva rutas y consultas HTTP; solo transforma formatos propios de Stremio."""
    text = raw.strip().strip('`"<>')
    markdown = re.fullmatch(r'\[[^\]]*\]\((\S+)\)', text)
    if markdown:
        text = markdown.group(1)
    if not text or len(text) > 4096 or re.search(r'[\s\x00-\x1f\\]', text):
        raise ManifestError('Pega una URL de hasta 4096 caracteres, sin espacios.')
    bare = not re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', text)
    if bare:
        text = 'https://' + text.removeprefix('//')
    parts = urlsplit(text)
    if parts.hostname == 'web.stremio.com':
        params = parse_qs(parts.fragment.partition('?')[2] or parts.query)
        if params.get('addon'):
            parts = urlsplit(params['addon'][0])
    installation = parts.scheme == 'stremio'
    if installation:
        parts = parts._replace(scheme='https')
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None:
        raise ManifestError('Usa un enlace HTTP, HTTPS o stremio:// público sin credenciales.')
    host = parts.hostname.encode('idna').decode('ascii')
    if ':' in host:
        host = '[' + host + ']'
    authority = host if parts.port is None else f'{host}:{parts.port}'
    path = parts.path
    if not parts.query and not path.rstrip('/') and (bare or installation):
        path = '/manifest.json'
    elif not parts.query and path.rstrip('/').endswith('/configure'):
        path = path.rstrip('/').removesuffix('/configure') + '/manifest.json'
    return parts._replace(netloc=authority, path=quote(path, safe="/%:;@!$&'()*+,=-"),
                          query=quote(parts.query, safe="/%:;@!$&'()*+,=?[]"), fragment='').geturl()


def _inspect_link(url):
    result = check_manifest_url(url, inspect=True)
    for key in ('url', 'final_url'):
        if result.get(key):
            result[key] = result[key].split('?', 1)[0].split('#', 1)[0]
    if result['http_status'] and result['http_status'] >= 400:
        result['verdict'] = 'error HTTP'
    return result


def inspect_addon(raw, limit=MAX_CATALOG_URLS):
    if type(limit) is not int or not 1 <= limit <= MAX_CATALOG_URLS:
        raise ManifestError('El límite debe ser un entero entre 1 y 100.')
    url = inspection_url(raw)
    result = _inspect_link(url)
    rows = [result]
    parts = urlsplit(url)
    # Una URL base de instalación puede ser una página o un directorio vacío.
    if (not result['valid'] and not parts.query and parts.path != '/manifest.json'
            and '.' not in parts.path.rstrip('/').rsplit('/', 1)[-1]
            and (result.get('kind') == 'HTML' or result['http_status'] == 404)):
        candidate = _inspect_link(url.rstrip('/') + '/manifest.json')
        rows.append(candidate)
        if candidate['valid']:
            result = candidate
    base = result.get('final_url', result['url'])
    if not urlsplit(base).path:
        base += '/'
    checks = catalog_variants(base, result['manifest_obj'], limit) if result['valid'] else []
    deadline = time.monotonic() + TOTAL_BUDGET
    # Lotes pequeños: no lanzar más consultas tras una limitación del servidor.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for i in range(0, len(checks), 4):
            batch = list(pool.map(_content_result, checks[i:i + 4]))
            rows.extend(batch)
            if time.monotonic() >= deadline or any(r['http_status'] == 429 for r in batch):
                for check in checks[i + 4:]:
                    rows.append(dict(check, http_status=None, verdict='omitida',
                                     detail='Límite de tiempo o HTTP 429.'))
                break
    return {'candidates': rows, 'limit': limit, 'generated': len(checks)}


def check_manifest_content(manifest_url, manifest):
    """Prueba si el manifest devuelve contenido real (catálogo) o solo responde 200."""
    checks = build_content_checks(manifest_url, manifest)
    if not checks:
        return {'checks': [], 'summary': {
            'checked': 0, 'with_content': 0, 'used': False,
            'high_confidence': bool(manifest_url), 'note': 'El manifest no expone un catálogo consultable.'}}
    with ThreadPoolExecutor(max_workers=min(PARALLEL, len(checks))) as pool:
        results = list(pool.map(_content_result, checks))
    with_content = sum(r['content'] for r in results if not r['optional'])
    used = any(r.get('http_status') is not None for r in results)
    return {'checks': results, 'summary': {
        'checked': len(results),
        'with_content': with_content,
        'used': used,
        'high_confidence': bool(manifest_url),
        'note': ('Consultado %s/catalog con el primer catálogo del manifest. '
                 '"Con contenido" = devuelve al menos un elemento. El catálogo puede estar '
                 'vacío sin que el addon esté roto (búsquedas, filtros o catálogo temporalmente sin datos).'
                 % manifest_url.rstrip('/')),
    }}


def _scan_one(url, deadline):
    if time.monotonic() > deadline:
        skipped = _base_result(url)
        skipped.update(verdict='omitida', detail='presupuesto de tiempo agotado')
        return skipped
    return check_manifest_url(url)


def scan_target(raw, deadline_seconds=TOTAL_BUDGET, extra_routes=None, mode='auto'):
    """Escanea las rutas candidatas en paralelo dentro de un presupuesto de tiempo."""
    target = normalize_target(raw)
    candidates = build_candidates(target, extra_routes, mode)
    deadline = time.monotonic() + max(5, deadline_seconds)
    workers = max(1, min(PARALLEL, len(candidates)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda url: _scan_one(url, deadline), candidates))
    valid = [r for r in results if r['valid']]
    # "200 pero vacío": comprobar si el manifest válido entrega contenido real.
    for item in valid[:3]:
        try:
            item['content'] = check_manifest_content(item['url'], item.get('manifest_obj') or {})
        except Exception:
            item['content'] = {'checks': [], 'summary': {'checked': 0, 'with_content': 0,
                                                         'used': False, 'high_confidence': True,
                                                         'note': 'No se pudo consultar el contenido.'}}
    rejected = [r for r in results if r['verdict'] in ('no es un manifest', 'rechazada')]
    no_answer = [r for r in results if r['verdict'] in ('sin respuesta', 'omitida')]
    blocked = [r for r in results if r['verdict'] == 'bloqueada']
    install_url = valid[0]['url'] if valid else manifest_url_for(target)
    summary = {
        'probed': len(results) - len(blocked),
        'tried': len(results),
        'errors': sum(r['verdict'] == 'sin respuesta' for r in results),
        'fastest_ms': min([r['latency_ms'] for r in results if r.get('latency_ms') is not None] or [0]) or None,
        'valid': len(valid),
        'empty_manifests': sum(1 for r in valid
                               if (r.get('content') or {}).get('summary', {}).get('used')
                               and not (r.get('content') or {}).get('summary', {}).get('with_content')),
        'rejected': len(rejected),
        'no_answer': len(no_answer),
        'blocked': len(blocked),
        'mode': 'wide' if str(mode).lower() == 'wide' else 'auto',
        'note': ('Escaneo %s en paralelo (hasta %d rutas, %ds por petición, %ds de presupuesto); '
                 'no se envían credenciales. Que una URL responda no confirma que el addon '
                 'funcione en Stremio ni autoriza su uso.'
                 % ('amplio' if str(mode).lower() == 'wide' else 'de rutas habituales',
                    WIDE_CANDIDATES if str(mode).lower() == 'wide' else MAX_CANDIDATES,
                    PER_TIMEOUT, TOTAL_BUDGET)),
    }
    return {'target': target, 'candidates': results, 'summary': summary, 'install': install_links(install_url)}


# --------------------------------------------------------------------------
# Generación del manifest
# --------------------------------------------------------------------------

def _slug(value, limit=40):
    cleaned = re.sub(r'[^a-z0-9-]+', '-', (value or '').lower()).strip('-')
    return (cleaned or 'addon')[:limit].strip('-')


def default_addon_id(host):
    """id estable derivado del dominio: ejemplo.com → com.ejemplo.addon."""
    labels = [_slug(lab, 30) for lab in host.split('.') if lab]
    reversed_name = '.'.join(reversed(labels))[:100].strip('.')
    if not reversed_name:
        return 'addon'
    return reversed_name if reversed_name.endswith('.addon') else reversed_name + '.addon'


def _clean_list(values, allowed, field):
    if values is None:
        return []
    if not isinstance(values, (list, tuple)) or not all(isinstance(v, str) for v in values):
        raise ManifestError('La opción %s debe ser una lista de textos.' % field)
    cleaned = []
    for value in values:
        item = value.strip()
        if item not in allowed:
            raise ManifestError('Valor no admitido en %s: %s' % (field, item[:40]))
        if item not in cleaned:
            cleaned.append(item)
    return cleaned


def generate_manifest(target, options=None):
    """Construye un manifest.json coherente para el dominio indicado."""
    options = options or {}
    if not isinstance(options, dict):
        raise ManifestError('Las opciones del manifest no son válidas.')
    host = target['host']
    name = (options.get('name') or host).strip()[:80] or host
    addon_id = (options.get('addon_id') or default_addon_id(host)).strip()[:120]
    if not ID_RE.match(addon_id):
        raise ManifestError('El id del addon solo admite letras, números, punto, guion, dos puntos y guion bajo.')
    version = (options.get('version') or '1.0.0').strip()
    if not VERSION_RE.match(version):
        raise ManifestError('La versión debe tener formato 1.0.0 (semántico).')
    resources = _clean_list(options.get('resources'), RESOURCES, 'resources') or ['catalog', 'meta', 'stream']
    types = _clean_list(options.get('types'), TYPES, 'types') or ['movie', 'series']
    prefixes = options.get('id_prefixes')
    if isinstance(prefixes, str):
        prefixes = [p.strip() for p in prefixes.split(',') if p.strip()]

    manifest = {
        'id': addon_id,
        'version': version,
        'name': name,
        'description': (options.get('description') or 'Addon de Stremio servido desde %s.' % host).strip()[:300],
    }
    logo = (options.get('logo') or '').strip()
    background = (options.get('background') or '').strip()
    for field, value in (('logo', logo), ('background', background)):
        if value:
            parts = urlsplit(value)
            if parts.scheme not in ('http', 'https') or not parts.hostname:
                raise ManifestError('%s debe ser una URL absoluta http(s).' % field)
            manifest[field] = value
    manifest['resources'] = resources
    manifest['types'] = types
    catalogs = options.get('catalogs')
    if catalogs is None:
        catalogs = []
        if 'catalog' in resources:
            catalogs = [{'type': t, 'id': 'top', 'name': 'Destacados'} for t in types]
    if not isinstance(catalogs, list):
        raise ManifestError('catalogs debe ser una lista.')
    if catalogs and 'catalog' not in resources:
        raise ManifestError('Hay catálogos declarados pero el recurso catalog no está activo.')
    for catalog in catalogs:
        if not isinstance(catalog, dict):
            raise ManifestError('Cada catálogo debe ser un objeto con type, id y name.')
        catalog['type'] = str(catalog.get('type') or '')
        catalog['id'] = str(catalog.get('id') or '')
        catalog['name'] = str(catalog.get('name') or '')
        if catalog['type'] not in types:
            raise ManifestError('El catálogo "%s" usa un type que no está en types.' % (catalog['id'] or '?'))
        if not CATALOG_ID_RE.match(catalog['id']):
            raise ManifestError('El id de catálogo solo admite letras, números y . _ : -')
        if not catalog['name'].strip():
            raise ManifestError('Cada catálogo necesita un nombre.')
        catalog['name'] = catalog['name'].strip()[:80]
    if catalogs:
        manifest['catalogs'] = catalogs
    if prefixes:
        if not isinstance(prefixes, list) or not all(isinstance(p, str) and p.strip() for p in prefixes):
            raise ManifestError('idPrefixes debe ser una lista de textos, por ejemplo ["tt"].')
        manifest['idPrefixes'] = [p.strip()[:12] for p in prefixes][:10]
    else:
        manifest['idPrefixes'] = []
    if options.get('configurable', True):
        manifest['behaviorHints'] = {'configurable': True}
    return manifest


def install_links(manifest_url):
    """Enlaces de instalación/uso para el manifest indicado."""
    secure = manifest_url.replace('http://', 'https://', 1) if manifest_url.startswith('http://') else manifest_url
    protocol = secure.split('://', 1)[-1]
    return {
        'manifest': manifest_url,
        'stremio': 'stremio://' + protocol,
        'web': 'https://web.stremio.com/#/addons?addon=' + quote(secure, safe=''),
    }


def build_report(raw, options=None, scan=False, extra_routes=None, endpoints=False, mode='auto'):
    """Escaneo del dominio (opt-in) + manifest generado + validación."""
    target = normalize_target(raw)
    if scan:
        report = scan_target(target['input'], extra_routes=extra_routes, mode=mode)
    else:
        report = {'candidates': [], 'summary': {'probed': 0, 'valid': 0, 'rejected': 0,
                                               'no_answer': 0, 'blocked': 0,
                                               'note': ('Escaneo desactivado: solo se generó el manifest y no se '
                                                        'hizo ninguna petición. Pulsa «Escanear enlace» para comprobarlo.')},
                  'install': install_links(manifest_url_for(target))}
    manifest = generate_manifest(target, options)
    validation = validate_manifest(manifest)
    best = next((c for c in report['candidates'] if c['valid']), None)
    install = install_links(best['url'] if best else manifest_url_for(target))
    probed = None
    endpoint_base = best or next((c for c in report['candidates'] if c.get('manifest_obj') is not None), None)
    if endpoints and endpoint_base is not None:
        probed = probe_endpoints(endpoint_base['url'], endpoint_base['manifest_obj'])
    payload = {
        'target': {k: target[k] for k in ('input', 'scheme', 'host', 'url', 'is_manifest')},
        'manifest': manifest,
        'validation': {'valid': validation['valid'], 'checks': validation['checks'],
                       'issues': validation['issues']},
        'scan': {'candidates': report['candidates'], 'summary': report['summary']},
        'install': install,
    }
    if probed is not None:
        payload['endpoints'] = probed
    return payload


__all__ = ['ManifestError', 'RESOURCES', 'TYPES', 'build_candidates', 'build_report',
           'build_content_checks', 'check_manifest_content',
           'COMMON_ROUTES', 'WIDE_ROUTES', 'normalize_manifest_url', 'MAX_CANDIDATES', 'WIDE_CANDIDATES',
           'check_endpoint', 'clean_extra_routes', 'probe_endpoints', 'suggest_endpoints',
           'check_manifest_url', 'default_addon_id', 'generate_manifest', 'install_links',
           'manifest_url_for', 'normalize_target', 'scan_target', 'validate_manifest',
           'MAX_CANDIDATES']
