"""Cliente mínimo de la API pública de Trading 212 (v0, beta).

Puntos importantes de la API:
  - Autenticación Basic con API Key + API Secret.
  - Las órdenes van en la divisa principal de la cuenta (usa una cuenta en EUR).
  - Venta = cantidad negativa.
  - El envío de órdenes NO es idempotente: si se reintenta, puede duplicarse.
    Por eso aquí nunca se reintenta un POST y antes de enviar se comprueba
    que no haya otra orden pendiente para el mismo ticker.
"""
from __future__ import annotations

import base64
import time

import requests

from .risk import Order, Position

URLS = {
    "demo": "https://demo.trading212.com/api/v0",
    "live": "https://live.trading212.com/api/v0",
}


class BrokerError(RuntimeError):
    pass


class Trading212:
    def __init__(self, api_key: str, api_secret: str, env: str = "demo", timeout: int = 30):
        if env not in URLS:
            raise ValueError("env debe ser 'demo' o 'live'")
        token = base64.b64encode(f"{api_key}:{api_secret}".encode()).decode()
        self.base = URLS[env]
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Basic {token}",
                                     "Content-Type": "application/json"})

    # -- lecturas (se pueden reintentar sin riesgo) --
    def _get(self, path: str, retries: int = 3):
        for attempt in range(retries):
            resp = self.session.get(self.base + path, timeout=self.timeout)
            if resp.status_code == 429 and attempt < retries - 1:
                time.sleep(6 * (attempt + 1))
                continue
            if not resp.ok:
                raise BrokerError(f"GET {path} -> {resp.status_code}: {resp.text[:300]}")
            return resp.json()
        raise BrokerError(f"GET {path}: límite de peticiones")

    def account_summary(self) -> dict:
        return self._get("/equity/account/summary")

    def cash_available(self) -> tuple[float, str]:
        s = self.account_summary()
        return float(s["cash"]["availableToTrade"]), s.get("currency", "?")

    def positions(self) -> list[dict]:
        return self._get("/equity/positions")

    def pending_orders(self) -> list[dict]:
        return self._get("/equity/orders")

    def instruments(self) -> list[dict]:
        return self._get("/equity/metadata/instruments")

    # -- helpers --
    def resolve_assets(self, assets, currency_default: str = "EUR") -> tuple[dict[str, str], dict[str, str]]:
        """Asigna a cada valor del universo su ticker de Trading 212.

        Orden de búsqueda: ISIN + divisa -> símbolo + divisa. Si hay varias
        coincidencias para el mismo símbolo y divisa, no adivina: lo descarta y
        pide añadir el ISIN en universe.csv.
        Devuelve (id -> ticker, id -> motivo de descarte).
        """
        insts = self.instruments()
        by_isin: dict[tuple, list] = {}
        by_sym: dict[tuple, list] = {}
        for inst in insts:
            cur = inst.get("currencyCode")
            if inst.get("isin"):
                by_isin.setdefault((inst["isin"], cur), []).append(inst)
            if inst.get("shortName"):
                by_sym.setdefault((inst["shortName"].upper(), cur), []).append(inst)
        found, missing = {}, {}
        for a in assets:
            cur = a.currency or currency_default
            if a.isin and (a.isin, cur) in by_isin:
                found[a.id] = by_isin[(a.isin, cur)][0]["ticker"]
                continue
            sym = (a.t212_symbol or a.id.split(".")[0]).upper()
            hits = by_sym.get((sym, cur), [])
            if len(hits) == 1:
                found[a.id] = hits[0]["ticker"]
            elif len(hits) > 1:
                missing[a.id] = f"símbolo {sym} ambiguo en Trading 212: añade el ISIN"
            else:
                missing[a.id] = "no encontrado en Trading 212"
        return found, missing

    def portfolio(self) -> dict[str, Position]:
        """Posiciones por ticker de Trading 212, con valores en la divisa de la cuenta."""
        out = {}
        for p in self.positions():
            inst = p.get("instrument", {})
            ticker = inst.get("ticker")
            qty = float(p.get("quantity") or 0)
            if not ticker or qty <= 0:
                continue
            wallet = p.get("walletImpact") or {}
            value = float(wallet.get("currentValue") or qty * float(p["currentPrice"]))
            out[ticker] = Position(
                asset=ticker, ticker=ticker, quantity=qty,
                available=float(p.get("quantityAvailableForTrading", qty)),
                price=value / qty,
                unrealized=float(wallet.get("unrealizedProfitLoss") or 0.0))
        return out

    # -- escritura (UNA sola vez, sin reintentos) --
    def place_market_order(self, order: Order) -> dict:
        qty = order.quantity if order.side == "BUY" else -order.quantity
        body = {"ticker": order.ticker, "quantity": qty, "extendedHours": False}
        resp = self.session.post(self.base + "/equity/orders/market", json=body,
                                 timeout=self.timeout)
        if not resp.ok:
            raise BrokerError(f"Orden {order.side} {order.ticker} rechazada -> "
                              f"{resp.status_code}: {resp.text[:300]}")
        return resp.json()
