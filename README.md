# APK Lens

Analizador estático de APK con interfaz web en español. Python 3.11+, sin dependencias externas.

## Ejecutar

```sh
python server.py
```

Abre el puerto 3000. Para pruebas: `python -m unittest discover -s tests -v`.

## Buscador de magnetos

En **Magnetos** (`/magnetos`) buscas por nombre de película, serie o anime y se
listan los enlaces magnéticos con audio en **español** y **castellano** (incluye
latino, dual y, opcionalmente, VOSE con subtítulos en español).

- **Fuentes**: Magnetar (`7e2a912be9c9-magnetar.baby-beamup.club`), Torrentio
  (`torrentio.strem.fun`), Peerflix (`peerflix.mov`) y Meteor
  (`meteorfortheweebs.midnightignite.me/stremio`), consultados en paralelo.
- **Metadatos**: Cinemeta (películas y series, IDs `tt…`) y Anime Kitsu (anime,
  IDs `kitsu:…`). Se aceptan IDs directos en el buscador. Las series y el anime
  permiten elegir temporada y episodio.
- **Filtro de idioma**: se detectan español/castellano por banderas (🇪🇸🇲🇽…),
  etiquetas (`Castellano`, `Latino`, `Dual`, `[Esp]`…), campos estructurados de
  cada addon y webs de origen en español (Wolfmax4k, MejorTorrent, Cinecalidad…).
  Sin marcas de español, el enlace no se muestra.
- **Filas únicas**: el mismo torrent devuelto por varios addons se combina en
  una fila con todos sus orígenes. Cada fila ofrece *Abrir* (magnet hacia tu
  cliente), *Copiar magnet* e *Infohash*, y hay un botón para copiar todos los
  magnetes filtrados a la vez.

El navegador consulta los addons directamente (usan CORS, igual que Stremio
Web). Como respaldo, `GET /api/magnets/<clave>/<ruta>` proxya las rutas
`catalog|meta|stream/*.json` contra los orígenes fijos de `magnet_search.py`
(no es un proxy abierto; las rutas se validan). El CSP de las páginas permite
`connect-src` solo hacia esos orígenes.

## Analizar un enlace público

En **Enlaces y Stremio** pega un enlace y pulsa Enter. Se consulta la URL HTTP(S)
y se identifica la respuesta (HTML, JSON, XML, HLS, DASH, vídeo u otro contenido)
a partir de una muestra de hasta 256 KB. El informe agrupa por código HTTP y
muestra la latencia. No se interpreta una página web como si fuera un addon.
Un JSON común puede mostrar una versión semántica si incluye `version`.

- Un dominio sin esquema ni ruta se interpreta como `https://dominio/manifest.json`.
- Para enlaces de configuración que terminan en `/configure`, se usa el
  `manifest.json` correspondiente. En rutas sin extensión ni consulta que devuelven
  HTML o 404 también se comprueba el `manifest.json` bajo esa ruta.
- Las consultas se envían al servidor de destino y se omiten en la URL del
  resultado. No pegues enlaces privados ni con credenciales. El manifest de
  un addon válido se devuelve completo, así que revísalo antes de compartirlo.
- Un enlace que termina en `.apk` abre el análisis de Android. También puedes
  usar **Analizar APK** para subir un archivo o pegar la URL pública HTTPS
  de descarga (puerto estándar, máximo 80 MB). `POST /api/analyze-url` recibe
  `{"url":"https://ejemplo.org/app.apk"}` y devuelve el mismo informe que una
  subida. No se contactan automáticamente las URLs encontradas en el APK.
- El resumen de Android separa permisos declarados de referencias encontradas
  en cadenas. **Archivos y DEX** muestra tamaños por categoría, arquitecturas
  de bibliotecas nativas y los diez archivos más grandes del directorio ZIP,
  incluidos los omitidos por el escaneo. Los tamaños son sin comprimir.

### Enlaces de Stremio

