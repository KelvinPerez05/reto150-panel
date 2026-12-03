"""Capa de riesgo: convierte pesos objetivo en órdenes concretas y aplica los límites.

Esta capa manda sobre la estrategia. Nada sale al bróker sin pasar por aquí.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta


@dataclass
class Position:
    asset: str            # id del valor dentro del bot (ticker de Yahoo)
    ticker: str           # ticker de Trading 212
    quantity: float
    available: float      # cantidad disponible para vender
    price: float          # precio actual en EUR
    unrealized: float     # plusvalía/minusvalía latente en EUR

    @property
    def value(self) -> float:
        return self.quantity * self.price


@dataclass
class Order:
    asset: str
    ticker: str
    side: str             # BUY / SELL
    quantity: float       # siempre positiva aquí; el bróker la firma
    est_price: float
    est_pnl: float = 0.0  # plusvalía/minusvalía estimada (solo ventas)
    note: str = ""

    @property
    def est_value(self) -> float:
        return self.quantity * self.est_price


@dataclass
class Plan:
    orders: list[Order] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    halted: bool = False


def floor_qty(qty: float, decimals: int = 3) -> float:
    f = 10 ** decimals
    return math.floor(qty * f) / f


def recent_loss_sales(ledger_rows: list[dict], today: date, days: int = 61) -> set[str]:
    """ISINs vendidos con pérdida en los últimos `days` días (regla de los dos meses)."""
    cutoff = today - timedelta(days=days)
    out = set()
    for row in ledger_rows:
        if row.get("side") != "SELL" or row.get("status") in ("dry_run", "rejected", "error"):
            continue
        try:
            when = date.fromisoformat(row["timestamp"][:10])
            pnl = float(row.get("est_pnl") or 0)
        except (KeyError, ValueError):
            continue
        if when >= cutoff and pnl < 0:
            out.add(row.get("asset") or row.get("asset"))
    return out


def check_drawdown(total_value: float, state: dict, max_dd: float) -> bool:
    """Actualiza el máximo histórico y devuelve True si hay que detener el bot."""
    peak = max(float(state.get("peak_value", 0)), total_value)
    state["peak_value"] = round(peak, 2)
    if state.get("halted"):
        return True
    if peak > 0 and total_value < peak * (1 - max_dd):
        state["halted"] = True
        state["halted_reason"] = (
            f"Drawdown {1 - total_value / peak:.1%} > límite {max_dd:.0%} "
            f"(máximo {peak:.2f}, actual {total_value:.2f})")
        return True
    return False


def build_plan(cash: float, positions: dict[str, Position], weights: dict[str, float],
               prices: dict[str, float], tickers: dict[str, str], risk: dict,
               blocked_buys: set[str] | None = None, uncapped: set[str] | None = None) -> Plan:
    """`uncapped`: valores defensivos (bonos/monetario) que pueden superar el tope por valor."""
    plan = Plan()
    uncapped = uncapped or set()
    blocked_buys = blocked_buys or set()
    total = cash + sum(p.value for p in positions.values())
    if total <= 0:
        plan.skipped.append("Cartera sin valor: nada que hacer")
        return plan

    investable = total * (1 - risk["cash_buffer"])
    tol = risk["rebalance_tolerance"] * total
    min_order = risk["min_order_eur"]
    cap = risk["max_weight_per_asset"]

    capped = {k: (w if k in uncapped else min(w, cap)) for k, w in weights.items()}
    assets = set(capped) | set(positions)

    sells: list[Order] = []
    buys: list[Order] = []
    for asset in sorted(assets):
        pos = positions.get(asset)
        current = pos.value if pos else 0.0
        target = capped.get(asset, 0.0) * investable
        diff = target - current
        price = prices.get(asset) or (pos.price if pos else None)
        ticker = tickers.get(asset) or (pos.ticker if pos else None)
        if not price or not ticker:
            plan.skipped.append(f"{asset}: sin precio o sin ticker de Trading 212")
            continue

        full_exit = target == 0 and pos is not None
        if not full_exit and abs(diff) < tol:
            continue
        if abs(diff) < min_order:
            continue

        if diff < 0:
            qty = pos.available if full_exit else min(floor_qty(-diff / price), pos.available)
            if qty <= 0:
                plan.skipped.append(f"{asset}: nada disponible para vender")
                continue
            pnl = pos.unrealized * qty / pos.quantity if pos.quantity else 0.0
            sells.append(Order(asset, ticker, "SELL", qty, price, round(pnl, 2),
                               "salida total" if full_exit else "reducción"))
        else:
            if asset in blocked_buys:
                if risk.get("two_month_rule", "block") == "block":
                    plan.skipped.append(f"{asset}: compra bloqueada por la regla de los dos meses")
                    continue
                note = "AVISO regla dos meses"
            else:
                note = "compra"
            buys.append(Order(asset, ticker, "BUY", floor_qty(diff / price), price, note=note))

    # Primero ventas, luego compras con el efectivo disponible
    available_cash = cash + sum(o.est_value for o in sells) - total * risk["cash_buffer"]
    for o in buys:
        if o.est_value > available_cash:
            o.quantity = floor_qty(max(available_cash, 0) / o.est_price)
            o.note += " (recortada por falta de liquidez)"
        if o.est_value < min_order or o.quantity <= 0:
            plan.skipped.append(f"{o.asset}: compra demasiado pequeña tras ajustar liquidez")
            continue
        available_cash -= o.est_value
        sells.append(o)

    orders = sells
    if len(orders) > risk["max_orders_per_run"]:
        plan.skipped.append(
            f"Demasiadas órdenes ({len(orders)}); se envían las {risk['max_orders_per_run']} primeras")
        orders = orders[: risk["max_orders_per_run"]]
    plan.orders = orders
    return plan
