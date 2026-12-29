# -*- coding: utf-8 -*-
"""
backtest_combos.py — 2015–2026（12 年）逐日真實撮合多策略組合回測與消融實驗（Ablation）。

    python backtest_combos.py                                              # 跑全 18 組 2015–2026 逐日回測
    python backtest_combos.py --out logs/paper_portfolio/backtest_12y.md   # 同時輸出 Markdown 完整報告
    python backtest_combos.py --start 2015-01-01 --capital 2000000

特色與防作弊規格：
  - 資料來源：本機 price_cache/longtest/（panel.pkl + feat.pkl + flows.pkl + raw 處置公告），含後來下市股。
  - 嚴格 T → T+1 收盤撮合：買進日鎖漲停買不到（>=9.5% 且收最高；2015-06-01 前 >=6.5%）、
    賣出日鎖跌停順延（<=-9.5% 且收最低）、下市股於最後交易日強制結清。
  - 真實摩擦成本：買進 0.2425%（手續費 0.1425% + 滑價 0.1%），賣出 0.5425%（手續費 0.1425% + 證交稅 0.3% + 滑價 0.1%），來回 0.785%。
  - 嚴格無前視股本：逐日股數僅由「已過去之月換股日市值÷股價」向後 ffill（絕不 bfill 偷看未來）。
  - 嚴格拆三期呈現：2015–2019 / 2020–2022 / 2023–2026，並附逐年報酬、MDD、Sharpe、Calmar、最長套牢月數。

⚠️ 科學提醒：2015–2026 資料於「選股回測紀錄.md」均已檢視過，本回測用於壓力測試各規則的消融效果與風控機制
   （避免把砍在阿呆谷或過度摩擦的規則帶進實盤），不可作為過度調參依據；乾淨樣本外檢驗自 2026-12-30 起。
"""
import argparse
import bisect
import math
import os
import re
import sys
import time
import warnings

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.abspath(__file__))
LT_DIR = os.path.join(ROOT, "price_cache", "longtest")
sys.path.insert(0, LT_DIR)

BUY_COST = 0.001425 + 0.0010             # 0.2425%
SELL_COST = 0.001425 + 0.0030 + 0.0010   # 0.5425%