Pega la URL de `manifest.json` y pulsa **Analizar enlace** o Enter. La versión,
nombre, ID, recursos y tipos vienen del JSON remoto, no del generador manual.
El límite (1–100, por defecto 100) cuenta URLs de catálogo adicionales al
manifest. Se usan los catálogos y las opciones de filtro declaradas, sin
inventar configuraciones ni búsquedas. Un addon que solo declara `stream`
puede producir únicamente la fila del manifest. Usa solo addons autorizados.

`POST /api/stremio` con `{"domain":"https://addon.example/manifest.json",
"scan":true,"inspect":true,"limit":100}` devuelve `candidates` (primero el
enlace inicial), `generated` y `limit`. Se procesan lotes de cuatro y se omiten los
lotes pendientes tras un HTTP 429 o al alcanzar el presupuesto de tiempo.
El CSV de esta vista exporta el grupo seleccionado. El generador anterior
sigue disponible en **Opciones avanzadas**.

## Funciones

- Subida y arrastre de un APK (máximo 80 MB).
- URLs HTTP/HTTPS/WebSocket y archivos de origen, dominios, permisos Android y posibles secretos redactados.
- **Manifiesto estructurado** (XML binario): paquete, versión, `minSdk/targetSdk`, permisos declarados, componentes con `exported`/permiso, intent-filters y **deep links**.
- **DEX estructurado** (multidex): cadenas limpias vía `string_ids`, nº de clases y versión.
- **Firma**: esquemas v1/v2/v3, certificados (subject/issuer, validez, huella SHA-256) y detección de certificado de depuración. La firma se identifica, no se verifica.
- **SDKs conocidos** por dominio (Firebase, analíticas, publicidad, push, CDN…), heurística offline sin consultas de red.
- **Enfoque en vídeo/streaming:** las APIs candidatas se etiquetan por tipo (`Vídeo/Streaming`, `Catálogo/Datos`, `Autenticación`, `API`) y se reconocen rutas y extensiones de streaming (HLS `.m3u8`, DASH `.mpd`, `/live`, `/vod`, `/player_api.php` tipo Xtream, etc.).
- **Verificación de APIs opt-in:** botón web "⚡ Verificar APIs" o `cli.py --verify` sondan la disponibilidad de las candidatas (sin credenciales, con protección SSRF y clasificación del contenido: JSON, HLS, DASH, vídeo). Nunca es automática.
- **`network_security_config.xml`** parseado (dominios con HTTP permitido, pinning) y hallazgos de **exportación implícita** (Android < 12).
- Secretos ampliados: claves Google/AWS, tokens GitHub/Slack/Stripe/SendGrid/Mailgun, JWT y claves privadas, siempre redactados.
- Filtro y exportación JSON, con hash SHA-256 del archivo.
- **Generador de `manifest.json` de Stremio** por dominio, con escaneo opcional de las rutas habituales y veredicto válida/rechazada (ver más abajo).
- Sin ejecutar ni extraer archivos del APK. Procesamiento en memoria; no se guarda el APK en disco.
- Límites de archivos, tamaño expandido y hallazgos; un análisis simultáneo.

## Límites y seguridad

Solo para apps propias o con autorización. Los hallazgos no confirman APIs activas ni vulnerabilidades. Las cadenas cifradas, ofuscadas o construidas en tiempo de ejecución pueden pasar desapercibidas. No se descompila DEX ni se realiza análisis dinámico. La detección de secretos es heurística, no exhaustiva. Se ocultan consultas, fragmentos, credenciales en URLs y segmentos largos de ruta; aun así, revisa el reporte antes de compartirlo, pues los nombres de archivos o rutas podrían contener información sensible.

Servidor de desarrollo sin autenticación: no lo expongas a Internet como servicio público. Para producción añade autenticación, TLS, límites de carga en un proxy y aislamiento con cuotas de CPU y memoria. Los APK se envían al servidor, no se analizan en el navegador.

## Desplegar en Railway

