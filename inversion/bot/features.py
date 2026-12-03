"""Indicadores por valor, calculados sobre precios en EUR."""
from __future__ import annotations

import numpy as np
import pandas as pd


def to_eur(closes: pd.DataFrame, currencies: dict[str, str], eurusd: pd.Series | None) -> pd.DataFrame:
    """Pasa a euros las columnas que cotizan en USD (EURUSD = dólares por euro)."""
    out = closes.copy()
    usd = [c for c in out.columns if currencies.get(c) == "USD"]
    if usd:
        if eurusd is None or eurusd.dropna().empty:
            raise ValueError("Faltan datos de EUR/USD para convertir acciones en dólares")
        fx = eurusd.reindex(out.index).ffill().bfill()
        out[usd] = out[usd].div(fx, axis=0)
    return out


def compute_features(closes_eur: pd.DataFrame, volumes: pd.DataFrame | None,
                     benchmark: pd.Series) -> pd.DataFrame:
    """Una fila por valor con todo lo que usa la puntuación."""
    rows = {}
    bench = benchmark.dropna()
    bench_mom6 = bench.iloc[-1] / bench.iloc[-127] - 1 if len(bench) > 127 else np.nan
    for col in closes_eur.columns:
        s = closes_eur[col].dropna()
        n = len(s)
        r = {"hist": n, "last_date": s.index[-1] if n else pd.NaT}
        if n >= 253:
            last = s.iloc[-1]
            sma200 = s.iloc[-200:].mean()
            sma200_prev = s.iloc[-220:-20].mean()
            rets = s.pct_change().dropna()
            r.update({
                "close": last,
                "sma200": sma200,
                "above200": bool(last > sma200),
                "dist200": last / sma200 - 1,
                "slope200": sma200 / sma200_prev - 1,
                "mom_12_1": s.iloc[-22] / s.iloc[-253] - 1,
                "mom_6": last / s.iloc[-127] - 1,
                "vol_63": rets.iloc[-63:].std() * np.sqrt(252),
                "dd_126": (s.iloc[-126:] / s.iloc[-126:].cummax() - 1).min(),
            })
            r["rel_strength"] = r["mom_6"] - bench_mom6
            if volumes is not None and col in volumes:
                v = volumes[col].reindex(s.index).fillna(0)
                r["turnover_eur"] = float((s * v).iloc[-20:].mean())
        rows[col] = r
    return pd.DataFrame.from_dict(rows, orient="index")
