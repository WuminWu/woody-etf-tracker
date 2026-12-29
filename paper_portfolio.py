# -*- coding: utf-8 -*-
"""
paper_portfolio.py — 無前視偏差之四軌模擬倉（Paper Trading）撮合、記帳與對標引擎。

    python paper_portfolio.py init --capital 2000000 --lot-mode odd
    python paper_portfolio.py step [--date 2026-12-29] [--force-core-entry]
    python paper_portfolio.py status
    python paper_portfolio.py audit --replay-days 40

設計原則：
  1. 嚴格 T → T+1 兩階段撮合：T 日收盤後依公開資料掛出 pending_orders（目標執行日 T+1），
     T+1 日收盤更新後才以官方還原價撮合。
  2. 真實摩擦與台股漲跌停限制（對齊 screener_live.py）：
     - 買進成本 0.2425%（手續費 0.1425% + 滑價 0.1%）；賣出成本 0.5425%（手續費 0.1425% + 證交稅 0.3% + 滑價 0.1%）；來回 0.785%。
     - 買進日漲幅 ≥ +9.5% → SKIPPED_LIMIT_UP（鎖漲停買不到）。
     - 賣出日跌幅 ≤ -9.5% → DEFERRED_LIMIT_DOWN（鎖跌停順延至下一交易日）。
  3. 含息與分割精確會計：
     - 每日盯市以同一份還原價面板的 close[cur] / close[prev] 複利更新持倉含息市值，避免 Yahoo 除息回溯改寫導致重複扣息；
       名目股數同步套用 stock_splits.ratio(code, prev, cur)。
     - 嚴格滿足恆等式：現金 + 持倉市值 == 初始本金 + 已實現損益 + 未實現損益（誤差 < 1 元）。
  4. 四軌分帳＋七條平行 Shadow Benchmarks：
     - core (65%, VERIFIED_16Y) / sat_disp (15%, SEMI_VERIFIED) / sat_chip (10%, EXPERIMENTAL) / sat_inst (10%, EXPERIMENTAL)。
     - 帳本預設寫在 logs/paper_portfolio/portfolio.json（.gitignore 已排除，絕不進公開 repo 或網站）。
"""
import argparse
import copy
import json
import math
import os
import sys
import warnings
from datetime import date

import numpy as np

import buyback as bb
import screener
import stock_splits as ss
import strategy_pick as sp
from tw_calendar import next_trading_day

ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DIR = os.path.join(ROOT, "logs", "paper_portfolio")
DEFAULT_LEDGER = os.path.join(DEFAULT_DIR, "portfolio.json")

# 成本與漲跌停常數（對齊 screener_live.py）
BUY_COST = 0.001425 + 0.0010      # 0.2425%
SELL_COST = 0.001425 + 0.0030 + 0.0010   # 0.5425%
LOCK_UP = 0.095
LOCK_DOWN = -0.095

DEFAULT_SLEEVE_WEIGHTS = {
    "core": 0.65,
    "sat_disp": 0.15,
    "sat_chip": 0.10,
    "sat_inst": 0.10,
}
SLEEVE_META = {
    "core": ("核心營收動能", "VERIFIED_16Y", 10),
    "sat_disp": ("衛星處置5日", "SEMI_VERIFIED", 3),
    "sat_chip": ("衛星主力籌碼", "EXPERIMENTAL", 2),
    "sat_inst": ("衛星土洋本比", "EXPERIMENTAL", 2),
}


def _r2(v):
    return round(float(v), 2)


def _atomic_write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")
    os.replace(tmp, path)


def load_ledger(path=DEFAULT_LEDGER):
    if not os.path.exists(path):
        raise FileNotFoundError(f"找不到模擬倉帳本：{path}，請先執行 python paper_portfolio.py init")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def init_ledger(capital=2_000_000, lot_mode="odd", created_date=None,
                sleeve_weights=None, path=DEFAULT_LEDGER, overwrite=False):
    """初始化四軌模擬倉帳本。"""
    if path and os.path.exists(path) and not overwrite:
        raise FileExistsError(f"帳本已存在：{path}（若要重置請加 --overwrite）")
    if lot_mode not in ("odd", "board"):
        raise ValueError("lot_mode 僅支援 odd 或 board")
    weights = dict(sleeve_weights or DEFAULT_SLEEVE_WEIGHTS)
    if abs(sum(weights.values()) - 1.0) > 1e-6:
        raise ValueError(f"子帳權重總和必須為 1.0，目前為 {sum(weights.values())}")

    created = created_date or date.today().isoformat()
    sleeves = {}
    for k, w in weights.items():
        cap = _r2(capital * w)
        sleeves[k] = {
            "label": SLEEVE_META[k][0],
            "status": SLEEVE_META[k][1],
            "max_positions": SLEEVE_META[k][2],
            "initial_capital": cap,
            "cash": cap,
            "positions": {},
            "realized_pnl": 0.0,
            "total_fees": 0.0,
            "trades": [],
            "skipped_orders": [],
        }

    # 補齊最後一個子帳因四捨五入造成的 1 分錢尾差
    diff = _r2(capital - sum(s["initial_capital"] for s in sleeves.values()))
    if diff:
        sleeves["core"]["initial_capital"] = _r2(sleeves["core"]["initial_capital"] + diff)
        sleeves["core"]["cash"] = sleeves["core"]["initial_capital"]

    ledger = {
        "version": "1.0",
        "created_date": created,
        "live_start_date": None,
        "last_processed_date": None,
        "config": {
            "initial_capital": float(capital),
            "lot_mode": lot_mode,
            "buy_cost": BUY_COST,
            "sell_cost": SELL_COST,
            "lock_up": LOCK_UP,
            "lock_down": LOCK_DOWN,
            "sleeve_weights": weights,
            "core_top_n": sp.CORE_TOP_N,
            "core_buffer_n": sp.CORE_BUFFER_N,
            "core_stop_loss": -0.15,
            "chip_stop_loss": -0.10,
            "chip_hold_days": 20,
            "inst_stop_loss": -0.10,
            "inst_hold_days": 20,
        },
        "sleeves": sleeves,
        "pending_orders": [],
        "nav_history": [],
        "benchmarks": {
            "twii": {"nav": 1.0, "last_val": None},
            "all_eq": {"nav": 1.0},
            "b_full": {"nav": 1.0, "held": [], "pending": None},
            "b_top10_raw": {"nav": 1.0, "held": [], "pending": None},
            "b_inst_ft": {"nav": 1.0, "held": [], "pending": None},
            "b_inst_t": {"nav": 1.0, "held": [], "pending": None},
            "core_strict_rebal": {"nav": 1.0, "held": [], "weight": 0.0, "pending": None},
        },
    }
    if path:
        _atomic_write_json(path, ledger)
    return ledger