El servidor funciona tal cual en Railway (o en cualquier PaaS que inyecte
`$PORT`):

1. **Sube la rama a GitHub** (ya está en `main`).
2. **New Project → Deploy from GitHub repo →** elige `noe359866-code/Mi-stremio-Addon`.
3. No hay variables obligatorias. El `railway.json` usa el **Dockerfile**
   (Python 3.11, usuario sin privilegios, `CMD python server.py`), que es
   determinista. Alternativa sin Docker: en **Settings → Build**, cambia el
   builder a *Nixpacks*; el `Procfile` (`web: python server.py`) sigue valiendo.
4. En **Settings → Networking → Generate Domain** obtienes la URL pública.
   Comprueba `https://tu-proyecto.up.railway.app/healthz`:
   `{"ok": true, "app": "apk-lens", "port": …, "public_dir": true}`.
5. En la web, pestaña **Enlaces y Stremio**, pega tu dominio y lanza el escaneo.

### Si ves 502 Bad Gateway

Un 502 en Railway significa que el proxy no encuentra nada escuchando: el
contenedor no arrancó o escucha en otro sitio. Revisa en este orden:

1. **Deployments → View logs.** El arranque imprime una línea como
   `APK Lens arrancando · puerto=8080 · PORT='8080' · public=True` y luego
   `APK Lens escuchando en 0.0.0.0:8080`. Si no aparecen, el build o el comando
   de inicio fallan (build de Nixpacks sin Python, `pip` instalando algo que
   rompe, etc.).
   - `ERROR: no se pudo escuchar en 0.0.0.0:…` → otro proceso ocupa el puerto o
     hay un comando de inicio que no es `python server.py`.
   - `AVISO: falta public/index.html` → la imagen no copió `public/`.
2. **Settings → Deploy → Start Command** debe estar **vacío** (lo define el
   Dockerfile) o ser `python server.py`. Si pusiste algo como
   `python cli.py …` o `npm start`, cámbialo.
3. **Variables → `PORT`**: no la fijes manualmente; Railway la inyecta. Si la
   creaste con un valor fijo y el proxy espera otro, aparece el 502. Bórrala.
4. Si el healthcheck nunca pasa, prueba temporalmente **Settings → Healthcheck
   Path** vacío para descartar que el chequeo sea el problema, y vuelve a
   ponerlo después.
5. **Redeploy** tras cambiar build/builder (`Cmd/Ctrl+Shift+R` en el panel o
   *Redeploy*).
6. Comprueba la URL completa: `https://…/healthz`, no `/health`; y que el
   proyecto esté en la región/estado *Active*.

**Causas más frecuentes del 502** y qué hacer:

| Síntoma en los logs de Railway | Causa | Solución |
| --- | --- | --- |
| No aparece ninguna línea `APK Lens arrancando…` | El build falló o el builder no encontró Python | Usa el builder **Dockerfile** (ya está en `railway.json`) y haz *Redeploy* |
| `ERROR: no se pudo escuchar en 0.0.0.0:…` | Otro proceso ocupa el puerto o el start command es distinto | Deja el start command vacío (lo pone el Dockerfile) |
| `AVISO: falta public/index.html` | La imagen no copió `public/` | Despliega desde `main`, donde ya está el Dockerfile corregido |
| App arranca pero el dominio no responde | `PORT` fijado a mano o healthcheck mal configurado | Borra la variable `PORT`; deja el healthcheck en `/healthz` |

El servidor también valida el arranque localmente:

```sh
PORT=8080 python server.py      # debe imprimir las dos líneas y escuchar
curl -s localhost:8080/healthz  # {"ok": true, …}
```

Detalles que importan en producción:

- **`$PORT`**: `server.py` escucha en `0.0.0.0:$PORT` (por defecto 3000 en local)
  y activa `daemon_threads` para no colgar el contenedor al reiniciar.
