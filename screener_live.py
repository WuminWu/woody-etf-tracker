# -*- coding: utf-8 -*-
"""
screener_live.py — 「長期驗證過的組合」上線之後的真實成績，每天自動累計，寫進 screener.json 的 live。

    python screener_live.py              # 印出目前的累計
    python screener_live.py 2025-12-01   # 換一個起算日（拿來和回測結果核對用）

為什麼：screener_longtest.json 是固定的回測數字，而且 2026-12 以前的資料回測時都看過了。
        只有 LIVE 之後選股、公布的才是真正沒看過的資料，這裡用同一套規則接著算，組合失效了看得出來。

規則（2026-12-25 上線時就定死，之後不要為了好看去改；要改就換一個新的 LIVE 重新累計）
  母體：和長期回測相同，近 20 日平均成交值 2 千萬元以上、股價 5 元以上、掛牌滿 60 個交易日（比選股清單的 1 千萬元嚴）。
        買進那天漲 LOCK 以上當作鎖漲停、買不到，不算進去；漏了這條，營收類一年會虛高約 5 個百分點。
  營收類：每月營收換月那天（revenue.usable_from）選股，隔一個交易日收盤買進，抱到下次換股；等權，
          換掉的部分扣 COST。和「全部股票」（母體裡有營收資料的等權平均）、大盤（不含息）比。還沒換股的月份算到最近收盤。
  處置股：公布隔天就是處置第 1 天，當天收盤買，處置最後一天收盤賣。
          每次扣 COST，和同期間全部股票的平均比。t 值以買進那一週分群。回測的 10 天舊制是第 5 天買，新制只有 5 天，所以改成第 1 天。
  夠不夠下結論：處置滿 ENOUGH_TRADES 次、營收滿 ENOUGH_MONTHS 個月，而且處置的 t 值 ≥ 2，才算上線後也成立。
"""
import bisect
import sys
import warnings

import numpy as np

import revenue

LIVE = "2026-12-25"
NEW_RULE = "2026-08-10"          # 處置由 10 天改 5 天
LOCK = .095
COST = .00785                    # 來回：手續費、證交稅、滑價（和長期回測相同）
ENOUGH_TRADES, ENOUGH_MONTHS = 100, 12
pct = lambda v: round(float(v) * 100, 1)                             # noqa: E731


def t_value(x, lag=1):
    x = np.asarray(x, float)
    if len(x) < 12:
        return None
    e = x - x.mean()
    var = e @ e / len(x) + sum(2 * (1 - k / (lag + 1)) * (e[k:] @ e[:-k]) for k in range(1, lag + 1)) / len(x)
    return round(float(x.mean() / np.sqrt(var / len(x))), 1) if var > 0 else None


def universe(x):
    return ((x.value >= 2e7) & (x.close >= 5) & (x.close.notna().cumsum() >= 60)).to_numpy()


def monthly(x, feats, match, start):
    """match(feats, day) → 每檔是否符合。回傳 None＝還沒有換過股。"""
    ym, picks = start[:4] + start[5:7], []
    while (day := revenue.usable_from(revenue.shift(ym, -1))) <= x.last:
        i = bisect.bisect_left(x.days, day)
        if day >= start and i + 1 < len(x.days):
            picks.append(i)
        ym = revenue.shift(ym, 1)
    px, twii = x.close.to_numpy(), x.twii.ffill().to_numpy()
    own = every = market = 1.0
    held, count, uni = set(), [], universe(x)
    for i, nxt in zip(picks, picks[1:] + [None]):
        a, b, day = i + 1, len(x.days) - 1 if nxt is None else nxt + 1, x.days[i]
        if day not in feats["revAcc"].index:
            return None                                              # 那個月的營收沒抓齊，寧可不算
        ok = uni[i] & (px[a] / px[i] - 1 < LOCK) & np.isfinite(px[b]) & feats["revAcc"].loc[day].notna().to_numpy()
        sel = ok & match(feats, day)
        now = set(np.flatnonzero(sel))
        r = px[b] / px[a] - 1
        if now:
            own *= 1 + r[sel].mean() - COST * (1 - len(now & held) / len(now))
        held = now
        count.append(len(now))
        every *= 1 + r[ok].mean()
        market *= twii[b] / twii[a]
    if not picks:
        return None
    return {"n": len(picks), "from": x.days[picks[0] + 1], "to": x.last, "own": pct(own - 1), "all": pct(every - 1), "mk": pct(market - 1),
            "stocks": round(float(np.mean(count)))}


