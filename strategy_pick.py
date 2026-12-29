# -*- coding: utf-8 -*-
"""
strategy_pick.py — 雙軌實戰選股、盤面水位與自動排雷引擎。

    python strategy_pick.py                                           # 以最新交易日資料產出選股與排雷摘要
    python strategy_pick.py --date 2026-12-29                         # 指定交易日（嚴格無前視偏差）
    python strategy_pick.py --report logs/paper_portfolio/report.md   # 輸出完整 Markdown 體檢報告
    python strategy_pick.py --json                                    # 輸出結構化 JSON 供模擬倉消費

架構與實證原則（見 選股回測紀錄.md）：
  1. 盤面 Regime 與水位（無調參市場寬度階梯＋波動上限）：
     - breadth = 流動性母體內收盤站上 60MA 的比例；搭配 TWII vs 60MA、20 日年化波動率。
     - BULL(100%) / VOL_CAP(50%) / CAUTION(60% 或 45%) / BEAR(30%)。
  2. 核心倉（VERIFIED_16Y，月換股）：
     - 底層為 16 年三期驗證通過的組合 B：revAcc ≥ 5、rev6 ≥ 10%、revCalm ≤ 20、成交值 ≥ 2,000 萬、股價 ≥ 5 元。
     - 濃縮 Top 10 採單調性排序 score = rank_pct(revAcc) + rank_pct(-revCalm)，附 Top 15 低換手緩衝區。
     - 自動排雷：投信停損週（fl.sl）、近 30 日內部人賣出（noInsider < 30）、高波動擁擠股（notCrowded ≥ 6）、
       主力近 20 日極端倒貨（mf_20d ≤ -3.0%）。不把「個股站上季線」當硬濾網（空頭期會過度集中惡化 MDD）。
  3. 衛星倉（嚴格分帳）：
     - S1 處置股（SEMI_VERIFIED）：明日進處置第 1 日、ret20 > 0%、無內部人賣出、處置最後一日賣出。
     - S2 主力籌碼（EXPERIMENTAL）：chip.json quiet / all / rank20 + 營收非衰退 + 排雷。
     - S3 土洋本比（EXPERIMENTAL）：institutional/*.json + issued_shares.json 5 日土洋同買共振 + 營收非衰退 + 排雷。
"""
import argparse
import bisect
import json
import math
import os
import sys
import warnings
from datetime import date, timedelta

import numpy as np
import pandas as pd

import buyback as bb
import disposal
import revenue
import screener
import stock_pages
import trust_view
from tw_calendar import next_trading_day

ROOT = os.path.dirname(os.path.abspath(__file__))

# ── 策略常數（上線前定死，避免看結果漂移） ──────────────────────
CORE_UNI_MIN_VALUE = 2e7        # 近 20 日均成交值 ≥ 2,000 萬（對齊 screener_live.py）
CORE_UNI_MIN_CLOSE = 5.0        # 收盤價 ≥ 5 元
CORE_UNI_MIN_DAYS = 60          # 掛牌滿 60 個交易日
CORE_TOP_N = 10                 # 核心目標檔數
CORE_BUFFER_N = 15              # 已持有標的續抱緩衝區名次
CORE_MF_DUMP_CUTOFF = -3.0      # 主力近 20 日倒貨熔斷門檻（% 自由流通股本）
CORE_NO_INSIDER_DAYS = 30       # 近 30 日無大股東／內部人申報賣出
CORE_CROWDED_ETFS = 6           # 排除 ≥ 6 檔主動 ETF 的高波動擁擠股

SAT_CHIP_MIN_VALUE = 5e7        # 主力實驗軌最低日均成交 5,000 萬
SAT_CHIP_RANK20_TOP = 15        # rank['20'] 前 15 名且 20 日買超 ≥ 2.0%
SAT_CHIP_RANK20_PCT = 2.0

SAT_INST_MIN_VALUE = 5e7        # 土洋本比實驗軌最低日均成交 5,000 萬
SAT_INST_F_MIN = 0.20           # 5 日外本比 ≥ 0.20%
SAT_INST_T_MIN = 0.20           # 5 日投本比 ≥ 0.20%
SAT_INST_FT_MIN = 1.00          # 5 日土洋本比合計 ≥ 1.00%


def _f(v, digits=2):
    if v is None:
        return None
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return None
    return round(fv, digits) if math.isfinite(fv) else None


def _jload(rel_or_abs):
    path = rel_or_abs if os.path.isabs(rel_or_abs) else os.path.join(ROOT, rel_or_abs)
    return bb._jload(path)