# ── 價格與漲跌幅輔助 ────────────────────────────────────────────
def _close_of(x, day, code):
    if day not in x.close.index or code not in x.close.columns:
        return None
    v = float(x.close.loc[day, code])
    return v if math.isfinite(v) and v > 0 else None


def _day_return(x, prev_day, day, code):
    """同一份還原價面板上的單日報酬率（已免疫除權息假跳空）。"""
    if not prev_day:
        return None
    p0, p1 = _close_of(x, prev_day, code), _close_of(x, day, code)
    if p0 and p1:
        return p1 / p0 - 1.0
    return None


def _prev_day_in_x(x, day):
    idx = x.days.index(day)
    return x.days[idx - 1] if idx > 0 else None


def _next_day_after(x, day):
    idx = x.days.index(day)
    if idx + 1 < len(x.days):
        return x.days[idx + 1]
    return next_trading_day(date.fromisoformat(day)).isoformat()


def sleeve_nav(slv):
    return _r2(slv["cash"] + sum(p["mkt_value"] for p in slv["positions"].values()))


def total_nav(ledger):
    return _r2(sum(sleeve_nav(s) for s in ledger["sleeves"].values()))


def check_accounting_identity(ledger, tol=1.0):
    """驗證每條子帳的現金與損益恆等式（誤差 < tol 元）。"""
    errors = []
    for name, slv in ledger["sleeves"].items():
        if slv["cash"] < -0.05:
            errors.append(f"{name} 現金為負：{slv['cash']}")
        nav = slv["cash"] + sum(p["mkt_value"] for p in slv["positions"].values())
        unreal = sum(p["mkt_value"] - p["cost_gross"] for p in slv["positions"].values())
        expected = slv["initial_capital"] + slv["realized_pnl"] + unreal
        if abs(nav - expected) > tol:
            errors.append(f"{name} 會計恆等式不符：nav={nav:.2f} vs expected={expected:.2f} (diff={nav-expected:+.2f})")
    return errors


# ── Step A: 每日盯市（含息複利＋配股分割股數更新） ────────────────
def mark_to_market(ledger, x, day):
    prev_day = ledger["last_processed_date"] or _prev_day_in_x(x, day)
    for slv in ledger["sleeves"].values():
        for code, pos in slv["positions"].items():
            ref_day = pos.get("last_date") or prev_day
            ret = _day_return(x, ref_day, day, code)
            cur_px = _close_of(x, day, code)
            if ret is not None:
                pos["mkt_value"] = _r2(pos["mkt_value"] * (1.0 + ret))
                pos["peak_value"] = _r2(max(pos["peak_value"], pos["mkt_value"]))
            elif cur_px and pos.get("last_price"):
                ratio = ss.ratio(code, ref_day, day) if ref_day else 1.0
                pos["mkt_value"] = _r2(pos["mkt_value"] * (cur_px * ratio / pos["last_price"]))
                pos["peak_value"] = _r2(max(pos["peak_value"], pos["mkt_value"]))
            # 配股／分割名目股數調整
            if ref_day and ref_day < day:
                ratio = ss.ratio(code, ref_day, day)
                if abs(ratio - 1.0) > 1e-9:
                    pos["shares"] = int(round(pos["shares"] * ratio))
            if cur_px:
                pos["last_price"] = _r2(cur_px)
            pos["last_date"] = day
            pos["hold_days"] = int(pos.get("hold_days", 0)) + 1