- **Healthcheck**: `GET /healthz` responde `{"ok":true}` sin tocar red.
- **Escaneo (siempre opt-in)**: 16 rutas (normal) o hasta 40 (amplia) en paralelo (8 hilos), 8 s
  por petición y 70 s de presupuesto total. `POST /api/stremio/scan` usará la red
  del contenedor. En modo amplio cada escaneo hace más peticiones salientes.
- **Límite de peticiones**: 30/minuto por IP. Ajusta `RATE_LIMIT` (por ejemplo
  `RATE_LIMIT=120`) si esperas más tráfico; el escaneo de endpoints añade hasta
  6 peticiones salientes por operación.
- **Un escaneo a la vez** por proceso (`429` si llega otro). Para más tráfico,
  sube réplicas o añade una cola; el servidor es de un solo proceso.
- **SSRF**: se bloquean IP privadas/reservadas. En Railway el contenedor puede
  resolver servicios internos, así que esa validación (y no exponer el servicio
  públicamente sin autenticación) sigue siendo necesaria.
- **Logs**: el servidor registra métodos y rutas, no cuerpos ni credenciales. Aun
  así, revisa los logs de Railway antes de hacerlos públicos.
- **TLS**: Railway termina HTTPS; deja que lo haga el proxy y no lo desactives.

Con el CLI de Railway también sirve `railway up` desde la raíz del repo. Si
prefieres un `Dockerfile`, basta con `FROM python:3.11-slim`, copiar el proyecto y
`CMD ["python", "server.py"]`; no hay dependencias que instalar.

## Analizar desde GitHub Actions

1. Publica estos cambios en GitHub. El workflow manual debe existir en la rama predeterminada para aparecer en **Actions**. Después podrás seleccionar otra rama al ejecutarlo.
2. Entra en **Actions → Analizar APK → Run workflow**.
3. Completa **solo uno** de estos campos:
   - `apk_url`: enlace HTTPS público de descarga directa (por ejemplo, un APK adjunto a una Release pública propia). No sirve una página HTML de descarga. No pegues tokens, credenciales ni URLs privadas firmadas: los inputs del workflow no son secretos.
   - `apk_path`: ruta de un APK ya presente en la rama seleccionada, por ejemplo `samples/mi-app.apk`. Los APK se ignoran por defecto para no guardar binarios accidentalmente; si realmente quieres versionar uno propio, usa `git add -f samples/mi-app.apk`. Recuerda que quedará en el historial.
4. Pulsa **Run workflow** y abre la ejecución. El resumen muestra los conteos.
5. Descarga **apk-lens-report** en **Artifacts**: contiene `report.json` y `summary.md`. Caduca tras 3 días. El APK no se sube como artefacto.

El límite sigue siendo 80 MB. La descarga admite redirecciones a HTTPS público; no admite autenticación ni hosts internos. Los permisos del workflow son de solo lectura y la ejecución tiene un máximo de 10 minutos. No se ejecuta código del APK.

**Privacidad:** en repositorios públicos, los logs y reportes pueden ser visibles a otras personas. Usa un repositorio privado para APK o hallazgos sensibles y revisa las políticas de acceso de GitHub. Aunque algunos valores se ocultan, el reporte puede contener rutas y dominios sensibles. El archivo se procesa en memoria del runner; el origen puede almacenarlo y GitHub controla la infraestructura.

### CLI local

```sh
python cli.py --apk /ruta/mi-app.apk
# O una URL pública de descarga directa:
python cli.py --url https://ejemplo.com/mi-app.apk
```

Los resultados se escriben en `reports/`, excluido de Git.

## Reportes organizados (versión 2)

El artefacto de Actions ahora incluye:

- **report.html**: reporte autónomo sin scripts ni recursos externos. Descárgalo y ábrelo en tu navegador. Incluye resumen, elementos a revisar con recomendaciones, dominios, conexiones agrupadas, permisos y cobertura.
- **connections.csv**: conexiones ordenadas por dominio para hojas de cálculo, con protección frente a fórmulas en celdas.
- **report.json**: datos estructurados, campos de versiones anteriores y nuevas secciones `summary`, `domains`, `permission_details`, `findings` y `schema_version`.
- **summary.md**: resumen breve mostrado también en GitHub Actions, sin listar URLs o secretos.

