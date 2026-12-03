"""Carga de configuración, universo y secretos."""
from __future__ import annotations

import csv
import os
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
# El workflow apunta BOT_STATE_DIR a la rama de datos; en local, inversion/state
STATE_DIR = Path(os.getenv("BOT_STATE_DIR") or ROOT / "state")

VALID_MODES = ("dry_run", "demo", "live")


@dataclass
class Secrets:
    t212_key: str | None
    t212_secret: str | None
    telegram_token: str | None
    telegram_chat_id: str | None
    healthcheck_url: str | None
    allow_live: bool


@dataclass(frozen=True)
class Asset:
    id: str          # ticker de Yahoo: identificador único dentro del bot
    name: str
    kind: str        # etf | stock
    region: str
    sector: str
    currency: str    # EUR | USD
    isin: str
    t212_symbol: str
    role: str        # equity | bond | cash


def load_config(path: Path | None = None) -> dict:
    path = path or ROOT / "config.yaml"
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    mode = os.getenv("BOT_MODE") or cfg.get("mode", "dry_run")
    if mode not in VALID_MODES:
        raise ValueError(f"Modo desconocido: {mode}. Usa uno de {VALID_MODES}")
    cfg["mode"] = mode
    return cfg


def load_universe(path: Path | None = None) -> list[Asset]:
    path = path or ROOT / "universe.csv"
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assets = [Asset(id=r["yahoo"].strip(), name=r["name"].strip(), kind=r["kind"].strip(),
                    region=r["region"].strip(), sector=r["sector"].strip(),
                    currency=r["currency"].strip().upper(), isin=r.get("isin", "").strip(),
                    t212_symbol=r.get("t212_symbol", "").strip(), role=r["role"].strip())
              for r in rows if r.get("yahoo", "").strip()]
    ids = [a.id for a in assets]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"Tickers repetidos en universe.csv: {dup}")
    return assets


def load_secrets() -> Secrets:
    def env(name: str) -> str | None:
        value = os.getenv(name, "").strip()
        return value or None

    return Secrets(
        t212_key=env("T212_API_KEY"),
        t212_secret=env("T212_API_SECRET"),
        telegram_token=env("TELEGRAM_TOKEN"),
        telegram_chat_id=env("TELEGRAM_CHAT_ID"),
        healthcheck_url=env("HEALTHCHECK_URL"),
        allow_live=(env("ALLOW_LIVE") or "").lower() == "yes",
    )
