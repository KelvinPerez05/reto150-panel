"""Lectura del mercado: ¿alcista, neutral o de riesgo?

Cuatro señales, cada una +1 / 0 / -1:
  tendencia  benchmark sobre su media de 200 y media de 50 > media de 200
  amplitud   % de valores del universo por encima de su media de 200
  VIX        nivel de miedo del mercado
  momentum   rentabilidad de 6 meses del benchmark
Se calcula vectorizado (serie diaria) para poder usarlo igual en el backtest.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

LABELS = ("riesgo", "neutral", "alcista")
ORDER = {"riesgo": 0, "neutral": 1, "alcista": 2}


def regime_frame(bench: pd.Series, equity_closes: pd.DataFrame, vix: pd.Series | None,
                 cfg: dict) -> pd.DataFrame:
    idx = equity_closes.index
    b = bench.reindex(idx).ffill()
    sma200, sma50 = b.rolling(200).mean(), b.rolling(50).mean()
    trend = np.where(b > sma200, np.where(sma50 > sma200, 1, 0), -1)
    trend = pd.Series(trend, index=idx).where(sma200.notna(), 0)

    smas = equity_closes.rolling(200).mean()
    valid = smas.notna()
    breadth = ((equity_closes > smas) & valid).sum(axis=1) / valid.sum(axis=1).replace(0, np.nan)
    breadth_sig = pd.Series(np.select([breadth >= cfg["breadth_bull"], breadth <= cfg["breadth_bear"]],
                                      [1, -1], 0), index=idx).where(breadth.notna(), 0)

    if vix is not None and not vix.dropna().empty:
        v = vix.reindex(idx).ffill()
        vix_sig = pd.Series(np.select([v < cfg["vix_calm"], v > cfg["vix_stress"]], [1, -1], 0),
                            index=idx).where(v.notna(), 0)
    else:
        v = pd.Series(np.nan, index=idx)
        vix_sig = pd.Series(0, index=idx)

    mom6 = b / b.shift(126) - 1
    mom_sig = pd.Series(np.where(mom6 > 0, 1, -1), index=idx).where(mom6.notna(), 0)

    score = trend + breadth_sig + vix_sig + mom_sig
    label = np.where(score >= cfg["bull_min_score"], "alcista",
                     np.where(score <= cfg["bear_max_score"], "riesgo", "neutral"))
    return pd.DataFrame({"trend": trend, "breadth": breadth, "breadth_sig": breadth_sig,
                         "vix": v, "vix_sig": vix_sig, "mom6": mom6, "mom_sig": mom_sig,
                         "score": score, "regime": label}, index=idx)


def describe(row: pd.Series) -> str:
    def sig(x):
        return {1: "+", 0: "=", -1: "−"}.get(int(x), "?")
    vix = "s/d" if pd.isna(row["vix"]) else f"{row['vix']:.1f}"
    breadth = "s/d" if pd.isna(row["breadth"]) else f"{row['breadth']:.0%}"
    mom = "s/d" if pd.isna(row["mom6"]) else f"{row['mom6']:+.1%}"
    return (f"Régimen {row['regime'].upper()} (puntuación {int(row['score']):+d}) · "
            f"tendencia {sig(row['trend'])} · amplitud {breadth} {sig(row['breadth_sig'])} · "
            f"VIX {vix} {sig(row['vix_sig'])} · momentum 6m {mom} {sig(row['mom_sig'])}")