def trades(x, rows, start):
    """處置股：已經出關的每一次。"""
    px, ok, col = x.close.to_numpy(), universe(x), {c: k for k, c in enumerate(x.codes)}
    out, base = [], {}
    for c, a, b in sorted({(r[0], r[2], r[3]) for r in rows if r[1] >= start}, key=lambda r: r[1]):
        i, j = bisect.bisect_left(x.days, a), bisect.bisect_right(x.days, b) - 1
        if c not in col or b > x.last or not 0 < i < j:
            continue
        k = col[c]
        if not ok[i - 1, k] or not np.isfinite(px[[i - 1, i, j], k]).all() or px[i, k] / px[i - 1, k] - 1 >= LOCK:
            continue
        if (i, j) not in base:
            base[i, j] = np.nanmean((px[j] / px[i] - 1)[ok[i - 1]])
        out.append((x.days[i], px[j, k] / px[i, k] - 1 - base[i, j] - COST))
    if not out:
        return None
    weeks = {}
    for d, e in out:
        weeks.setdefault(np.datetime64(d, "W"), []).append(e)
    e = np.array([v for _, v in out])
    return {"n": len(e), "from": out[0][0], "to": x.last, "ex": pct(e.mean()), "t": t_value([np.mean(v) for v in weeks.values()]),
            "win": round(float((e > 0).mean()) * 100), "worst": pct(e.min())}


def _md(d):
    return f"{int(d[5:7])}/{int(d[8:])}"


def say_monthly(v, nxt):
    if not v:
        return f"上線後的成績從 {_md(nxt)} 第一次選股開始累計。"
    s = f"上線後 {v['n']} 個月（{_md(v['from'])}～{_md(v['to'])}）{v['own']:+.1f}%，全部股票 {v['all']:+.1f}%、大盤 {v['mk']:+.1f}%。"
    if v["n"] < ENOUGH_MONTHS:
        return s + f"滿 {ENOUGH_MONTHS} 個月才下結論。"
    return s + ("到目前為止贏過全部股票。" if v["own"] > v["all"] else "輸給全部股票，上線後沒有優勢。")


def say_trades(v, new, start):
    s = f"處置改 5 天後（{_md(NEW_RULE)} 起）{new['n']} 次，第 1 天買、最後一天賣，平均每次比全部股票 {new['ex']:+.1f}%（t 值 {new['t']}）。" if new else ""
    if not v:
        return s + f"上線後（{_md(start)} 起公布的）還沒有出關的。"
    s += f"其中上線後（{_md(start)} 起公布的）{v['n']} 次，平均 {v['ex']:+.1f}%。"
    if v["n"] < ENOUGH_TRADES or v["t"] is None:
        return s + f"滿 {ENOUGH_TRADES} 次才下結論。"
    return s + (f"t 值 {v['t']}，上線後也成立。" if v["t"] >= 2 else f"t 值 {v['t']}，看不出優勢。")


def build(x, feats, sets, match_for, rows, start=LIVE):
    """{組合代號: 成績＋一句話 text}（網頁和通知直接顯示 text）。處置股另外附整個新制期間（new）的，上線前那段回測時看過，只供參考。"""
    out = {}
    for s in sets:
        if s["per"] == "trade":
            v, new = trades(x, rows, start), trades(x, rows, NEW_RULE)
            out[s["id"]] = {"live": v, "new": new, "text": say_trades(v, new, start)}
        else:
            nxt = next(d for k in range(3) if (d := revenue.usable_from(revenue.shift(start[:4] + start[5:7], k - 1))) >= start)
            v = monthly(x, feats, match_for(s["sc"]), start)
            out[s["id"]] = {"live": v, "text": say_monthly(v, nxt)}
    return out


def main(argv):
    import buyback as bb
    import disposal
    import screener
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    x = screener.Data()
    print(f"起算日 {(argv or [LIVE])[0]}，資料到 {x.last}")
    for k, v in build(x, screener.features(x), bb._jload("screener_longtest.json")["sets"], screener.matcher, disposal.load()["rows"], *argv[:1]).items():
        print(k, v)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