# ── 1. 盤面 Regime 與水位控制 ──────────────────────────────────
def compute_regime(x, day=None):
    """計算指定交易日的盤面狀態與目標水位（純用 <= day 資料）。"""
    day = day or x.last
    if day not in x.days:
        raise ValueError(f"交易日 {day} 不在股價序列內（最新：{x.last}）")
    idx = x.days.index(day)
    twii = x.twii.iloc[:idx + 1].dropna()
    close = float(twii.iloc[-1]) if len(twii) else np.nan
    ma20 = float(twii.rolling(20, min_periods=10).mean().iloc[-1]) if len(twii) >= 10 else np.nan
    ma60 = float(twii.rolling(60, min_periods=40).mean().iloc[-1]) if len(twii) >= 40 else np.nan
    ma120 = float(twii.rolling(120, min_periods=80).mean().iloc[-1]) if len(twii) >= 80 else np.nan
    high60 = float(twii.rolling(60, min_periods=20).max().iloc[-1]) if len(twii) >= 20 else np.nan
    ret = twii.pct_change().dropna()
    vol20 = float(ret.tail(20).std(ddof=1) * math.sqrt(252) * 100) if len(ret) >= 15 else np.nan

    liq = x.liquid.loc[day].fillna(False)
    liq_n = int(liq.sum())
    above_ma60 = int(((x.ma60.loc[day] >= 0) & liq).sum()) if liq_n else 0
    breadth = (above_ma60 / liq_n * 100.0) if liq_n else np.nan

    twii_above_ma60 = bool(math.isfinite(close) and math.isfinite(ma60) and close >= ma60)
    high_vol = bool(math.isfinite(vol20) and vol20 >= 35.0)

    if not math.isfinite(breadth) or breadth < 35.0:
        state, core_weight, sat_cap_pct = "BEAR", 0.30, 0.025
        note = "空頭防禦：市場寬度低於 35%，核心倉壓至 30% 水位、衛星單筆減半至 2.5%。"
    elif breadth < 50.0:
        state = "CAUTION"
        core_weight = 0.45 if high_vol else 0.60
        sat_cap_pct = 0.035
        note = f"震盪防禦：市場寬度 35–50%{' 且高波動壓倉' if high_vol else ''}，核心倉維持 {int(core_weight*100)}%。"
    elif not twii_above_ma60 or high_vol:
        state, core_weight, sat_cap_pct = "VOL_CAP", 0.50, 0.035
        note = "高波警戒：寬度雖 ≥ 50%，但大盤未站穩季線或年化波動 ≥ 35%，核心倉上限 50%。"
    else:
        state, core_weight, sat_cap_pct = "BULL", 1.00, 0.050
        note = "多頭擴張：寬度 ≥ 50%、大盤站上季線且波動受控，核心倉 100% 滿水位。"

    return {
        "date": day,
        "twii": _f(close, 1),
        "ma20": _f(ma20, 1),
        "ma60": _f(ma60, 1),
        "ma120": _f(ma120, 1),
        "vs_ma60_pct": _f((close / ma60 - 1) * 100, 1) if math.isfinite(close) and math.isfinite(ma60) and ma60 else None,
        "from_high60_pct": _f((close / high60 - 1) * 100, 1) if math.isfinite(close) and math.isfinite(high60) and high60 else None,
        "vol20_pct": _f(vol20, 1),
        "breadth_pct": _f(breadth, 1),
        "breadth_n": [above_ma60, liq_n],
        "state": state,
        "core_weight": core_weight,
        "sat_cap_pct": sat_cap_pct,
        "note": note,
    }


# ── 2. 土洋買賣比（與 js/tabs/inst.js 100% 同口徑） ──────────────
def load_inst_ratios(day, windows=(1, 3, 5, 10), root=ROOT, fallback_x=None):
    """計算各股 1/3/5/10 日土洋本比、外本比、投本比、土洋金額（排除 00 開頭 ETF）。

    優先使用 institutional/index.json + institutional/{date}.json + issued_shares.json
    （與前端 js/tabs/inst.js 同一公式，避免彈性面額股 * 被資本額÷10 放大）。
    若歷史日期缺少 institutional 檔案且傳入 fallback_x，則退回 x.flows 計算（不偷看未來）。
    回傳 {code: {w: {ft_ratio, f_ratio, t_ratio, ft_amt, f_amt, t_amt, lots, dates}}}。
    """
    shares_doc = bb._jload(os.path.join(root, "issued_shares.json")) or {}
    shares_map = shares_doc.get("shares") or {}
    inst_idx = bb._jload(os.path.join(root, "institutional", "index.json")) or []
    max_w = max(windows)

    # inst_idx 由新到舊；只取 <= day 的前 max_w 天（嚴格不偷看未來）
    avail_dates = [it["date"] for it in inst_idx if it.get("date") and it["date"] <= day][:max_w]

    daily_rows = []
    for d in avail_dates:
        doc = bb._jload(os.path.join(root, "institutional", f"{d}.json")) or {}
        rows = (doc.get("stocks") or {}).get("rows") or []
        if rows:
            daily_rows.append((d, rows))

    out = {}
    if daily_rows and shares_map:
        for w in windows:
            slice_days = daily_rows[:w]
            if len(slice_days) < w:
                continue
            agg = {}
            used_dates = [d for d, _ in slice_days]
            # 由新到舊走訪：先遇到的收盤價即為 day（或區間內最近一日）收盤價，與 inst.js 一致
            for _, rows in slice_days:
                for row in rows:
                    code, name, mkt, close, f, t, dl = row[0], row[1], row[2], row[3], row[4], row[5], row[6]
                    if code.startswith("00"):
                        continue
                    issued = shares_map.get(code)
                    if not issued:
                        continue
                    cur = agg.get(code)
                    if cur is None:
                        agg[code] = [name, mkt, close or 0.0, f or 0, t or 0, dl or 0, issued]
                    else:
                        cur[3] += (f or 0)
                        cur[4] += (t or 0)
                        cur[5] += (dl or 0)
            for code, (name, mkt, close, f, t, dl, issued) in agg.items():
                ft = f + t
                out.setdefault(code, {})[w] = {
                    "name": name,
                    "mkt": mkt,
                    "close": close,
                    "ft_ratio": round(ft / issued * 100.0, 4),
                    "f_ratio": round(f / issued * 100.0, 4),
                    "t_ratio": round(t / issued * 100.0, 4),
                    "ft_amt": round(ft * close / 1e8, 3),
                    "f_amt": round(f * close / 1e8, 3),
                    "t_amt": round(t * close / 1e8, 3),
                    "lots": round(ft / 1000.0, 1),
                    "dates": [used_dates[-1], used_dates[0]],
                }
        return out

    # Fallback：當歷史回放超出 institutional/index.json 或測試使用 synthetic Data
    if fallback_x is not None and day in fallback_x.flows["f"].index:
        f_df = fallback_x.flows["f"].loc[:day]
        t_df = fallback_x.flows["t"].loc[:day]
        c_row = fallback_x.close.loc[day]
        sh_series = fallback_x.shares
        for w in windows:
            if len(f_df) < w:
                continue
            fs = f_df.tail(w).sum()
            ts = t_df.tail(w).sum()
            d_span = [str(f_df.index[-w]), str(f_df.index[-1])]
            for code in fallback_x.codes:
                if code.startswith("00"):
                    continue
                issued = shares_map.get(code) or float(sh_series.get(code, 0) or 0)
                if not issued or not math.isfinite(issued):
                    continue
                fv, tv = float(fs.get(code, 0) or 0), float(ts.get(code, 0) or 0)
                cl = float(c_row.get(code, 0) or 0)
                if not math.isfinite(cl):
                    cl = 0.0
                ft = fv + tv
                out.setdefault(code, {})[w] = {
                    "name": fallback_x.uni.get(code, {}).get("name", code),
                    "mkt": 0,
                    "close": cl,
                    "ft_ratio": round(ft / issued * 100.0, 4),
                    "f_ratio": round(fv / issued * 100.0, 4),
                    "t_ratio": round(tv / issued * 100.0, 4),
                    "ft_amt": round(ft * cl / 1e8, 3),
                    "f_amt": round(fv * cl / 1e8, 3),
                    "t_amt": round(tv * cl / 1e8, 3),
                    "lots": round(ft / 1000.0, 1),
                    "dates": d_span,
                }
    return out