# ── 1. 載入 12 年逐日完整資料面板 ─────────────────────────────────
def load_market_data(start_date="2015-01-01"):
    """載入 panel.pkl / feat.pkl / flows.pkl / raw 處置公告，預先向量化計算無前視逐日訊號。"""
    t0 = time.time()
    Z = pd.read_pickle(os.path.join(LT_DIR, "panel.pkl"))
    F = pd.read_pickle(os.path.join(LT_DIR, "feat.pkl"))
    T_flow, W_flow = pd.read_pickle(os.path.join(LT_DIR, "flows.pkl"))   # T=投信, W=外資 (股)

    ds = Z["ds"]
    cs = Z["cs"]
    ci = {c: j for j, c in enumerate(cs)}
    pos = {d: i for i, d in enumerate(ds)}
    D, N = len(ds), len(cs)

    ap = np.asarray(Z["ap"], float)
    raw_p = np.asarray(Z["q"]["p"], float)
    raw_h = np.asarray(Z["q"]["h"], float)
    raw_l = np.asarray(Z["q"]["l"], float)
    val = np.asarray(Z["q"]["val"], float)
    apf = pd.DataFrame(ap).ffill().to_numpy()

    # 上市首日／最後交易日（處理下市強制結清與掛牌滿 60 日）
    has_ap = np.isfinite(ap)
    first_idx = np.where(has_ap.any(0), np.argmax(has_ap, axis=0), D)
    last_idx = np.where(has_ap.any(0), D - 1 - np.argmax(has_ap[::-1], axis=0), -1)

    # 成交值 20 日均、日報酬、60MA、20日漲幅、60日漲幅
    v0 = pd.DataFrame(np.nan_to_num(val, nan=0.0))
    adv20 = v0.rolling(20, min_periods=5).mean().to_numpy()
    ap_df = pd.DataFrame(apf)
    ma60 = (ap_df / ap_df.rolling(60, min_periods=30).mean() - 1.0).to_numpy()
    ret20 = (ap_df / ap_df.shift(20) - 1.0).to_numpy()
    ret60 = (ap_df / ap_df.shift(60) - 1.0).to_numpy()
    day_ret = np.zeros_like(apf)
    day_ret[1:] = np.where((apf[:-1] > 0) & np.isfinite(ap[1:]), ap[1:] / apf[:-1] - 1.0, 0.0)

    # 鎖漲停／鎖跌停矩陣（2015-06-01 前 6.5%，後 9.5%，與 disp.py / feat.py 同口徑）
    lim_thr = np.array([0.095 if d >= "2015-06-01" else 0.065 for d in ds])[:, None]
    lock_up = np.zeros((D, N), bool)
    lock_dn = np.zeros((D, N), bool)
    lock_up[1:] = (day_ret[1:] >= lim_thr[1:]) & np.isfinite(raw_p[1:]) & (raw_p[1:] >= raw_h[1:] - 1e-9)
    lock_dn[1:] = (day_ret[1:] <= -lim_thr[1:]) & np.isfinite(raw_p[1:]) & (raw_p[1:] <= raw_l[1:] + 1e-9)

    # 流動性母體：均成交 >= 2,000 萬、收盤 >= 5 元、掛牌滿 60 日
    age_mat = np.arange(D)[:, None] - first_idx[None, :]
    uni = (adv20 >= 2e7) & np.isfinite(raw_p) & (raw_p >= 5.0) & (age_mat >= 60)

    # 寬度（站上季線比例）與大盤指數（含息報酬指數 + 加權指數 60MA 與 20日波動）
    liq_cnt = np.maximum(uni.sum(axis=1), 1)
    breadth = ((ma60 >= 0) & uni).sum(axis=1) / liq_cnt * 100.0

    ix_df = Z["ix"]
    twii_tr = ix_df["發行量加權股價報酬指數"].ffill().to_numpy(float)
    twii_px = ix_df["發行量加權股價指數"].ffill().to_numpy(float)
    twii_s = pd.Series(twii_px)
    twii_ma60 = twii_s.rolling(60, min_periods=40).mean().to_numpy()
    twii_vol20 = (twii_s.pct_change().rolling(20, min_periods=15).std(ddof=1) * math.sqrt(252) * 100.0).to_numpy()

    # 逐日市場 Regime 水位陣列（嚴格無前視）
    core_w = np.full(D, 1.0)
    sat_cap = np.full(D, 0.050)
    for i in range(D):
        br = breadth[i]
        above_ma = math.isfinite(twii_px[i]) and math.isfinite(twii_ma60[i]) and twii_px[i] >= twii_ma60[i]
        hi_vol = math.isfinite(twii_vol20[i]) and twii_vol20[i] >= 35.0
        if not math.isfinite(br) or br < 35.0:
            core_w[i], sat_cap[i] = 0.30, 0.025
        elif br < 50.0:
            core_w[i], sat_cap[i] = (0.45 if hi_vol else 0.60), 0.035
        elif not above_ma or hi_vol:
            core_w[i], sat_cap[i] = 0.50, 0.035
        else:
            core_w[i], sat_cap[i] = 1.00, 0.050

    # 無前視逐日股數：由 feat.pkl 月換股日 mcap*1e8/price 填到 FM 日期再 ffill，缺值才補 q['sh'] ffill
    FM = F["FM"]
    fm_map = {}           # signal_day_idx -> (fm_t, exec_day_idx)
    sh_daily = np.full((D, N), np.nan)
    mcap_fm = F["ft"]["mcap"]
    px_fm = F["ft"]["price"]
    sh_fm = np.where((px_fm > 0) & np.isfinite(mcap_fm), mcap_fm * 1e8 / px_fm, np.nan)
    for t, (sig_d, exe_d) in enumerate(FM):
        if sig_d in pos and exe_d in pos:
            si, ei = pos[sig_d], pos[exe_d]
            fm_map[si] = (t, ei)
            sh_daily[si] = sh_fm[t]
    sh_q = pd.DataFrame(Z["q"]["sh"]).ffill().to_numpy()
    sh_daily = pd.DataFrame(sh_daily).ffill().to_numpy()
    sh_daily = np.where(np.isfinite(sh_daily) & (sh_daily > 0), sh_daily, sh_q)

    # 逐日外資／投信本比（5日、10日）：該日市場覆蓋>500檔時 NaN 視同 0 股
    has_flow_day = np.isfinite(T_flow).sum(axis=1) > 500
    T0 = np.where(has_flow_day[:, None], np.nan_to_num(T_flow, nan=0.0), np.nan)
    W0 = np.where(has_flow_day[:, None], np.nan_to_num(W_flow, nan=0.0), np.nan)

    t5_sh = pd.DataFrame(T0).rolling(5, min_periods=5).sum().to_numpy()
    w5_sh = pd.DataFrame(W0).rolling(5, min_periods=5).sum().to_numpy()
    t10_sh = pd.DataFrame(T0).rolling(10, min_periods=10).sum().to_numpy()
    w10_sh = pd.DataFrame(W0).rolling(10, min_periods=10).sum().to_numpy()

    with np.errstate(divide="ignore", invalid="ignore"):
        t_r5 = t5_sh / sh_daily * 100.0
        f_r5 = w5_sh / sh_daily * 100.0
        ft_r5 = t_r5 + f_r5
        t_r10 = t10_sh / sh_daily * 100.0
        f_r10 = w10_sh / sh_daily * 100.0
        ft_r10 = t_r10 + f_r10

    # 向量化投信停損週旗標（對齊 trust_view.stop_loss：近4天賣>=3天、近5日淨賣>=5億、賣均價 < 近40日買均價*0.85）
    t_neg_4 = pd.DataFrame((T0 < 0).astype(float)).rolling(4, min_periods=4).sum().to_numpy()
    t_amt = T0 * np.where(np.isfinite(raw_p), raw_p, apf)
    t_amt_5 = pd.DataFrame(t_amt).rolling(5, min_periods=5).sum().to_numpy()
    # 賣均價（5日）與買均價（40日）用還原價 apf 算才不會受除權息扭曲
    sell_sh = np.where(T0 < 0, -T0, 0.0)
    sell_val = sell_sh * apf
    buy_sh = np.where(T0 > 0, T0, 0.0)
    buy_val = buy_sh * apf
    s_sh5 = pd.DataFrame(sell_sh).rolling(5, min_periods=5).sum().to_numpy()
    s_vl5 = pd.DataFrame(sell_val).rolling(5, min_periods=5).sum().to_numpy()
    b_sh40 = pd.DataFrame(buy_sh).rolling(40, min_periods=20).sum().to_numpy()
    b_vl40 = pd.DataFrame(buy_val).rolling(40, min_periods=20).sum().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        s_avg5 = s_vl5 / s_sh5
        b_avg40 = b_vl40 / b_sh40
    sl_flag = (t_neg_4 >= 3) & (t_amt_5 <= -5e8) & (s_sh5 > 0) & (b_sh40 > 0) & (s_avg5 <= 0.85 * b_avg40)

    # 把月營收特徵對應到逐日（在每次換股日 fm_t 更新，嚴格不偷看未來）
    rev_acc_d = np.full((D, N), np.nan)
    rev_6_d = np.full((D, N), np.nan)
    rev_3_d = np.full((D, N), np.nan)
    rev_calm_d = np.full((D, N), np.nan)
    ft = F["ft"]
    sorted_fm = sorted(fm_map.items())
    for k_idx, (si, (fm_t, _)) in enumerate(sorted_fm):
        nxt_si = sorted_fm[k_idx + 1][0] if k_idx + 1 < len(sorted_fm) else D
        rev_acc_d[si:nxt_si] = ft["r_acc3_12"][fm_t] * 100.0
        rev_6_d[si:nxt_si] = ft["r_yoy6"][fm_t] * 100.0
        rev_3_d[si:nxt_si] = ft["r_yoy3"][fm_t] * 100.0
        rev_calm_d[si:nxt_si] = ft["r_rcv"][fm_t] * 100.0

    # 讀取 2011–2026 處置股事件（對齊 disp.py）
    import fetch as lt_fetch
    import panel as lt_panel
    disp_buy_on = {}    # buy_day_idx -> list of (j, sell_day_idx, ret20_before)
    rec = []
    for kind, cd, dt, pd_, ms in (("tpun", 2, 1, 6, 7), ("opun", 2, 1, 5, 7)):
        for k in lt_panel.keys(kind):
            for r in lt_fetch.load(kind, k)["d"]:
                c = str(r[cd]).strip()
                w = re.findall(r"\d{2,3}/\d{2}/\d{2}", str(r[pd_]))
                if lt_panel.isc(c) and len(w) >= 2 and c in ci:
                    rec.append((lt_panel.rocd(r[dt]), lt_panel.rocd(w[0]), lt_panel.rocd(w[1]), ci[c]))
    seen_disp = set()
    for ann, s_d, e_d, j in sorted(set(rec)):
        if (s_d, e_d, j) in seen_disp:
            continue
        seen_disp.add((s_d, e_d, j))
        i_s = bisect.bisect_left(ds, s_d)
        i_e = bisect.bisect_right(ds, e_d) - 1
        span_len = i_e - i_s + 1
        if i_s <= 25 or i_e >= D or i_e <= i_s:
            continue
        # 舊制（10天，2026-08-10 前）：第 5 天收盤買（i_s + 4）；新制（5天，>= 2026-08-10）：第 1 天收盤買（i_s）
        if ann >= "2026-08-10" or span_len <= 6:
            buy_i = i_s
        elif span_len >= 9:
            buy_i = i_s + 4
        else:
            continue
        if buy_i >= i_e:
            continue
        # 處置前一日流動性與前 20 日動能（嚴格只看處置起日前一天 i_s - 1）
        if adv20[i_s - 1, j] < 2e7 or not np.isfinite(raw_p[i_s - 1, j]) or raw_p[i_s - 1, j] < 5.0:
            continue
        r20_pre = ret20[i_s - 1, j]
        if not math.isfinite(r20_pre) or r20_pre <= 0.0:
            continue
        disp_buy_on.setdefault(buy_i, []).append((j, i_e, float(r20_pre)))

    start_idx = bisect.bisect_left(ds, start_date)
    print(f"資料載入完成（{time.time()-t0:.1f}s）：{ds[start_idx]} ～ {ds[-1]}（{D - start_idx} 交易日，{N} 檔含下市股，處置事件 {sum(len(v) for v in disp_buy_on.values())} 筆）", flush=True)
    return {
        "ds": ds, "cs": cs, "D": D, "N": N, "start_idx": start_idx,
        "ap": ap, "apf": apf, "raw_p": raw_p, "adv20": adv20,
        "ma60": ma60, "ret20": ret20, "ret60": ret60, "day_ret": day_ret,
        "lock_up": lock_up, "lock_dn": lock_dn, "uni": uni,
        "first_idx": first_idx, "last_idx": last_idx,
        "breadth": breadth, "twii_tr": twii_tr, "twii_px": twii_px,
        "twii_ma60": twii_ma60, "twii_vol20": twii_vol20,
        "core_w": core_w, "sat_cap": sat_cap,
        "fm_map": fm_map,
        "rev_acc": rev_acc_d, "rev_6": rev_6_d, "rev_3": rev_3_d, "rev_calm": rev_calm_d,
        "f_r5": f_r5, "t_r5": t_r5, "ft_r5": ft_r5,
        "f_r10": f_r10, "t_r10": t_r10, "ft_r10": ft_r10,
        "sl_flag": sl_flag,
        "disp_buy_on": disp_buy_on,
    }


