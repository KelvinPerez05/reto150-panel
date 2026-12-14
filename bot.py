"""
Reto 150 Bot G (14/12/2026) - tendencia diaria (Donchian 55/20) sobre perpetuos de Kraken Futures.

Reglas (las mismas del backtest knowledge/resultados/backtest-tendencia-lenta-2026-12-14.md):
- Cada día, al cerrar la vela diaria (00:00 UTC), en cada moneda sin posición:
  cierre > máximo de los 55 días anteriores -> LARGO;  cierre < mínimo de los 55 días anteriores -> CORTO.
  Entrada a mercado al abrir el día siguiente (taker + deslizamiento).
- Stop inicial a 2 x ATR(14) diario de la entrada = 1 R. Riesgo 2 % del saldo por operación.
- Stop móvil: cada día el stop sube (baja en cortos) al mínimo (máximo) de los 20 días anteriores, nunca retrocede.
- Salida solo por stop (vigilado cada minuto con velas de 1 min). Sin take profit.
- Puede tener una posición por moneda a la vez (hasta 10).

Modo "paper": precios reales de Kraken (API pública, sin cuenta ni claves); simula las órdenes.
No envía nada a ningún exchange. La financiación (funding) no se simula.

Solo librería estándar de Python 3.9+. Arranque:  python bot.py
Parar: crea un archivo STOP en esta carpeta. Como las posiciones duran semanas, al parar NO se cierran:
quedan guardadas en estado.json y se siguen gestionando al volver a arrancar.
Con  --servicio  (tarea de arranque automático) no abre el navegador.
"""
import csv
import json
import math
import os
import socket
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

DIR = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.path.join(DIR, "config.json")
STATE_PATH = os.path.join(DIR, "estado.json")
TRADES_PATH = os.path.join(DIR, "operaciones.csv")
LOG_PATH = os.path.join(DIR, "bot.log")
STOP_PATH = os.path.join(DIR, "STOP")
PANEL_PATH = os.path.join(DIR, "panel.html")
PANEL_PORT = 8156
MONITOR = {"activos": {}, "estado": "Arrancando", "franja": None, "proxima_franja": None}
API = "https://futures.kraken.com/api/charts/v1/trade/{sym}/{tf}?from={f}&to={t}"
TICKERS = "https://futures.kraken.com/derivatives/api/v3/tickers"
INSTRUMENTS = "https://futures.kraken.com/derivatives/api/v3/instruments"
_TICK = {"t": 0, "datos": {}}
_INSTR = {"t": 0, "datos": {}}
TF_SEC = {"1m": 60, "5m": 300, "1h": 3600, "1d": 86400}
SERVICIO = "--servicio" in sys.argv

TRADE_FIELDS = ["id", "simbolo", "activo", "direccion", "franja", "hora_entrada", "hora_salida",
                "entrada", "sl", "tp", "salida_precio", "salida", "cantidad", "nominal",
                "riesgo_usd", "comisiones", "pnl", "r_neto", "saldo_despues",
                "variante", "salida_modo", "parcial", "mfe_r", "cuerpo_atr", "dist_ema_pct", "minutos"]