# ── 3. 個股自動排雷診斷（無前視偏差） ───────────────────────────
def _compute_stop_loss_asof(x, code, day):
    """歷史回放專用：僅使用 <= day 的投信買賣超與股價呼叫 trust_view.stop_loss。"""
    if code not in x.flows["t"].columns or day not in x.flows["t"].index:
        return None
    t_ser = (x.flows["t"].loc[:day, code].tail(40) / 1000.0).tolist()
    p_ser = x.close.loc[:day, code].reindex(x.flows["t"].loc[:day].tail(40).index).tolist()
    if len(t_ser) < 5:
        return None
    tp = x.trust_pct.loc[day, code] if day in x.trust_pct.index and code in x.trust_pct.columns else np.nan
    sh = x.shares.get(code, np.nan)
    if not (math.isfinite(tp) and math.isfinite(sh) and sh > 0):
        return None
    holding_lots = (tp / 100.0) * sh / 1000.0
    cap = float(x.cap.loc[day, code]) if day in x.cap.index and code in x.cap.columns and math.isfinite(x.cap.loc[day, code]) else 0.0
    return trust_view.stop_loss(t_ser, p_ser, holding_lots, 0.0, cap)


def load_stock_diagnostics(codes, day, x=None, root=ROOT):
    """讀取個股排雷診斷：停損週 (sl)、投信狀態 (st)、主力占比 (mf)、近 30 日內部人與大戶申報。

    防前視偏差規則：
      - 若 stock/<末兩碼>.json 的 date == day：直接使用個股頁預算之 fl.sl、fl.st、mf。
      - 若 day < stock_date（歷史回放）：不讀取未來的 mf 與 fl.sl，改以 <= day 序列現場算停損週，
        並只保留日期 <= day 的 ins 與 bh 紀錄。
    """
    buckets = {}
    for c in codes:
        buckets.setdefault(c[-2:], []).append(c)

    d_obj = date.fromisoformat(day)
    cutoff_30d = (d_obj - timedelta(days=30)).isoformat()
    out = {}
    for suffix, group in buckets.items():
        doc = bb._jload(os.path.join(root, "stock", f"{suffix}.json")) or {}
        sp_date = doc.get("date")
        is_exact_day = (sp_date == day)
        stocks = doc.get("stocks") or {}
        for c in group:
            s = stocks.get(c) or {}
            fl = s.get("fl") or {}
            if is_exact_day:
                sl = fl.get("sl")
                st = fl.get("st")
                mf = s.get("mf") if doc.get("chipDate") == day or not doc.get("chipDate") else s.get("mf")
            else:
                sl = _compute_stop_loss_asof(x, c, day) if x is not None else None
                st = None
                mf = None

            ins_recent = [r for r in (s.get("ins") or []) if r[0] <= day and r[0] >= cutoff_30d and r[5]]
            bh_recent = [r for r in (s.get("bh") or []) if r[0] <= day and r[0] >= cutoff_30d]
            out[c] = {
                "sl": sl,
                "st": st,
                "mf_p": (mf or {}).get("p"),      # [1d, 5d, 10d, 20d] 占自由流通股本 %
                "mf_t": (mf or {}).get("t") or [],
                "mf_r": (mf or {}).get("r") or {},
                "ins_recent": ins_recent,
                "bh_recent": bh_recent,
            }
    return out


# ── 4. 核心倉選股：組合 B ＋ 排雷 ＋ 單調濃縮 Top 10 ＋ 緩衝區 ─────
def core_universe_mask(x, day):
    """對齊 screener_live.universe：均成交 ≥ 2,000 萬、收盤 ≥ 5 元、掛牌滿 60 日。"""
    idx = x.days.index(day)
    age = x.close.iloc[:idx + 1].notna().sum(axis=0)
    val = x.value.loc[day]
    px = x.close.loc[day]
    return ((val >= CORE_UNI_MIN_VALUE) & (px >= CORE_UNI_MIN_CLOSE) & (age >= CORE_UNI_MIN_DAYS)).fillna(False)


def next_core_rebalance_day(day):
    """大於 day 的下一個月營收換股日（revenue.usable_from）。"""
    ym = day[:4] + day[5:7]
    for k in range(-2, 4):
        d = revenue.usable_from(revenue.shift(ym, k))
        if d > day:
            return d
    return revenue.usable_from(ym)


