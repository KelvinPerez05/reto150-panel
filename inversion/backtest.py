"""Backtest del bot con aportaciones mensuales, frente a alternativas sencillas.

    python backtest.py                         # ~15 años, 300 € + 50 €/mes
    python backtest.py --years 10 --initial 300 --monthly 50 --json backtest.json

Variantes que se comparan (todas con el mismo dinero y los mismos costes):
  1. Bot completo         régimen + puntuación sobre ETFs y acciones (lo que corre en vivo)
  2. Bot solo ETFs        igual, sin acciones (casi sin sesgo de supervivencia)
  3. Solo régimen         MSCI World cuando el mercado está bien; bonos/monetario cuando no
  4. MSCI World mensual   comprar el ETF cada mes y no tocarlo (la alternativa "sin bot")

Usa exactamente la función decide() del bot en vivo (sin fundamentales: Yahoo no
da su histórico). Rebalanceo mensual + reducción si empeora el régimen.

LIMITACIONES (importante):
  - Sesgo de supervivencia: la lista de acciones es la de HOY (empresas a las que
    les fue bien). La variante 1 sale inflada; la 2 es más fiable.
  - No modela impuestos. Por eso se informa de las ventas: cada una es un hecho
    imponible en España, y comprar y mantener (variante 4) no tributa hasta el final.
  - Muchos ETFs tienen pocos años de historia; al principio hay menos candidatos.
"""
from __future__ import annotations

import argparse
import json
from datetime import date

import numpy as np
import pandas as pd

from bot.brain import decide
from bot.config import ROOT, load_config, load_universe
from bot.features import to_eur
from bot.regime import ORDER, regime_frame


def _xirr(flows: list[tuple[pd.Timestamp, float]]) -> float:
    """TIR anual de una serie de flujos (negativo = aportación, positivo = valor final)."""
    t0 = flows[0][0]
    yrs = np.array([(d - t0).days / 365.25 for d, _ in flows])
    amt = np.array([a for _, a in flows])

    def npv(r):
        return float((amt / (1 + r) ** yrs).sum())
    lo, hi = -0.95, 3.0
    if npv(lo) * npv(hi) > 0:
        return float("nan")
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def simulate(closes_eur: pd.DataFrame, weight_fn, start: int, cost_bps: pd.Series,
             initial: float = 300.0, monthly: float = 50.0,
             regime: pd.Series | None = None) -> dict:
    """Motor común: valor en euros, aportación cada inicio de mes, costes por lo operado.

    weight_fn(fecha_decision, pesos_actuales) -> dict de pesos objetivo.
    Si se pasa `regime`, también rebalancea entre medias cuando el régimen empeora.
    """
    cols = list(closes_eur.columns)
    rets = closes_eur.pct_change().fillna(0.0)
    idx = closes_eur.index
    month_start = pd.Series(idx.month, index=idx).diff().fillna(1).ne(0)

    w = pd.Series(0.0, index=cols)
    value = initial
    contributed = initial
    flows = [(idx[start], -initial)]
    tw_index = 1.0                       # índice que no se ve afectado por las aportaciones
    rows = []
    sells = trades = 0
    traded = 0.0
    last_reg = None
    first = True
    for i in range(start + 1, len(idx)):
        prev, day = idx[i - 1], idx[i]
        down = regime is not None and last_reg is not None and ORDER[regime[prev]] < ORDER[last_reg]
        if first or month_start.iloc[i - 1] or down:
            if not first and month_start.iloc[i - 1] and monthly:
                w = w * value / (value + monthly)          # la aportación entra como liquidez
                value += monthly
                contributed += monthly
                flows.append((prev, -monthly))
            new_w = pd.Series(weight_fn(prev, {k for k, v in w.items() if v > 1e-9}),
                              dtype=float).reindex(cols).fillna(0.0)
            delta = new_w - w
            moved = delta.abs() * value
            moved = moved[moved >= 1.0]                     # ignora restos de menos de 1 €
            value -= float((moved * cost_bps.reindex(moved.index)).sum()) / 10_000
            sells += int((delta[moved.index] < 0).sum())
            trades += len(moved)
            traded += float(moved.sum())
            w = new_w
            first = False
        if regime is not None:
            last_reg = regime[prev]
        r = float((w * rets.loc[day]).sum())
        value *= 1 + r
        tw_index *= 1 + r
        rows.append((day, value, contributed, tw_index))
        grown = w * (1 + rets.loc[day])
        tot = 1 - w.sum() + grown.sum()
        w = grown / tot if tot > 0 else w
    df = pd.DataFrame(rows, columns=["fecha", "valor", "aportado", "indice"]).set_index("fecha")
    flows.append((df.index[-1], float(df["valor"].iloc[-1])))
    return {"serie": df, "flows": flows, "ventas": sells, "operaciones": trades, "operado": traded}


