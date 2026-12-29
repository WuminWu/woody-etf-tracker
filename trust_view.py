# -*- coding: utf-8 -*-
"""
trust_view.py — 「個股投信買賣狀況」的網頁資料（股票搜尋分頁、個股頁）。

    python trust_view.py 6223 [2454 …]     # 印目前持股與加減碼狀況（讀 stock/，先要跑過 stock_pages.py）

三類的目前持有張數怎麼來：
    主動 ETF   每日持股（snapshots/），確切值
    被動 ETF   規模 500 億以上 15 檔的每日持股（passive_snapshots/），確切值
    一般基金   沒有每日持股，兩種推估取高的（見 general_holding()，兩種都偏低）：
               券商的投信估計總持股 − 上面兩類；公會月底「前十大」合計＋之後的「投信扣 ETF」買賣超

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
    now  [主動持有, 被動持有, 一般基金推估或 null]
    gx   [券商口徑, 公會口徑]（一般基金的兩種推估，算不出來是 null）
    st   {"a"|"p"|"g"|"t": [加減碼狀況, 連續天數（正＝連買、負＝連賣）]}   （主動／被動／一般基金／投信合計）
    fund {m: 公會最新月份, end: 月底日, lots: 前十大合計, n: 基金數, top: [[基金, 張, 前月或 null]],
          hist: [[月, 張, 基金數]]（舊到新）, moves: [[基金, 前月或 null, 本月或 null]]（null＝沒進前十大）}
"""
import os
import sys

import stock_splits as ss
import trust_flow as tf
from non_active_flow import INKIND_DEFAULT, jload, say

ROOT = os.path.dirname(os.path.abspath(__file__))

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


# (近 5 日方向, 近 20 日方向) → 狀況
STATUS = {(1, 1): "加碼中", (-1, -1): "減碼中", (1, -1): "轉為加碼", (-1, 1): "轉為減碼",
          (0, 1): "加碼後停手", (0, -1): "減碼後停手", (1, 0): "開始加碼", (-1, 0): "開始減碼", (0, 0): "沒有明顯動作"}


def status(flows, holding):
    """每日淨買賣（張，舊到新）＋目前持有 → [狀況, 連續天數]。
    累計超過持股的 0.5%（至少 10 張）才算有方向；連續天數正＝連買、負＝連賣。"""
    if not holding and not any(flows[-20:]):
        return ["沒有持股", 0]
    eps = max(10, (holding or 0) * 0.005)
    side = tuple((v > eps) - (v < -eps) for v in (sum(flows[-5:]), sum(flows[-20:])))
    streak = 0
    for v in reversed(flows):
        if not v or (streak and (v > 0) != (streak > 0)):
            break
        streak += 1 if v > 0 else -1
    return [STATUS[side], streak]


def streak_text(label, streak):
    """「連 3 天賣」；和狀況的方向相反寫「但近 3 天在賣」，狀況是停手／沒動作寫「近 3 天小賣」。網頁的 flStreak 同一套。"""
    word = "買" if streak > 0 else "賣"
    if "停手" in label or "沒有" in label:
        return f"近 {abs(streak)} 天小{word}"
    against = label in (("減碼中", "轉為減碼", "開始減碼") if streak > 0 else ("加碼中", "轉為加碼", "開始加碼"))
    return f"但近 {abs(streak)} 天在{word}" if against else f"連 {abs(streak)} 天{word}"


def general_holding(broker, etf, fund_lots, since_end):
    """一般基金目前持有的兩種推估 → (採用值或 None, 券商口徑, 公會口徑)。
    券商口徑＝投信估計總持股 − ETF；大型權值股會偏低甚至變負（實物申購不算買超，總數沒跟上）。
    公會口徑＝月底前十大合計＋之後的買賣超；沒進前十大的部位看不到，賣超超過前十大合計就沒有意義。"""
    a = None if broker is None or broker - etf <= 0 else round(broker - etf)
    b = None if fund_lots is None or fund_lots + since_end <= 0 else round(fund_lots + since_end)
    return max((v for v in (a, b) if v is not None), default=None), a, b