La detección también reconoce cadenas ASCII en UTF-16LE, barras escapadas, hosts internos/localhost y puertos. Clasifica las conexiones como **Posible API**, **WebSocket**, **Recurso** u **Otra URL**. Estas categorías son heurísticas por ruta y esquema: no garantizan el propósito de una URL. Una referencia HTTP o un permiso sensible es un elemento para revisión, no una vulnerabilidad confirmada. No se hacen peticiones a los endpoints encontrados. Los archivos de origen por URL están limitados a cinco; el listado no es exhaustivo.

### APIs candidatas y recomendaciones

La sección **APIs candidatas** del HTML (y la pestaña equivalente en la web) muestra únicamente URLs observadas, ordenadas con reglas explicables: segmentos `/api`, `/graphql`, `/rest`, versiones como `/v2`, subdominios `api`, rutas de autenticación y nombres habituales de datos. Cada candidato incluye confianza heurística, puntos, motivos, archivos de origen y recomendaciones de revisión. Recursos estáticos y WebSockets se mantienen en conexiones pero no en este ranking.

La confianza indica fuerza de los patrones, no disponibilidad, calidad, seguridad ni permiso de uso. Un `.json` puede ser un archivo estático. No se inventan rutas, métodos ni parámetros; no se prueban endpoints y no se reutilizan credenciales. Los valores redactados no se recuperan en las recomendaciones. JSON: sección `api_candidates`, esquema `2.1`. Si no hay candidatos, se indica expresamente sin concluir que la app carece de APIs.

### Descargas desde servicios de archivos

El campo `apk_url` de Actions y `cli.py --url` aceptan:

| Origen | Soporte |
| --- | --- |
| MediaFire | Páginas públicas con botón HTML de descarga HTTPS. Se resuelve el enlace sin ejecutar JavaScript. |
| Dropbox | Enlaces compartidos públicos: se solicita `dl=1`. |
| GitHub | URLs de archivos tipo `blob` se convierten a `raw`; adjuntos públicos de Releases por su enlace de descarga directa. |
| Otros alojamientos, incluido File.io | Solo si proporcionan directamente el archivo por HTTPS o redirigen al archivo; sus páginas intermedias no se resuelven. |

Se admiten cookies en memoria y redirecciones HTTPS. Se rechazan destinos DNS privados/no globales, páginas genéricas de descarga y archivos sin cabecera ZIP. No hay soporte para login, captchas, contraseñas, cuotas premium ni páginas que exigen ejecutar JavaScript. No se garantiza compatibilidad con todos los enlaces de un servicio: sus páginas pueden cambiar. Las pruebas de MediaFire son con respuestas simuladas, no con descargas reales del proveedor.

**1fichier y otros servicios con formularios/esperas no tienen un resolvedor específico.** Usa un enlace directo autorizado. No pegues credenciales ni enlaces sensibles en inputs de Actions. La validación DNS es una defensa básica, no aislamiento de red frente a DNS rebinding: en despliegues expuestos añade control de salida de red a nivel de infraestructura.

### Código Downloader / go.aftvnews.com

En **Actions → Analizar APK → Run workflow**, completa **exactamente uno**:

- `downloader_code`: por ejemplo `5842501` (solo números).
- `apk_url`: enlace HTTPS directo o página pública compatible (también admite `https://go.aftvnews.com/5842501`).
- `apk_path`: ruta de un APK de la rama elegida.

El código se transforma en `https://go.aftvnews.com/<código>`. Se siguen redirecciones HTTP HTTPS, etiquetas HTML `meta refresh` o enlaces de destino con identificadores reconocidos. Si el destino es MediaFire, se continúa con su resolvedor. Los enlaces HTTP de **go.aftvnews.com** se actualizan a HTTPS; no se permite HTTP para otros destinos. Límite: seis pasos de resolución HTML, con detección de bucles y validación de los destinos. No se seleccionan enlaces publicitarios arbitrarios ni se ejecuta JavaScript. Si la página requiere otro mecanismo, se pide el enlace directo.