def is_core_rebalance_day(day):
    """day 是否剛好為某月份的營收換股日（次月 10 日順延後的下一個交易日）。"""
    ym = day[:4] + day[5:7]
    for k in (-2, -1, 0):
        if revenue.usable_from(revenue.shift(ym, k)) == day:
            return True
    return False


def screen_core(x, feats, day, held_codes=(), diag=None, inst_ratios=None,
                top_n=CORE_TOP_N, buffer_n=CORE_BUFFER_N):
    """核心倉篩選：組合 B → 自動排雷 → score = rank_pct(revAcc) + rank_pct(-revCalm) → 緩衝區換股。"""
    uni = core_universe_mask(x, day)
    if "revAcc" not in feats or day not in feats["revAcc"].index:
        return {
            "date": day,
            "is_rebalance_day": is_core_rebalance_day(day),
            "next_rebalance_day": next_core_rebalance_day(day),
            "pool_count": 0,
            "clean_count": 0,
            "rejected": [],
            "keep": [],
            "buys": [],
            "sells": list(held_codes),
            "target": [],
            "ranked_top20": [],
        }

    rev_acc = feats["revAcc"].loc[day]
    rev_6 = feats["rev6"].loc[day]
    rev_3 = feats["rev3"].loc[day]
    rev_calm = feats["revCalm"].loc[day]
    no_ins = feats["noInsider"].loc[day] if "noInsider" in feats and day in feats["noInsider"].index else pd.Series(9999.0, index=x.codes)
    not_crowd = feats["notCrowded"].loc[day] if "notCrowded" in feats and day in feats["notCrowded"].index else pd.Series(0.0, index=x.codes)
    ma60 = feats["ma60"].loc[day] if "ma60" in feats and day in feats["ma60"].index else pd.Series(np.nan, index=x.codes)
    strong = feats["strong"].loc[day] if "strong" in feats and day in feats["strong"].index else pd.Series(np.nan, index=x.codes)

    b_mask = (uni & (rev_acc >= 5.0) & (rev_6 >= 10.0) & (rev_calm <= 20.0)).fillna(False)
    pool_codes = [c for c in x.codes if bool(b_mask.loc[c])]
    if diag is None:
        diag = load_stock_diagnostics(pool_codes + list(held_codes), day, x=x)
    inst_ratios = inst_ratios or {}

    clean, rejected = [], []
    for c in pool_codes:
        dg = diag.get(c) or {}
        reasons = []
        if dg.get("sl"):
            reasons.append(f"投信停損週(本週賣{dg['sl']['sold']}%)")
        ni = no_ins.get(c, 9999.0)
        if math.isfinite(ni) and ni < CORE_NO_INSIDER_DAYS:
            reasons.append(f"近{int(ni)+1}日內部人申報賣出")
        nc = not_crowd.get(c, 0.0)
        if math.isfinite(nc) and nc >= CORE_CROWDED_ETFS:
            reasons.append(f"擁擠高波動({int(nc)}檔ETF)")
        mf_p = dg.get("mf_p")
        if mf_p and len(mf_p) >= 4 and mf_p[3] is not None and mf_p[3] <= CORE_MF_DUMP_CUTOFF:
            reasons.append(f"主力20日倒貨({mf_p[3]:+.2f}%)")

        ir5 = (inst_ratios.get(c) or {}).get(5)
        ir10 = (inst_ratios.get(c) or {}).get(10)
        item = {
            "code": c,
            "name": x.uni.get(c, {}).get("name", c),
            "close": _f(x.close.loc[day, c], 2),
            "value_yi": _f(x.value.loc[day, c] / 1e8, 2),
            "cap_yi": _f(x.cap.loc[day, c], 0),
            "revAcc": _f(rev_acc.loc[c], 1),
            "rev6": _f(rev_6.loc[c], 1),
            "rev3": _f(rev_3.loc[c], 1),
            "revCalm": _f(rev_calm.loc[c], 1),
            "ma60_pct": _f(ma60.loc[c], 1),
            "strong_pct": _f(strong.loc[c], 1),
            "etfs": int(x.etfs.loc[day, c]) if day in x.etfs.index and c in x.etfs.columns and math.isfinite(x.etfs.loc[day, c]) else 0,
            "mf_20d": _f(mf_p[3], 2) if mf_p and len(mf_p) >= 4 else None,
            "mf_5d": _f(mf_p[1], 2) if mf_p and len(mf_p) >= 2 else None,
            "mf_tags": dg.get("mf_t") or [],
            "ft_5d": _f(ir5["ft_ratio"], 2) if ir5 else None,
            "f_5d": _f(ir5["f_ratio"], 2) if ir5 else None,
            "t_5d": _f(ir5["t_ratio"], 2) if ir5 else None,
            "ft_10d": _f(ir10["ft_ratio"], 2) if ir10 else None,
            "ft_amt_5d": _f(ir5["ft_amt"], 2) if ir5 else None,
            "trust_st": (dg.get("st") or {}).get("t"),
            "warnings": [],
        }
        if item["ma60_pct"] is not None and item["ma60_pct"] < 0:
            item["warnings"].append(f"季線下({item['ma60_pct']:+.1f}%)")
        if ir5 and ir5["ft_ratio"] <= -1.0:
            item["warnings"].append(f"5日土洋賣超({ir5['ft_ratio']:+.2f}%)")
        if reasons:
            item["reject_reasons"] = reasons
            rejected.append(item)
        else:
            clean.append(item)

    # 以已驗證單調性指標排序：rank_pct(revAcc) + rank_pct(-revCalm)（同分比流動性）
    if clean:
        df = pd.DataFrame(clean)
        df["score"] = (df["revAcc"].rank(pct=True) + (-df["revCalm"]).rank(pct=True)).round(4)
        df = df.sort_values(["score", "value_yi", "code"], ascending=[False, False, True]).reset_index(drop=True)
        df["rank"] = np.arange(1, len(df) + 1)
        clean = df.to_dict("records")

    rank_map = {r["code"]: r for r in clean}
    held_set = list(dict.fromkeys(held_codes))
    keep = [c for c in held_set if c in rank_map and rank_map[c]["rank"] <= buffer_n]
    sells = [c for c in held_set if c not in keep]
    slots = max(0, top_n - len(keep))
    buys = [r["code"] for r in clean if r["code"] not in keep][:slots]
    target = keep + buys

    # 補標被賣出或被剔除股的原因
    rejected_sorted = sorted(rejected, key=lambda r: -(r["revAcc"] or -999))
    return {
        "date": day,
        "is_rebalance_day": is_core_rebalance_day(day),
        "next_rebalance_day": next_core_rebalance_day(day),
        "pool_count": len(pool_codes),
        "clean_count": len(clean),
        "rejected": rejected_sorted,
        "keep": keep,
        "buys": buys,
        "sells": sells,
        "target": target,
        "ranked_top20": clean[:20],
    }


