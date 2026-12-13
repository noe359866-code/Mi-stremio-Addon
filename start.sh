#!/bin/sh
# Arranque usado por el Procfile: respeta $PORT y muestra diagnóstico en logs.
set -eu
: "${PORT:=3000}"
echo "start.sh · PORT=$PORT · python=$(python --version 2>&1)"
exec python server.py
