"""Datos de mercado gratuitos desde Yahoo Finance (librería yfinance, no oficial).

- Precios y volúmenes diarios de todo el universo + VIX + EUR/USD en una sola descarga.
- Fundamentales y fecha de resultados de las acciones, con caché semanal en state/
  para no saturar a Yahoo (son una llamada por acción).
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd


class DataError(RuntimeError):
    pass


def fetch_market(tickers: list[str], years: int = 2) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Devuelve (cierres ajustados, volúmenes), una columna por ticker."""
    import yfinance as yf

    df = yf.download(sorted(set(tickers)), period=f"{years}y", interval="1d",
                     auto_adjust=True, progress=False, threads=True, group_by="column")
    if df is None or df.empty:
        raise DataError("Yahoo no devolvió datos")
    closes = df["Close"].sort_index()
    volumes = df["Volume"].sort_index() if "Volume" in df else pd.DataFrame(index=closes.index)
    return closes, volumes


FUND_FIELDS = ("returnOnEquity", "profitMargins", "debtToEquity", "forwardPE")


def _earnings_date(t) -> str | None:
    try:
        cal = t.calendar
        dates = cal.get("Earnings Date") if isinstance(cal, dict) else None
        if dates:
            d = dates[0]
            return d.isoformat() if hasattr(d, "isoformat") else str(d)
    except Exception:
        pass
    return None


def fetch_fundamentals(stock_ids: list[str], cache_path: Path,
                       max_age_days: int = 7, pause_s: float = 0.5) -> dict[str, dict]:
    """Fundamentales básicos por acción. Si Yahoo falla, se trabaja sin ellos."""
    cache: dict = {}
    if cache_path.exists():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
    fetched_at = cache.get("_fetched_at")
    fresh = fetched_at and (date.today() - date.fromisoformat(fetched_at[:10])).days < max_age_days
    if fresh and all(s in cache.get("data", {}) for s in stock_ids):
        return cache["data"]

    import yfinance as yf

    data = cache.get("data", {})
    for sid in stock_ids:
        try:
            t = yf.Ticker(sid)
            info = t.info or {}
            data[sid] = {k: info.get(k) for k in FUND_FIELDS}
            data[sid]["earnings_date"] = _earnings_date(t)
        except Exception as e:  # una acción sin datos no debe parar el bot
            data.setdefault(sid, {})["error"] = str(e)[:100]
        time.sleep(pause_s)
    cache = {"_fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "data": data}
    cache_path.write_text(json.dumps(cache, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    return data