# ── 5. 衛星 S1：處置股 5 天新制（SEMI_VERIFIED） ─────────────────
def screen_sat_disposal(x, feats, disp_rows, day, diag=None, inst_ratios=None):
    """篩選『今日公布、明日進入處置第 1 日』且處置前 20 日動能為正、無內部人賣出之標的。"""
    nxt = next_trading_day(date.fromisoformat(day)).isoformat()
    uni = core_universe_mask(x, day)
    no_ins = feats["noInsider"].loc[day] if "noInsider" in feats and day in feats["noInsider"].index else pd.Series(9999.0, index=x.codes)
    ret20 = x.ret20.loc[day] * 100.0

    # 取最新一筆處置紀錄：公布日 <= day 且處置起日 == 明日
    candidates = {}
    for code, ann, start, end in disp_rows:
        if ann <= day and start == nxt and end >= start:
            candidates[code] = (ann, start, end)

    if not candidates:
        return []
    if diag is None:
        diag = load_stock_diagnostics(list(candidates.keys()), day, x=x)
    inst_ratios = inst_ratios or {}

    out = []
    for c, (ann, start, end) in sorted(candidates.items()):
        if c not in x.codes or not bool(uni.loc[c]):
            continue
        r20 = float(ret20.loc[c]) if math.isfinite(ret20.loc[c]) else np.nan
        ni = float(no_ins.get(c, 9999.0))
        dg = diag.get(c) or {}
        reasons = []
        if not math.isfinite(r20) or r20 <= 0:
            reasons.append(f"處置前20日弱勢({r20:+.1f}%)" if math.isfinite(r20) else "缺20日漲幅")
        if math.isfinite(ni) and ni < CORE_NO_INSIDER_DAYS:
            reasons.append(f"近{int(ni)+1}日內部人賣出")
        if dg.get("sl"):
            reasons.append("投信停損週")
        ir5 = (inst_ratios.get(c) or {}).get(5)
        out.append({
            "code": c,
            "name": x.uni.get(c, {}).get("name", c),
            "close": _f(x.close.loc[day, c], 2),
            "value_yi": _f(x.value.loc[day, c] / 1e8, 2),
            "cap_yi": _f(x.cap.loc[day, c], 0),
            "ret20_pct": _f(r20, 1),
            "ann_date": ann,
            "start_date": start,
            "end_date": end,
            "ft_5d": _f(ir5["ft_ratio"], 2) if ir5 else None,
            "passed": len(reasons) == 0,
            "reject_reasons": reasons,
        })
    out.sort(key=lambda r: (not r["passed"], -(r["ret20_pct"] or -999)))
    return out


