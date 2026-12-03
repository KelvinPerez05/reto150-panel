"""Punto de entrada del bot. Lo ejecuta GitHub Actions cada día laborable.

    python -m bot.main

Flujo: datos -> cerebro (régimen, puntuación, cartera, motivos) -> riesgo
       -> órdenes -> registro -> resumen por Telegram.
"""
from __future__ import annotations

import os
import sys
import traceback
from datetime import date

from . import notify, panel
from .brain import decide
from .broker_t212 import BrokerError, Trading212
from .config import ROOT, STATE_DIR, load_config, load_secrets, load_universe
from .data import fetch_fundamentals, fetch_market
from .features import to_eur
from .ledger import Ledger
from .regime import ORDER
from .risk import Position, build_plan, check_drawdown, recent_loss_sales


def _sim_positions(state: dict, prices: dict[str, float]) -> tuple[float, dict[str, Position]]:
    """Cartera simulada propia (dry_run sin Trading 212): paper trading gratis."""
    sim = state.get("sim") or {}
    cash = float(sim.get("cash", 0))
    out = {}
    for aid, p in (sim.get("positions") or {}).items():
        px = prices.get(aid)
        if px is None or p["qty"] <= 0:
            continue
        out[aid] = Position(aid, f"SIM:{aid}", p["qty"], p["qty"], px, p["qty"] * px - p["cost"])
    return cash, out


def _sim_apply(state: dict, order, cost_bps: float = 10) -> None:
    sim = state["sim"]
    pos = sim["positions"].setdefault(order.asset, {"qty": 0.0, "cost": 0.0})
    value = order.est_value
    fee = value * cost_bps / 10_000
    if order.side == "BUY":
        pos["qty"] += order.quantity
        pos["cost"] += value + fee
        sim["cash"] -= value + fee
    else:
        frac = order.quantity / pos["qty"] if pos["qty"] else 1
        pos["cost"] -= pos["cost"] * frac
        pos["qty"] -= order.quantity
        sim["cash"] += value - fee
        if pos["qty"] <= 1e-9:
            sim["positions"].pop(order.asset)
    sim["cash"] = round(sim["cash"], 2)