CLI:

```sh
python cli.py --code 5842501
```

La cadena código → MediaFire → APK está cubierta con respuestas simuladas. No se ha confirmado la descarga real del código `5842501`: el entorno de desarrollo no tiene acceso a ese proveedor. La compatibilidad depende del formato de respuesta actual de AFTVnews.

## Generador y escáner de manifest de Stremio (web)

Flujo pensado para pegar **solo el enlace**:

- Acepta `mi-addon.beapup`, `pelis.cc/stremio`, `https://x.xyz/addon`,
  `stremio://mi-addon.com/manifest.json` o un enlace de Stremio Web
  (`web.stremio.com/#/addons?addon=…`). **No hay lista de TLD**: cualquier
  extensión vale porque se valida el formato del host, no el sufijo.
- Pegar el enlace no contacta al destino. **Analizar enlace** o Enter inicia la
  consulta. Para trabajar sin red, abre **Opciones avanzadas**
  y pulsa **Generar manifest** con el escaneo desmarcado.

El panel opcional **Opciones avanzadas** permite lo siguiente:

1. **Genera** un `manifest.json` de Stremio coherente para el enlace que pegues
   (`id`, `version`, `name`, `resources`, `types`, `catalogs`, `idPrefixes`,
   `logo`, `behaviorHints.configurable`…). El `id` se deriva del dominio
   (`addon.ejemplo.com` → `com.ejemplo.addon`) y puedes ajustar nombre, versión,
   recursos, tipos, prefijos, logo y catálogos. El JSON se valida al generarse y
   se puede copiar o descargar como `manifest.json`.
2. **Escanea** el dominio para llenar una tabla de **válidas** y **rechazadas**
   con latencia, código HTTP, redirección final y aviso si baja de HTTPS a HTTP.
   Hay dos alcances:
   - **Normal (16 rutas)**: `/manifest.json`, `/stremio/manifest.json`,
     `/addon/manifest.json`, `/api/manifest.json`, `/manifest`,
     `/v1/manifest.json`, `/v2/manifest.json`, `/config/manifest.json`,
     `/configure/manifest.json`, `/user/manifest.json`, `/u/manifest.json`,
     `/me/manifest.json`, `/stremio/v1/manifest.json`, `/stremio/addon/manifest.json`,
     el subdominio `www` y el equivalente HTTP.
   - **Amplia (hasta 40 rutas)**: añade barridos bajo `/stremio`, `/addon`,
     `/api`, `/v1`, `/config`, `/configure`, `/user`, `/u`, `/me` y los
     subdominios `addon.`, `api.` y `stremio.`. Pensada para addons cuyo
     manifest **solo** existe en una ruta personalizada.
   - **Rutas personalizadas** (hasta 8, van primero): acepta rutas
     (`/mi-ruta/manifest.json`) o **URLs completas** de manifest
     (`https://mi-dominio.com/propio/manifest.json`). Si pegas directamente una
     URL de manifest en el dominio, se sondea solo esa.
3. **Comprueba si el manifest da contenido** (automático al escanear). Un 200 no
   garantiza nada: para cada manifest válido se consulta su primer catálogo
   (`/catalog/<tipo>/<id>.json`) y, como comprobación opcional, un stream de
   ejemplo. El resultado por ruta es **con contenido** (≥1 elemento),
   **vacío** (`metas: []` con 200), **sin contenido** (forma incorrecta),
   **error HTTP** o **bloqueada**. El resumen del escaneo añade
   `empty_manifests` y la tabla marca «200 sin contenido».
   Los resultados se agrupan por **código HTTP exacto** (200, 403, 404, etc.),
   con grupos separados para rutas sin respuesta u omitidas. Los filtros
   aíslan un grupo y **↓ CSV** exporta la tabla. La vista **Detalle** conserva
   las tarjetas con toda la información (manifest, contenido, incidencias).
   Matiz: un catálogo vacío puede ser legítimo (requiere búsqueda, filtros o
   configuración previa); se informa, no se sentencia.
