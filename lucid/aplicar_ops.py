"""Aplica a lucid.json las mismas operaciones que se escriben en la base de datos del panel de Claude.

Uso: python3 aplicar_ops.py lucid.json ops.json [ops2.json ...]
- lucid.json se crea si no existe.
- ops.json es la salida de db_ops.py: [{"op": "set"|"merge", "path": "coleccion/id", "data": {...}}, ...]
El resultado tiene la forma {"generado": ISO, "cuentas": {id: datos}, "dias": {...}, "trades": {...}, "eventos": {...}}
y lo lee lucid.html desde la rama datos-lucid.
"""
import json, os, sys
from datetime import datetime, timezone

COLECCIONES = ("cuentas", "dias", "trades", "eventos")


def cargar(ruta):
    if os.path.exists(ruta):
        with open(ruta, encoding="utf-8") as f:
            base = json.load(f)
    else:
        base = {}
    for c in COLECCIONES:
        base.setdefault(c, {})
    return base


def aplicar(base, ops):
    for op in ops:
        col, _, doc = op["path"].partition("/")
        if col not in COLECCIONES or not doc:
            raise SystemExit(f"Ruta no válida: {op['path']}")
        if op.get("op") == "delete":
            base[col].pop(doc, None)
        elif op.get("op") == "merge":
            base[col][doc] = {**base[col].get(doc, {}), **op["data"]}
        else:
            base[col][doc] = op["data"]
    return base


def main():
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    destino = sys.argv[1]
    base = cargar(destino)
    for ruta in sys.argv[2:]:
        with open(ruta, encoding="utf-8") as f:
            aplicar(base, json.load(f))
    base["generado"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(destino, "w", encoding="utf-8") as f:
        json.dump(base, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    print(f"{destino}: " + ", ".join(f"{c} {len(base[c])}" for c in COLECCIONES))


if __name__ == "__main__":
    main()