# ── 2. 逐日撮合回測核心（支援單軌與多軌混合帳戶） ──────────────────
def _pct_rank_desc(vals):
    """回傳 0..1 的百分位（值越大越高）。"""
    order = np.argsort(vals)
    ranks = np.empty(len(vals), float)
    ranks[order] = np.arange(1, len(vals) + 1) / len(vals)
    return ranks


def _select_core_candidates(M, i, cfg, held_set):
    """在訊號日 i 依 cfg 選出核心倉目標標的索引清單。"""
    uni_i = M["uni"][i]
    ra = M["rev_acc"][i]
    r6 = M["rev_6"][i]
    rc = M["rev_calm"][i]

    mask = uni_i & np.isfinite(ra) & np.isfinite(r6) & np.isfinite(rc) & (ra >= 5.0) & (r6 >= 10.0) & (rc <= 20.0)
    if cfg.get("require_strong50"):
        r60 = M["ret60"][i]
        ok_r60 = uni_i & np.isfinite(r60)
        if ok_r60.sum() > 20:
            med = float(np.nanmedian(r60[ok_r60]))
            mask &= np.isfinite(r60) & (r60 >= med)
    if cfg.get("use_sl_gate"):
        mask &= ~M["sl_flag"][i]
    if cfg.get("min_ft10") is not None:
        ft10 = M["ft_r10"][i]
        mask &= np.isfinite(ft10) & (ft10 > cfg["min_ft10"])
    if cfg.get("min_t10") is not None:
        t10 = M["t_r10"][i]
        mask &= np.isfinite(t10) & (t10 > cfg["min_t10"])

    idxs = np.flatnonzero(mask)
    if len(idxs) == 0:
        return []
    if cfg.get("full_pool"):
        return idxs.tolist()

    # 排序：rank_pct(revAcc) + rank_pct(-revCalm) (+ 可選軟加權 10 日土洋本比)
    sc = _pct_rank_desc(ra[idxs]) + _pct_rank_desc(-rc[idxs])
    w_ft = cfg.get("ft_score_weight", 0.0)
    if w_ft > 0:
        ft10_v = np.nan_to_num(M["ft_r10"][i, idxs], nan=0.0)
        sc = sc + w_ft * _pct_rank_desc(ft10_v)

    order = np.argsort(-sc)
    ranked = idxs[order].tolist()
    top_n = cfg.get("top_n", 10)
    buf_n = cfg.get("buffer_n", top_n)

    if buf_n > top_n and held_set:
        buf_set = set(ranked[:buf_n])
        keep = [j for j in ranked[:buf_n] if j in held_set]
        slots = max(0, top_n - len(keep))
        adds = [j for j in ranked if j not in keep][:slots]
        return keep + adds
    return ranked[:top_n]