def summarize(res: dict) -> dict:
    df = res["serie"]
    years = (df.index[-1] - df.index[0]).days / 365.25
    idx = df["indice"]
    daily = idx.pct_change().dropna()
    vol = daily.std() * np.sqrt(252)
    final, aport = float(df["valor"].iloc[-1]), float(df["aportado"].iloc[-1])
    return {
        "valor_final": round(final, 2),
        "aportado": round(aport, 2),
        "ganancia": round(final - aport, 2),
        "tir_anual": round(_xirr(res["flows"]), 4),
        "cagr_estrategia": round(idx.iloc[-1] ** (1 / years) - 1, 4) if years > 0 else None,
        "volatilidad": round(vol, 4),
        "max_caida": round(float((idx / idx.cummax() - 1).min()), 4),
        "sharpe": round(daily.mean() * 252 / vol, 2) if vol > 0 else None,
        "peor_año": round(float(idx.resample("YE").last().pct_change().min()), 4) if years > 2 else None,
        "ventas": res["ventas"],
        "ventas_por_año": round(res["ventas"] / years, 1) if years else None,
        "años": round(years, 1),
    }


def run_all(closes_eur, volumes, vix, assets, cfg, benchmark, initial, monthly, cost_bps_base, fx_bps):
    meta = {a.id: a for a in assets}
    cols = list(closes_eur.columns)
    cost = pd.Series([cost_bps_base + (fx_bps if meta.get(c) and meta[c].currency == "USD" else 0)
                      for c in cols], index=cols)
    eq_ids = [a.id for a in assets if a.role == "equity" and a.id in closes_eur]
    reg = regime_frame(closes_eur[benchmark], closes_eur[eq_ids], vix, cfg["regime"])
    start = max(int(np.argmax(closes_eur[benchmark].notna().values)) + 273, 273)

    def bot_fn(universe):
        def fn(day, holdings):
            d = decide(closes_eur.loc[:day], volumes.loc[:day] if volumes is not None else None,
                       universe, cfg, benchmark, vix=vix.loc[:day] if vix is not None else None,
                       holdings=holdings, today=day.date())
            return d.weights
        return fn

    etfs = [a for a in assets if a.kind == "etf"]
    bond = next(a.id for a in assets if a.role == "bond")
    cash = next(a.id for a in assets if a.role == "cash")

    def regime_only(day, holdings):
        r = reg.loc[day]
        e = cfg["regime"]["exposure"][r["regime"]]
        b = closes_eur[bond].loc[:day].dropna()
        defensive = bond if len(b) > 200 and b.iloc[-1] > b.iloc[-200:].mean() else cash
        return {benchmark: e, defensive: 1 - e}

    def dca(day, holdings):
        return {benchmark: 1.0}

    variants = {
        "Bot completo (ETFs + acciones)": (bot_fn(assets), reg["regime"]),
        "Bot solo ETFs": (bot_fn(etfs), reg["regime"]),
        "Solo régimen (MSCI World / defensivo)": (regime_only, reg["regime"]),
        "MSCI World cada mes (sin bot)": (dca, None),
    }
    out = {}
    for name, (fn, r) in variants.items():
        res = simulate(closes_eur, fn, start, cost, initial, monthly, r)
        out[name] = {"resumen": summarize(res),
                     "curva": [[d.date().isoformat(), round(v, 2), round(a, 2)]
                               for d, v, a in res["serie"][["valor", "aportado"]].resample("ME").last()
                               .itertuples()]}
    meses = reg.iloc[start:]["regime"].value_counts(normalize=True).round(3).to_dict()
    return out, meses, closes_eur.index[start].date()