def fund_info(code, funds):
    """這檔股票在公會基金前十大的歷月合計與最新月份的變動；任何月份都沒有基金列進前十大回 None。"""
    months = sorted(funds.get("ends", {}))
    by = funds.get("stocks", {}).get(code) or {}
    if not months or not any(m in by for m in months):
        return None
    ym = months[-1]
    lots_now, n = by.get(ym, (0, 0))
    return {"m": ym, "end": funds["ends"][ym], "lots": lots_now, "n": n,
            "hist": [[m, *by.get(m, (0, 0))] for m in months],
            "top": funds.get("top", {}).get(code, []), "moves": funds.get("moves", {}).get(code, [])}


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
        path = os.path.join(ROOT, "sitca_funds.json")
        self.funds = jload(path) if os.path.exists(path) else {}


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

    # 目前持有與加減碼狀況
    end = span[-1]
    a_now = lots(sum(st["meta"][max(d for d in st["meta"] if d <= end)][2] for st in state.values() if min(st["meta"]) <= end))
    p_now = lots(sum(holders.values()))
    fund = fund_info(code, src.funds)
    since_end = 0
    if fund:
        since_end = lots(sum(rows[d]["trust"] - sum(act.get(d, {}).values()) - sum(pas.get(d, {}).values())
                             for d in rows if fund["end"] < d <= end))
        out["fund"] = fund
    broker = None if page.get("tp") is None else page["tp"] / 100 * page["sh"] / 1000
    g_now, g_broker, g_fund = general_holding(broker, a_now + p_now, fund["lots"] or None if fund else None, since_end)
    zero = [0] * len(span)
    a, pa = out.get("a", zero), out.get("pa", zero)
    trust = [(n or 0) for n in page["t"][-len(span):]]
    general = [t - x - y for t, x, y in zip(trust, a, pa)]
    if a_now or p_now or g_now or any(trust):
        out["now"] = [a_now, p_now, g_now]
        out["gx"] = [g_broker, g_fund]
        total = a_now + p_now + (g_now or 0)
        out["st"] = {"a": status(a, a_now), "p": status(pa, p_now), "g": status(general, g_now), "t": status(trust, total)}

    # 停損週。券商的投信估計持股對大型權值股偏低，低於自己加總的就用加總值
    last = next((v for v in reversed(page["p"]) if v), 0)
    sl = stop_loss(page["t"], page["p"], max(broker or 0, a_now + p_now + (g_now or 0)), p_now, last * page["sh"] / 1e8)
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


def report(code):
    """命令列版的「目前持股與加減碼」（和網頁同一份資料）。"""
    pack = jload(os.path.join(ROOT, "stock", f"{code[-2:]}.json"))
    page = pack["stocks"].get(code)
    fl = (page or {}).get("fl") or {}
    if "st" not in fl:
        say(f"{code}：沒有投信持股或買賣資料")
        return
    say(f"\n===== {code} {page['n']}　資料日期 {pack['date']}（張）=====")
    say("族群 | 目前持有 | 今日 | 5 日 | 20 日 | 狀況")
    zero = [0] * SPAN
    a, pa = fl.get("a", zero), fl.get("pa", zero)
    trust = [(n or 0) for n in page["t"][-SPAN:]]
    general = [t - x - y for t, x, y in zip(trust, a, pa)]
    a_now, p_now, g_now = fl["now"]
    for key, name, hold, flows in (("a", "主動 ETF", a_now, a), ("p", "被動 ETF", p_now, pa), ("g", "一般基金", g_now, general),
                                   ("t", "投信合計", None if g_now is None else a_now + p_now + g_now, trust)):
        label, streak = fl["st"][key]
        note = f"（{streak_text(label, streak)}）" if abs(streak) >= 2 else ""
        held = "—" if hold is None else f"{'約 ' if key in 'gt' else ''}{hold:,}"
        say(f"{name} | {held} | {flows[-1]:+,} | {sum(flows[-5:]):+,} | {sum(flows[-20:]):+,} | {label}{note}")
    say("一般基金兩種推估：券商口徑 " + " ／ 公會口徑 ".join("—" if v is None else f"{v:,}" for v in fl["gx"]))
    fund = fl.get("fund")
    if fund:
        say(f"公會 {fund['m']}：{fund['n']} 檔基金前十大合計 {fund['lots']:,} 張；"
            + "、".join(f"{f} {n:,}" for f, n, _ in fund["top"]))
        say("歷月：" + " → ".join(f"{int(m[4:])}月 {n:,}" for m, n, _ in fund["hist"][-6:]))
        if fund["moves"]:
            say("上月變動最多：" + "、".join(f"{f} {'新進' if b is None else format(b, ',')}→{'掉出' if n is None else format(n, ',')}"
                                          for f, b, n in fund["moves"]))


if __name__ == "__main__":
    for c in sys.argv[1:]:
        report(c)