def run_core_sleeve(M, capital, cfg, buy_cost=BUY_COST, sell_cost=SELL_COST, adv_cap_pct=0.02):
    """逐日模擬核心倉（嚴格 T→T+1 撮合、漲停跳過、跌停順延、下市強制結清、可設流動性容量上限與成本倍率）。"""
    D, start = M["D"], M["start_idx"]
    apf, day_ret = M["apf"], M["day_ret"]
    lock_up, lock_dn, last_idx = M["lock_up"], M["lock_dn"], M["last_idx"]
    adv20 = M["adv20"]
    core_w = M["core_w"] if cfg.get("use_regime") else np.ones(D)
    stop_loss = cfg.get("stop_loss")           # e.g. -0.15 or None
    use_sl_stop = cfg.get("use_sl_gate", False)
    fm_map = M["fm_map"]

    cash = float(capital)
    # pos[j] = [mkt_value, cost_gross, entry_i]
    positions = {}
    pending_sells = {}    # j -> sell_frac (1.0 = 全賣)
    pending_buys = {}     # j -> budget
    pending_exec_i = -1

    nav_arr = np.full(D - start, np.nan)
    trades = 0
    fees = 0.0
    skip_up = 0
    defer_dn = 0

    for i in range(start, D):
        # 1. 盯市（今日還原日報酬）
        for j in list(positions.keys()):
            positions[j][0] *= (1.0 + day_ret[i, j])
            if i >= last_idx[j] and last_idx[j] < D - 6:
                pending_sells[j] = 1.0
                if pending_exec_i < 0:
                    pending_exec_i = i

        # 2. 撮合到期委託單（先賣後買）
        if pending_exec_i != -1 and i >= pending_exec_i:
            next_sells = {}
            for j, frac in list(pending_sells.items()):
                if j not in positions:
                    continue
                is_delist = (i >= last_idx[j] and last_idx[j] < D - 6)
                if not is_delist and lock_dn[i, j]:
                    next_sells[j] = frac
                    defer_dn += 1
                    continue
                mv, cg, _ = positions[j]
                if frac >= 0.999:
                    fee = mv * sell_cost
                    cash += mv - fee
                    fees += fee
                    trades += 1
                    del positions[j]
                else:
                    sell_mv = mv * frac
                    fee = sell_mv * sell_cost
                    cash += sell_mv - fee
                    fees += fee
                    trades += 1
                    positions[j][0] = mv - sell_mv
                    positions[j][1] = cg * (1.0 - frac)

            for j, budget in list(pending_buys.items()):
                if lock_up[i, j] or not np.isfinite(M["raw_p"][i, j]):
                    skip_up += 1
                    continue
                # 真實容量上限：單筆不超過近 20 日均成交值的 adv_cap_pct
                cap_lim = float(adv20[i - 1, j] * adv_cap_pct) if adv_cap_pct and i > 0 else float("inf")
                b = min(budget, cash, cap_lim)
                if b <= 100.0:
                    continue
                net = b / (1.0 + buy_cost)
                fee = b - net
                cash -= b
                fees += fee
                trades += 1
                if j in positions:
                    positions[j][0] += net
                    positions[j][1] += b
                else:
                    positions[j] = [net, b, i]

            pending_sells = next_sells
            pending_buys = {}
            pending_exec_i = (i + 1) if pending_sells else -1

        # 3. 紀錄當日淨值
        nav = cash + sum(p[0] for p in positions.values())
        nav_arr[i - start] = nav

        # 4. 盤後產生明日訊號
        if i + 1 >= D:
            break
        if i in fm_map:
            target = _select_core_candidates(M, i, cfg, set(positions.keys()))
            target_set = set(target)
            w = float(core_w[i])
            target_invest = nav * w
            per_stock = (target_invest / len(target)) if target else 0.0

            for j in list(positions.keys()):
                if j not in target_set:
                    pending_sells[j] = 1.0
            for j in target:
                if j in positions:
                    mv = positions[j][0]
                    if per_stock > 0 and mv > per_stock * 1.15:
                        pending_sells[j] = (mv - per_stock) / mv
                    elif mv < per_stock * 0.85:
                        add = per_stock - mv
                        if add >= 1000.0:
                            pending_buys[j] = add
                else:
                    if per_stock >= 1000.0:
                        pending_buys[j] = per_stock
            if pending_sells or pending_buys:
                pending_exec_i = i + 1
        else:
            for j, (mv, cg, _) in list(positions.items()):
                if j in pending_sells:
                    continue
                hit_sl = (stop_loss is not None and cg > 0 and (mv / cg - 1.0) <= stop_loss)
                hit_tsl = (use_sl_stop and bool(M["sl_flag"][i, j]))
                if hit_sl or hit_tsl:
                    pending_sells[j] = 1.0
                    pending_exec_i = i + 1

    return {"nav": nav_arr, "trades": trades, "fees": fees, "skip_up": skip_up, "defer_dn": defer_dn}


