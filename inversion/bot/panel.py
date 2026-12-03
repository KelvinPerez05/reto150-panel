"""Genera inversion.json, lo que lee la sección del bot de inversión en el panel."""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timezone
from pathlib import Path


def _num(x, d=4):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else round(x, d)


def update_history(state: dict, today: date, value: float, contributed: float,
                   keep: int = 800) -> list:
    """Un punto por día: [fecha, valor de la cartera, total aportado hasta ese día]."""
    hist = [h for h in state.get("historial", []) if h[0] != today.isoformat()]
    hist.append([today.isoformat(), round(value, 2), round(contributed, 2)])
    state["historial"] = hist[-keep:]
    return state["historial"]


def build(*, mode: str, sim_mode: bool, today: date, decision, regime_row, meta: dict,
          positions: dict, cash: float, total: float, initial: float, state: dict,
          ledger_rows: list[dict], summary: str, rebalanced: str | None,
          aportacion: float = 0) -> dict:
    pos = []
    for aid, p in sorted(positions.items(), key=lambda kv: -kv[1].value):
        a = meta.get(aid)
        pos.append({
            "id": aid, "nombre": a.name if a else aid, "tipo": a.kind if a else "",
            "sector": a.sector if a else "", "region": a.region if a else "",
            "divisa": a.currency if a else "", "valor": _num(p.value, 2),
            "peso": _num(p.value / total if total else 0),
            "pnl": _num(p.unrealized, 2),
            "pnl_pct": _num(p.unrealized / (p.value - p.unrealized) if p.value - p.unrealized else 0),
            "motivo": decision.reasons.get(aid, ""),
        })
    objetivo = [{"id": k, "nombre": meta[k].name if k in meta else k, "peso": _num(v),
                 "motivo": decision.reasons.get(k, "")}
                for k, v in sorted(decision.weights.items(), key=lambda kv: -kv[1])]
    top = []
    if decision.ranking is not None:
        for aid, r in decision.ranking.head(10).iterrows():
            top.append({"id": aid, "nombre": meta[aid].name, "tipo": meta[aid].kind,
                        "sector": meta[aid].sector, "puesto": int(r["rank"]), "nota": _num(r["score"], 3),
                        "mom12": _num(r["mom_12_1"]), "mom6": _num(r["mom_6"]), "vol": _num(r["vol_63"])})
    ops = []
    for row in ledger_rows[-60:][::-1]:
        a = meta.get(row.get("asset"))
        ops.append({"fecha": row.get("timestamp"), "lado": row.get("side"),
                    "nombre": a.name if a else row.get("asset"), "id": row.get("asset"),
                    "cantidad": _num(row.get("quantity")), "importe": _num(row.get("est_value"), 2),
                    "pnl": _num(row.get("est_pnl"), 2), "estado": row.get("status"),
                    "motivo": row.get("note", "")})
    señales = {k: _num(regime_row.get(k)) for k in
               ("trend", "breadth", "breadth_sig", "vix", "vix_sig", "mom6", "mom_sig", "score")}
    return {
        "generado": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fecha": today.isoformat(),
        "modo": mode, "simulacion": sim_mode,
        "regimen": {"nombre": decision.regime, "texto": decision.regime_text,
                    "exposicion": decision.exposure, "senales": señales},
        "cartera": {"valor": _num(total, 2), "liquidez": _num(cash, 2), "inicial": _num(initial, 2),
                    "aportado": _num(state.get("aportado", initial), 2),
                    "aportacion_mensual": _num(aportacion, 2),
                    "posiciones": pos},
        "objetivo": objetivo,
        "top": top,
        "excluidos": len(decision.excluded),
        "historial": state.get("historial", []),
        "operaciones": ops,
        "ultimo_rebalanceo": state.get("last_rebalance"),
        "rebalanceo_hoy": rebalanced,
        "detenido": bool(state.get("halted")),
        "resumen": summary,
    }


def write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