4. **Prueba los endpoints del addon** (opt-in, cuarto paso) cuando hay un
   manifest válido: construye `/catalog/…`, `/meta/…`,
   `/stream/movie/tt1375666.json`, `/subtitles/…` o `/addon_catalog.json` según
   los recursos declarados y comprueba la forma de la respuesta. Usa ids de
   ejemplo; no inventa catálogos ni credenciales.

Cómo se decide el veredicto:

| Resultado | Criterio |
| --- | --- |
| **válida** | HTTP 2xx, cuerpo JSON con `id`, `version`, `name`, `resources` y `types` correctos. Se muestra id, versión, recursos, tipos y nº de catálogos. |
| **válida con avisos** | Cumple lo obligatorio, pero usa tipos/recursos no estándar, declara catálogos sin el recurso `catalog` (o al revés) o pone `idPrefixes`/`logo` mal formados. |
| **no es un manifest** | Responde HTML o login, un JSON que no es objeto, o un objeto al que le faltan campos obligatorios (se listan). |
| **sin respuesta** | 404/403/429/5xx, timeout, DNS o TLS fallido. Se indica el código y el motivo. |
| **bloqueada** | Destino privado/reservado o URL con credenciales: no se sondea (protección SSRF). |

Los enlaces de resultado apuntan a `stremio://…` (instalar en la app) y a
Stremio Web. La web no publica nada: para que el addon exista de verdad, el
dominio debe servir ese JSON en la URL indicada. Un 200 confirma que la ruta
existe y tiene forma de manifest; **no** demuestra que los handlers funcionen ni
autoriza su uso.

El escaneo es **opt-in** (casilla marcada por defecto en esta vista), no envía
credenciales, tiene timeout por petición y presupuesto total, y solo trabaja con
un dominio a la vez. En este entorno de desarrollo la salida a Internet está
restringida, así que las pruebas de dominios reales deben ejecutarse en tu
máquina o servidor. Código: `stremio_manifest.py`; pruebas:
`tests/test_stremio_manifest.py`.

### Interfaz y control de errores

- Diseño oscuro con sistema de tokens (colores, radios, sombras), indicadores de
  estado, métricas, insignias por veredicto, filtros por resultado y vista
  responsive. El formulario se guarda en `localStorage` y hay atajo
  `Ctrl/⌘+Enter`.
- Cliente: tiempo máximo por petición con `AbortController`, mensajes por tipo
  (`429`, `5xx`, red caída, JSON ilegible), avisos flotantes (toasts), estados de
  carga con spinner, validación del dominio en vivo y validación previa del APK
  (extensión, tamaño, archivo vacío). Botones bloqueados mientras se opera.
- Servidor: errores JSON claros (`400`/`404`/`429`/`500`), límite de
  **30 peticiones por minuto e IP** (`RATE_LIMIT`, `0` lo desactiva), una
  operación pesada a la vez (`429`), cuerpos limitados y cabeceras
  `Content-Security-Policy`, `X-Frame-Options: DENY`, `Referrer-Policy:
  no-referrer` y `nosniff`. Los logs no guardan cuerpos ni query strings.

## Análisis estructurado (versión 3)

Además de buscar cadenas, ahora se parsean las estructuras binarias de Android
(sin dependencias externas y con *fallback* al escaneo crudo si fallan):

- **`axml.py`**: manifiesto XML binario → paquete, `versionName/versionCode`,
  `minSdk/targetSdk`, permisos declarados y definidos, flags de `application`
  (`debuggable`, `allowBackup`, `usesCleartextTraffic`, `networkSecurityConfig`…),
  componentes (`activity/service/receiver/provider`) con `exported`, permiso e
  intent-filters, y **deep links BROWSABLE**. También lee el string pool global de
  `resources.arsc`.
