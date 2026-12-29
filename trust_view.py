# -*- coding: utf-8 -*-
"""
trust_view.py — 「個股投信買賣狀況」的網頁資料（股票搜尋分頁）。

口徑和 trust_flow.py 完全相同（直接呼叫它的函式）：
    一般基金等 = 投信買賣超 − 主動 ETF 淨異動 − 被動 ETF 淨異動
stock_pages.py 把結果放在 stock/<末兩碼>.json 每檔的 "fl"；每日的投信、外資、收盤用同一包原有的欄位。
看的順序與判讀規則（SOP）寫在 .claude/skills/etf-holder-flow/SKILL.md。

"fl" 的欄位（沒有內容的不放；單位是張，a／pa 對齊 days 的最後 40 天）：
    a    主動 ETF 每日淨異動          pa   被動 ETF 每日淨異動（實物申購造成的清單縮放不算）
    etf  {"10"|"20"|"40": [[ETF, 期初, 期末, 賣, 賣均價, 賣出損益%, 買, 買均價, [判讀]]]}
    hold [[主動 ETF, 持有, 估計成本, 成本是否含推定]]（成本算法同 trust_flow；追蹤前就持有的用首日收盤代替）
    ph   [[被動 ETF, 持有]]           pn   指數換股公告／偵測          pm   這天以前部分被動 ETF 缺存檔
    old  [[ETF, 持股只到哪天]]        sn   配股／分割換算提醒          sl   停損週：之後還會賣多少（推估）
"""
import trust_flow as tf
from non_active_flow import INKIND_DEFAULT, jload
import stock_splits as ss

SPAN = 40
PERIODS = (10, 20, 40)          # 網頁的 2 週／1 個月／2 個月

# 停損週之後 20 個交易日「最多再淨賣」占剩餘非被動持股：(本週賣掉原持股 <, 中位數, 第 75 百分位)
# 由 stop_study.py 算（2026-03～11 共 151 次事件，只有一年資料、沒做樣本外驗證），改定義後要重跑更新。
STOP_BUCKETS = ((0.10, 0.13, 0.31), (0.25, 0.28, 0.57), (float("inf"), 0.60, 0.92))
BIG_CAP, BIG_CAP_MID = 3000, 0.08      # 億；大型股只賣掉 <10% 的那一組，中位數明顯低（偏多值差不多）


def lots(v):
    return int(round(v / 1000))


def stop_loss(trust, price, holding, passive, cap=0):
    """停損週＝最近 4 天賣 3 天以上、近 5 天淨賣 ≥ 5 億、這 5 天的賣均價比 40 天內買超日均價低 15% 以上。
    trust／price 是每日投信買賣超（張）與收盤；holding 是投信估計持股（張）、passive 是被動 ETF 持股（張）、cap 是市值（億）。
    符合 → {sold: 本週賣掉原持股 %, mid, high: 之後 20 個交易日還可能淨賣的張數}，不符合 → None。"""
    def avg(pairs):
        return sum(n * p for n, p in pairs) / sum(n for n, _ in pairs)

    week = [(n or 0, p) for n, p in zip(trust[-5:], price[-5:])]
    net = sum(n for n, _ in week)
    if sum((n or 0) < 0 for n in trust[-4:]) < 3 or sum(n * (p or 0) for n, p in week) * 1000 > -5e8:
        return None
    sells = [(-n, p) for n, p in week if n < 0 and p]
    buys = [(n, p) for n, p in zip(trust[-40:], price[-40:]) if n and n > 0 and p]
    if not sells or not buys or avg(sells) > 0.85 * avg(buys) or not holding:
        return None
    sold = -net / (holding - net)
    left = max(holding - passive, 0)
    mid, high = next((m, h) for limit, m, h in STOP_BUCKETS if sold < limit)
    if cap >= BIG_CAP and sold < STOP_BUCKETS[0][0]:
        mid = BIG_CAP_MID
    return {"sold": round(sold * 100, 1), "mid": round(left * mid), "high": round(left * high)}