# ── 6. 衛星 S2：主力籌碼共振／默默吸籌（EXPERIMENTAL） ───────────
def screen_sat_chip(x, feats, chip_data, day, diag=None, inst_ratios=None, limit=5):
    """篩選 chip.json（quiet / all / rank20）＋ 營收非衰退 ＋ 排雷。嚴格要求 chip_data.date == day。"""
    if not chip_data or chip_data.get("date") != day:
        return []
    dg_sec = chip_data.get("digest") or {}
    cols = chip_data.get("cols") or []
    col_i = {k: i for i, k in enumerate(cols)}

    # 收集候選與標籤（優先序：quiet > all > rank20）
    pool = {}
    for row in dg_sec.get("quiet") or []:
        c = str(row.get("code") or "")
        if c:
            pool.setdefault(c, {"tags": [], "pct20": None, "quiet_pct": row.get("pct"), "quiet_rise": row.get("rise")})
            pool[c]["tags"].append("quiet")
    for row in dg_sec.get("all") or []:
        c = str(row.get("code") or "")
        if c:
            pool.setdefault(c, {"tags": [], "pct20": None})
            pool[c]["tags"].append("all")
    r20_rows = ((chip_data.get("rank") or {}).get("20") or {}).get("rows") or []
    if "code" in col_i and "pct" in col_i:
        for rk, row in enumerate(r20_rows[:SAT_CHIP_RANK20_TOP], 1):
            c = str(row[col_i["code"]])
            pct20 = float(row[col_i["pct"]])
            if pct20 >= SAT_CHIP_RANK20_PCT:
                pool.setdefault(c, {"tags": [], "pct20": pct20})
                pool[c]["pct20"] = pct20
                pool[c]["rank20"] = rk
                if f"rank20#{rk}" not in pool[c]["tags"]:
                    pool[c]["tags"].append(f"rank20#{rk}")

    if not pool:
        return []
    if diag is None:
        diag = load_stock_diagnostics(list(pool.keys()), day, x=x)
    inst_ratios = inst_ratios or {}

    no_ins = feats["noInsider"].loc[day] if "noInsider" in feats and day in feats["noInsider"].index else pd.Series(9999.0, index=x.codes)
    not_crowd = feats["notCrowded"].loc[day] if "notCrowded" in feats and day in feats["notCrowded"].index else pd.Series(0.0, index=x.codes)
    rev3 = feats["rev3"].loc[day] if "rev3" in feats and day in feats["rev3"].index else pd.Series(np.nan, index=x.codes)
    rev6 = feats["rev6"].loc[day] if "rev6" in feats and day in feats["rev6"].index else pd.Series(np.nan, index=x.codes)

    out = []
    for c, info in pool.items():
        if c not in x.codes:
            continue
        val = float(x.value.loc[day, c]) if math.isfinite(x.value.loc[day, c]) else 0.0
        px = float(x.close.loc[day, c]) if math.isfinite(x.close.loc[day, c]) else 0.0
        if val < SAT_CHIP_MIN_VALUE or px < CORE_UNI_MIN_CLOSE:
            continue
        r3, r6 = float(rev3.get(c, np.nan)), float(rev6.get(c, np.nan))
        rev_ok = (math.isfinite(r3) and r3 >= 0) or (math.isfinite(r6) and r6 >= 0)
        if not rev_ok:
            continue
        dg = diag.get(c) or {}
        if dg.get("sl"):
            continue
        ni = float(no_ins.get(c, 9999.0))
        if math.isfinite(ni) and ni < CORE_NO_INSIDER_DAYS:
            continue
        nc = float(not_crowd.get(c, 0.0))
        if math.isfinite(nc) and nc >= CORE_CROWDED_ETFS:
            continue
        mf_p = dg.get("mf_p") or [None, None, None, None]
        pct20 = info.get("pct20") if info.get("pct20") is not None else (mf_p[3] if len(mf_p) >= 4 else None)
        ir5 = (inst_ratios.get(c) or {}).get(5)
        prio = 0 if "quiet" in info["tags"] else (1 if "all" in info["tags"] else 2)
        out.append({
            "code": c,
            "name": x.uni.get(c, {}).get("name", c),
            "close": _f(px, 2),
            "value_yi": _f(val / 1e8, 2),
            "tags": info["tags"],
            "mf_5d": _f(mf_p[1], 2) if len(mf_p) >= 2 else None,
            "mf_20d": _f(pct20, 2),
            "rev3": _f(r3, 1),
            "rev6": _f(r6, 1),
            "ft_5d": _f(ir5["ft_ratio"], 2) if ir5 else None,
            "f_5d": _f(ir5["f_ratio"], 2) if ir5 else None,
            "t_5d": _f(ir5["t_ratio"], 2) if ir5 else None,
            "_prio": prio,
        })
    out.sort(key=lambda r: (r["_prio"], -(r["mf_20d"] or -999), -r["value_yi"]))
    for r in out:
        r.pop("_prio", None)
    return out[:limit]


# ── 7. 衛星 S3：土洋本比同買共振（EXPERIMENTAL） ────────────────
def screen_sat_inst(x, feats, inst_ratios, day, diag=None, limit=5):
    """篩選 5 日土洋同買共振（外本比 ≥ 0.2%、投本比 ≥ 0.2%、合計 ≥ 1.0%）＋ 營收非衰退 ＋ 排雷。"""
    if not inst_ratios:
        return []
    no_ins = feats["noInsider"].loc[day] if "noInsider" in feats and day in feats["noInsider"].index else pd.Series(9999.0, index=x.codes)
    not_crowd = feats["notCrowded"].loc[day] if "notCrowded" in feats and day in feats["notCrowded"].index else pd.Series(0.0, index=x.codes)
    rev3 = feats["rev3"].loc[day] if "rev3" in feats and day in feats["rev3"].index else pd.Series(np.nan, index=x.codes)
    rev6 = feats["rev6"].loc[day] if "rev6" in feats and day in feats["rev6"].index else pd.Series(np.nan, index=x.codes)

    prelim = []
    for c, win_map in inst_ratios.items():
        r5 = win_map.get(5)
        if not r5 or c not in x.codes:
            continue
        if r5["f_ratio"] >= SAT_INST_F_MIN and r5["t_ratio"] >= SAT_INST_T_MIN and r5["ft_ratio"] >= SAT_INST_FT_MIN:
            prelim.append((c, r5, win_map.get(10)))

    if not prelim:
        return []
    if diag is None:
        diag = load_stock_diagnostics([c for c, _, _ in prelim], day, x=x)

    out = []
    for c, r5, r10 in prelim:
        val = float(x.value.loc[day, c]) if math.isfinite(x.value.loc[day, c]) else 0.0
        px = float(x.close.loc[day, c]) if math.isfinite(x.close.loc[day, c]) else 0.0
        if val < SAT_INST_MIN_VALUE or px < CORE_UNI_MIN_CLOSE:
            continue
        r3, r6 = float(rev3.get(c, np.nan)), float(rev6.get(c, np.nan))
        if not ((math.isfinite(r3) and r3 >= 0) or (math.isfinite(r6) and r6 >= 0)):
            continue
        dg = diag.get(c) or {}
        if dg.get("sl"):
            continue
        ni = float(no_ins.get(c, 9999.0))
        if math.isfinite(ni) and ni < CORE_NO_INSIDER_DAYS:
            continue
        nc = float(not_crowd.get(c, 0.0))
        if math.isfinite(nc) and nc >= CORE_CROWDED_ETFS:
            continue
        mf_p = dg.get("mf_p") or [None, None, None, None]
        out.append({
            "code": c,
            "name": x.uni.get(c, {}).get("name", c),
            "close": _f(px, 2),
            "value_yi": _f(val / 1e8, 2),
            "ft_5d": _f(r5["ft_ratio"], 2),
            "f_5d": _f(r5["f_ratio"], 2),
            "t_5d": _f(r5["t_ratio"], 2),
            "ft_amt_5d": _f(r5["ft_amt"], 2),
            "ft_10d": _f(r10["ft_ratio"], 2) if r10 else None,
            "rev3": _f(r3, 1),
            "rev6": _f(r6, 1),
            "mf_20d": _f(mf_p[3], 2) if len(mf_p) >= 4 else None,
            "mf_tags": dg.get("mf_t") or [],
        })
    out.sort(key=lambda r: (-r["ft_5d"], -r["value_yi"]))
    return out[:limit]


