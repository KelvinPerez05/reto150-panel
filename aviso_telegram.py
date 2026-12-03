"""Manda a Telegram el resumen de lo que acaba de publicarse en lucid.json (rama datos-lucid).
Compara la versión nueva con la anterior y solo avisa de los días nuevos.
Necesita TELEGRAM_TOKEN y TELEGRAM_CHAT_ID (los mismos secretos que usa el bot de inversión)."""
import json, os, subprocess, sys, urllib.request

PANEL = "https://kelvinperez05.github.io/reto150-panel/lucid.html"
FASE = {"eval": "Evaluación", "fondeada": "Fondeada", "retiro": "Retiro listo"}


def leer(ref):
    try:
        return json.loads(subprocess.run(["git", "show", f"{ref}:lucid.json"], capture_output=True, check=True, text=True).stdout)
    except subprocess.CalledProcessError:
        return {}


def eur(v, signo=False):
    s = f"{abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("+" if v > 0 else "−" if v < 0 else "") + s + " $" if signo else ("−" if v < 0 else "") + s + " $"


def mensaje(antes, ahora):
    nuevos = {k: d for k, d in ahora.get("dias", {}).items() if antes.get("dias", {}).get(k) != d}
    if not nuevos:
        return None
    trades = ahora.get("trades", {})
    viejos_t = antes.get("trades", {})
    eventos = [e for k, e in ahora.get("eventos", {}).items() if k not in antes.get("eventos", {})]
    fechas = sorted({d["fecha"] for d in nuevos.values()})
    lineas = [f"📊 Reto Lucid MNQ · {', '.join(f[8:10] + '/' + f[5:7] for f in fechas)}"]
    for e in eventos:
        lineas.append(f"⚠️ Bot {e.get('bot')}: {e.get('texto') or e.get('tipo') or 'evento'}")
    for k in sorted(nuevos):
        d = nuevos[k]
        b = d["bot"]
        c = ahora.get("cuentas", {}).get(b, {})
        ops = [t for tk, t in trades.items() if t.get("bot") == b and t.get("fecha") == d["fecha"] and tk not in viejos_t]
        icono = "🟢" if d["pnl"] > 0 else "🔴" if d["pnl"] < 0 else "⚪"
        saldo = d.get("saldo") if d.get("saldo") is not None else c.get("saldo", 0)
        suelo = d.get("suelo", c.get("suelo", 0))
        dia = f" · {d['fecha'][8:10]}/{d['fecha'][5:7]}" if len(fechas) > 1 else ""
        lineas.append(f"\n{icono} Bot {b}{dia} · {FASE.get(d.get('fase'), d.get('fase'))}, intento {d.get('intento', 1)}"
                      f"\n{d.get('trades', len(ops))} op. · {eur(d['pnl'], True)} · saldo {eur(saldo)} · margen al suelo {eur(saldo - suelo)}")
        for t in sorted(ops, key=lambda t: t["ts"]):
            lado = "Largo" if int(t.get("dir", 1)) == 1 else "Corto"
            setup = f" {t['setup']}" if t.get("setup") else ""
            lineas.append(f"  · {t['ts'][11:16]}{setup} {lado} → {t.get('salida', '')} {eur(t['pnl'], True)}")
    lineas.append(f"\n{PANEL}")
    return "\n".join(lineas)


def main():
    prueba = os.environ.get("PRUEBA") == "workflow_dispatch"
    texto = mensaje({} if prueba else leer("HEAD~1"), leer("HEAD"))
    if prueba and texto:
        texto = "🧪 Prueba del aviso\n" + texto
    if not texto:
        print("Sin días nuevos: no se avisa.")
        return
    print(texto)
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("[aviso] Faltan TELEGRAM_TOKEN o TELEGRAM_CHAT_ID: no se envía.")
        return
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                 data=json.dumps({"chat_id": chat, "text": texto[:4000], "disable_web_page_preview": True}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        print("Telegram:", r.status)


if __name__ == "__main__":
    sys.exit(main())
