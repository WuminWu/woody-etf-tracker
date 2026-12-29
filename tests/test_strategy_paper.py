# -*- coding: utf-8 -*-
"""
tests/test_strategy_paper.py — strategy_pick.py 與 paper_portfolio.py 的離線單元與整合測試。

用法（專案根目錄）：
    python -m pytest -q tests/test_strategy_paper.py
"""
import json
import os
import sys
from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import paper_portfolio as pp   # noqa: E402
import stock_splits as ss      # noqa: E402
import strategy_pick as sp     # noqa: E402


def _trading_days(n=80, start=date(2026, 8, 3)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _make_synthetic_env(tmp_path, n_days=80, codes=None, twii_series=None, ma60_above_frac=0.6):
    """建立完全離線的 synthetic screener.Data + features + 檔案目錄。"""
    days = _trading_days(n_days)
    codes = codes or [f"{1000 + i}" for i in range(20)]
    n_codes = len(codes)

    # 預設溫和上漲價格面板
    base_px = np.linspace(50.0, 200.0, n_codes)
    px_mat = np.tile(base_px, (n_days, 1))
    # 依 ma60_above_frac 決定多少股票在最後一天站上季線
    n_up = int(round(n_codes * ma60_above_frac))
    for j in range(n_codes):
        slope = 0.002 if j < n_up else -0.002
        px_mat[:, j] = base_px[j] * np.exp(slope * np.arange(n_days))

    close = pd.DataFrame(px_mat, index=days, columns=codes)
    value = pd.DataFrame(np.full((n_days, n_codes), 1e8), index=days, columns=codes)
    liquid = pd.DataFrame(True, index=days, columns=codes)
    ma60 = close / close.rolling(60, min_periods=20).mean() - 1.0
    ret20 = close / close.shift(20) - 1.0
    etfs = pd.DataFrame(0.0, index=days, columns=codes)
    shares = pd.Series({c: 100_000_000.0 for c in codes})
    cap = close * shares / 1e8
    trust_pct = pd.DataFrame(1.0, index=days, columns=codes)

    if twii_series is None:
        twii_vals = 20000.0 * np.exp(0.001 * np.arange(n_days))
    else:
        twii_vals = np.asarray(twii_series, float)
    twii = pd.Series(twii_vals, index=days)

    flows = {k: pd.DataFrame(0.0, index=days, columns=codes) for k in ("f", "t", "d")}
    uni = {c: {"name": f"測試股{c}", "market": "上市", "shares": 100_000_000} for c in codes}

    x = SimpleNamespace(
        days=days, codes=codes, last=days[-1],
        close=close, value=value, liquid=liquid, ma60=ma60, ret20=ret20,
        etfs=etfs, shares=shares, cap=cap, trust_pct=trust_pct,
        twii=twii, flows=flows, uni=uni,
    )

    # 預設全部股票都符合 B，且給不同 revAcc / revCalm 以便驗證排序
    rev_acc = pd.DataFrame(np.tile(np.linspace(25.0, 6.0, n_codes), (n_days, 1)), index=days, columns=codes)
    rev_6 = pd.DataFrame(np.full((n_days, n_codes), 25.0), index=days, columns=codes)
    rev_3 = pd.DataFrame(np.full((n_days, n_codes), 30.0), index=days, columns=codes)
    rev_calm = pd.DataFrame(np.tile(np.linspace(5.0, 19.0, n_codes), (n_days, 1)), index=days, columns=codes)
    no_ins = pd.DataFrame(9999.0, index=days, columns=codes)
    not_crowd = pd.DataFrame(0.0, index=days, columns=codes)
    strong = pd.DataFrame(20.0, index=days, columns=codes)

    feats = {
        "revAcc": rev_acc, "rev6": rev_6, "rev3": rev_3, "revCalm": rev_calm,
        "noInsider": no_ins, "notCrowded": not_crowd, "ma60": ma60 * 100.0, "strong": strong,
    }
    return x, feats, str(tmp_path)


def test_regime_tiers(tmp_path):
    # 1. BULL: breadth 70%, TWII > MA60, low vol
    x, _, _ = _make_synthetic_env(tmp_path, ma60_above_frac=0.70)
    rg = sp.compute_regime(x, x.last)
    assert rg["state"] == "BULL"
    assert rg["core_weight"] == 1.00
    assert rg["sat_cap_pct"] == 0.050

    # 2. VOL_CAP: breadth 70%, 但 TWII 跌破 60MA
    twii_down = np.concatenate([np.full(60, 22000.0), np.linspace(22000.0, 19000.0, 20)])
    x2, _, _ = _make_synthetic_env(tmp_path, twii_series=twii_down, ma60_above_frac=0.70)
    rg2 = sp.compute_regime(x2, x2.last)
    assert rg2["state"] == "VOL_CAP"
    assert rg2["core_weight"] == 0.50

    # 3. CAUTION: breadth 40%, low vol
    x3, _, _ = _make_synthetic_env(tmp_path, ma60_above_frac=0.40)
    rg3 = sp.compute_regime(x3, x3.last)
    assert rg3["state"] == "CAUTION"
    assert rg3["core_weight"] == 0.60

    # 4. BEAR: breadth 25%
    x4, _, _ = _make_synthetic_env(tmp_path, ma60_above_frac=0.25)
    rg4 = sp.compute_regime(x4, x4.last)
    assert rg4["state"] == "BEAR"
    assert rg4["core_weight"] == 0.30
    assert rg4["sat_cap_pct"] == 0.025


def test_core_ranking_rejection_and_buffer(tmp_path):
    x, feats, _ = _make_synthetic_env(tmp_path)
    day = x.last
    # 刻意幫前 4 檔注入四種地雷：停損週、內部人賣出、擁擠高波動、主力倒貨
    c0, c1, c2, c3 = x.codes[0], x.codes[1], x.codes[2], x.codes[3]
    feats["noInsider"].loc[day, c1] = 5.0
    feats["notCrowded"].loc[day, c2] = 8.0
    diag = {
        c0: {"sl": {"sold": 12.5, "mid": 500, "high": 900}, "mf_p": [0, 0, 0, 0.5], "mf_t": []},
        c3: {"sl": None, "mf_p": [0, -1.0, -2.0, -4.5], "mf_t": []},
    }
    # 假設已持有排在第 12 名的 c15（因前 4 檔被踢，c15 會在前 15 緩衝區內，應續抱）
    held = [x.codes[15]]
    res = sp.screen_core(x, feats, day, held_codes=held, diag=diag, top_n=10, buffer_n=15)

    rej_codes = {r["code"] for r in res["rejected"]}
    assert {c0, c1, c2, c3} == rej_codes
    assert len(res["target"]) == 10
    assert x.codes[15] in res["keep"]
    assert x.codes[15] not in res["sells"]
    # 排序第一位應是未被踢的最高加速+最低起伏標的 c4
    assert res["ranked_top20"][0]["code"] == x.codes[4]


def test_limit_up_skip_and_limit_down_defer(tmp_path):
    x, _, _ = _make_synthetic_env(tmp_path, n_days=70, codes=["2330", "2317", "2454"])
    d0, d1, d2 = x.days[-3], x.days[-2], x.days[-1]
    # 2330 在 d1 鎖漲停 (+10%) → 買單必須跳過
    x.close.loc[d1, "2330"] = x.close.loc[d0, "2330"] * 1.10
    # 2317 在 d1 正常 (+1%)，在 d2 正常
    x.close.loc[d1, "2317"] = x.close.loc[d0, "2317"] * 1.01
    # 2454 已持有，在 d1 鎖跌停 (-9.9%) → 賣單必須順延到 d2 才成交
    x.close.loc[d1, "2454"] = x.close.loc[d0, "2454"] * 0.901
    x.close.loc[d2, "2454"] = x.close.loc[d1, "2454"] * 1.00

    ledger = pp.init_ledger(capital=1_000_000, lot_mode="odd", created_date=d0, path=None)
    ledger["last_processed_date"] = d0
    # 預放一筆 2454 持倉（透過正常會計欄位）
    slv = ledger["sleeves"]["core"]
    cost_net = 100_000.0
    fee = round(cost_net * pp.BUY_COST, 2)
    cost_gross = round(cost_net + fee, 2)
    slv["cash"] = round(slv["cash"] - cost_gross, 2)
    slv["total_fees"] = fee
    slv["positions"]["2454"] = {
        "code": "2454", "name": "測試2454", "entry_date": d0,
        "entry_price": float(x.close.loc[d0, "2454"]), "last_date": d0,
        "last_price": float(x.close.loc[d0, "2454"]), "shares": 500,
        "cost_net": cost_net, "cost_gross": cost_gross, "mkt_value": cost_net,
        "peak_value": cost_net, "hold_days": 0, "meta": {},
    }
    ledger["pending_orders"] = [
        {"signal_date": d0, "exec_date": d1, "sleeve": "core", "code": "2330", "name": "台積電", "side": "BUY", "budget": 100_000},
        {"signal_date": d0, "exec_date": d1, "sleeve": "core", "code": "2317", "name": "鴻海", "side": "BUY", "budget": 100_000},
        {"signal_date": d0, "exec_date": d1, "sleeve": "core", "code": "2454", "name": "聯發科", "side": "SELL", "sell_frac": 1.0},
    ]

    pp.mark_to_market(ledger, x, d1)
    log1 = pp.execute_pending_orders(ledger, x, d1)
    ledger["last_processed_date"] = d1

    assert "2330" not in slv["positions"]
    assert any(ev["code"] == "2330" and ev["status"] == "SKIPPED_LIMIT_UP" for ev in log1)
    assert "2317" in slv["positions"]
    # 2454 鎖跌停，應順延到 d2 且仍在持倉中
    assert "2454" in slv["positions"]
    assert any(o["code"] == "2454" and o["exec_date"] == d2 and o["status"] == "DEFERRED_LIMIT_DOWN" for o in ledger["pending_orders"])

    # 進入 d2，2454 解除跌停應順利賣出
    pp.mark_to_market(ledger, x, d2)
    log2 = pp.execute_pending_orders(ledger, x, d2)
    assert "2454" not in slv["positions"]
    assert any(ev["code"] == "2454" and ev["status"] == "FILLED" for ev in log2)
    assert pp.check_accounting_identity(ledger) == []


def test_cost_accounting_and_board_vs_odd(tmp_path):
    x, _, _ = _make_synthetic_env(tmp_path, n_days=65, codes=["5536", "2330"])
    d0, d1, d2 = x.days[-3], x.days[-2], x.days[-1]
    x.close.loc[d0:, "5536"] = 783.0   # 高價股：整張要 78.3 萬
    x.close.loc[d1, "5536"] = 783.0
    x.close.loc[d2, "5536"] = 783.0 * 1.10   # 隔日漲 10%（已買入後）

    # 1. odd 模式：預算 50,000 可以零股買進 63 股
    l_odd = pp.init_ledger(capital=1_000_000, lot_mode="odd", created_date=d0, path=None)
    l_odd["last_processed_date"] = d0
    l_odd["pending_orders"] = [
        {"signal_date": d0, "exec_date": d1, "sleeve": "core", "code": "5536", "name": "聖暉*", "side": "BUY", "budget": 50_000}
    ]
    pp.mark_to_market(l_odd, x, d1)
    pp.execute_pending_orders(l_odd, x, d1)
    pos = l_odd["sleeves"]["core"]["positions"]["5536"]
    assert pos["shares"] == int((50_000 / (1 + pp.BUY_COST)) // 783.0)
    assert pp.check_accounting_identity(l_odd) == []

    # 賣出並驗證完整來回 0.785% 成本與會計恆等式
    l_odd["pending_orders"] = [
        {"signal_date": d1, "exec_date": d2, "sleeve": "core", "code": "5536", "name": "聖暉*", "side": "SELL", "sell_frac": 1.0}
    ]
    l_odd["last_processed_date"] = d1
    pp.mark_to_market(l_odd, x, d2)
    pp.execute_pending_orders(l_odd, x, d2)
    tr = l_odd["sleeves"]["core"]["trades"][-1]
    # 漲 10% 後扣 0.2425% 買、0.5425% 賣 → 淨報酬約 (1.10 * (1 - 0.005425) / (1 + 0.002425) - 1) ≈ +9.14%
    expected_pct = (1.10 * (1 - pp.SELL_COST) / (1 + pp.BUY_COST) - 1.0) * 100
    assert abs(tr["pnl_pct"] - expected_pct) < 0.05
    assert pp.check_accounting_identity(l_odd) == []

    # 2. board 模式：預算 50,000 買不起 78.3 萬整張，應 SKIPPED_TOO_EXPENSIVE
    l_bd = pp.init_ledger(capital=1_000_000, lot_mode="board", created_date=d0, path=None)
    l_bd["last_processed_date"] = d0
    l_bd["pending_orders"] = [
        {"signal_date": d0, "exec_date": d1, "sleeve": "core", "code": "5536", "name": "聖暉*", "side": "BUY", "budget": 50_000}
    ]
    pp.mark_to_market(l_bd, x, d1)
    pp.execute_pending_orders(l_bd, x, d1)
    assert "5536" not in l_bd["sleeves"]["core"]["positions"]
    assert any(s["status"] == "SKIPPED_TOO_EXPENSIVE" for s in l_bd["sleeves"]["core"]["skipped_orders"])


def test_disposal_lifecycle(tmp_path):
    x, feats, root = _make_synthetic_env(tmp_path, n_days=75, codes=["4198", "9999"])
    d0, d1, d2, d3, d4, d5 = x.days[-6], x.days[-5], x.days[-4], x.days[-3], x.days[-2], x.days[-1]
    # 4198 處置前 20 日正報酬 (+20%)；9999 處置前 20 日負報酬 (-10%) → 9999 應被排除
    x.ret20.loc[d0, "4198"] = 0.20
    x.ret20.loc[d0, "9999"] = -0.10
    disp_rows = [
        ["4198", d0, d1, d5],
        ["9999", d0, d1, d5],
    ]
    os.makedirs(os.path.join(root, "price_cache"), exist_ok=True)
    with open(os.path.join(root, "price_cache", "disposal.json"), "w", encoding="utf-8") as f:
        json.dump({"checked": d5, "rows": disp_rows}, f)

    cands = sp.screen_sat_disposal(x, feats, disp_rows, d0, diag={})
    passed = [r["code"] for r in cands if r["passed"]]
    assert passed == ["4198"]

    # 完整走完 d0(訊號) → d1(買) → ... → d4(掛賣) → d5(處置最後一日賣出)
    ledger = pp.init_ledger(capital=2_000_000, lot_mode="odd", created_date=d0, path=None)
    for d in (d0, d1, d2, d3, d4, d5):
        pp.step_day(ledger, x, feats, day=d, force_core_entry=False, root=root)

    disp_slv = ledger["sleeves"]["sat_disp"]
    assert "4198" not in disp_slv["positions"]
    assert len(disp_slv["trades"]) == 1
    assert disp_slv["trades"][0]["entry_date"] == d1
    assert disp_slv["trades"][0]["exit_date"] == d5
    assert pp.check_accounting_identity(ledger) == []


def test_idempotent_step(tmp_path):
    x, feats, root = _make_synthetic_env(tmp_path, n_days=65)
    ledger = pp.init_ledger(capital=2_000_000, lot_mode="odd", created_date=x.days[-2], path=None)
    r1 = pp.step_day(ledger, x, feats, day=x.days[-2], force_core_entry=True, root=root)
    assert not r1["skipped"]
    n_orders = len(ledger["pending_orders"])
    # 同日重跑應直接略過，不增加委託或重複紀錄
    r2 = pp.step_day(ledger, x, feats, day=x.days[-2], force_core_entry=True, root=root)
    assert r2["skipped"]
    assert len(ledger["pending_orders"]) == n_orders
    assert len(ledger["nav_history"]) == 1


def test_split_adjustment(tmp_path, monkeypatch):
    x, _, _ = _make_synthetic_env(tmp_path, n_days=65, codes=["8070"])
    d0, d1 = x.days[-2], x.days[-1]
    # 假設 8070 在 d1 1 拆 2，還原價 x.close 保持不變（報酬 0%），但名目股數應自動 ×2
    x.close.loc[d1, "8070"] = x.close.loc[d0, "8070"]
    monkeypatch.setattr(ss, "ratio", lambda code, a, b: 2.0 if code == "8070" and a < d1 <= b else 1.0)

    ledger = pp.init_ledger(capital=1_000_000, lot_mode="odd", created_date=d0, path=None)
    ledger["last_processed_date"] = d0
    slv = ledger["sleeves"]["core"]
    slv["cash"] -= 100_242.5
    slv["positions"]["8070"] = {
        "code": "8070", "name": "長華*", "entry_date": d0, "entry_price": 100.0,
        "last_date": d0, "last_price": 100.0, "shares": 1000,
        "cost_net": 100_000.0, "cost_gross": 100_242.5, "mkt_value": 100_000.0,
        "peak_value": 100_000.0, "hold_days": 0, "meta": {},
    }
    pp.mark_to_market(ledger, x, d1)
    assert slv["positions"]["8070"]["shares"] == 2000
    assert slv["positions"]["8070"]["mkt_value"] == 100_000.0
    assert pp.check_accounting_identity(ledger) == []


def test_inst_ratio_matches_frontend_formula_and_sat_inst(tmp_path):
    """驗證 load_inst_ratios 與 js/tabs/inst.js 公式 100% 一致（含彈性面額股 *、多日累計與排除 ETF），並測試 sat_inst 進出場。"""
    x, feats, root = _make_synthetic_env(tmp_path, n_days=70, codes=["5536", "5388", "0050"])
    # 建立 issued_shares.json：5536 彈性面額股採官方實際股數 124,000,000（非資本額÷10）
    with open(os.path.join(root, "issued_shares.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": x.last, "shares": {"5536": 124_000_000, "5388": 300_000_000}}, f)

    inst_dir = os.path.join(root, "institutional")
    os.makedirs(inst_dir, exist_ok=True)
    win5 = x.days[-7:-2]   # 5 個連續交易日作為訊號窗口
    d_sig = win5[-1]
    d_buy = x.days[-2]
    d_next = x.days[-1]

    # inst index 由新到舊
    with open(os.path.join(inst_dir, "index.json"), "w", encoding="utf-8") as f:
        json.dump([{"date": d} for d in reversed(x.days[-10:])], f)

    # 5 日內：5536 每天外資買 124,000 股、投信買 248,000 股 → 5 日外本比=0.50%、投本比=1.00%、土洋本比=1.50%
    # 0050 即使有大量買超也應被排除
    for i, d in enumerate(win5):
        px_5536 = 700.0 + i * 10.0   # 最新一日 d_sig 收盤 740.0
        rows = [
            ["5536", "聖暉*", 1, px_5536, 124_000, 248_000, 0],
            ["5388", "中磊", 0, 110.0, 600_000, -100_000, 0],   # 投信為負，不符土洋同買
            ["0050", "元大台灣50", 0, 190.0, 5_000_000, 5_000_000, 0],
        ]
        with open(os.path.join(inst_dir, f"{d}.json"), "w", encoding="utf-8") as f:
            json.dump({"date": d, "stocks": {"rows": rows}}, f)

    ratios = sp.load_inst_ratios(d_sig, windows=(1, 5), root=root)
    assert "0050" not in ratios
    r5 = ratios["5536"][5]
    assert r5["close"] == 740.0                         # 採窗口最新一日收盤價（與 inst.js 一致）
    assert abs(r5["f_ratio"] - 0.50) < 1e-4
    assert abs(r5["t_ratio"] - 1.00) < 1e-4
    assert abs(r5["ft_ratio"] - 1.50) < 1e-4
    expected_amt_yi = (124_000 + 248_000) * 5 * 740.0 / 1e8
    assert abs(r5["ft_amt"] - expected_amt_yi) < 1e-2

    # screen_sat_inst 只挑出土洋同買的 5536，排除單邊的 5388
    picks = sp.screen_sat_inst(x, feats, ratios, d_sig, diag={})
    assert [p["code"] for p in picks] == ["5536"]

    # 測試 sat_inst 進場 → 遇到土洋 5 日雙賣反轉自動掛賣出單
    ledger = pp.init_ledger(capital=2_000_000, lot_mode="odd", created_date=d_sig, path=None)
    pp.step_day(ledger, x, feats, day=d_sig, force_core_entry=False, root=root)
    assert any(o["sleeve"] == "sat_inst" and o["code"] == "5536" and o["side"] == "BUY" for o in ledger["pending_orders"])

    # 在 d_buy 補入反轉大賣的 institutional 檔（外 -2,000,000, 投 -2,000,000 → 5日雙負且合計 < -1.0%）
    with open(os.path.join(inst_dir, f"{d_buy}.json"), "w", encoding="utf-8") as f:
        json.dump({"date": d_buy, "stocks": {"rows": [["5536", "聖暉*", 1, 730.0, -2_000_000, -2_000_000, 0]]}}, f)
    with open(os.path.join(inst_dir, f"{d_next}.json"), "w", encoding="utf-8") as f:
        json.dump({"date": d_next, "stocks": {"rows": [["5536", "聖暉*", 1, 725.0, 0, 0, 0]]}}, f)

    pp.step_day(ledger, x, feats, day=d_buy, force_core_entry=False, root=root)
    assert "5536" in ledger["sleeves"]["sat_inst"]["positions"]
    assert any(o["sleeve"] == "sat_inst" and o["code"] == "5536" and o["side"] == "SELL" and "雙賣反轉" in o["reason"]
               for o in ledger["pending_orders"])
    pp.step_day(ledger, x, feats, day=d_next, force_core_entry=False, root=root)
    assert "5536" not in ledger["sleeves"]["sat_inst"]["positions"]
    assert len(ledger["sleeves"]["sat_inst"]["trades"]) == 1
    assert pp.check_accounting_identity(ledger) == []
