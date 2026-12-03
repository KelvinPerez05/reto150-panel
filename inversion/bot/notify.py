"""Alertas por Telegram y latido para Healthchecks.io (ambos gratuitos y opcionales)."""
from __future__ import annotations

import requests


def telegram(token: str | None, chat_id: str | None, text: str) -> None:
    print(text)
    if not token or not chat_id:
        return
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat_id, "text": text[:4000]}, timeout=20)
    except requests.RequestException as e:  # una alerta fallida no debe tumbar el bot
        print(f"[aviso] Telegram no disponible: {e}")


def heartbeat(url: str | None, failed: bool = False) -> None:
    """Healthchecks.io avisa si el bot deja de dar señales."""
    if not url:
        return
    try:
        requests.get(url.rstrip("/") + ("/fail" if failed else ""), timeout=15)
    except requests.RequestException as e:
        print(f"[aviso] Healthcheck no disponible: {e}")