def etf_rows(state, since, until):
    """期間內有交易（≥ 0.5 張）的主動 ETF，淨賣在前。"""
    out = []
    for etf, st in state.items():
        s = tf.summarize(st, since, until)
        if not s or (s["sold"] < 500 and s["bought"] < 500):
            continue
        pl = round((s["sell_px"] / s["sell_cost"] - 1) * 100) if s["sold"] and s["sell_cost"] else None
        out.append([etf, lots(s["start"]), lots(s["end"]), lots(s["sold"]), round(s["sell_px"], 1) or None, pl,
                    lots(s["bought"]), round(s["buy_px"], 1) or None, s["tags"]])
    return sorted(out, key=lambda r: (r[2] - r[1], r[0]))


class Sources:
    """四種本機存檔讀一次，給所有股票共用。"""

    def __init__(self, codes):
        inst_files, snap_files = tf.dated("institutional"), tf.dated("snapshots")
        self.inst = tf.load_inst(codes)
        snaps = [(d, jload(p)) for d, p in snap_files]
        self.latest = snaps[-1][0]
        self.active = tf.index_snaps(snaps)
        tdays = [d for d, _ in inst_files]
        pfiles = {d: jload(p) for d, p in tf.dated("passive_snapshots")}
        self.passive = tf.index_passive(pfiles, dict(zip(tdays[1:], tdays)), tuple(INKIND_DEFAULT.split(",")))
        self.notes = tf.rebalance_doc()


def view(code, src, days, page):
    """一檔股票的 "fl"。days＝個股頁的交易日；page＝個股頁已經有的資料（t、p、tp、sh）。"""
    rows = src.inst.get(code) or {}
    if not rows:
        return None
    span = days[-SPAN:]
    act, state = tf.active_from_index(code, src.active, tf.closes(rows))
    pas, covered, holders, _ = tf.passive_from_index(code, src.passive)
    relevant = {e for e, sh in holders.items() if sh} | {e for d in span for e in pas.get(d, {})}
    out = {}
    for key, daily in (("a", act), ("pa", pas)):
        series = [lots(sum(daily.get(d, {}).values())) for d in span]
        if any(series):
            out[key] = series
    etf = {str(n): r for n in PERIODS if (r := etf_rows(state, span[-n], span[-1]))}
    if etf:
        out["etf"] = etf
    active = sorted(([e, lots(st["sh"]), round(st["cost"], 1), int(st["seeded"])] for e, st in state.items() if st["sh"] >= 500),
                    key=lambda r: (-r[1], r[0]))
    if active:
        out["hold"] = active
    held = sorted(([e, lots(sh)] for e, sh in holders.items() if sh >= 500), key=lambda r: -r[1])
    if held:
        out["ph"] = held
    notes = tf.rebalance_notes(code, span[0], src.notes)
    if notes:
        out["pn"] = notes
    missing = [d for d in span if relevant - covered.get(d, set())]
    if missing:
        out["pm"] = missing[-1]
    old = sorted([e, max(st["meta"])] for e, st in state.items() if st["sh"] >= 500 and max(st["meta"]) < src.latest)
    if old:
        out["old"] = old
    splits = [n for n in ss.notes(code, rows, span[0], span[-1])]
    if splits:
        out["sn"] = splits
    holding = (page.get("tp") or 0) / 100 * page["sh"] / 1000
    last = next((v for v in reversed(page["p"]) if v), 0)
    sl = stop_loss(page["t"], page["p"], holding, sum(n for _, n in held), last * page["sh"] / 1e8)
    if sl:
        out["sl"] = sl
    return out or None


def attach(stocks, days):
    """把 "fl" 加進個股頁資料。"""
    src = Sources(list(stocks))
    for code, page in stocks.items():
        fl = view(code, src, days, page)
        if fl:
            page["fl"] = fl