# ── 8. 整合掃描與 Markdown 報告 ─────────────────────────────────
def run_scan(x=None, feats=None, day=None, held_core=(), root=ROOT):
    """一次掃描全部四軌並回傳結構化 dict。"""
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    if x is None:
        x = screener.Data()
    if feats is None:
        feats = screener.features(x)
    day = day or x.last
    regime = compute_regime(x, day)
    inst_ratios = load_inst_ratios(day, windows=(1, 3, 5, 10), root=root, fallback_x=x)
    disp_rows = (bb._jload(os.path.join(root, "price_cache", "disposal.json")) or {}).get("rows") or []
    chip_data = bb._jload(os.path.join(root, "chip.json")) or {}

    core = screen_core(x, feats, day, held_codes=held_core, inst_ratios=inst_ratios)
    sat_disp = screen_sat_disposal(x, feats, disp_rows, day, inst_ratios=inst_ratios)
    sat_chip = screen_sat_chip(x, feats, chip_data, day, inst_ratios=inst_ratios)
    sat_inst = screen_sat_inst(x, feats, inst_ratios, day)

    # 順便列出今日市場 5 日土洋本比前 10 檔供盤勢對照
    top_ft5 = sorted(
        ((m[5]["ft_ratio"], m[5]["f_ratio"], m[5]["t_ratio"], m[5]["ft_amt"], c, m[5]["name"], m[5]["close"])
         for c, m in inst_ratios.items() if 5 in m),
        reverse=True,
    )[:10]

    return {
        "date": day,
        "regime": regime,
        "core": core,
        "sat_disp": sat_disp,
        "sat_chip": sat_chip,
        "sat_inst": sat_inst,
        "market_top_ft5": [
            {"code": c, "name": nm, "close": cl, "ft_5d": round(ft, 2), "f_5d": round(fr, 2),
             "t_5d": round(tr, 2), "ft_amt_5d": round(amt, 2)}
            for ft, fr, tr, amt, c, nm, cl in top_ft5
        ],
    }


def _fmt(v, fmt_str, na="—"):
    return na if v is None else format(v, fmt_str)


