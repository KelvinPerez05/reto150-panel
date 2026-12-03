"""Registro de operaciones (CSV) y estado persistente (JSON) dentro del repositorio.

GitHub Actions borra la máquina en cada ejecución, así que el workflow vuelve a
guardar (commit) la carpeta state/ al terminar. Así el historial no se pierde.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

from .config import STATE_DIR
from .risk import Order

FIELDS = ["timestamp", "mode", "asset", "ticker", "side", "quantity", "est_price",
          "est_value", "est_pnl", "order_id", "status", "note"]


class Ledger:
    def __init__(self, state_dir: Path | None = None):
        self.dir = state_dir or STATE_DIR
        self.dir.mkdir(parents=True, exist_ok=True)
        self.csv_path = self.dir / "ledger.csv"
        self.state_path = self.dir / "state.json"

    def rows(self) -> list[dict]:
        if not self.csv_path.exists():
            return []
        with open(self.csv_path, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def record(self, order: Order, mode: str, status: str,
               order_id: str = "", note: str = "") -> None:
        new = not self.csv_path.exists()
        with open(self.csv_path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            if new:
                w.writeheader()
            w.writerow({
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "mode": mode, "asset": order.asset, "ticker": order.ticker,
                "side": order.side, "quantity": order.quantity,
                "est_price": round(order.est_price, 4),
                "est_value": round(order.est_value, 2), "est_pnl": order.est_pnl,
                "order_id": order_id, "status": status,
                "note": "; ".join(x for x in (order.note, note) if x),
            })

    def load_state(self) -> dict:
        if not self.state_path.exists():
            return {}
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def save_state(self, state: dict) -> None:
        self.state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False),
                                   encoding="utf-8")