def run_disp_sleeve(M, capital, max_pos=3, use_regime_cap=True, buy_cost=BUY_COST, sell_cost=SELL_COST,
                    adv_cap_pct=0.02, abs_trade_cap=500_000.0):
    """逐日模擬處置股衛星軌（附真實容量上限：單筆 ≤ 2% 日均成交值 且 ≤ abs_trade_cap）。"""
    D, start = M["D"], M["start_idx"]
    day_ret, lock_up, lock_dn, last_idx = M["day_ret"], M["lock_up"], M["lock_dn"], M["last_idx"]
    adv20 = M["adv20"]
    disp_buy_on = M["disp_buy_on"]
    sat_cap = M["sat_cap"]

    cash = float(capital)
    positions = {}
    deferred_sells = set()
    nav_arr = np.full(D - start, np.nan)
    trades = 0
    fees = 0.0
    skip_up = 0
    defer_dn = 0

    for i in range(start, D):
        for j in positions:
            positions[j][0] *= (1.0 + day_ret[i, j])

        to_sell = [j for j, p in positions.items() if i >= p[2] or j in deferred_sells or (i >= last_idx[j] and last_idx[j] < D - 6)]
        for j in to_sell:
            is_delist = (i >= last_idx[j] and last_idx[j] < D - 6)
            if not is_delist and lock_dn[i, j]:
                deferred_sells.add(j)
                defer_dn += 1
                continue
            deferred_sells.discard(j)
            mv = positions[j][0]
            fee = mv * sell_cost
            cash += mv - fee
            fees += fee
            trades += 1
            del positions[j]

        cands = disp_buy_on.get(i)
        if cands and len(positions) < max_pos:
            nav_now = cash + sum(p[0] for p in positions.values())
            cap_frac = (1.0 / max_pos) * (sat_cap[i] / 0.050 if use_regime_cap else 1.0)
            unit_budget = nav_now * cap_frac
            for j, sell_i, _ in sorted(cands, key=lambda x: -x[2]):
                if len(positions) >= max_pos:
                    break
                if j in positions:
                    continue
                if lock_up[i, j] or not np.isfinite(M["raw_p"][i, j]):
                    skip_up += 1
                    continue
                liq_cap = float(adv20[i - 1, j] * adv_cap_pct) if adv_cap_pct and i > 0 else float("inf")
                hard_cap = abs_trade_cap if abs_trade_cap else float("inf")
                b = min(unit_budget, cash, liq_cap, hard_cap)
                if b <= 100.0:
                    continue
                net = b / (1.0 + buy_cost)
                cash -= b
                fees += (b - net)
                trades += 1
                positions[j] = [net, b, sell_i]

        nav_arr[i - start] = cash + sum(p[0] for p in positions.values())

    return {"nav": nav_arr, "trades": trades, "fees": fees, "skip_up": skip_up, "defer_dn": defer_dn}


def run_twii_regime(M, capital, cost=0.002):
    """對照組：純買大盤含息指數（如 0050）＋ 同一套市場寬度水位階梯（月換股日調整水位）。"""
    D, start = M["D"], M["start_idx"]
    tw = M["twii_tr"]
    tw_ret = np.zeros(D)
    tw_ret[1:] = tw[1:] / tw[:-1] - 1.0
    fm_map = M["fm_map"]
    w = 1.0
    nav = np.full(D - start, np.nan)
    val = float(capital)
    trades = 0
    for i in range(start, D):
        if i > start:
            val *= (1.0 + w * tw_ret[i])
        nav[i - start] = val
        if i in fm_map:
            nw = float(M["core_w"][i])
            if abs(nw - w) > 1e-6:
                val *= (1.0 - abs(nw - w) * cost)
                w = nw
                trades += 1
    return {"nav": nav, "trades": trades, "fees": 0.0, "skip_up": 0, "defer_dn": 0}


def combine_rebalanced(parts, weights, ds_sub, capital, rebal_every_month=True):
    """以每月首日再平衡回固定目標權重組合多條子帳（避免單軌無限複利吃掉整個組合）。"""
    n = len(ds_sub)
    k = len(parts)
    rets = [np.r_[0.0, p["nav"][1:] / p["nav"][:-1] - 1.0] for p in parts]
    w_arr = np.array(weights, float)
    alloc = capital * w_arr
    nav = np.empty(n, float)
    prev_ym = ds_sub[0][:7]
    for i in range(n):
        alloc = alloc * (1.0 + np.array([r[i] for r in rets]))
        tot = float(alloc.sum())
        nav[i] = tot
        ym = ds_sub[i][:7]
        if rebal_every_month and ym != prev_ym:
            alloc = tot * w_arr
            prev_ym = ym
    return {
        "nav": nav,
        "trades": sum(p["trades"] for p in parts),
        "fees": 0.0,
        "skip_up": sum(p["skip_up"] for p in parts),
        "defer_dn": sum(p["defer_dn"] for p in parts),
    }


