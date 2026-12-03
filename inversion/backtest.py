"""Backtest del cerebro completo (régimen + puntuación + cartera), con costes.

    python backtest.py                 # descarga ~15 años de Yahoo
    python backtest.py --years 10 --cost-bps 15

Usa exactamente la misma función decide() que el bot en vivo, sin fundamentales
(Yahoo no da su histórico). Simula rebalanceo mensual y reducción de riesgo
cuando empeora el régimen. Compara con comprar y mantener el benchmark.

LIMITACIONES (importante):
  - Sesgo de supervivencia: el universo es la lista de HOY, llena de empresas que
    salieron bien. El resultado de las acciones estará inflado.
  - No modela impuestos ni el deslizamiento real de una orden a mercado.
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from bot.brain import decide
from bot.config import ROOT, load_config, load_universe
from bot.features import to_eur
from bot.regime import ORDER, regime_frame


def simulate(closes_eur: pd.DataFrame, volumes: pd.DataFrame | None, assets, cfg: dict,
             benchmark: str, vix: pd.Series | None = None, cost_bps: float = 10.0,
             fx_bps: float = 15.0, warmup: int = 273) -> tuple[pd.Series, pd.DataFrame]:
    meta = {a.id: a for a in assets}
    cols = list(closes_eur.columns)
    rets = closes_eur.pct_change().fillna(0.0)
    eq_ids = [a.id for a in assets if a.role == "equity" and a.id in closes_eur]
    bench = closes_eur[benchmark] if benchmark in closes_eur else closes_eur[eq_ids].mean(axis=1)
    reg = regime_frame(bench, closes_eur[eq_ids], vix, cfg["regime"])["regime"]

    idx = closes_eur.index
    month_start = pd.Series(idx.month, index=idx).diff().fillna(1).ne(0)
    cost = pd.Series([cost_bps + (fx_bps if meta[c].currency == "USD" else 0) for c in cols], index=cols)

    w = pd.Series(0.0, index=cols)
    equity, dates, log = [1.0], [idx[warmup]], []
    last_regime = None
    for i in range(warmup + 1, len(idx)):
        prev, day = idx[i - 1], idx[i]
        downgrade = last_regime and ORDER[reg[prev]] < ORDER[last_regime]
        if month_start.iloc[i - 1] or downgrade:
            hist = closes_eur.loc[:prev]
            d = decide(hist, volumes.loc[:prev] if volumes is not None else None, assets, cfg,
                       benchmark, vix=vix.loc[:prev] if vix is not None else None,
                       holdings={k for k, v in w.items() if v > 0}, today=prev.date())
            new_w = pd.Series(d.weights, dtype=float).reindex(cols).fillna(0.0)
            delta = (new_w - w).abs()
            equity[-1] *= 1 - float((delta * cost).sum()) / 10_000
            log.append({"fecha": prev.date(), "régimen": d.regime, "rotación": delta.sum() / 2,
                        "posiciones": int((new_w > 0).sum())})
            w = new_w
        last_regime = reg[prev]
        r = float((w * rets.loc[day]).sum())
        equity.append(equity[-1] * (1 + r))
        dates.append(day)
        grown = w * (1 + rets.loc[day])
        total = 1 - w.sum() + grown.sum()
        w = grown / total if total > 0 else w
    return pd.Series(equity, index=dates), pd.DataFrame(log)


def stats(eq: pd.Series) -> dict:
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    daily = eq.pct_change().dropna()
    vol = daily.std() * np.sqrt(252)
    return {"CAGR": eq.iloc[-1] ** (1 / years) - 1 if years > 0 else np.nan,
            "Volatilidad": vol,
            "Máx. drawdown": (eq / eq.cummax() - 1).min(),
            "Sharpe (rf=0)": daily.mean() * 252 / vol if vol > 0 else np.nan,
            "Años": years}


def main() -> None:
    from bot.data import fetch_market

    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=int, default=15)
    ap.add_argument("--cost-bps", type=float, default=10.0, help="spread+deslizamiento por operación (pb)")
    args = ap.parse_args()

    cfg = load_config()
    assets = load_universe(ROOT / cfg.get("universe_file", "universe.csv"))
    mk = cfg["market"]
    closes, volumes = fetch_market([a.id for a in assets] + [mk["benchmark"], mk["vix"], mk["eurusd"]],
                                   years=args.years)
    vix = closes.pop(mk["vix"]) if mk["vix"] in closes else None
    eurusd = closes.pop(mk["eurusd"])
    closes_eur = to_eur(closes, {a.id: a.currency for a in assets}, eurusd)
    closes_eur = closes_eur[closes_eur[mk["benchmark"]].notna()].ffill(limit=5)

    eq, log = simulate(closes_eur, volumes, assets, cfg, mk["benchmark"], vix, args.cost_bps)
    bench = closes_eur[mk["benchmark"]].loc[eq.index[0]:]
    bench = bench / bench.iloc[0]

    table = pd.DataFrame({"Bot": stats(eq), "Benchmark (MSCI World)": stats(bench)})
    print(f"Periodo: {eq.index[0].date()} -> {eq.index[-1].date()}")
    print(table.to_string(float_format=lambda x: f"{x:,.3f}"))
    print(f"\nRebalanceos: {len(log)} · rotación media por rebalanceo: {log['rotación'].mean():.0%}")
    print("Meses por régimen:", log["régimen"].value_counts().to_dict())
    print("\nAVISO: sesgo de supervivencia en las acciones (universo de hoy). Sin impuestos.")


if __name__ == "__main__":
    main()