- **`dex.py`**: `classes*.dex` (multidex) → cadenas limpias (`string_ids` +
  ULEB128/MUTF-8), nº de clases y versión DEX.
- **`certs.py`**: certificados X.509 de `META-INF/*.RSA|DSA|EC` (PKCS#7) →
  subject/issuer, validez, serial, huella SHA-256, autofirmado y certificado de
  depuración; detección del bloque de firma v2/v3. **No verifica** la firma ni la
  cadena de confianza.
- **`known_domains.py`**: clasificación heurística offline de SDKs/servicios por
  sufijo de dominio.

El JSON pasa a **esquema 3.0** con secciones `manifest`, `dex`, `signature` y
`sdks`; el HTML añade las secciones Manifiesto, Componentes/deep links, Firma y
SDKs; la web suma pestañas equivalentes. Los hallazgos incluyen ahora
`debuggable`, `allowBackup`, `usesCleartextTraffic`, componentes exportados sin
permiso y certificado de depuración. Todo sigue redactado y escapado.

Validado con APKs reales de Androguard (TV Leanback, Jamendo, TestActivity) y con
`certificate.der` contrastado contra OpenSSL. 86 pruebas automatizadas.

## Verificación de APIs (opt-in)

Por defecto APK Lens **no contacta ningún endpoint**: el análisis es offline. La
verificación es un paso **opcional y explícito** que solo corre si la pides:

- Web: botón **⚡ Verificar APIs** (envía las candidatas a `POST /api/verify`).
- CLI: `python cli.py --apk app.apk --verify`.

Qué hace y qué no:

- Sondea la **disponibilidad** (código HTTP, tipo de contenido) de hasta 40
  candidatas, con timeout por petición y presupuesto total. Clasifica la respuesta
  como JSON (solo claves, nunca valores), playlist HLS, manifiesto DASH, vídeo,
  XML/EPG o HTML.
- **Nunca** envía credenciales, tokens, cookies ni cabeceras del APK. No reutiliza
  secretos hallados.
- **Protección SSRF:** bloquea destinos con IP privada/reservada y URLs con
  usuario/contraseña. Las rutas redactadas (`[oculto]`) se marcan "No verificable".
- Devuelve un resumen redactado; no guarda el cuerpo de las respuestas.

**Importante:** que una API responda 200 **no concede permiso de uso**. Confirma
siempre la autorización con el propietario antes de integrar nada. La validación
DNS es una defensa básica, no aislamiento frente a DNS rebinding: en despliegues
expuestos añade control de salida de red. En este entorno de desarrollo la red
está restringida, así que la verificación real de proveedores externos debe
ejecutarse en tu propia máquina/servidor.

## Investigación y validación

Consulta [docs/INVESTIGACION.md](docs/INVESTIGACION.md) (ronda 1) y
[docs/INVESTIGACION2.md](docs/INVESTIGACION2.md) (ronda 2: brechas frente a
Androguard, MobSF y APKLeaks, implementación y validación real).
MediaFire admite además `data-scrambled-url` Base64 y redirecciones literales restringidas a sus hosts de descarga, sin ejecutar JavaScript. Se descargan bloques de hasta 64 KiB con un presupuesto temporal y errores de proveedor redactados. Namespaces XML conocidos se separan de las conexiones de red para no alertar por tráfico inexistente.

**Identidad del proyecto:** este repositorio es **APK Lens**, un analizador
estático de APK. El nombre del repo (`Mi-stremio-Addon`) es histórico y no
describe el contenido: no es un addon de Stremio. La única pieza relacionada con
Stremio es la utilidad `stremio_manifest.py` (generar/validar un `manifest.json`
y escanear las rutas de un dominio), añadida como herramienta aparte; el resto
del proyecto es el analizador de APK.