def run_sat_inst_sleeve(M, capital, max_pos=2, hold_days=20, stop_loss=-0.10, use_regime_cap=True):
    """逐日模擬土洋同買本比衛星軌（5日外>=0.2%, 投>=0.2%, 合>=1.0%, 營收非衰退, 成交>=5000萬）。"""
    D, start = M["D"], M["start_idx"]
    day_ret, lock_up, lock_dn, last_idx = M["day_ret"], M["lock_up"], M["lock_dn"], M["last_idx"]
    f_r5, t_r5, ft_r5 = M["f_r5"], M["t_r5"], M["ft_r5"]
    rev_3, rev_6, adv20, raw_p, sl_flag = M["rev_3"], M["rev_6"], M["adv20"], M["raw_p"], M["sl_flag"]
    sat_cap = M["sat_cap"]

    cash = float(capital)
    # pos[j] = [mkt_value, cost_gross, hold_days]
    positions = {}
    pending_sells = set()
    pending_buys = []     # [(j, budget)]
    nav_arr = np.full(D - start, np.nan)
    trades = 0
    fees = 0.0
    skip_up = 0
    defer_dn = 0

    for i in range(start, D):
        # 1. 盯市
        for j in positions:
            positions[j][0] *= (1.0 + day_ret[i, j])
            positions[j][2] += 1
            if i >= last_idx[j] and last_idx[j] < D - 6:
                pending_sells.add(j)

        # 2. 賣出
        next_sells = set()
        for j in list(pending_sells):
            if j not in positions:
                continue
            is_delist = (i >= last_idx[j] and last_idx[j] < D - 6)
            if not is_delist and lock_dn[i, j]:
                next_sells.add(j)
                defer_dn += 1
                continue
            mv = positions[j][0]
            fee = mv * SELL_COST
            cash += mv - fee
            fees += fee
            trades += 1
            del positions[j]
        pending_sells = next_sells

        # 3. 買進
        for j, budget in pending_buys:
            if len(positions) >= max_pos or j in positions:
                continue
            if lock_up[i, j] or not np.isfinite(raw_p[i, j]):
                skip_up += 1
                continue
            b = min(budget, cash)
            if b <= 100.0:
                continue
            net = b / (1.0 + BUY_COST)
            cash -= b
            fees += (b - net)
            trades += 1
            positions[j] = [net, b, 0]
        pending_buys = []

        nav = cash + sum(p[0] for p in positions.values())
        nav_arr[i - start] = nav
        if i + 1 >= D:
            break

        # 4. 盤後賣出檢查
        for j, (mv, cg, hd) in positions.items():
            if j in pending_sells:
                continue
            pnl = mv / cg - 1.0 if cg > 0 else 0.0
            rev_dump = (math.isfinite(f_r5[i, j]) and math.isfinite(t_r5[i, j])
                        and f_r5[i, j] < 0 and t_r5[i, j] < 0 and ft_r5[i, j] <= -1.0)
            if hd >= hold_days - 1 or pnl <= stop_loss or bool(sl_flag[i, j]) or rev_dump:
                pending_sells.add(j)

        # 5. 盤後補買（5日土洋同買 + 營收非衰退 + 成交 >= 5000萬）
        active = len(positions) - len(pending_sells)
        slots = max(0, max_pos - active)
        if slots > 0:
            rev_ok = (np.isfinite(rev_3[i]) & (rev_3[i] >= 0)) | (np.isfinite(rev_6[i]) & (rev_6[i] >= 0))
            m = ((adv20[i] >= 5e7) & np.isfinite(raw_p[i]) & (raw_p[i] >= 5.0)
                 & np.isfinite(f_r5[i]) & np.isfinite(t_r5[i])
                 & (f_r5[i] >= 0.20) & (t_r5[i] >= 0.20) & (ft_r5[i] >= 1.00)
                 & rev_ok & (~sl_flag[i]))
            cands = np.flatnonzero(m)
            if len(cands):
                cands = cands[np.argsort(-ft_r5[i, cands])]
                cap_frac = (1.0 / max_pos) * (sat_cap[i] / 0.050 if use_regime_cap else 1.0)
                unit = nav * cap_frac
                for j in cands:
                    if slots <= 0:
                        break
                    if j in positions:
                        continue
                    pending_buys.append((int(j), unit))
                    slots -= 1

    return {"nav": nav_arr, "trades": trades, "fees": fees, "skip_up": skip_up, "defer_dn": defer_dn}


def combine_sleeves(parts, weights, capital):
    """按固定初始資金比例組合多條獨立子帳（不跨帳挪用資金，與實戰分帳一致）。"""
    nav = sum(p["nav"] / p["nav"][0] * (capital * w) for p, w in zip(parts, weights))
    return {
        "nav": nav,
        "trades": sum(p["trades"] for p in parts),
        "fees": sum(p["fees"] * w for p, w in zip(parts, weights)),
        "skip_up": sum(p["skip_up"] for p in parts),
        "defer_dn": sum(p["defer_dn"] for p in parts),
    }