# ── Step B: 撮合 Pending Orders（先賣後買，漲停跳過／跌停順延） ───
def execute_pending_orders(ledger, x, day):
    cfg = ledger["config"]
    prev_day = _prev_day_in_x(x, day)
    nxt_day = _next_day_after(x, day)
    buy_cost = cfg["buy_cost"]
    sell_cost = cfg["sell_cost"]
    lot_mode = cfg["lot_mode"]

    due = [o for o in ledger["pending_orders"] if o["exec_date"] <= day]
    future = [o for o in ledger["pending_orders"] if o["exec_date"] > day]
    # 先賣後買，同類型依建立順序
    sells = [o for o in due if o["side"] == "SELL"]
    buys = [o for o in due if o["side"] == "BUY"]

    deferred = []
    executed_log = []

    for o in sells:
        slv = ledger["sleeves"][o["sleeve"]]
        code = o["code"]
        pos = slv["positions"].get(code)
        if not pos:
            continue
        ret = _day_return(x, prev_day, day, code)
        if ret is not None and ret <= cfg["lock_down"]:
            o2 = dict(o)
            o2["exec_date"] = nxt_day
            o2["deferred_count"] = o2.get("deferred_count", 0) + 1
            o2["status"] = "DEFERRED_LIMIT_DOWN"
            deferred.append(o2)
            executed_log.append({"date": day, "sleeve": o["sleeve"], "code": code, "side": "SELL",
                                 "status": "DEFERRED_LIMIT_DOWN", "ret_pct": round(ret * 100, 2)})
            continue

        frac = min(1.0, max(0.0, float(o.get("sell_frac", 1.0))))
        if frac >= 0.999 or o.get("target_value", 0) <= 0:
            gross_val = pos["mkt_value"]
            fee = _r2(gross_val * sell_cost)
            proceeds = _r2(gross_val - fee)
            pnl = _r2(proceeds - pos["cost_gross"])
            pnl_pct = round(pnl / pos["cost_gross"] * 100.0, 2) if pos["cost_gross"] > 0 else 0.0
            slv["cash"] = _r2(slv["cash"] + proceeds)
            slv["realized_pnl"] = _r2(slv["realized_pnl"] + pnl)
            slv["total_fees"] = _r2(slv["total_fees"] + fee)
            trade = {
                "code": code,
                "name": pos["name"],
                "entry_date": pos["entry_date"],
                "exit_date": day,
                "entry_price": pos["entry_price"],
                "exit_price": pos["last_price"],
                "shares": pos["shares"],
                "cost_gross": pos["cost_gross"],
                "proceeds": proceeds,
                "sell_fee": fee,
                "pnl": pnl,
                "pnl_pct": pnl_pct,
                "hold_days": pos["hold_days"],
                "reason": o.get("reason", ""),
            }
            slv["trades"].append(trade)
            del slv["positions"][code]
            executed_log.append({"date": day, "sleeve": o["sleeve"], "code": code, "side": "SELL",
                                 "status": "FILLED", "pnl": pnl, "pnl_pct": pnl_pct, "reason": o.get("reason", "")})
        else:
            # 部分減碼（水位下調或再平衡）
            gross_val = _r2(pos["mkt_value"] * frac)
            sell_shares = max(1, int(round(pos["shares"] * frac)))
            if sell_shares >= pos["shares"]:
                sell_shares = pos["shares"] - 1
            if sell_shares <= 0:
                continue
            real_frac = sell_shares / pos["shares"]
            gross_val = _r2(pos["mkt_value"] * real_frac)
            cost_part = _r2(pos["cost_gross"] * real_frac)
            cost_net_part = _r2(pos["cost_net"] * real_frac)
            fee = _r2(gross_val * sell_cost)
            proceeds = _r2(gross_val - fee)
            pnl = _r2(proceeds - cost_part)
            slv["cash"] = _r2(slv["cash"] + proceeds)
            slv["realized_pnl"] = _r2(slv["realized_pnl"] + pnl)
            slv["total_fees"] = _r2(slv["total_fees"] + fee)
            pos["shares"] -= sell_shares
            pos["mkt_value"] = _r2(pos["mkt_value"] - gross_val)
            pos["cost_gross"] = _r2(pos["cost_gross"] - cost_part)
            pos["cost_net"] = _r2(pos["cost_net"] - cost_net_part)
            slv["trades"].append({
                "code": code, "name": pos["name"], "entry_date": pos["entry_date"], "exit_date": day,
                "entry_price": pos["entry_price"], "exit_price": pos["last_price"], "shares": sell_shares,
                "cost_gross": cost_part, "proceeds": proceeds, "sell_fee": fee, "pnl": pnl,
                "pnl_pct": round(pnl / cost_part * 100.0, 2) if cost_part > 0 else 0.0,
                "hold_days": pos["hold_days"], "reason": f"部分減碼:{o.get('reason', '')}",
            })
            executed_log.append({"date": day, "sleeve": o["sleeve"], "code": code, "side": "TRIM",
                                 "status": "FILLED", "pnl": pnl, "reason": o.get("reason", "")})

    for o in buys:
        slv = ledger["sleeves"][o["sleeve"]]
        code = o["code"]
        px = _close_of(x, day, code)
        if not px:
            slv["skipped_orders"].append({"date": day, "code": code, "status": "SKIPPED_NO_PRICE", "reason": o.get("reason", "")})
            continue
        ret = _day_return(x, prev_day, day, code)
        if ret is not None and ret >= cfg["lock_up"]:
            slv["skipped_orders"].append({"date": day, "code": code, "status": "SKIPPED_LIMIT_UP",
                                          "ret_pct": round(ret * 100, 2), "reason": o.get("reason", "")})
            executed_log.append({"date": day, "sleeve": o["sleeve"], "code": code, "side": "BUY",
                                 "status": "SKIPPED_LIMIT_UP", "ret_pct": round(ret * 100, 2)})
            continue

        # 衛星倉不可重複持有同股；核心倉支援加碼至目標金額
        existing = slv["positions"].get(code)
        if existing and o["sleeve"] != "core":
            continue
        budget = min(float(o["budget"]), slv["cash"])
        if budget <= 100.0:
            continue

        max_net = budget / (1.0 + buy_cost)
        if lot_mode == "board":
            lot_px = px * 1000.0
            lots = int(max_net // lot_px)
            if lots == 0 and lot_px * (1.0 + buy_cost) <= min(slv["cash"], float(o["budget"]) * 1.25):
                lots = 1
            shares = lots * 1000
        else:
            shares = int(max_net // px)

        if shares <= 0:
            slv["skipped_orders"].append({"date": day, "code": code, "status": "SKIPPED_TOO_EXPENSIVE",
                                          "price": _r2(px), "budget": _r2(budget)})
            continue

        cost_net = _r2(shares * px)
        fee = _r2(cost_net * buy_cost)
        cost_gross = _r2(cost_net + fee)
        # 避免極端尾差使 cash 變 -0.01
        if cost_gross > slv["cash"]:
            shares -= (1000 if lot_mode == "board" else 1)
            if shares <= 0:
                continue
            cost_net = _r2(shares * px)
            fee = _r2(cost_net * buy_cost)
            cost_gross = _r2(cost_net + fee)

        slv["cash"] = _r2(slv["cash"] - cost_gross)
        slv["total_fees"] = _r2(slv["total_fees"] + fee)
        if existing:
            existing["shares"] += shares
            existing["cost_net"] = _r2(existing["cost_net"] + cost_net)
            existing["cost_gross"] = _r2(existing["cost_gross"] + cost_gross)
            existing["mkt_value"] = _r2(existing["mkt_value"] + cost_net)
            existing["peak_value"] = _r2(max(existing["peak_value"], existing["mkt_value"]))
            existing["last_price"] = _r2(px)
            existing["last_date"] = day
        else:
            slv["positions"][code] = {
                "code": code,
                "name": o.get("name") or x.uni.get(code, {}).get("name", code),
                "entry_date": day,
                "entry_price": _r2(px),
                "last_date": day,
                "last_price": _r2(px),
                "shares": shares,
                "cost_net": cost_net,
                "cost_gross": cost_gross,
                "mkt_value": cost_net,
                "peak_value": cost_net,
                "hold_days": 0,
                "meta": o.get("meta") or {},
            }
        executed_log.append({"date": day, "sleeve": o["sleeve"], "code": code, "side": "BUY",
                             "status": "FILLED", "shares": shares, "price": _r2(px), "cost_gross": cost_gross})

    ledger["pending_orders"] = future + deferred
    return executed_log


# ── Step C: 盤後產生 T+1 新委託單 ────────────────────────────────
def _has_pending(ledger, sleeve, code, side=None):
    return any(o["sleeve"] == sleeve and o["code"] == code and (side is None or o["side"] == side)
               for o in ledger["pending_orders"])


def generate_orders(ledger, x, feats, scan, day, force_core_entry=False, root=ROOT):
    cfg = ledger["config"]
    nxt = _next_day_after(x, day)
    rg = scan["regime"]
    tot_nav = total_nav(ledger)
    inst_ratios = sp.load_inst_ratios(day, windows=(5, 10), root=root, fallback_x=x)

    # 先取得全部現有持股的無前視診斷
    all_held = list({c for s in ledger["sleeves"].values() for c in s["positions"]})
    held_diag = sp.load_stock_diagnostics(all_held, day, x=x, root=root) if all_held else {}

    new_orders = []

    # ── 1. 核心倉 (core) ──
    core_slv = ledger["sleeves"]["core"]
    core_info = scan["core"]
    do_rebal = core_info["is_rebalance_day"] or force_core_entry

    if do_rebal:
        # 月換股（或首波建倉）：依 Top 10 + Top 15 緩衝區換股並對齊 Regime 水位
        target_codes = core_info["target"]
        target_nav = sleeve_nav(core_slv) * rg["core_weight"]
        per_stock = (target_nav / len(target_codes)) if target_codes else 0.0
        name_map = {r["code"]: r["name"] for r in core_info["ranked_top20"]}

        for c in list(core_slv["positions"]):
            if c not in target_codes and not _has_pending(ledger, "core", c, "SELL"):
                new_orders.append({
                    "signal_date": day, "exec_date": nxt, "sleeve": "core",
                    "code": c, "name": core_slv["positions"][c]["name"],
                    "side": "SELL", "sell_frac": 1.0,
                    "reason": "月換股汰換/排雷剔除",
                })
        for c in target_codes:
            pos = core_slv["positions"].get(c)
            if pos:
                # 續抱股水位超配超過 15% 則減碼、低配超過 15% 則加碼
                if pos["mkt_value"] > per_stock * 1.15 and per_stock > 0 and not _has_pending(ledger, "core", c, "SELL"):
                    trim_frac = (pos["mkt_value"] - per_stock) / pos["mkt_value"]
                    new_orders.append({
                        "signal_date": day, "exec_date": nxt, "sleeve": "core",
                        "code": c, "name": pos["name"], "side": "SELL",
                        "sell_frac": round(trim_frac, 4), "target_value": _r2(per_stock),
                        "reason": f"水位再平衡({int(rg['core_weight']*100)}%)",
                    })
                elif pos["mkt_value"] < per_stock * 0.85 and not _has_pending(ledger, "core", c, "BUY"):
                    add_budget = _r2(per_stock - pos["mkt_value"])
                    if add_budget >= 2000:
                        new_orders.append({
                            "signal_date": day, "exec_date": nxt, "sleeve": "core",
                            "code": c, "name": pos["name"], "side": "BUY",
                            "budget": add_budget,
                            "reason": f"水位再平衡補倉({int(rg['core_weight']*100)}%)",
                        })
            else:
                if per_stock >= 2000 and not _has_pending(ledger, "core", c, "BUY"):
                    new_orders.append({
                        "signal_date": day, "exec_date": nxt, "sleeve": "core",
                        "code": c, "name": name_map.get(c, c), "side": "BUY",
                        "budget": _r2(per_stock),
                        "reason": "首波防禦建倉" if force_core_entry and not core_info["is_rebalance_day"] else "月換股新進Top10",
                    })
    else:
        # 月間黑天鵝風控：單檔還原虧損 <= -15% 或新觸發投信停損週 → 止損出場（當月不補新股）
        for c, pos in core_slv["positions"].items():
            if _has_pending(ledger, "core", c, "SELL"):
                continue
            pnl_pct = pos["mkt_value"] / pos["cost_gross"] - 1.0 if pos["cost_gross"] > 0 else 0.0
            dg = held_diag.get(c) or {}
            reason = None
            if pnl_pct <= cfg["core_stop_loss"]:
                reason = f"月間止損({pnl_pct*100:+.1f}%)"
            elif dg.get("sl"):
                reason = f"月間投信停損週(賣{dg['sl']['sold']}%)"
            if reason:
                new_orders.append({
                    "signal_date": day, "exec_date": nxt, "sleeve": "core",
                    "code": c, "name": pos["name"], "side": "SELL", "sell_frac": 1.0,
                    "reason": reason,
                })

    # ── 2. 衛星 S1 處置股 (sat_disp) ──
    disp_slv = ledger["sleeves"]["sat_disp"]
    for c, pos in disp_slv["positions"].items():
        if _has_pending(ledger, "sat_disp", c, "SELL"):
            continue
        end_d = (pos.get("meta") or {}).get("end_date")
        if end_d and nxt >= end_d:
            new_orders.append({
                "signal_date": day, "exec_date": nxt, "sleeve": "sat_disp",
                "code": c, "name": pos["name"], "side": "SELL", "sell_frac": 1.0,
                "reason": f"處置最後一日({end_d})賣出",
            })

    disp_active = len(disp_slv["positions"]) + sum(1 for o in ledger["pending_orders"] if o["sleeve"] == "sat_disp" and o["side"] == "BUY")
    disp_active -= sum(1 for o in new_orders if o["sleeve"] == "sat_disp" and o["side"] == "SELL")
    disp_slots = max(0, disp_slv["max_positions"] - disp_active)
    sat_unit = _r2(tot_nav * rg["sat_cap_pct"])
    for r in [x_ for x_ in scan["sat_disp"] if x_["passed"]][:disp_slots]:
        c = r["code"]
        if c in disp_slv["positions"] or _has_pending(ledger, "sat_disp", c, "BUY"):
            continue
        new_orders.append({
            "signal_date": day, "exec_date": r["start_date"], "sleeve": "sat_disp",
            "code": c, "name": r["name"], "side": "BUY", "budget": sat_unit,
            "reason": f"處置第1日買進(前20日{r['ret20_pct']:+.1f}%)",
            "meta": {"start_date": r["start_date"], "end_date": r["end_date"]},
        })

    # ── 3. 衛星 S2 主力籌碼 (sat_chip) ──
    chip_slv = ledger["sleeves"]["sat_chip"]
    for c, pos in chip_slv["positions"].items():
        if _has_pending(ledger, "sat_chip", c, "SELL"):
            continue
        pnl_pct = pos["mkt_value"] / pos["cost_gross"] - 1.0 if pos["cost_gross"] > 0 else 0.0
        dg = held_diag.get(c) or {}
        mf_p = dg.get("mf_p")
        reason = None
        if pos["hold_days"] >= cfg["chip_hold_days"] - 1:
            reason = f"持有滿{cfg['chip_hold_days']}日到期"
        elif pnl_pct <= cfg["chip_stop_loss"]:
            reason = f"停損出場({pnl_pct*100:+.1f}%)"
        elif dg.get("sl"):
            reason = "觸發投信停損週"
        elif mf_p and len(mf_p) >= 2 and mf_p[1] is not None and mf_p[1] <= -1.5:
            reason = f"主力5日轉大賣({mf_p[1]:+.2f}%)"
        if reason:
            new_orders.append({
                "signal_date": day, "exec_date": nxt, "sleeve": "sat_chip",
                "code": c, "name": pos["name"], "side": "SELL", "sell_frac": 1.0,
                "reason": reason,
            })

    chip_active = len(chip_slv["positions"]) + sum(1 for o in ledger["pending_orders"] if o["sleeve"] == "sat_chip" and o["side"] == "BUY")
    chip_active -= sum(1 for o in new_orders if o["sleeve"] == "sat_chip" and o["side"] == "SELL")
    chip_slots = max(0, chip_slv["max_positions"] - chip_active)
    for r in scan["sat_chip"]:
        if chip_slots <= 0:
            break
        c = r["code"]
        if c in chip_slv["positions"] or _has_pending(ledger, "sat_chip", c, "BUY"):
            continue
        new_orders.append({
            "signal_date": day, "exec_date": nxt, "sleeve": "sat_chip",
            "code": c, "name": r["name"], "side": "BUY", "budget": sat_unit,
            "reason": f"主力實驗({','.join(r['tags'])})",
        })
        chip_slots -= 1

    # ── 4. 衛星 S3 土洋本比 (sat_inst) ──
    inst_slv = ledger["sleeves"]["sat_inst"]
    for c, pos in inst_slv["positions"].items():
        if _has_pending(ledger, "sat_inst", c, "SELL"):
            continue
        pnl_pct = pos["mkt_value"] / pos["cost_gross"] - 1.0 if pos["cost_gross"] > 0 else 0.0
        dg = held_diag.get(c) or {}
        ir5 = (inst_ratios.get(c) or {}).get(5)
        reason = None
        if pos["hold_days"] >= cfg["inst_hold_days"] - 1:
            reason = f"持有滿{cfg['inst_hold_days']}日到期"
        elif pnl_pct <= cfg["inst_stop_loss"]:
            reason = f"停損出場({pnl_pct*100:+.1f}%)"
        elif dg.get("sl"):
            reason = "觸發投信停損週"
        elif ir5 and ir5["f_ratio"] < 0 and ir5["t_ratio"] < 0 and ir5["ft_ratio"] <= -1.0:
            reason = f"土洋5日雙賣反轉({ir5['ft_ratio']:+.2f}%)"
        if reason:
            new_orders.append({
                "signal_date": day, "exec_date": nxt, "sleeve": "sat_inst",
                "code": c, "name": pos["name"], "side": "SELL", "sell_frac": 1.0,
                "reason": reason,
            })

    inst_active = len(inst_slv["positions"]) + sum(1 for o in ledger["pending_orders"] if o["sleeve"] == "sat_inst" and o["side"] == "BUY")
    inst_active -= sum(1 for o in new_orders if o["sleeve"] == "sat_inst" and o["side"] == "SELL")
    inst_slots = max(0, inst_slv["max_positions"] - inst_active)
    for r in scan["sat_inst"]:
        if inst_slots <= 0:
            break
        c = r["code"]
        if c in inst_slv["positions"] or _has_pending(ledger, "sat_inst", c, "BUY"):
            continue
        new_orders.append({
            "signal_date": day, "exec_date": nxt, "sleeve": "sat_inst",
            "code": c, "name": r["name"], "side": "BUY", "budget": sat_unit,
            "reason": f"土洋同買5日({r['ft_5d']:+.2f}%)",
        })
        inst_slots -= 1

    ledger["pending_orders"].extend(new_orders)
    return new_orders


# ── Step D: 七條平行 Shadow Benchmarks ───────────────────────────
def update_benchmarks(ledger, x, feats, scan, day, force_core_entry=False, root=ROOT):
    bm = ledger["benchmarks"]
    prev_day = ledger["last_processed_date"]
    cfg = ledger["config"]
    round_trip_cost = cfg["buy_cost"] + cfg["sell_cost"]

    # 1. TWII
    twii_now = float(x.twii.loc[day]) if day in x.twii.index and math.isfinite(x.twii.loc[day]) else None
    if twii_now:
        if bm["twii"]["last_val"]:
            bm["twii"]["nav"] = round(bm["twii"]["nav"] * (twii_now / bm["twii"]["last_val"]), 6)
        bm["twii"]["last_val"] = twii_now

    # 2. 全市場流動股等權（含掛牌與 2,000 萬門檻）
    if prev_day and prev_day in x.close.index:
        uni_prev = sp.core_universe_mask(x, prev_day)
        rets = (x.close.loc[day] / x.close.loc[prev_day] - 1.0)[uni_prev]
        rets = rets[np.isfinite(rets)]
        if len(rets):
            bm["all_eq"]["nav"] = round(bm["all_eq"]["nav"] * (1.0 + float(rets.mean())), 6)

    # 3~7. 籃子型 Shadow Strategies：先算既有籃子今日報酬，再撮合今日待換股籃子，最後於換股日掛出明日新籃子
    def step_basket(key, target_fn, is_rebal_now, weight=1.0):
        st = bm[key]
        # 既有籃子當日報酬
        if prev_day and st["held"]:
            w_eff = st.get("weight", 1.0)
            rs = [r for c in st["held"] if (r := _day_return(x, prev_day, day, c)) is not None]
            if rs:
                st["nav"] = round(st["nav"] * (1.0 + w_eff * float(np.mean(rs))), 6)
        # 執行今日到期的換股籃子（跳過鎖漲停，換手部分扣來回 0.785%）
        pend = st.get("pending")
        if pend and pend["exec_date"] <= day:
            cand = [c for c in pend["codes"] if (_day_return(x, prev_day, day, c) or 0.0) < cfg["lock_up"]]
            old_set = set(st["held"])
            new_set = set(cand)
            new_w = pend.get("weight", 1.0)
            if new_set:
                turn = 1.0 - len(new_set & old_set) / len(new_set)
                st["nav"] = round(st["nav"] * (1.0 - new_w * turn * round_trip_cost), 6)
            elif old_set:
                st["nav"] = round(st["nav"] * (1.0 - st.get("weight", 1.0) * cfg["sell_cost"]), 6)
            st["held"] = cand
            st["weight"] = new_w
            st["pending"] = None
        # 盤後若為換股日，產生明日目標籃子
        if is_rebal_now:
            st["pending"] = {"exec_date": _next_day_after(x, day), "codes": target_fn(), "weight": weight}

    rebal_inc_init = scan["core"]["is_rebalance_day"] or force_core_entry
    rebal_strict = scan["core"]["is_rebalance_day"]

    uni = sp.core_universe_mask(x, day)
    has_rev = "revAcc" in feats and day in feats["revAcc"].index
    if has_rev:
        ra, r6, rc = feats["revAcc"].loc[day], feats["rev6"].loc[day], feats["revCalm"].loc[day]
        b_all = [c for c in x.codes if bool((uni & (ra >= 5.0) & (r6 >= 10.0) & (rc <= 20.0)).fillna(False).loc[c])]
    else:
        b_all = []

    def raw_b_top10():
        if not b_all:
            return []
        s1 = feats["revAcc"].loc[day, b_all].rank(pct=True)
        s2 = (-feats["revCalm"].loc[day, b_all]).rank(pct=True)
        return (s1 + s2).sort_values(ascending=False).index.tolist()[:sp.CORE_TOP_N]

    inst10 = sp.load_inst_ratios(day, windows=(10,), root=root, fallback_x=x) if rebal_inc_init else {}
    step_basket("b_full", lambda: b_all, rebal_inc_init, 1.0)
    step_basket("b_top10_raw", raw_b_top10, rebal_inc_init, 1.0)
    step_basket("b_inst_ft", lambda: [c for c in b_all if ((inst10.get(c) or {}).get(10) or {}).get("ft_ratio", -999) > 0.5], rebal_inc_init, 1.0)
    step_basket("b_inst_t", lambda: [c for c in b_all if ((inst10.get(c) or {}).get(10) or {}).get("t_ratio", -999) > 0.1], rebal_inc_init, 1.0)
    # 嚴格等正式換股日（如 1/12）才啟動的對照組
    step_basket("core_strict_rebal", lambda: scan["core"]["target"], rebal_strict, scan["regime"]["core_weight"])


# ── 主步進函式（冪等） ──────────────────────────────────────────
def step_day(ledger, x, feats, day=None, force_core_entry=False, root=ROOT):
    day = day or x.last
    if day not in x.days:
        raise ValueError(f"日期 {day} 不在有效交易日內（最新：{x.last}）")
    if ledger["last_processed_date"] and day <= ledger["last_processed_date"]:
        return {"skipped": True, "date": day, "reason": f"已處理過 {ledger['last_processed_date']}"}

    if ledger["live_start_date"] is None:
        ledger["live_start_date"] = _next_day_after(x, day)

    # A. 盯市
    mark_to_market(ledger, x, day)
    # B. 撮合今日到期委託單
    exec_log = execute_pending_orders(ledger, x, day)
    # C. 盤後掃描與掛 T+1 委託單
    held_core = list(ledger["sleeves"]["core"]["positions"].keys())
    scan = sp.run_scan(x=x, feats=feats, day=day, held_core=held_core, root=root)
    new_orders = generate_orders(ledger, x, feats, scan, day, force_core_entry=force_core_entry, root=root)
    # D. 更新 Shadow Benchmarks
    update_benchmarks(ledger, x, feats, scan, day, force_core_entry=force_core_entry, root=root)

    # E. 紀錄當日淨值快照
    tot = total_nav(ledger)
    init_cap = ledger["config"]["initial_capital"]
    cash_tot = _r2(sum(s["cash"] for s in ledger["sleeves"].values()))
    invested_pct = round((1.0 - cash_tot / tot) * 100.0, 1) if tot > 0 else 0.0
    snap = {
        "date": day,
        "regime": scan["regime"]["state"],
        "breadth": scan["regime"]["breadth_pct"],
        "nav": tot,
        "ret_pct": round((tot / init_cap - 1.0) * 100.0, 2),
        "cash": cash_tot,
        "invested_pct": invested_pct,
        "sleeves": {
            k: {
                "nav": sleeve_nav(s),
                "ret_pct": round((sleeve_nav(s) / s["initial_capital"] - 1.0) * 100.0, 2),
                "n_pos": len(s["positions"]),
            }
            for k, s in ledger["sleeves"].items()
        },
        "benchmarks": {k: round((v["nav"] - 1.0) * 100.0, 2) for k, v in ledger["benchmarks"].items()},
    }
    ledger["nav_history"].append(snap)
    ledger["last_processed_date"] = day

    errs = check_accounting_identity(ledger)
    if errs:
        raise RuntimeError("模擬倉會計校驗失敗：" + "；".join(errs))

    return {"skipped": False, "date": day, "scan": scan, "executed": exec_log, "new_orders": new_orders, "snapshot": snap}


def format_status(ledger):
    """格式化輸出模擬倉總覽、各子帳表現、持倉與待執行委託單。"""
    tot = total_nav(ledger)
    init_cap = ledger["config"]["initial_capital"]
    tot_ret = (tot / init_cap - 1.0) * 100.0
    cash_tot = sum(s["cash"] for s in ledger["sleeves"].values())
    inv_pct = (1.0 - cash_tot / tot) * 100.0 if tot > 0 else 0.0

    # 計算 MDD
    navs = [h["nav"] for h in ledger["nav_history"]] or [init_cap]
    peak = navs[0]
    mdd = 0.0
    for v in navs:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1.0)

    lines = [
        f"- 資料日：`{ledger['last_processed_date'] or '尚未執行'}`｜起算成交日：`{ledger['live_start_date'] or '待啟動'}`｜模式：`{ledger['config']['lot_mode']}`",
        f"- 總淨值：**NT\\${tot:,.0f}**（初始 NT\\${init_cap:,.0f}，總報酬 **{tot_ret:+.2f}%**，最大回檔 **{mdd*100:.2f}%**，持股水位 **{inv_pct:.1f}%**）",
        "",
        "| 子帳 | 性質 | 初始本金 | 最新淨值 | 報酬 | 現金 | 持倉數 | 已平倉筆數 | 累計費用 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for k, s in ledger["sleeves"].items():
        nv = sleeve_nav(s)
        rt = (nv / s["initial_capital"] - 1.0) * 100.0
        lines.append(
            f"| `{k}` {s['label']} | {s['status']} | {s['initial_capital']:,.0f} | {nv:,.0f} | {rt:+.2f}% | "
            f"{s['cash']:,.0f} | {len(s['positions'])}/{s['max_positions']} | {len(s['trades'])} | {s['total_fees']:,.0f} |"
        )

    bm = ledger["benchmarks"]
    bm_labels = [
        ("twii", "大盤加權 (TWII)"),
        ("all_eq", "全市場流動等權"),
        ("b_full", "原版 B 全買滿倉"),
        ("b_top10_raw", "B Top10 無排雷滿倉"),
        ("b_inst_ft", "B + 10日土洋本比>0.5%"),
        ("b_inst_t", "B + 10日投本比>0.1%"),
        ("core_strict_rebal", "核心嚴格等月換股日版"),
    ]
    lines += [
        "",
        "### 對照組累計報酬（Shadow Benchmarks）",
        "",
        "| 對照基準 | 累計報酬 | 目前成分數 |",
        "|---|---:|---:|",
    ]
    for k, lab in bm_labels:
        v = bm[k]
        n_c = len(v["held"]) if "held" in v else "—"
        lines.append(f"| {lab} | {(v['nav']-1)*100:+.2f}% | {n_c} |")

    # 持倉明細
    pos_rows = []
    for k, s in ledger["sleeves"].items():
        for c, p in sorted(s["positions"].items()):
            pnl = p["mkt_value"] - p["cost_gross"]
            pnl_pct = pnl / p["cost_gross"] * 100.0 if p["cost_gross"] > 0 else 0.0
            pos_rows.append(
                f"| `{k}` | `{c}` {p['name']} | {p['entry_date']} | {p['shares']:,} | {p['entry_price']:.1f} → {p['last_price']:.1f} | "
                f"{p['mkt_value']:,.0f} | {pnl:+,.0f} ({pnl_pct:+.1f}%) | {p['hold_days']}d |"
            )
    if pos_rows:
        lines += [
            "",
            "### 目前持倉明細",
            "",
            "| 子帳 | 標的 | 建倉日 | 股數 | 均價→現價 | 含息市值 | 未實現損益 | 天數 |",
            "|---|---|---|---:|---|---:|---|---:|",
            *pos_rows,
        ]

    # 待執行委託單
    if ledger["pending_orders"]:
        lines += [
            "",
            f"### 待執行委託單（{len(ledger['pending_orders'])} 筆，將於次一交易日收盤撮合）",
            "",
            "| 預計執行日 | 子帳 | 方向 | 標的 | 金額／比例 | 理由 |",
            "|---|---|---|---|---:|---|",
        ]
        for o in ledger["pending_orders"]:
            amt_s = f"NT\\${o['budget']:,.0f}" if o["side"] == "BUY" else f"賣出 {o.get('sell_frac', 1.0)*100:.0f}%"
            lines.append(f"| {o['exec_date']} | `{o['sleeve']}` | **{o['side']}** | `{o['code']}` {o.get('name', '')} | {amt_s} | {o.get('reason', '')} |")

    return "\n".join(lines)


def run_audit_replay(replay_days=40, capital=2_000_000, lot_mode="odd"):
    """以最近 N 個交易日於記憶體回放驗證引擎（絕不改寫正式帳本，嚴格標示樣本內驗收）。"""
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    x = screener.Data()
    feats = screener.features(x)
    days = x.days[-replay_days:]
    ledger = init_ledger(capital=capital, lot_mode=lot_mode, created_date=days[0], path=None)

    skip_up = defer_dn = fills = 0
    for i, d in enumerate(days):
        res = step_day(ledger, x, feats, day=d, force_core_entry=(i == 0))
        for ev in res["executed"]:
            if ev["status"] == "FILLED":
                fills += 1
            elif ev["status"] == "SKIPPED_LIMIT_UP":
                skip_up += 1
            elif ev["status"] == "DEFERRED_LIMIT_DOWN":
                defer_dn += 1

    errs = check_accounting_identity(ledger)
    header = (
        f"=== 系統回放驗收（{days[0]} ～ {days[-1]}，共 {len(days)} 個交易日）===\n"
        f"⚠️ 注意：此為撮合與會計引擎驗收（2026-12-25 前資料已看過，非樣本外實戰成績；歷史無 chip.json 故 sat_chip 略過）。\n"
        f"成交 {fills} 筆｜鎖漲停跳過 {skip_up} 筆｜鎖跌停順延 {defer_dn} 筆｜會計異常 {len(errs)} 項\n"
    )
    return header + "\n" + format_status(ledger), ledger, errs


def main(argv=None):
    ap = argparse.ArgumentParser(description="雙軌實戰模擬倉（Paper Trading）")
    ap.add_argument("--ledger", default=DEFAULT_LEDGER, help="帳本 JSON 路徑（預設 logs/paper_portfolio/portfolio.json）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="初始化模擬倉帳本")
    p_init.add_argument("--capital", type=float, default=2_000_000, help="總本金（預設 200 萬）")
    p_init.add_argument("--lot-mode", choices=("odd", "board"), default="odd", help="odd=零股(預設) / board=整張")
    p_init.add_argument("--date", help="建立日期（預設今日）")
    p_init.add_argument("--overwrite", action="store_true", help="覆蓋既有帳本")

    p_step = sub.add_parser("step", help="推進一個交易日（盯市→撮合→產出明日委託單→輸出報告）")
    p_step.add_argument("--date", help="指定交易日（預設最新交易日）")
    p_step.add_argument("--force-core-entry", action="store_true", help="非月換股日亦依當日水位建立核心首波倉位")
    p_step.add_argument("--no-report", action="store_true", help="不寫入每日 Markdown 報告")

    sub.add_parser("status", help="顯示模擬倉現況與對照組績效")

    p_aud = sub.add_parser("audit", help="以最近 N 個交易日於記憶體回放驗收引擎（不碰正式帳本）")
    p_aud.add_argument("--replay-days", type=int, default=40, help="回放交易日數（預設 40）")
    p_aud.add_argument("--capital", type=float, default=2_000_000)
    p_aud.add_argument("--lot-mode", choices=("odd", "board"), default="odd")

    a = ap.parse_args(argv)
    warnings.filterwarnings("ignore", category=RuntimeWarning)

    if a.cmd == "init":
        ledger = init_ledger(capital=a.capital, lot_mode=a.lot_mode, created_date=a.date, path=a.ledger, overwrite=a.overwrite)
        print(f"已初始化模擬倉：{a.ledger}（本金 NT${ledger['config']['initial_capital']:,.0f}，模式 {a.lot_mode}）")
        return 0

    if a.cmd == "status":
        ledger = load_ledger(a.ledger)
        print(format_status(ledger))
        return 0

    if a.cmd == "audit":
        txt, _, errs = run_audit_replay(replay_days=a.replay_days, capital=a.capital, lot_mode=a.lot_mode)
        print(txt)
        return 1 if errs else 0

    if a.cmd == "step":
        ledger = load_ledger(a.ledger)
        x = screener.Data()
        feats = screener.features(x)
        res = step_day(ledger, x, feats, day=a.date, force_core_entry=a.force_core_entry)
        if res["skipped"]:
            print(f"略過 {res['date']}：{res['reason']}")
            return 0
        _atomic_write_json(a.ledger, ledger)
        summary = format_status(ledger)
        if not a.no_report:
            report_path = os.path.join(os.path.dirname(os.path.abspath(a.ledger)), f"report_{res['date']}.md")
            with open(report_path, "w", encoding="utf-8") as f:
                f.write(sp.render_markdown_report(res["scan"], portfolio_summary=summary))
            print(f"已更新模擬倉（{res['date']}）並輸出報告：{report_path}")
        print(summary)
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