def to_markdown(out: dict, meses: dict, start: date, initial: float, monthly: float) -> str:
    names = list(out)
    fmt = {
        "valor_final": ("Valor final", lambda v: f"{v:,.0f} €"),
        "aportado": ("Aportado", lambda v: f"{v:,.0f} €"),
        "ganancia": ("Ganancia", lambda v: f"{v:+,.0f} €"),
        "tir_anual": ("Rentabilidad anual (TIR)", lambda v: f"{v:+.1%}"),
        "max_caida": ("Peor caída", lambda v: f"{v:.0%}"),
        "peor_año": ("Peor año", lambda v: "—" if v is None else f"{v:+.0%}"),
        "volatilidad": ("Volatilidad", lambda v: f"{v:.0%}"),
        "sharpe": ("Sharpe", lambda v: "—" if v is None else f"{v:.2f}"),
        "ventas_por_año": ("Ventas al año (tributan)", lambda v: f"{v:.0f}"),
    }
    lines = [f"Desde {start} · {initial:.0f} € iniciales + {monthly:.0f} €/mes · costes incluidos, sin impuestos", "",
             "| | " + " | ".join(names) + " |", "|---|" + "---|" * len(names)]
    for k, (label, f) in fmt.items():
        lines.append(f"| {label} | " + " | ".join(f(out[n]["resumen"][k]) for n in names) + " |")
    lines += ["", "Tiempo en cada régimen: " + ", ".join(f"{k} {v:.0%}" for k, v in meses.items()),
              "", "Aviso: la variante con acciones tiene sesgo de supervivencia (lista de hoy)."]
    return "\n".join(lines)


def main() -> None:
    from bot.data import fetch_market

    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=int, default=15)
    ap.add_argument("--initial", type=float, default=None)
    ap.add_argument("--monthly", type=float, default=None)
    ap.add_argument("--cost-bps", type=float, default=10.0, help="spread+deslizamiento por operación (pb)")
    ap.add_argument("--fx-bps", type=float, default=15.0, help="cambio de divisa en USD (pb)")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    cfg = load_config()
    initial = args.initial if args.initial is not None else float(cfg.get("dry_run_cash", 300))
    monthly = args.monthly if args.monthly is not None else float(cfg.get("aportacion_mensual", 50))
    assets = load_universe(ROOT / cfg.get("universe_file", "universe.csv"))
    mk = cfg["market"]
    closes, volumes = fetch_market([a.id for a in assets] + [mk["benchmark"], mk["vix"], mk["eurusd"]],
                                   years=args.years)
    vix = closes.pop(mk["vix"]) if mk["vix"] in closes else None
    eurusd = closes.pop(mk["eurusd"])
    closes_eur = to_eur(closes, {a.id: a.currency for a in assets}, eurusd)
    closes_eur = closes_eur[closes_eur[mk["benchmark"]].notna()].ffill(limit=5)
    if vix is not None:
        vix = vix.reindex(closes_eur.index).ffill()

    out, meses, start = run_all(closes_eur, volumes.reindex(closes_eur.index), vix, assets, cfg,
                                mk["benchmark"], initial, monthly, args.cost_bps, args.fx_bps)
    md = to_markdown(out, meses, start, initial, monthly)
    print(md)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"generado": pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"),
                       "desde": start.isoformat(), "inicial": initial, "mensual": monthly,
                       "variantes": out, "regimen": meses, "markdown": md}, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
