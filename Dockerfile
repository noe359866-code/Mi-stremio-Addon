# APK Lens — imagen mínima sin dependencias externas.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080

WORKDIR /app

# Solo código y recursos estáticos; las pruebas y la documentación no hacen falta.
COPY server.py analyzer.py api_candidates.py api_probe.py axml.py certs.py \
     cli.py dex.py downloader.py known_domains.py magnet_search.py reporting.py \
     stremio_manifest.py /app/
COPY public /app/public

# Usuario sin privilegios.
RUN useradd --create-home --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os,sys,urllib.request;\
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8080'), timeout=4).status == 200 else 1)"

CMD ["python", "server.py"]