# ── 3. 績效指標與三期統計 ─────────────────────────────────────────
def calc_metrics(nav, ds_sub):
    yrs = np.array([int(d[:4]) for d in ds_sub])
    rets = nav[1:] / nav[:-1] - 1.0
    n_days = len(rets)
    n_years = n_days / 245.0
    cagr = (nav[-1] / nav[0]) ** (1.0 / n_years) - 1.0
    vol = float(np.std(rets, ddof=1) * math.sqrt(245.0))
    sharpe = (float(np.mean(rets)) * 245.0) / vol if vol > 0 else 0.0
    dn = rets[rets < 0]
    dn_vol = float(np.sqrt(np.mean(dn ** 2)) * math.sqrt(245.0)) if len(dn) else 0.0
    sortino = (float(np.mean(rets)) * 245.0) / dn_vol if dn_vol > 0 else 0.0

    peak = np.maximum.accumulate(nav)
    dd = nav / peak - 1.0
    mdd = float(dd.min())
    calmar = cagr / abs(mdd) if mdd < 0 else 0.0

    # 最長水下（套牢）交易日數 → 換算約略月數
    cur_uw = max_uw = 0
    for v in dd:
        if v < -1e-9:
            cur_uw += 1
            if cur_uw > max_uw:
                max_uw = cur_uw
        else:
            cur_uw = 0
    max_uw_m = max_uw / 20.4

    # 逐年報酬
    yr_ret = {}
    for y in sorted(set(yrs)):
        idx = np.flatnonzero(yrs == y)
        base = nav[idx[0] - 1] if idx[0] > 0 else nav[0]
        yr_ret[int(y)] = (nav[idx[-1]] / base - 1.0) * 100.0
    pos_years = sum(v > 0 for v in yr_ret.values())

    # 三期年化與 MDD
    sub = {}
    for lab, y0, y1 in (("15-19", 2015, 2019), ("20-22", 2020, 2022), ("23-26", 2023, 2026)):
        idx = np.flatnonzero((yrs >= y0) & (yrs <= y1))
        if len(idx) < 20:
            sub[lab] = (0.0, 0.0)
            continue
        p0 = nav[idx[0] - 1] if idx[0] > 0 else nav[idx[0]]
        seg = np.concatenate([[p0], nav[idx]])
        ny = len(idx) / 245.0
        scagr = ((seg[-1] / seg[0]) ** (1.0 / ny) - 1.0) * 100.0
        smdd = float((seg / np.maximum.accumulate(seg) - 1.0).min()) * 100.0
        sub[lab] = (scagr, smdd)

    return {
        "end_nav": float(nav[-1]),
        "cagr": cagr * 100.0,
        "vol": vol * 100.0,
        "sharpe": sharpe,
        "sortino": sortino,
        "mdd": mdd * 100.0,
        "calmar": calmar,
        "uw_m": max_uw_m,
        "pos_y": pos_years,
        "n_y": len(yr_ret),
        "worst_y": min(yr_ret.items(), key=lambda x: x[1]),
        "yr_ret": yr_ret,
        "sub": sub,
    }


def run_all_combos(start_date="2015-01-01", capital=2_000_000):
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    M = load_market_data(start_date=start_date)
    ds_sub = M["ds"][M["start_idx"]:]
    tw_nav = M["twii_tr"][M["start_idx"]:]
    tw_nav = tw_nav / tw_nav[0] * capital
    res_tw = {"nav": tw_nav, "trades": 0, "fees": 0.0, "skip_up": 0, "defer_dn": 0}

    # 預先跑共用的單軌結果（全數套用真實 2% ADV 流動性容量上限）
    res_tw_reg = run_twii_regime(M, capital)
    c_bfull = run_core_sleeve(M, capital, {"full_pool": True})
    c1 = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 10})
    c2 = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 15})
    c2_n5 = run_core_sleeve(M, capital, {"top_n": 5, "buffer_n": 8})
    c2_n15 = run_core_sleeve(M, capital, {"top_n": 15, "buffer_n": 22})
    c2_n20 = run_core_sleeve(M, capital, {"top_n": 20, "buffer_n": 30})
    c3 = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 15, "stop_loss": -0.15})
    c4 = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 15, "stop_loss": -0.20})
    c5 = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 15, "use_sl_gate": True})
    c6 = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 15, "use_regime": True})
    c6_2x = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 15, "use_regime": True}, buy_cost=BUY_COST * 2, sell_cost=SELL_COST * 2)
    c7 = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 15, "use_regime": True, "stop_loss": -0.15, "use_sl_gate": True})
    c8 = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 15, "use_regime": True, "require_strong50": True})

    i1 = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 15, "min_ft10": 0.5})
    i2 = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 15, "min_t10": 0.1})
    i3 = run_core_sleeve(M, capital, {"top_n": 10, "buffer_n": 15, "use_regime": True, "ft_score_weight": 0.5})
    i4 = run_sat_inst_sleeve(M, capital, max_pos=2, hold_days=20, stop_loss=-0.10, use_regime_cap=True)

    # 處置股：單筆硬上限 = 2% ADV 且 ≤ 50 萬（防止 200 萬複利後幻想把數億元塞進小型股）
    d1_cap = run_disp_sleeve(M, capital * 0.20, max_pos=3, use_regime_cap=True, adv_cap_pct=0.02, abs_trade_cap=500_000.0)
    d1_2x = run_disp_sleeve(M, capital * 0.20, max_pos=3, use_regime_cap=True, buy_cost=BUY_COST * 2, sell_cost=SELL_COST * 2, adv_cap_pct=0.02, abs_trade_cap=500_000.0)

    # 組合策略：嚴格採每月再平衡回固定權重（避免單軌無限膨脹失真）
    p_barbell_nodisp = combine_rebalanced([res_tw, c6], [0.40, 0.60], ds_sub, capital)
    p_barbell_regtw = combine_rebalanced([res_tw_reg, c6], [0.40, 0.60], ds_sub, capital)
    p1 = combine_rebalanced([c7, d1_cap, i4], [0.72, 0.17, 0.11], ds_sub, capital)
    p2 = combine_rebalanced([c6, d1_cap], [0.80, 0.20], ds_sub, capital)
    p2_2x = combine_rebalanced([c6_2x, d1_2x], [0.80, 0.20], ds_sub, capital)
    p3 = combine_rebalanced([res_tw, c6, d1_cap], [0.40, 0.45, 0.15], ds_sub, capital)
    p4 = combine_rebalanced([res_tw_reg, c6, d1_cap], [0.35, 0.50, 0.15], ds_sub, capital)

    combos = [
        ("BM0 大盤含息指數 (TWII TR 滿倉)", res_tw),
        ("BM2 大盤含息 + 市場寬度水位", res_tw_reg),
        ("BM1 原版 B 全買滿倉", c_bfull),
        ("C1  B Top10 (無緩衝/無止損/滿倉)", c1),
        ("C2  B Top10 + Top15緩衝 (滿倉)", c2),
        ("S1  檔數敏感：B Top5 + Buf8", c2_n5),
        ("S2  檔數敏感：B Top15 + Buf22", c2_n15),
        ("S3  檔數敏感：B Top20 + Buf30", c2_n20),
        ("C3  C2 + 月間-15%止損", c3),
        ("C4  C2 + 月間-20%止損", c4),
        ("C5  C2 + 投信停損週排雷", c5),
        ("C6  C2 + 市場寬度水位(100/60/30)", c6),
        ("C6X 壓力測試：C6 × 雙倍成本(1.57%)", c6_2x),
        ("C7  C2 + 水位 + -15%止損 + 停損週", c7),
        ("C8  H(B+強50%) Top10 + 緩衝 + 水位", c8),
        ("I1  B + 10日土洋本比>0.5% (Top10)", i1),
        ("I2  B + 10日投本比>0.1% (Top10)", i2),
        ("I3  B + 土洋軟加權排序 + 緩衝 + 水位", i3),
        ("I4  純衛星S3：5日土洋同買(20日)", i4),
        ("D1  處置股(限2%ADV/50萬上限, 40萬池)", d1_cap),
        ("P0  無處置純槓鈴(大盤40%+C6 60%)", p_barbell_nodisp),
        ("P0R 無處置雙防禦(擇時大盤40%+C6 60%)", p_barbell_regtw),
        ("P1  現行多軌月再平衡(C7 72%+處17%+土11%)", p1),
        ("P2  純驗證雙軌月再平衡(C6 80%+處置20%)", p2),
        ("P2X 壓力測試：P2 × 雙倍成本(1.57%)", p2_2x),
        ("P3  三引擎槓鈴(大盤40%+C6 45%+處置15%)", p3),
        ("P4  全天候防禦(擇時大盤35%+C6 50%+處15%)", p4),
    ]

    rows = []
    for name, r in combos:
        m = calc_metrics(r["nav"], ds_sub)
        m["name"] = name
        m["trades"] = r["trades"]
        m["skip_up"] = r["skip_up"]
        m["defer_dn"] = r["defer_dn"]
        rows.append(m)
    return rows, ds_sub