# ---------------------------------------------------------------- utilidades
def log(msg):
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def fp(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    if v == 0 or not math.isfinite(v):
        return f"{v:g}"
    dec = max(0, 4 - math.floor(math.log10(abs(v))))
    txt = f"{v:.{dec}f}"
    return txt.rstrip("0").rstrip(".") if "." in txt else txt


def px_csv(v, cifras=8):
    v = float(v)
    if v == 0 or not math.isfinite(v):
        return v
    dec = max(0, cifras - 1 - math.floor(math.log10(abs(v))))
    txt = f"{v:.{dec}f}"
    return txt.rstrip("0").rstrip(".") if "." in txt else txt


def instrumento(sym):
    if time.time() - _INSTR["t"] > 6 * 3600:
        try:
            req = urllib.request.Request(INSTRUMENTS, headers={"User-Agent": "reto150bot/1.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.load(r)
            _INSTR["datos"] = {x["symbol"]: {"tick": float(x["tickSize"]),
                                             "lote": 10.0 ** -int(x.get("contractValueTradePrecision", 0))}
                               for x in data.get("instruments", []) if x.get("tickSize")}
            _INSTR["t"] = time.time()
        except Exception as e:
            log(f"Aviso: no se pudieron leer los contratos de Kraken ({e}); sin ajuste a lote")
    return _INSTR["datos"].get(sym)


def mantener_despierto():
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
    except Exception as e:
        log(f"Aviso: no se pudo impedir la suspensión de Windows: {e}")


def duracion(seg):
    seg = int(seg)
    d, h, m = seg // 86400, seg % 86400 // 3600, seg % 3600 // 60
    return (f"{d} d " if d else "") + (f"{h} h " if h or d else "") + f"{m} min"


def madrid(dt_utc):
    y = dt_utc.year

    def last_sunday(month):
        d = datetime(y, month, 31, 1, tzinfo=timezone.utc)
        return d - timedelta(days=(d.weekday() + 1) % 7)

    dst = last_sunday(3) <= dt_utc < last_sunday(10)
    return (dt_utc + timedelta(hours=2 if dst else 1)).replace(tzinfo=None)


def telegram(cfg, text):
    tok, chat = cfg.get("telegram_token"), cfg.get("telegram_chat_id")
    if not tok or not chat:
        return
    try:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data, timeout=10)
    except Exception as e:
        log(f"Telegram no disponible: {e}")


def fetch(sym, tf, bars):
    """Velas cerradas de Kraken Futures, de más antigua a más reciente."""
    now = int(time.time())
    step = TF_SEC[tf]
    url = API.format(sym=sym, tf=tf, f=now - step * (bars + 2), t=now)
    req = urllib.request.Request(url, headers={"User-Agent": "reto150bot/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.load(r)
    out = []
    for c in data.get("candles", []):
        t = int(c["time"]) // 1000
        if t + step <= now:
            out.append({"t": t, "o": float(c["open"]), "h": float(c["high"]),
                        "l": float(c["low"]), "c": float(c["close"])})
    return out


def precio_actual(sym):
    if time.time() - _TICK["t"] > 3:
        try:
            req = urllib.request.Request(TICKERS, headers={"User-Agent": "reto150bot/1.0"})
            with urllib.request.urlopen(req, timeout=5) as r:
                data = json.load(r)
            _TICK["datos"] = {x["symbol"]: float(x.get("last") or x.get("markPrice"))
                              for x in data.get("tickers", []) if x.get("last") or x.get("markPrice")}
            _TICK["t"] = time.time()
        except Exception:
            pass
    if sym in _TICK["datos"]:
        return _TICK["datos"][sym], "directo"
    c = fetch(sym, "1m", 3)
    return (c[-1]["c"], "cierre 1 min") if c else (None, None)


# ---------------------------------------------------------------- estrategia (pura, comprobable)
def atr(d, n):
    """ATR simple de n velas sobre la lista de velas diarias cerradas (incluye la última)."""
    tr = []
    for i in range(1, len(d)):
        pc = d[i - 1]["c"]
        tr.append(max(d[i]["h"] - d[i]["l"], abs(d[i]["h"] - pc), abs(d[i]["l"] - pc)))
    return sum(tr[-n:]) / n if len(tr) >= n else None


def evaluar(cfg, d):
    """d = velas diarias cerradas (la última es la que acaba de cerrar).
    Devuelve señal (1/-1/0), canal de entrada, canal de salida para el día siguiente y ATR."""
    N, M = cfg["dias_entrada"], cfg["dias_salida"]
    if len(d) < N + 2:
        return None
    last = d[-1]
    hiN = max(x["h"] for x in d[-N - 1:-1])
    loN = min(x["l"] for x in d[-N - 1:-1])
    # canal de salida para el día que empieza: extremos de los M días anteriores a ese día (los M últimos cerrados)
    loM = min(x["l"] for x in d[-M:])
    hiM = max(x["h"] for x in d[-M:])
    a = atr(d, cfg["atr_dias"])
    s = 1 if last["c"] > hiN else -1 if last["c"] < loN else 0
    return {"dir": s, "vela": last["t"], "cierre": last["c"], "max_entrada": hiN, "min_entrada": loN,
            "min_salida": loM, "max_salida": hiM, "atr": a}


def plan(cfg, sym, d, precio, ev, saldo, nominal_abierto):
    """Tamaño de la posición: riesgo % del saldo / distancia del stop, con topes de apalancamiento y lote."""
    dist = cfg["atr_stop"] * ev["atr"]
    sl = precio - d * dist
    if (d == 1 and sl <= 0) or dist <= 0:
        return None, "stop no válido"
    riesgo = saldo * cfg["riesgo_pct"] / 100
    nominal = riesgo / (dist / precio)
    tope = saldo * cfg["apalancamiento_max_por_posicion"]
    libre = saldo * cfg["apalancamiento_max_total"] - nominal_abierto
    nominal = min(nominal, tope, libre)
    if nominal <= 0:
        return None, "sin margen libre (apalancamiento total al máximo)"
    cantidad = nominal / precio
    ins = instrumento(sym)
    if ins and ins.get("lote"):
        cantidad = math.floor(cantidad / ins["lote"] + 1e-9) * ins["lote"]
        if cantidad <= 0:
            return None, "cantidad menor que el lote mínimo"
    return {"dir": d, "entrada": precio, "sl": sl, "sl_inicial": sl, "r_dist": dist, "cantidad": cantidad,
            "nominal": cantidad * precio, "riesgo_usd": cantidad * dist}, None


# ---------------------------------------------------------------- estado
def load_state(cfg):
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as f:
            st = json.load(f)
        st.setdefault("posiciones", {})
        return st
    return {"saldo": cfg["capital_inicial"], "orden": None, "posicion": None, "posiciones": {},
            "dia": None, "ops_dia": 0, "perdidas_dia": 0, "ultima_vela": {}, "latido": None}


def save_state(st):
    # compatibilidad con el panel: "posicion" = la posición abierta más reciente (o None)
    ps = list(st["posiciones"].values())
    st["posicion"] = max(ps, key=lambda p: p["abierta"]) if ps else None
    st["abiertas"] = len(ps)
    datos = json.dumps(st, indent=2, ensure_ascii=False)
    for intento in range(10):
        tmp = f"{STATE_PATH}.{os.getpid()}.{intento}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(datos)
            os.replace(tmp, STATE_PATH)
            return
        except OSError:
            time.sleep(0.3)
            try:
                os.remove(tmp)
            except OSError:
                pass
    log("Aviso: no se pudo guardar estado.json en este ciclo; se guardará en el siguiente")


def append_trade(row):
    new = not os.path.exists(TRADES_PATH)
    with open(TRADES_PATH, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=TRADE_FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)


# ---------------------------------------------------------------- broker paper
def cerrar(cfg, st, activo, p, exit_px, t_salida, motivo="STOP"):
    tk = cfg["comision_taker_pct"] / 100
    fees = p["nominal"] * tk + p["cantidad"] * exit_px * tk
    pnl = p["dir"] * (exit_px - p["entrada"]) * p["cantidad"] - fees
    st["saldo"] += pnl
    r = pnl / p["riesgo_usd"] if p["riesgo_usd"] else 0
    st["perdidas_dia"] += 1 if pnl < 0 else 0
    append_trade({"id": p["id"], "simbolo": p["simbolo"], "activo": activo,
                  "direccion": "Largo" if p["dir"] == 1 else "Corto", "franja": "Diario",
                  "hora_entrada": datetime.fromtimestamp(p["abierta"], timezone.utc).isoformat(),
                  "hora_salida": datetime.fromtimestamp(t_salida, timezone.utc).isoformat(),
                  "entrada": px_csv(p["entrada"]), "sl": px_csv(p["sl_inicial"]), "tp": "",
                  "salida_precio": px_csv(exit_px), "salida": motivo if motivo != "STOP" else
                  ("SL" if p["dir"] * (p["sl"] - p["sl_inicial"]) <= 0 else "TRAIL"),
                  "cantidad": round(p["cantidad"], 8), "nominal": round(p["nominal"], 4),
                  "riesgo_usd": round(p["riesgo_usd"], 4), "comisiones": round(fees, 4),
                  "pnl": round(pnl, 4), "r_neto": round(r, 3), "saldo_despues": round(st["saldo"], 2),
                  "variante": cfg.get("variante", ""), "salida_modo": cfg.get("salida", "canal"), "parcial": "no",
                  "mfe_r": round(p.get("mfe", 0.0) / p["r_dist"], 2), "cuerpo_atr": "", "dist_ema_pct": "",
                  "minutos": int((t_salida - p["abierta"]) / 60)})
    log(f"SALIDA {activo} {'LARGO' if p['dir'] == 1 else 'CORTO'} a {fp(exit_px)}: {pnl:+.2f} $ ({r:+.2f} R). "
        f"Saldo {st['saldo']:.2f} $")
    telegram(cfg, f"Reto150 [Bot G] salida {activo}: {pnl:+.2f} $ ({r:+.2f} R). Saldo {st['saldo']:.2f} $")


def vigilar_stops(cfg, st):
    """Revisa cada posición con las velas de 1 min cerradas desde la última revisión."""
    slip = cfg["slippage_pct"] / 100
    for activo in list(st["posiciones"].keys()):
        p = st["posiciones"][activo]
        try:
            # tras un apagón se leen todas las velas de 1 min desde la última revisión (hasta ~3 días)
            falta = int((time.time() - p.get("revisada", p["abierta"])) / 60) + 5
            velas = fetch(p["simbolo"], "1m", max(30, min(falta, 4320)))
        except Exception as e:
            log(f"Error leyendo 1 min de {activo}: {e}")
            continue
        for c in velas:
            if c["t"] < p.get("revisada", p["abierta"]):
                continue
            p["revisada"] = c["t"] + 60
            hit = c["l"] <= p["sl"] if p["dir"] == 1 else c["h"] >= p["sl"]
            if hit:
                # si la vela abre ya más allá del stop (hueco), se sale a la apertura
                base = min(c["o"], p["sl"]) if p["dir"] == 1 else max(c["o"], p["sl"])
                cerrar(cfg, st, activo, p, base * (1 - p["dir"] * slip), c["t"] + 60)
                del st["posiciones"][activo]
                break
            fav = (c["h"] - p["entrada"]) if p["dir"] == 1 else (p["entrada"] - c["l"])
            p["mfe"] = max(p.get("mfe", 0.0), fav)


def nuevo_dia(cfg, st, activo, sym, stopping):
    """Tras cerrar la vela diaria: mueve el stop de la posición o busca entrada."""
    d = fetch(sym, "1d", cfg["dias_entrada"] + cfg["atr_dias"] + 10)
    ev = evaluar(cfg, d)
    if not ev:
        MONITOR["activos"][activo] = {"error": "pocas velas diarias"}
        return
    MONITOR["activos"][activo] = {"precio": ev["cierre"], "max_55": ev["max_entrada"], "min_55": ev["min_entrada"],
                                  "senal": ev["dir"], "hora": madrid(datetime.now(timezone.utc)).strftime("%d/%m %H:%M"),
                                  "error": None}
    if ev["vela"] == st["ultima_vela"].get(sym):
        return
    st["ultima_vela"][sym] = ev["vela"]
    p = st["posiciones"].get(activo)
    if p:
        nivel = ev["min_salida"] if p["dir"] == 1 else ev["max_salida"]
        if p["dir"] * (nivel - p["sl"]) > 0:
            log(f"Stop {activo}: {fp(p['sl'])} -> {fp(nivel)} (canal de {cfg['dias_salida']} días)")
            p["sl"] = nivel
        return
    if stopping or ev["dir"] == 0 or not ev["atr"]:
        return
    retraso = time.time() - (ev["vela"] + 86400)
    if retraso > cfg.get("horas_max_retraso_entrada", 12) * 3600:
        log(f"Señal {activo} del día anterior ignorada: el bot llega {duracion(retraso)} tarde")
        return
    if st["ops_dia"] >= cfg["max_operaciones_dia"]:
        log(f"Señal {activo} descartada: máximo de operaciones del día")
        return
    precio, _ = precio_actual(sym)
    if not precio:
        log(f"Señal {activo} descartada: sin precio")
        return
    slip = cfg["slippage_pct"] / 100
    precio = precio * (1 + ev["dir"] * slip)
    nominal_abierto = sum(x["nominal"] for x in st["posiciones"].values())
    o, why = plan(cfg, sym, ev["dir"], precio, ev, st["saldo"], nominal_abierto)
    if not o:
        log(f"Señal {activo} descartada: {why}")
        return
    # el canal de salida ya cuenta desde el primer día (como en el backtest)
    nivel = ev["min_salida"] if ev["dir"] == 1 else ev["max_salida"]
    if ev["dir"] * (nivel - o["sl"]) > 0 and ev["dir"] * (precio - nivel) > 0:
        o["sl"] = nivel
    ahora = int(time.time())
    st["posiciones"][activo] = {**o, "id": f"{activo}-{ev['vela']}", "simbolo": sym, "activo": activo,
                                "abierta": ahora, "revisada": ahora - ahora % 60, "franja": "Diario",
                                "tp": None}
    st["ops_dia"] += 1
    rot = ev["max_entrada"] if ev["dir"] == 1 else ev["min_entrada"]
    log(f"ENTRADA {activo} {'LARGO' if ev['dir'] == 1 else 'CORTO'} a mercado {fp(precio)} (cierre {fp(ev['cierre'])} "
        f"rompe {fp(rot)} de {cfg['dias_entrada']} días). Stop {fp(o['sl'])}, nominal {o['nominal']:.2f} $, "
        f"riesgo {o['riesgo_usd']:.2f} $")
    telegram(cfg, f"Reto150 [Bot G] entrada {activo} {'largo' if ev['dir'] == 1 else 'corto'} {fp(precio)} stop {fp(o['sl'])}")


def step(cfg, st, stopping):
    now = datetime.now(timezone.utc)
    hoy = madrid(now).date().isoformat()
    if st["dia"] != hoy:
        st["dia"], st["ops_dia"], st["perdidas_dia"] = hoy, 0, 0
    vigilar_stops(cfg, st)
    # una vez por hora (y siempre al arrancar) se leen las velas diarias; la lógica solo actúa con vela nueva
    if not MONITOR.get("leido") or time.time() - MONITOR["leido"] > 3600 or (now.hour == 0 and now.minute < 10):
        errores = 0
        for activo, sym in cfg["simbolos"].items():
            try:
                nuevo_dia(cfg, st, activo, sym, stopping)
            except Exception as e:
                errores += 1
                MONITOR["activos"][activo] = {**MONITOR["activos"].get(activo, {}), "error": str(e)[:120]}
                log(f"Error leyendo {activo}: {e}")
        MONITOR["conexion_ok"] = errores < len(cfg["simbolos"])
        MONITOR["leido"] = time.time()
    n = len(st["posiciones"])
    if stopping:
        MONITOR["estado"] = "Parando (las posiciones quedan guardadas)"
    elif n:
        MONITOR["estado"] = f"{n} posición(es) abierta(s): " + ", ".join(st["posiciones"].keys())
    else:
        MONITOR["estado"] = "Esperando rupturas de 55 días (se revisa al cerrar cada día, 01:00 en Madrid)"


def resumen_consola(st):
    print(f"{datetime.now().strftime('%H:%M')}  {MONITOR['estado']} | saldo {st['saldo']:.2f} $", flush=True)


# ---------------------------------------------------------------- panel web local
def panel_data(cfg, st):
    trades = []
    if os.path.exists(TRADES_PATH):
        with open(TRADES_PATH, encoding="utf-8") as f:
            trades = list(csv.DictReader(f))
    lines = []
    if os.path.exists(LOG_PATH):
        with open(LOG_PATH, encoding="utf-8") as f:
            lines = f.readlines()[-150:]
    return {"monitor": MONITOR, "estado": st,
            "config": {"modo": cfg["modo"], "capital_inicial": cfg["capital_inicial"], "riesgo_pct": cfg["riesgo_pct"],
                       "rr": cfg.get("rr", 0), "max_operaciones_dia": cfg["max_operaciones_dia"],
                       "parar_tras_perdidas_dia": cfg["parar_tras_perdidas_dia"], "solo_en_franjas": False,
                       "variante": cfg.get("variante", ""), "salida": cfg.get("salida", "canal"),
                       "cuerpo_min_atr": None, "parcial_r": None, "parcial_pct": None, "be_r": None,
                       "dias_entrada": cfg["dias_entrada"], "dias_salida": cfg["dias_salida"],
                       "atr_stop": cfg["atr_stop"], "descripcion": cfg.get("descripcion", "")},
            "franjas": [], "operaciones": trades[-1000:], "log": [l.rstrip() for l in lines],
            "ahora": datetime.now(timezone.utc).isoformat()}


def start_panel(cfg, st):
    global PANEL_PORT
    PANEL_PORT = int(cfg.get("puerto_panel", PANEL_PORT))

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/otro"):
                try:
                    puerto = int(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("port", ["0"])[0])
                    with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/datos", timeout=3) as r:
                        body = r.read()
                except Exception:
                    body = b"{}"
                ctype = "application/json; charset=utf-8"
            elif self.path.startswith("/precio"):
                p = st.get("posicion")
                px, fuente = (None, None)
                if p:
                    try:
                        px, fuente = precio_actual(p["simbolo"])
                    except Exception:
                        pass
                body = json.dumps({"precio": px, "fuente": fuente, "simbolo": p["simbolo"] if p else None,
                                   "ahora": time.time()}).encode("utf-8")
                ctype = "application/json; charset=utf-8"
            elif self.path.startswith("/datos"):
                for _ in range(3):
                    try:
                        body = json.dumps(panel_data(cfg, st), ensure_ascii=False, default=str).encode("utf-8")
                        break
                    except RuntimeError:
                        time.sleep(0.05)
                else:
                    body = b"{}"
                ctype = "application/json; charset=utf-8"
            else:
                try:
                    with open(PANEL_PATH, "rb") as f:
                        body = f.read()
                except OSError:
                    body = b"<p>Bot G: sin panel.html; los datos estan en /datos</p>"
                ctype = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    class Servidor(ThreadingHTTPServer):
        allow_reuse_address = False

        def server_bind(self):
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    try:
        srv = Servidor(("127.0.0.1", PANEL_PORT), H)
    except OSError:
        return False
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"Panel en http://localhost:{PANEL_PORT}")
    if not SERVICIO:
        try:
            webbrowser.open(f"http://localhost:{PANEL_PORT}")
        except Exception:
            pass
    return True


def main():
    with open(CFG_PATH, encoding="utf-8") as f:
        cfg = json.load(f)
    if cfg["modo"] != "paper":
        sys.exit("Este bot solo tiene el modo 'paper'.")
    st = load_state(cfg)
    if not start_panel(cfg, st):
        print(f"\nYa hay un bot funcionando en esta carpeta (panel en http://localhost:{PANEL_PORT}).\n", flush=True)
        return
    if os.path.exists(STOP_PATH):
        os.remove(STOP_PATH)
    log(f"Bot G iniciado en modo {cfg['modo']}. Saldo {st['saldo']:.2f} $. Riesgo {cfg['riesgo_pct']} %, "
        f"Donchian {cfg['dias_entrada']}/{cfg['dias_salida']} días, stop {cfg['atr_stop']} ATR. "
        f"Posiciones guardadas: {len(st['posiciones'])}")
    mantener_despierto()
    try:
        hueco = (datetime.now(timezone.utc) - datetime.fromisoformat(st["latido"])).total_seconds() if st.get("latido") else None
    except Exception:
        hueco = None
    if hueco is not None and hueco > 180:
        log(f"REINICIO tras {duracion(hueco)} sin funcionar" + (". Arrancado automáticamente" if SERVICIO else ""))
    hora_vivo = datetime.now().hour
    while True:
        try:
            stopping = os.path.exists(STOP_PATH)
            step(cfg, st, stopping)
            st["latido"] = datetime.now(timezone.utc).isoformat()
            st["parando"] = stopping
            save_state(st)
            resumen_consola(st)
            if datetime.now().hour != hora_vivo:
                hora_vivo = datetime.now().hour
                log(f"Sigo vivo. {MONITOR['estado']}. Saldo {st['saldo']:.2f} $")
            if stopping:
                log(f"Parado. Quedan {len(st['posiciones'])} posiciones guardadas que se gestionarán al volver a arrancar.")
                break
        except KeyboardInterrupt:
            log("Interrumpido con Ctrl+C. Estado guardado.")
            save_state(st)
            break
        except Exception as e:
            log(f"Error en el ciclo: {e}")
        time.sleep(max(5, 62 - time.time() % 60))


if __name__ == "__main__":
    main()
