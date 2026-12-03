"""El cerebro: lee el mercado, puntúa, elige y explica cada decisión.

decide() es una función pura (datos en -> decisión out): la usan igual el bot en
vivo y el backtest. Así lo que se prueba es exactamente lo que se ejecuta.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from .config import Asset
from .features import compute_features
from .regime import describe, regime_frame


@dataclass
class Decision:
    regime: str
    regime_text: str
    exposure: float
    weights: dict[str, float]                       # id -> peso objetivo (resto = liquidez)
    reasons: dict[str, str] = field(default_factory=dict)
    ranking: pd.DataFrame | None = None
    excluded: dict[str, str] = field(default_factory=dict)
    signals: dict = field(default_factory=dict)


def _rank(s: pd.Series, ascending: bool = True) -> pd.Series:
    """Percentil 0..1 dentro de los candidatos (NaN -> 0,5 neutro)."""
    r = s.rank(pct=True, ascending=ascending)
    return r.fillna(0.5)


def _fundamental_score(ids: list[str], fundamentals: dict[str, dict]) -> pd.Series:
    if not ids or not fundamentals:
        return pd.Series(np.nan, index=ids, dtype=float)
    f = pd.DataFrame({i: fundamentals.get(i, {}) for i in ids}).T.reindex(ids)
    parts = []
    if "returnOnEquity" in f:
        parts.append(_rank(pd.to_numeric(f["returnOnEquity"], errors="coerce")))
    if "profitMargins" in f:
        parts.append(_rank(pd.to_numeric(f["profitMargins"], errors="coerce")))
    if "debtToEquity" in f:
        parts.append(_rank(pd.to_numeric(f["debtToEquity"], errors="coerce"), ascending=False))
    if "forwardPE" in f:
        pe = pd.to_numeric(f["forwardPE"], errors="coerce").where(lambda x: x > 0)
        parts.append(_rank(pe, ascending=False))
    if not parts:
        return pd.Series(np.nan, index=ids, dtype=float)
    has_any = f.apply(lambda r: any(pd.notna(pd.to_numeric(r.get(k), errors="coerce"))
                                    for k in ("returnOnEquity", "profitMargins", "debtToEquity", "forwardPE")), axis=1)
    return pd.concat(parts, axis=1).mean(axis=1).where(has_any)


def _cap_weights(raw: pd.Series, caps: pd.Series, total: float) -> pd.Series:
    """Reparte `total` en proporción a `raw` respetando el tope de cada valor."""
    w = raw / raw.sum() * total
    for _ in range(20):
        over = w > caps + 1e-12
        if not over.any():
            break
        excess = (w[over] - caps[over]).sum()
        w[over] = caps[over]
        free = ~over & (w < caps - 1e-12)
        if not free.any():
            break
        w[free] += excess * raw[free] / raw[free].sum()
    return w


def decide(closes_eur: pd.DataFrame, volumes: pd.DataFrame | None, assets: list[Asset],
           cfg: dict, benchmark_id: str, vix: pd.Series | None = None,
           fundamentals: dict | None = None, holdings: set[str] | None = None,
           tradable: set[str] | None = None, today: date | None = None) -> Decision:
    holdings = holdings or set()
    fundamentals = fundamentals or {}
    today = today or closes_eur.index[-1].date()
    meta = {a.id: a for a in assets}
    sc, pf = cfg["scoring"], cfg["portfolio"]

    # ---------- 1) Régimen ----------
    eq_ids = [a.id for a in assets if a.role == "equity" and a.id in closes_eur]
    bench = closes_eur[benchmark_id] if benchmark_id in closes_eur else closes_eur[eq_ids].mean(axis=1)
    reg = regime_frame(bench, closes_eur[eq_ids], vix, cfg["regime"]).iloc[-1]
    regime = str(reg["regime"])
    exposure = float(cfg["regime"]["exposure"][regime])

    # ---------- 2) Indicadores y filtros ----------
    feats = compute_features(closes_eur[[c for c in closes_eur.columns if c in meta]], volumes, bench)
    excluded: dict[str, str] = {}
    eligible = []
    last_day = pd.Timestamp(today)
    for aid in eq_ids:
        f = feats.loc[aid] if aid in feats.index else None
        a = meta[aid]
        if f is None or f.get("hist", 0) < sc["min_history_days"] or pd.isna(f.get("mom_12_1")):
            excluded[aid] = "histórico insuficiente"
        elif (last_day - f["last_date"]).days > sc["max_stale_days"]:
            excluded[aid] = "datos sin actualizar"
        elif tradable is not None and aid not in tradable:
            excluded[aid] = "no disponible en Trading 212"
        elif volumes is not None and pd.notna(f.get("turnover_eur")) and \
                f["turnover_eur"] < sc["min_turnover_eur"][a.kind]:
            excluded[aid] = "poca liquidez"
        elif sc.get("require_uptrend", True) and not f["above200"]:
            excluded[aid] = "por debajo de su media de 200 sesiones"
        else:
            ed = (fundamentals.get(aid) or {}).get("earnings_date")
            if aid not in holdings and ed:
                try:
                    days = (date.fromisoformat(str(ed)[:10]) - today).days
                    if 0 <= days <= sc["earnings_blackout_days"]:
                        excluded[aid] = f"presenta resultados en {days} días"
                        continue
                except ValueError:
                    pass
            eligible.append(aid)

    # ---------- 3) Puntuación ----------
    ranking = pd.DataFrame(index=eligible)
    if eligible:
        F = feats.loc[eligible]
        w = sc["weights"]
        trend_q = 0.5 * _rank(F["dist200"]) + 0.5 * _rank(F["slope200"])
        price = (w["mom_12_1"] * _rank(F["mom_12_1"]) + w["mom_6"] * _rank(F["mom_6"])
                 + w["rel_strength"] * _rank(F["rel_strength"]) + w["trend_quality"] * trend_q
                 + w["low_vol"] * _rank(F["vol_63"], ascending=False)
                 + w["low_drawdown"] * _rank(F["dd_126"]))
        stocks = [i for i in eligible if meta[i].kind == "stock"]
        fund = _fundamental_score(stocks, fundamentals).reindex(eligible)
        fw = sc["fundamental_weight"]
        score = price.where(fund.isna(), (1 - fw) * price + fw * fund)
        usd = pd.Series([meta[i].currency == "USD" for i in eligible], index=eligible)
        score = score - usd * pf["usd_score_penalty"]
        ranking = F[["mom_12_1", "mom_6", "rel_strength", "vol_63", "dd_126"]].copy()
        ranking["fund"] = fund
        ranking["score"] = score
        ranking = ranking.sort_values("score", ascending=False)
        ranking["rank"] = range(1, len(ranking) + 1)

    # ---------- 4) Selección con freno de rotación, sectores y correlación ----------
    n = pf["n_positions"]
    keep_limit = math.ceil(n * pf["keep_rank_multiple"])
    ordered = list(ranking.index)
    kept = [i for i in ordered[:keep_limit] if i in holdings]
    candidates = kept + [i for i in ordered if i not in kept]
    rets = closes_eur.pct_change().iloc[-126:]
    selected: list[str] = []
    sector_count: dict[str, int] = {}
    skip_reason: dict[str, str] = {}
    for c in candidates:
        if len(selected) >= n:
            break
        sector = meta[c].sector
        if sector_count.get(sector, 0) >= pf["max_per_sector"]:
            skip_reason[c] = f"sector {sector} ya completo"
            continue
        if selected:
            corr = rets[selected].corrwith(rets[c]).max()
            if pd.notna(corr) and corr > pf["max_correlation"]:
                twin = rets[selected].corrwith(rets[c]).idxmax()
                skip_reason[c] = f"se mueve casi igual que {meta[twin].name} (correlación {corr:.2f})"
                continue
        selected.append(c)
        sector_count[sector] = sector_count.get(sector, 0) + 1

    # ---------- 5) Pesos ----------
    weights: dict[str, float] = {}
    reasons: dict[str, str] = {}
    if selected:
        vol = feats.loc[selected, "vol_63"].astype(float).clip(lower=0.05)
        raw = ranking.loc[selected, "score"].clip(lower=0.01) / vol
        caps = pd.Series([pf["max_weight_stock"] if meta[i].kind == "stock" else pf["max_weight_etf"]
                          for i in selected], index=selected)
        cw = _cap_weights(raw, caps, exposure)
        weights.update({k: float(v) for k, v in cw.items() if v > 0})
        for i in selected:
            r = ranking.loc[i]
            fund_txt = "" if pd.isna(r["fund"]) else f"; calidad/valoración p{r['fund']*100:.0f}"
            reasons[i] = (f"nota {r['score']:.2f} (puesto {int(r['rank'])}/{len(ranking)}); "
                          f"momentum 12m {r['mom_12_1']:+.0%}, 6m {r['mom_6']:+.0%}; "
                          f"volatilidad {r['vol_63']:.0%}{fund_txt}; {meta[i].sector}"
                          + (" · se mantiene (sigue en el top)" if i in kept else ""))

    # ---------- 6) Parte defensiva ----------
    defensive = max(0.0, 1.0 - sum(weights.values()))
    if defensive > 0.01:
        bond = next((a for a in assets if a.role == "bond" and a.id in feats.index
                     and feats.loc[a.id].get("above200") == True  # noqa: E712
                     and (tradable is None or a.id in tradable)), None)
        cash = next((a for a in assets if a.role == "cash" and a.id in closes_eur
                     and (tradable is None or a.id in tradable)), None)
        target = bond or cash
        if target:
            weights[target.id] = weights.get(target.id, 0) + defensive
            why = "bonos en tendencia alcista" if target is bond else "monetario (los bonos no están en tendencia)"
            short = defensive - (1 - exposure) > 0.02
            extra = (f" (incluye {defensive - (1 - exposure):.0%} que no se invierte en bolsa porque "
                     f"solo {len(selected)} valores pasan los filtros o topan en su límite)") if short else ""
            reasons[target.id] = f"parte defensiva {defensive:.0%} por régimen {regime}: {why}{extra}"

    # ---------- 7) Por qué se vende lo que había ----------
    for h in holdings:
        if h in weights:
            continue
        if h in excluded:
            reasons[h] = f"fuera: {excluded[h]}"
        elif h in skip_reason:
            reasons[h] = f"fuera: {skip_reason[h]}"
        elif h in ranking.index:
            reasons[h] = f"fuera: cayó al puesto {int(ranking.loc[h, 'rank'])} (se mantiene hasta el {keep_limit})"
        else:
            reasons[h] = "fuera: ya no está en el universo de candidatos"

    return Decision(regime=regime, regime_text=describe(reg), exposure=exposure,
                    weights=weights, reasons=reasons, ranking=ranking, excluded=excluded,
                    signals=reg.to_dict())
