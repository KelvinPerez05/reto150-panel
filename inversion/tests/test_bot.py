import base64
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from bot.brain import decide
from bot.config import Asset, load_config, load_universe
from bot.regime import regime_frame
from bot.risk import Order, Position, build_plan, check_drawdown, recent_loss_sales

CFG = load_config()
RISK = CFG["risk"]


def A(id, kind="stock", sector="Tec", role="equity", cur="EUR", isin="", sym=""):
    return Asset(id, id, kind, "Europa", sector, cur, isin, sym or id, role)


def market(days=420, seed=1):
    """Universo sintético: varias tendencias, un gemelo correlacionado, bonos y monetario."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-01-01", periods=days)
    t = np.arange(days)
    noise = lambda s=0.004: rng.normal(0, s, days).cumsum()  # noqa: E731
    base = 100 * 1.0012 ** t * np.exp(noise())
    closes = pd.DataFrame({
        "BENCH": 100 * 1.0006 ** t * np.exp(noise(0.002)),
        "UP1": base,
        "TWIN": base * np.exp(rng.normal(0, 0.0005, days)),   # casi idéntico a UP1
        "UP2": 100 * 1.0009 ** t * np.exp(noise()),
        "UP3": 100 * 1.0007 ** t * np.exp(noise()),
        "UP4": 100 * 1.0005 ** t * np.exp(noise()),
        "DOWN": 100 * 0.999 ** t * np.exp(noise()),
        "BOND": 100 * 1.0001 ** t * np.exp(noise(0.001)),
        "CASH": 100 * 1.00008 ** t,
    }, index=idx)
    vols = pd.DataFrame(1e6, index=idx, columns=closes.columns)
    assets = [A("BENCH", "etf", "Amplio"), A("UP1"), A("TWIN", sector="Otro"),
              A("UP2", sector="Salud"), A("UP3", sector="Salud"), A("UP4", sector="Salud"),
              A("DOWN", sector="Energía"), A("BOND", "etf", "Bonos", "bond"),
              A("CASH", "etf", "Monetario", "cash")]
    return closes, vols, assets


def cfg_small(**pf):
    cfg = {k: (dict(v) if isinstance(v, dict) else v) for k, v in CFG.items()}
    cfg["portfolio"] = {**CFG["portfolio"], "n_positions": 3, **pf}
    cfg["scoring"] = {**CFG["scoring"], "min_turnover_eur": {"etf": 0, "stock": 0}}
    return cfg


# ---------------- universo y configuración ----------------
def test_universe_file_is_valid():
    assets = load_universe()
    assert len(assets) > 80
    assert {a.role for a in assets} == {"equity", "bond", "cash"}
    assert {a.currency for a in assets} <= {"EUR", "USD"}
    assert abs(sum(CFG["scoring"]["weights"].values()) - 1) < 1e-9


# ---------------- régimen ----------------
def test_regime_bull_and_bear():
    closes, _, _ = market()
    calm = pd.Series(14.0, index=closes.index)
    r = regime_frame(closes["BENCH"], closes[["UP1", "UP2", "UP3"]], calm, CFG["regime"]).iloc[-1]
    assert r["regime"] == "alcista"
    crash = closes * np.linspace(1, 0.5, len(closes))[:, None]
    fear = pd.Series(40.0, index=closes.index)
    r = regime_frame(crash["BENCH"], crash[["UP1", "DOWN"]], fear, CFG["regime"]).iloc[-1]
    assert r["regime"] == "riesgo"


# ---------------- cerebro ----------------
def test_decide_selects_logically_and_explains():
    closes, vols, assets = market()
    vix = pd.Series(14.0, index=closes.index)
    d = decide(closes, vols, assets, cfg_small(), "BENCH", vix=vix)
    eq = {k for k, v in d.weights.items() if k not in ("BOND", "CASH")}
    assert "DOWN" not in d.weights and d.excluded["DOWN"].startswith("por debajo")
    assert not ({"UP1", "TWIN"} <= eq)                     # nunca los dos gemelos
    assert sum(1 for k in eq if k.startswith("UP") and k != "UP1") <= 2   # tope por sector
    assert len(eq) <= 3
    assert abs(sum(d.weights.values()) - 1) < 1e-6         # resto a la parte defensiva
    assert all(d.weights[k] <= CFG["portfolio"]["max_weight_stock"] + 1e-9 for k in eq)
    assert all(k in d.reasons for k in d.weights)
    assert "nota" in d.reasons[next(iter(eq))]


def test_decide_reduces_risk_in_bad_regime():
    closes, vols, assets = market()
    calm = decide(closes, vols, assets, cfg_small(max_weight_stock=0.5), "BENCH",
                  vix=pd.Series(14.0, index=closes.index))
    fall = np.ones(len(closes))
    fall[-120:] = np.linspace(1, 0.75, 120)                 # caída del 25 % en 6 meses
    crash = closes.copy()
    eq_cols = ["BENCH", "UP1", "TWIN", "UP2", "UP3", "UP4", "DOWN"]
    crash[eq_cols] = crash[eq_cols].mul(fall, axis=0)
    fear = decide(crash, vols, assets, cfg_small(max_weight_stock=0.5), "BENCH",
                  vix=pd.Series(40.0, index=closes.index))
    eq_w = lambda d: sum(v for k, v in d.weights.items() if k not in ("BOND", "CASH"))  # noqa: E731
    assert calm.regime == "alcista" and fear.regime == "riesgo"
    assert eq_w(fear) <= CFG["regime"]["exposure"]["riesgo"] + 1e-9 < eq_w(calm)
    assert abs(sum(fear.weights.values()) - 1) < 1e-6      # el resto va a bonos/monetario


def test_keeps_holding_while_in_top_and_explains_exits():
    closes, vols, assets = market()
    d0 = decide(closes, vols, assets, cfg_small(), "BENCH")
    ranked = list(d0.ranking.index)
    weak = ranked[3]                                        # fuera del top 3, dentro del top 6
    d1 = decide(closes, vols, assets, cfg_small(), "BENCH", holdings={weak, "DOWN"})
    if weak not in ("UP1", "TWIN") or "TWIN" not in d1.weights:
        assert weak in d1.weights and "se mantiene" in d1.reasons[weak]
    assert d1.reasons["DOWN"].startswith("fuera")


def test_earnings_blackout_blocks_new_buys_only():
    closes, vols, assets = market()
    today = closes.index[-1].date()
    best = decide(closes, vols, assets, cfg_small(), "BENCH").ranking.index[0]
    f = {best: {"earnings_date": (today + timedelta(days=2)).isoformat()}}
    d = decide(closes, vols, assets, cfg_small(), "BENCH", fundamentals=f, today=today)
    assert best not in d.weights and "resultados" in d.excluded[best]
    d2 = decide(closes, vols, assets, cfg_small(), "BENCH", fundamentals=f, holdings={best}, today=today)
    assert best in d2.weights


def test_not_tradable_is_excluded():
    closes, vols, assets = market()
    d = decide(closes, vols, assets, cfg_small(), "BENCH",
               tradable={"UP2", "UP3", "BOND", "CASH", "BENCH"})
    assert "UP1" not in d.weights and d.excluded["UP1"] == "no disponible en Trading 212"


# ---------------- riesgo ----------------
def P(asset, qty, price, unreal=0.0):
    return Position(asset, asset + "_EQ", qty, qty, price, unreal)


def test_plan_from_cash_respects_buffer_and_cap():
    plan = build_plan(1000, {}, {"A": 0.9, "B": 0.1}, {"A": 50, "B": 20},
                      {"A": "A_EQ", "B": "B_EQ"}, RISK)
    assert sum(o.est_value for o in plan.orders) <= 980 + 1e-6
    assert next(o for o in plan.orders if o.asset == "A").est_value <= 0.30 * 1000 + 1e-6


def test_plan_sells_first_with_eur_pnl():
    plan = build_plan(500, {"A": P("A", 10, 50, -100)}, {"B": 0.5}, {"A": 50, "B": 20},
                      {"A": "A_EQ", "B": "B_EQ"}, RISK)
    assert plan.orders[0].side == "SELL" and plan.orders[0].est_pnl == -100
    assert plan.orders[1].side == "BUY"


def test_two_month_rule():
    today = date(2026, 12, 3)
    rows = [{"timestamp": (today - timedelta(days=20)).isoformat(), "side": "SELL",
             "asset": "A", "est_pnl": "-35", "status": "filled"},
            {"timestamp": (today - timedelta(days=90)).isoformat(), "side": "SELL",
             "asset": "B", "est_pnl": "-10", "status": "filled"}]
    blocked = recent_loss_sales(rows, today)
    assert blocked == {"A"}
    plan = build_plan(1000, {}, {"A": 0.3}, {"A": 10}, {"A": "A_EQ"}, RISK, blocked)
    assert plan.orders == [] and "dos meses" in plan.skipped[0]


def test_drawdown_kill_switch():
    s = {}
    assert not check_drawdown(1000, s, 0.25) and not check_drawdown(800, s, 0.25)
    assert check_drawdown(700, s, 0.25) and check_drawdown(1200, s, 0.25)


# ---------------- bróker ----------------
class _Resp:
    def __init__(self, data, status=200):
        self._d, self.status_code, self.ok, self.text = data, status, status < 400, str(data)

    def json(self):
        return self._d


def test_t212_resolution_and_orders(monkeypatch):
    from bot.broker_t212 import Trading212
    c = Trading212("KEY", "SECRET", env="demo")
    assert c.session.headers["Authorization"] == "Basic " + base64.b64encode(b"KEY:SECRET").decode()
    gets = {
        "/equity/metadata/instruments": [
            {"ticker": "SXR8l_EQ", "isin": "IE1", "currencyCode": "USD", "shortName": "CSPX"},
            {"ticker": "SXR8d_EQ", "isin": "IE1", "currencyCode": "EUR", "shortName": "SXR8"},
            {"ticker": "AAPL_US_EQ", "isin": "US1", "currencyCode": "USD", "shortName": "AAPL"},
            {"ticker": "SANe_EQ", "isin": "ES1", "currencyCode": "EUR", "shortName": "SAN"},
            {"ticker": "SANp_EQ", "isin": "FR1", "currencyCode": "EUR", "shortName": "SAN"}],
        "/equity/positions": [{"instrument": {"ticker": "AAPL_US_EQ"}, "quantity": 2,
                               "quantityAvailableForTrading": 2, "currentPrice": 250,
                               "averagePricePaid": 200,
                               "walletImpact": {"currentValue": 430.0, "unrealizedProfitLoss": 60.0}}],
    }
    monkeypatch.setattr(c.session, "get", lambda url, timeout: _Resp(gets[url.split("/api/v0")[1]]))
    sent = {}
    monkeypatch.setattr(c.session, "post",
                        lambda url, json, timeout: (sent.update(json), _Resp({"id": 1, "status": "NEW"}))[1])
    found, missing = c.resolve_assets([A("SXR8.DE", "etf", isin="IE1"), A("AAPL", cur="USD"),
                                       A("SAN.MC", sym="SAN"), A("SAN.PA", isin="FR1", sym="SAN"),
                                       A("ZZZ")])
    assert found == {"SXR8.DE": "SXR8d_EQ", "AAPL": "AAPL_US_EQ", "SAN.PA": "SANp_EQ"}
    assert "ambiguo" in missing["SAN.MC"] and "ZZZ" in missing
    pos = c.portfolio()["AAPL_US_EQ"]
    assert pos.price == 215 and pos.unrealized == 60        # valores en EUR de la cuenta
    c.place_market_order(Order("AAPL", "AAPL_US_EQ", "SELL", 1.5, 215))
    assert sent == {"ticker": "AAPL_US_EQ", "quantity": -1.5, "extendedHours": False}


# ---------------- de punta a punta ----------------
def test_main_dry_run_simulation(monkeypatch, tmp_path):
    import bot.main as m
    from bot.ledger import Ledger

    closes, vols, assets = market()
    closes = closes.rename(columns={"BENCH": "EUNL.DE"})
    vols = vols.rename(columns={"BENCH": "EUNL.DE"})
    assets = [Asset("EUNL.DE", "World", "etf", "Mundo", "Amplio", "EUR", "", "", "equity")] + assets[1:]
    closes["^VIX"] = 15.0
    closes["EURUSD=X"] = 1.1
    today = closes.index[-1].date()

    class FakeDate(date):
        @classmethod
        def today(cls):
            return today

    monkeypatch.setattr(m, "date", FakeDate)
    monkeypatch.setattr(m, "load_universe", lambda *_: assets)
    monkeypatch.setattr(m, "fetch_market", lambda *a, **k: (closes.copy(), vols))
    monkeypatch.setattr(m, "fetch_fundamentals", lambda *a, **k: {})
    monkeypatch.setattr(m, "Ledger", lambda: Ledger(tmp_path))
    monkeypatch.setattr(m, "STATE_DIR", tmp_path)
    monkeypatch.setenv("BOT_MODE", "dry_run")
    for v in ("T212_API_KEY", "T212_API_SECRET", "TELEGRAM_TOKEN", "FORCE_REBALANCE", "APORTACION_EXTRA"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr("bot.main.load_config",
                        lambda: {**cfg_small(), "mode": "dry_run", "dry_run_cash": 1000})

    first = m.run()
    assert "REBALANCEO (mensual)" in first and "[simulada] COMPRA" in first and "nota" in first
    state = Ledger(tmp_path).load_state()
    assert state["sim"]["positions"] and state["sim"]["cash"] < 1000
    import json
    pj = json.loads((tmp_path / "inversion.json").read_text())
    assert pj["regimen"]["nombre"] == "alcista" and pj["simulacion"] is True
    assert pj["cartera"]["posiciones"] and pj["cartera"]["inicial"] == 1000
    assert all(p["motivo"] for p in pj["cartera"]["posiciones"])
    assert pj["operaciones"][0]["motivo"] and len(pj["historial"]) == 1
    assert pj["regimen"]["senales"]["score"] == 4
    second = m.run()                                         # mismo mes: no repite
    assert "Sin rebalanceo hoy" in second
    assert len(json.loads((tmp_path / "inversion.json").read_text())["historial"]) == 1  # mismo día


def test_live_requires_unlock(monkeypatch):
    import bot.main as m
    monkeypatch.setenv("BOT_MODE", "live")
    monkeypatch.delenv("ALLOW_LIVE", raising=False)
    with pytest.raises(RuntimeError, match="ALLOW_LIVE"):
        m.run()


def test_backtest_runs():
    from backtest import run_all, simulate, summarize
    closes, vols, assets = market(days=700)
    vix = pd.Series(15.0, index=closes.index)
    out, meses, start = run_all(closes, vols, vix, assets, cfg_small(), "BENCH", 300, 50, 10, 15)
    assert set(out) == {"Bot completo (ETFs + acciones)", "Bot solo ETFs",
                        "Solo régimen (MSCI World / defensivo)", "MSCI World cada mes (sin bot)"}
    for v in out.values():
        r = v["resumen"]
        assert r["aportado"] > 300 and r["valor_final"] > 0 and r["tir_anual"] == r["tir_anual"]
    assert out["MSCI World cada mes (sin bot)"]["resumen"]["ventas"] == 0


def test_backtest_contributions_math():
    from backtest import simulate, summarize
    idx = pd.bdate_range("2024-01-01", periods=300)
    flat = pd.DataFrame({"X": 100.0}, index=idx)                       # precio constante
    res = simulate(flat, lambda d, h: {"X": 1.0}, 0, pd.Series({"X": 0.0}), 300, 50)
    s = summarize(res)
    months = res["serie"].index.to_period("M").nunique()
    assert s["aportado"] == 300 + 50 * (months - 1)
    assert abs(s["valor_final"] - s["aportado"]) < 1e-6 and abs(s["tir_anual"]) < 1e-3
    up = pd.DataFrame({"X": 100 * 1.0004 ** np.arange(300)}, index=idx)
    s2 = summarize(simulate(up, lambda d, h: {"X": 1.0}, 0, pd.Series({"X": 0.0}), 300, 50))
    assert 0.09 < s2["tir_anual"] < 0.12                                # ~10,6 % anual


def test_defensive_assets_skip_per_asset_cap():
    plan = build_plan(1000, {}, {"BOND": 0.6, "A": 0.3}, {"BOND": 10, "A": 10},
                      {"BOND": "B_EQ", "A": "A_EQ"}, RISK, uncapped={"BOND"})
    bond = next(o for o in plan.orders if o.asset == "BOND")
    assert bond.est_value > 0.55 * 980


def test_monthly_contributions_are_added_and_invested(monkeypatch, tmp_path):
    import json
    import bot.main as m
    from bot.ledger import Ledger

    closes, vols, assets = market(days=440)
    closes = closes.rename(columns={"BENCH": "EUNL.DE"})
    vols = vols.rename(columns={"BENCH": "EUNL.DE"})
    assets = [Asset("EUNL.DE", "World", "etf", "Mundo", "Amplio", "EUR", "", "", "equity")] + assets[1:]
    closes["^VIX"] = 15.0
    closes["EURUSD=X"] = 1.1
    monkeypatch.setattr(m, "load_universe", lambda *_: assets)
    monkeypatch.setattr(m, "fetch_fundamentals", lambda *a, **k: {})
    monkeypatch.setattr(m, "Ledger", lambda: Ledger(tmp_path))
    monkeypatch.setattr(m, "STATE_DIR", tmp_path)
    monkeypatch.setenv("BOT_MODE", "dry_run")
    for v in ("T212_API_KEY", "T212_API_SECRET", "TELEGRAM_TOKEN", "FORCE_REBALANCE", "APORTACION_EXTRA"):
        monkeypatch.delenv(v, raising=False)
    cfg = {**cfg_small(), "mode": "dry_run", "dry_run_cash": 300, "aportacion_mensual": 50}
    monkeypatch.setattr("bot.main.load_config", lambda: cfg)

    def run_on(day):
        class FD(date):
            @classmethod
            def today(cls):
                return day
        monkeypatch.setattr(m, "date", FD)
        sl = closes.loc[:pd.Timestamp(day)]
        monkeypatch.setattr(m, "fetch_market", lambda *a, **k: (sl.copy(), vols.loc[sl.index]))
        return m.run()

    days = [d.date() for d in closes.index[-30:]]
    first, nxt = days[0], next(d for d in days if d.month != days[0].month)
    run_on(first)
    s1 = Ledger(tmp_path).load_state()
    assert s1["aportado"] == 300 and s1["sim"]["cash"] < 300          # invierte los 300
    out = run_on(nxt)
    s2 = Ledger(tmp_path).load_state()
    assert s2["aportado"] == 350 and "Aportación mensual simulada: +50" in out
    assert "REBALANCEO (mensual)" in out                                  # se invierte ese mismo día
    run_on(nxt)                                                           # mismo mes: no se duplica
    assert Ledger(tmp_path).load_state()["aportado"] == 350
    pj = json.loads((tmp_path / "inversion.json").read_text())
    assert pj["cartera"]["aportado"] == 350 and pj["cartera"]["aportacion_mensual"] == 50
    assert pj["historial"][-1][2] == 350 and pj["historial"][0][2] == 300

    monkeypatch.setenv("APORTACION_EXTRA", "25")                        # aportación extra a mano
    run_on(nxt)
    assert Ledger(tmp_path).load_state()["aportado"] == 375