def render_markdown_report(scan, portfolio_summary=None):
    """產出人類可讀的每日實戰選股、排雷與模擬倉體檢 Markdown。"""
    rg, core = scan["regime"], scan["core"]
    lines = [
        f"# 實戰選股與籌碼排雷報告（{scan['date']}）",
        "",
        "## 1. 盤面 Regime 與水位控制",
        "",
        "| 項目 | 數值 | 判定 |",
        "|---|---|---|",
        f"| 加權指數 (TWII) | {_fmt(rg['twii'], ',.1f')}（60MA {_fmt(rg['ma60'], ',.1f')}，{_fmt(rg['vs_ma60_pct'], '+.1f')}%） | 距 60 日高點 {_fmt(rg['from_high60_pct'], '+.1f')}% |",
        f"| 20 日年化波動率 | {_fmt(rg['vol20_pct'], '.1f')}% | {'高波動警戒（≥35%）' if (rg['vol20_pct'] or 0) >= 35 else '正常'} |",
        f"| 市場寬度（站上季線） | {_fmt(rg['breadth_pct'], '.1f')}%（{rg['breadth_n'][0]}/{rg['breadth_n'][1]} 檔） | **{rg['state']}** |",
        f"| 核心倉目標水位 | **{int(rg['core_weight']*100)}%** | 衛星單筆上限 **{rg['sat_cap_pct']*100:.1f}%** 總資金 |",
        "",
        f"> {rg['note']}",
        "",
        f"## 2. 核心倉候選（VERIFIED_16Y｜組合 B 濃縮 Top 10）",
        "",
        f"- 當日狀態：**{'正式月換股日' if core['is_rebalance_day'] else '非換股日'}**；下一次營收換股日：`{core['next_rebalance_day']}`",
        f"- 組合 B 原始符合 `{core['pool_count']}` 檔 → 自動排雷剔除 `{len(core['rejected'])}` 檔 → 淨池 `{core['clean_count']}` 檔",
        "",
        "| 名次 | 代號 | 名稱 | 收盤 | 日均(億) | 加速 | 近6月年增 | 起伏 | 季線 | 主力20日 | 5日土洋本比(外/投) | 狀態／提醒 |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for r in core["ranked_top20"][:10]:
        ft_s = "—" if r["ft_5d"] is None else f"{r['ft_5d']:+.2f}% ({r['f_5d']:+.2f}/{r['t_5d']:+.2f})"
        warn_s = "、".join(r["warnings"]) if r["warnings"] else "OK"
        lines.append(
            f"| {r['rank']} | `{r['code']}` | {r['name']} | {_fmt(r['close'], '.1f')} | {_fmt(r['value_yi'], '.2f')} | "
            f"{_fmt(r['revAcc'], '+.1f')} | {_fmt(r['rev6'], '+.1f')}% | {_fmt(r['revCalm'], '.1f')} | "
            f"{_fmt(r['ma60_pct'], '+.1f')}% | {_fmt(r['mf_20d'], '+.2f')}% | {ft_s} | {warn_s} |"
        )

    if core["rejected"]:
        lines += [
            "",
            "### 自動排雷剔除名單（前 10 檔高加速被攔截標的）",
            "",
            "| 代號 | 名稱 | 營收加速 | 近6月年增 | 剔除原因 |",
            "|---|---|---:|---:|---|",
        ]
        for r in core["rejected"][:10]:
            lines.append(
                f"| `{r['code']}` | {r['name']} | {_fmt(r['revAcc'], '+.1f')} | {_fmt(r['rev6'], '+.1f')}% | {'；'.join(r['reject_reasons'])} |"
            )

    lines += ["", "## 3. 衛星倉掃描（分帳追蹤）", "", "### S1 處置股 5 天新制（SEMI_VERIFIED｜明日進處置第 1 日）", ""]
    if scan["sat_disp"]:
        lines += [
            "| 代號 | 名稱 | 收盤 | 日均(億) | 近20日漲幅 | 處置起迄 | 5日土洋 | 判定 |",
            "|---|---|---:|---:|---:|---|---:|---|",
        ]
        for r in scan["sat_disp"]:
            verdict = "符合進場" if r["passed"] else f"排除：{'；'.join(r['reject_reasons'])}"
            lines.append(
                f"| `{r['code']}` | {r['name']} | {_fmt(r['close'], '.1f')} | {_fmt(r['value_yi'], '.2f')} | "
                f"{_fmt(r['ret20_pct'], '+.1f')}% | {r['start_date']}～{r['end_date']} | {_fmt(r['ft_5d'], '+.2f')}% | {verdict} |"
            )
    else:
        lines.append("- 今日無「明日進入處置第 1 日」之合規流動股。")

    lines += ["", "### S2 主力籌碼共振／默默吸籌（EXPERIMENTAL）", ""]
    if scan["sat_chip"]:
        lines += [
            "| 代號 | 名稱 | 收盤 | 日均(億) | 標籤 | 主力20日 | 主力5日 | 近3/6月營收 | 5日土洋本比 |",
            "|---|---|---:|---:|---|---:|---:|---|---:|",
        ]
        for r in scan["sat_chip"]:
            lines.append(
                f"| `{r['code']}` | {r['name']} | {_fmt(r['close'], '.1f')} | {_fmt(r['value_yi'], '.2f')} | "
                f"{','.join(r['tags'])} | {_fmt(r['mf_20d'], '+.2f')}% | {_fmt(r['mf_5d'], '+.2f')}% | "
                f"{_fmt(r['rev3'], '+.1f')}% / {_fmt(r['rev6'], '+.1f')}% | {_fmt(r['ft_5d'], '+.2f')}% |"
            )
    else:
        lines.append("- 今日無符合條件之主力籌碼實驗標的。")

    lines += ["", "### S3 土洋同買本比共振（EXPERIMENTAL｜5日外≥0.2% & 投≥0.2% & 合≥1.0%）", ""]
    if scan["sat_inst"]:
        lines += [
            "| 代號 | 名稱 | 收盤 | 日均(億) | 5日土洋本比 | 外本比 | 投本比 | 5日土洋金額(億) | 近3/6月營收 | 主力20日 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---|---:|",
        ]
        for r in scan["sat_inst"]:
            lines.append(
                f"| `{r['code']}` | {r['name']} | {_fmt(r['close'], '.1f')} | {_fmt(r['value_yi'], '.2f')} | "
                f"{_fmt(r['ft_5d'], '+.2f')}% | {_fmt(r['f_5d'], '+.2f')}% | {_fmt(r['t_5d'], '+.2f')}% | "
                f"{_fmt(r['ft_amt_5d'], '+.2f')} | {_fmt(r['rev3'], '+.1f')}% / {_fmt(r['rev6'], '+.1f')}% | {_fmt(r['mf_20d'], '+.2f')}% |"
            )
    else:
        lines.append("- 今日無符合條件之土洋同買實驗標的。")

    if portfolio_summary:
        lines += ["", "## 4. 模擬倉帳戶快照", "", portfolio_summary]

    top_codes = " ".join(r["code"] for r in core["ranked_top20"][:5])
    sat_codes = " ".join(dict.fromkeys([r["code"] for r in scan["sat_disp"] if r["passed"]]
                                       + [r["code"] for r in scan["sat_chip"][:2]]
                                       + [r["code"] for r in scan["sat_inst"][:2]]))
    lines += [
        "",
        "## 5. 一鍵深度籌碼複查指令",
        "",
        "```powershell",
        f"python trust_view.py {top_codes}",
        f"python trust_flow.py {top_codes} --since 1m --no-daily",
        f"python foreign_flow.py {top_codes} --since 2m",
        "python non_active_flow.py",
    ]
    if sat_codes:
        lines.append(f"python trust_view.py {sat_codes}")
    lines += ["```", ""]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="雙軌實戰選股、盤面水位與自動排雷")
    ap.add_argument("--date", help="指定交易日 YYYY-MM-DD（預設最新交易日）")
    ap.add_argument("--json", action="store_true", help="輸出 JSON")
    ap.add_argument("--report", help="輸出 Markdown 報告路徑")
    a = ap.parse_args(argv)
    scan = run_scan(day=a.date)
    if a.report:
        os.makedirs(os.path.dirname(os.path.abspath(a.report)), exist_ok=True)
        with open(a.report, "w", encoding="utf-8") as f:
            f.write(render_markdown_report(scan))
    if a.json:
        print(json.dumps(scan, ensure_ascii=False, indent=2))
    else:
        print(render_markdown_report(scan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
