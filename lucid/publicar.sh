#!/usr/bin/env bash
# Publica las operaciones del día en lucid.json (rama datos-lucid) para el panel de GitHub Pages.
# Uso: lucid/publicar.sh ops.json [ops2.json ...]   (desde la raíz del repositorio)
set -euo pipefail
RAIZ="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"
OPS=(); for f in "$@"; do OPS+=("$(cd "$(dirname "$f")" && pwd)/$(basename "$f")"); done
cd "$TMP"
git init -q && git remote add origin "$(git -C "$RAIZ" remote get-url origin)"
if git fetch -q --depth 1 origin datos-lucid 2>/dev/null; then git checkout -q -b datos-lucid FETCH_HEAD; else git checkout -q --orphan datos-lucid; fi
python3 "$RAIZ/lucid/aplicar_ops.py" lucid.json "${OPS[@]}"
git add lucid.json
git -c user.name="Bot Lucid" -c user.email="bot-lucid@users.noreply.github.com" commit -q -m "Datos Lucid $(date -u +%F)" || { echo "Sin cambios"; exit 0; }
git -c push.negotiate=true push -q origin datos-lucid
echo "Publicado en datos-lucid"