def run() -> str:
    cfg = load_config()
    sec = load_secrets()
    mode = cfg["mode"]
    assets = load_universe(ROOT / cfg.get("universe_file", "universe.csv"))
    meta = {a.id: a for a in assets}
    ledger = Ledger()
    state = ledger.load_state()
    today = date.today()

    if mode == "live" and not sec.allow_live:
        raise RuntimeError("Modo live sin ALLOW_LIVE=yes: me niego a operar con dinero real.")

    # ---------- Datos ----------
    mk = cfg["market"]
    closes, volumes = fetch_market([a.id for a in assets] + [mk["benchmark"], mk["vix"], mk["eurusd"]])
    vix = closes.pop(mk["vix"]) if mk["vix"] in closes else None
    eurusd = closes.pop(mk["eurusd"]) if mk["eurusd"] in closes else None
    currencies = {a.id: a.currency for a in assets}
    closes_eur = to_eur(closes, currencies, eurusd).ffill()
    prices = closes_eur.iloc[-1].dropna().to_dict()

    notes = []
    stocks = [a.id for a in assets if a.kind == "stock"]
    try:
        fundamentals = fetch_fundamentals(stocks, STATE_DIR / "fundamentals.json")
    except Exception as e:
        fundamentals = {}
        notes.append(f"Fundamentales no disponibles hoy ({e}); se puntúa solo con precios")

    # ---------- Cartera actual ----------
    broker = None
    sim_mode = False
    if sec.t212_key and sec.t212_secret:
        broker = Trading212(sec.t212_key, sec.t212_secret, env="live" if mode == "live" else "demo")
        cash, currency = broker.cash_available()
        if currency != "EUR":
            raise RuntimeError(f"La cuenta está en {currency}; el bot está pensado para EUR")
        tickers, missing = broker.resolve_assets(assets)
        by_ticker = {t: aid for aid, t in tickers.items()}
        positions, others = {}, []
        for t, p in broker.portfolio().items():
            if t in by_ticker:
                p.asset = by_ticker[t]
                positions[p.asset] = p
            else:
                others.append(t)
        if others:
            notes.append("Posiciones fuera del universo (no se tocan): " + ", ".join(others))
        if missing:
            notes.append(f"{len(missing)} candidatos no operables en Trading 212 "
                         f"(p. ej. {', '.join(list(missing)[:5])})")
        tradable = set(tickers)
    elif mode == "dry_run":
        sim_mode = True
        if "sim" not in state:
            state["sim"] = {"cash": float(cfg.get("dry_run_cash", 300)), "positions": {}}
            state["aportado"] = float(cfg.get("dry_run_cash", 300))
            state["aportacion_mes"] = today.strftime("%Y-%m")
        monthly = float(cfg.get("aportacion_mensual", 0) or 0)
        if monthly > 0 and state.get("aportacion_mes") != today.strftime("%Y-%m"):
            state["sim"]["cash"] = round(state["sim"]["cash"] + monthly, 2)
            state["aportado"] = round(state.get("aportado", 0) + monthly, 2)
            state["aportacion_mes"] = today.strftime("%Y-%m")
            notes.append(f"Aportación mensual simulada: +{monthly:.0f} € (total aportado {state['aportado']:.0f} €)")
        cash, positions = _sim_positions(state, prices)
        tickers = {a.id: f"SIM:{a.id}" for a in assets}
        tradable = None
    else:
        raise RuntimeError("Faltan T212_API_KEY / T212_API_SECRET")

    total = cash + sum(p.value for p in positions.values())
    initial = state.setdefault("initial", round(float(cfg.get("dry_run_cash", 300)) if sim_mode else total, 2))
    state.setdefault("aportado", initial)
    # Aportación extra registrada a mano desde GitHub (en real: para llevar la cuenta de lo ingresado)
    extra = float(os.getenv("APORTACION_EXTRA", "0") or 0)
    if extra:
        state["aportado"] = round(state["aportado"] + extra, 2)
        if sim_mode:
            state["sim"]["cash"] = round(state["sim"]["cash"] + extra, 2)
            cash += extra
            total += extra
        notes.append(f"Aportación extra registrada: +{extra:.0f} € (total aportado {state['aportado']:.0f} €)")

    # ---------- Cerebro ----------
    decision = decide(closes_eur, volumes, assets, cfg, mk["benchmark"], vix=vix,
                      fundamentals=fundamentals, holdings=set(positions), tradable=tradable,
                      today=today)

    lines = [f"Bot ETF · {today.isoformat()} · {mode.upper()}{' (simulación propia)' if sim_mode else ''}",
             decision.regime_text,
             f"Renta variable objetivo: {decision.exposure:.0%}",
             f"Cartera: {total:,.2f} € (liquidez {cash:,.2f} €) · aportado {state['aportado']:,.0f} € · "
             f"resultado {total - state['aportado']:+,.2f} €"]

    def finish(rebalanced: str | None = None) -> str:
        """Guarda estado, curva de valor y el JSON del panel; devuelve el resumen."""
        nonlocal cash, positions
        if sim_mode:
            cash, positions = _sim_positions(state, prices)
        value = cash + sum(p.value for p in positions.values())
        panel.update_history(state, today, value, state.get("aportado", initial))
        text = "\n".join(lines)
        data = panel.build(mode=mode, sim_mode=sim_mode, today=today, decision=decision,
                           regime_row=decision.signals, meta=meta, positions=positions, cash=cash,
                           total=value, initial=initial, state=state, ledger_rows=ledger.rows(),
                           summary=text, rebalanced=rebalanced,
                           aportacion=float(cfg.get("aportacion_mensual", 0) or 0) if sim_mode else 0)
        panel.write(STATE_DIR / "inversion.json", data)
        ledger.save_state(state)
        return text

    # ---------- Interruptor de emergencia ----------
    if check_drawdown(total, state, cfg["risk"]["max_drawdown_pct"]):
        lines += ["BOT DETENIDO: " + state.get("halted_reason", "ver state.json"),
                  'Para reactivarlo pon "halted": false en state/state.json']
        return finish()

    # ---------- ¿Toca rebalancear? ----------
    month = today.strftime("%Y-%m")
    prev_regime = state.get("regime")
    downgrade = bool(prev_regime) and ORDER[decision.regime] < ORDER.get(prev_regime, 1)
    force = os.getenv("FORCE_REBALANCE", "").lower() == "yes"
    reb = cfg["rebalance"]
    reason = ("forzado" if force else
              "mensual" if reb["monthly"] and state.get("last_rebalance") != month else
              f"el régimen empeora ({prev_regime} → {decision.regime})"
              if downgrade and reb["on_regime_downgrade"] else None)
    state["regime"] = decision.regime

    lines.append("Objetivo: " + (", ".join(f"{meta[k].name} {v:.0%}" for k, v in
                                           sorted(decision.weights.items(), key=lambda x: -x[1]))
                                 or "todo en liquidez"))
    if decision.ranking is not None and len(decision.ranking):
        top = decision.ranking.head(5)
        lines.append("Top 5 hoy: " + ", ".join(f"{meta[i].name} ({r.score:.2f})" for i, r in top.iterrows()))

    if not reason:
        lines.append(f"Sin rebalanceo hoy (el de {month} ya está hecho y el régimen no empeora).")
        lines += ["· " + n for n in notes]
        return finish()
    lines.append(f"REBALANCEO ({reason}):")

    # ---------- Plan con reglas de riesgo ----------
    blocked = recent_loss_sales(ledger.rows(), today)
    defensive = {a.id for a in assets if a.role in ("bond", "cash")}
    plan = build_plan(cash, positions, decision.weights, prices, tickers, cfg["risk"], blocked, defensive)
    pending = {o.get("ticker") for o in broker.pending_orders()} if broker else set()

    for order in plan.orders:
        order.note = decision.reasons.get(order.asset, order.note)
        label = f"{'COMPRA' if order.side == 'BUY' else 'VENTA'} {meta[order.asset].name} " \
                f"~{order.est_value:.0f} € — {order.note}"
        if order.ticker in pending:
            plan.skipped.append(f"{meta[order.asset].name}: ya hay una orden pendiente, no se duplica")
            continue
        if mode == "dry_run":
            ledger.record(order, mode, "dry_run")
            if sim_mode:
                _sim_apply(state, order)
            lines.append("[simulada] " + label)
            continue
        try:
            resp = broker.place_market_order(order)
            ledger.record(order, mode, str(resp.get("status", "sent")).lower(),
                          order_id=str(resp.get("id", "")))
            lines.append("[enviada] " + label)
        except BrokerError as e:
            ledger.record(order, mode, "error", note=str(e)[:200])
            lines.append(f"[ERROR] {label}: {e}")

    if not plan.orders:
        lines.append("Sin órdenes: la cartera ya está dentro de la tolerancia.")
    lines += ["· " + s for s in plan.skipped] + ["· " + n for n in notes]

    if mode != "dry_run" or sim_mode:
        state["last_rebalance"] = month
    return finish(reason)


def main() -> int:
    sec = load_secrets()
    try:
        summary = run()
        notify.telegram(sec.telegram_token, sec.telegram_chat_id, summary)
        notify.heartbeat(sec.healthcheck_url)
        return 0
    except Exception as e:
        msg = f"Bot ETF ERROR: {e}\n\n{traceback.format_exc()[-1500:]}"
        notify.telegram(sec.telegram_token, sec.telegram_chat_id, msg)
        notify.heartbeat(sec.healthcheck_url, failed=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