def render_report(rows, ds_sub, capital):
    lines = [
        f"# 2015–2026（12 年）逐日真實撮合多策略組合回測與消融報告",
        "",
        f"- 期間：`{ds_sub[0]}` ～ `{ds_sub[-1]}`（共 {len(ds_sub)} 個交易日，上市櫃三大法人全齊、含下市股）",
        f"- 初始本金：`NT\\${capital:,.0f}`｜撮合規則：T→T+1 收盤、鎖漲停買不到、鎖跌停順延、來回成本 `0.785%`、官方還原含息價",
        "- ⚠️ 2015–2026 資料已於先前研究檢視過，本表用於**結構消融測試與壓力測試**（找出有效與拖油瓶規則），非乾淨樣本外驗證。",
        "",
        "## 1. 總覽對決表（27 組，含 2% ADV 流動性容量上限、月度固定權重再平衡與雙倍成本壓力測試）",
        "",
        "| 策略組合 | 200萬期末(萬) | 年化CAGR | 波動 | Sharpe | Calmar | 最大回檔 | 套牢月 | 正年 | 最差年 | 15-19年化(MDD) | 20-22年化(MDD) | 23-26年化(MDD) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|",
    ]
    for r in rows:
        wy, wv = r["worst_y"]
        s1, s2, s3 = r["sub"]["15-19"], r["sub"]["20-22"], r["sub"]["23-26"]
        lines.append(
            f"| {r['name']} | {r['end_nav']/1e4:,.0f} | **{r['cagr']:+.1f}%** | {r['vol']:.1f}% | {r['sharpe']:.2f} | "
            f"{r['calmar']:.2f} | {r['mdd']:.1f}% | {r['uw_m']:.1f}m | {r['pos_y']}/{r['n_y']} | {wy}({wv:+.0f}%) | "
            f"{s1[0]:+.1f}%({s1[1]:.0f}%) | {s2[0]:+.1f}%({s2[1]:.0f}%) | {s3[0]:+.1f}%({s3[1]:.0f}%) |"
        )

    # 逐年明細表（精選關鍵策略）
    key_prefixes = ("BM0", "BM2", "BM1", "C2 ", "C6 ", "C6X", "C7 ", "I2 ", "I4 ", "D1 ", "P0 ", "P0R", "P1 ", "P2 ", "P2X", "P3 ", "P4 ")
    sel = [r for r in rows if r["name"].startswith(key_prefixes)]
    yrs = sorted(rows[0]["yr_ret"].keys())
    lines += [
        "",
        "## 2. 逐年報酬明細（%）",
        "",
        "| 策略 | " + " | ".join(str(y) for y in yrs) + " | 成交筆數(漲停跳/跌停延) |",
        "|---|" + "|".join(["---:"] * len(yrs)) + "|---:|",
    ]
    for r in sel:
        vals = " | ".join(f"{r['yr_ret'][y]:+.0f}" for y in yrs)
        lines.append(f"| {r['name']} | {vals} | {r['trades']} ({r['skip_up']}/{r['defer_dn']}) |")

    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="12 年逐日多策略組合回測")
    ap.add_argument("--start", default="2015-01-01")
    ap.add_argument("--capital", type=float, default=2_000_000)
    ap.add_argument("--out", help="輸出 Markdown 報告路徑")
    a = ap.parse_args(argv)
    rows, ds_sub = run_all_combos(start_date=a.start, capital=a.capital)
    md = render_report(rows, ds_sub, a.capital)
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(md)
        print(f"已寫出報告：{a.out}", flush=True)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
