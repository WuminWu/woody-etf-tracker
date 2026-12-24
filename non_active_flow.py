# -*- coding: utf-8 -*-
"""
non_active_flow.py — 找出「投信買賣超裡，不是主動式 ETF 造成」的個股。

背景：本專案只追蹤主動式 ETF，投信（證交所 T86）的買賣超裡還有「一般共同基金」與「被動 ETF」，
網頁看不到。這支腳本用「投信全體買賣超 − 已知 ETF 異動」得到殘留，殘留大的個股就是要另外留意的標的。

算法（單位：股；金額＝股數 × 當日收盤價，個股金額官方不公布）：
  殘留 = 投信買賣超（institutional/{日期}.json）
         − 主動式 ETF 當日淨異動（snapshots/{日期}.json 對前一個快照；持股消失視為清倉）
         − 被動 ETF 淨異動（預設開，--no-passive 關閉）：
             passive_snapshots/ 每天存的 15 檔（規模 >= 500 億，元大／富邦也在內；2026-10-01 起有存檔，富邦 12/17 起）
             ＋ 00701、00923（沒存檔，即時向來源抓當日與前一日；富邦只有最新一天，補不了過去）
             存檔缺當日或前一日、且來源只有最新一天（富邦）的 ETF 會略過並列出
             --inkind（預設 0050,0056,006208）：這幾檔整份清單等比例放大時，按比例變動的個股視為實物申購、不計入扣除
             （逐檔判斷：同一天被剔除／納入／另外加減碼的照計）
  殘留 ≈ 一般共同基金 ＋ 沒納入的被動 ETF（規模 < 500 億的、略過的、以及 15 檔以外的）。

注意：
  - 主動 ETF 今天沒更新的（多為海外型）不在內；腳本會列出。
  - 被動 ETF 的「換股／配息變現」也算在投信賣超裡，不等於停損。
  - ETF 的買賣和投信買賣同一天對得上（已用 00982A 愛普、00985A 台泥驗證）。

用法：
    python non_active_flow.py                  # 最新一個有三大法人資料的交易日
    python non_active_flow.py --date 2026-12-16 --min 1.5 --top 25
    python non_active_flow.py --no-passive     # 不抓被動 ETF（快、不開瀏覽器）
"""
import argparse
import json
import os
import re
import sys
from datetime import date, datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import passive_holdings as ph   # 被動 ETF 每日持股存檔與各投信抓取（匯入時會 chdir 到專案根目錄）
import stock_splits


def say(msg=""):
    sys.stdout.buffer.write((msg + "\n").encode(sys.stdout.encoding or "utf-8", errors="replace"))


def jload(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------- 投信、價格 ----------------
def load_trust(d):
    inst = jload(os.path.join(ROOT, "institutional", f"{d}.json"))
    rows = inst["stocks"]["rows"]       # [代號, 名稱, 市場, 收盤, 外資, 投信, 自營]
    return {r[0]: dict(name=r[1], close=r[3], trust=r[5]) for r in rows}, inst["summary"]


def prev_close_map(d):
    import tw_calendar
    p = tw_calendar.prev_trading_day(datetime.strptime(d, "%Y-%m-%d").date()).isoformat()
    path = os.path.join(ROOT, "price_cache", f"{p}.json")
    return jload(path) if os.path.exists(path) else {}


# ---------------- 主動式 ETF ----------------
def active_deltas(d):
    """回傳 ({代號: {etf: Δ股}}, 有資料的 etf 集合, 沒更新到 d 的台股主動 ETF 清單)"""
    snaps = sorted(f[:-5] for f in os.listdir(os.path.join(ROOT, "snapshots")) if re.fullmatch(r"\d{4}-\d\d-\d\d\.json", f))
    prev = max(x for x in snaps if x < d)
    cur, old = jload(os.path.join(ROOT, "snapshots", f"{d}.json")), jload(os.path.join(ROOT, "snapshots", f"{prev}.json"))
    out = {}
    for e, v in cur.items():
        now = {h["code"]: h["shares"] for h in v["holdings"]}
        if e in old:
            was = {h["code"]: stock_splits.rebase(h["code"], h["shares"], prev, d, now.get(h["code"]))
                   for h in old[e]["holdings"]}
        else:   # 新掛牌：沒有前一份快照，用 prevShares
            was = {h["code"]: (h.get("prevShares") or 0) for h in v["holdings"]}
        for c in set(now) | set(was):
            x = now.get(c, 0) - was.get(c, 0)
            if x:
                out.setdefault(c, {})[e] = x
    stale = []
    etfs = {x["code"]: x for x in jload(os.path.join(ROOT, "etfs.json"))}
    for e, meta in etfs.items():
        if e not in cur and meta.get("group") == "tw":
            stale.append(e)
    return out, set(cur), stale


def missing_active(d, covered):
    """d 那天已掛牌、但 snapshots/{d} 還沒有的主動 ETF（多為海外／混合型：持股隔一個交易日才公布）。
    它們的台股買賣沒被扣掉，暫時算在殘留裡。"""
    return [e["code"] for e in jload(os.path.join(ROOT, "etfs.json"))
            if e["code"] not in covered and (not e.get("ipo") or e["ipo"][0] <= d)]


# ---------------- 被動 ETF ----------------
# passive_snapshots/ 每天存的 15 檔（規模 >= 500 億，見 passive_holdings.PASSIVE）＋ 兩檔額外即時抓的小檔
EXTRA = {"00701": ("cathay", {"fund": "AD"}), "00923": ("capital", {"fund": "365"})}
# 這幾檔若整份清單等比例放大／縮小，按比例變動的個股視為實物申購／買回（股票沒經過市場、不進投信買賣超），不計入扣除。
# 股票籃實物申贖不經過投信下單。2026-10-13～12/17 驗證：0050 的申贖籃子不進投信買賣超（斜率 -0.01±0.15，n=28）；
# 0056 官網清單同為「實物申購買回」，實測 -0.15±0.59（n=18，力道不足）；006208 沒有歷史持股，比照 0050（推測）
INKIND_DEFAULT = "0050,0056,006208"
EXTRA_NAMES = {"00701": "國泰股利精選30", "00923": "群益台ESG低碳50"}


def _holdings(etf, d):
    """(持股 {代號: 股數}, 單位數) 或 None。先讀 passive_snapshots；沒有再向來源補（只有支援日期參數的來源）。"""
    e = ((ph.load_day(d) or {}).get("etfs") or {}).get(etf)
    if e:
        return {h["code"]: h["shares"] for h in e["holdings"]}, ph.basket_units(e)
    issuer, params = ph.PASSIVE[etf][1:3] if etf in ph.PASSIVE else EXTRA[etf]
    if issuer == "fubon":
        return None                       # 來源只有最新一天，補不了過去
    res = ph.FETCHERS[issuer](etf, params, date.fromisoformat(d))
    if not res:
        return None
    return {h["code"]: h["shares"] for h in res["holdings"]}, ph.basket_units(res)


def passive_deltas(d, notes, inkind=()):
    import tw_calendar
    pd_ = tw_calendar.prev_trading_day(datetime.strptime(d, "%Y-%m-%d").date()).isoformat()
    out = {}     # 代號 -> {etf: Δ}
    missing = []
    for etf in list(ph.PASSIVE) + list(EXTRA):
        try:
            a, b = _holdings(etf, d), _holdings(etf, pd_)
        except Exception as e:
            notes.append(f"{etf}：抓取失敗 {type(e).__name__}: {e}")
            continue
        if a is None or b is None:
            missing.append(f"{etf}（缺{'當日' if a is None else '前一日'}）")
            continue
        (sa, ua), (sb, ub) = a, b
        sb = {c: stock_splits.rebase(c, v, pd_, d, sa.get(c)) for c, v in sb.items()}
        changed = [c for c in set(sa) | set(sb) if sa.get(c, 0) != sb.get(c, 0)]
        units = f"單位 {ub:,} → {ua:,}（{ua - ub:+,}）" if ua and ub else "單位不明"
        skip = ph.inkind_codes(sa, sb, ua, ub) if etf in inkind else set()
        counted = [c for c in changed if c not in skip]
        if skip:
            rest = f"；另 {len(counted)} 檔比例對不上，照計" if counted else ""
            notes.append(f"{etf}：{units}，{len(skip)} 檔持股按單位數比例變動 → 視為實物申購，不計入扣除{rest}")
        else:
            flag = "；整份清單等比例變動（若為實物申購，殘留會被多扣）" if ph.looks_proportional(sa, sb, ua, ub) else ""
            notes.append(f"{etf}：{units}，{len(changed)} 檔持股異動{flag}")
        for c in counted:
            out.setdefault(c, {})[etf] = sa.get(c, 0) - sb.get(c, 0)
    if missing:
        notes.append("略過（存檔與來源都沒有）：" + "、".join(missing))
    return out


# ---------------- 疑似停損 ----------------
# 一般基金沒有每日持股，看不到真實成本：拿「投信（扣掉被動 ETF）近 40 個交易日的買超均價」代替，再看是不是連著賣。
# 是推估不是事實。被動持股存檔之前的日子（2026-10-01 以前）扣不掉被動 ETF 的買賣。
COST_DAYS = 40                  # 買超均價看幾個交易日
SELL_SPAN, SELL_DAYS = 3, 2     # 近 3 日至少 2 天淨賣超
STOP_DROP = 0.20                # 收盤比買超均價低這麼多以上


def saved_passive(d, prev, inkind=()):
    """只讀 passive_snapshots 存檔（不連網）的被動 ETF 當日異動 {代號: Δ股}；缺前後日存檔的 ETF 略過。"""
    cur, old = (((ph.load_day(x) or {}).get("etfs")) or {} for x in (d, prev))
    out = {}
    for etf in set(cur) & set(old):
        now = {h["code"]: h["shares"] for h in cur[etf]["holdings"]}
        was = {h["code"]: stock_splits.rebase(h["code"], h["shares"], prev, d, now.get(h["code"]))
               for h in old[etf]["holdings"]}
        skip = ph.inkind_codes(now, was, ph.basket_units(cur[etf]), ph.basket_units(old[etf])) if etf in inkind else set()
        for c in (set(now) | set(was)) - skip:
            out[c] = out.get(c, 0) + now.get(c, 0) - was.get(c, 0)
    return out


def stop_loss(d, rows, inkind=()):
    """rows：analyze() 的個股列。回傳 {代號: (投信買超均價, 收盤相對均價的幅度)}，只列符合「疑似停損」的。
    條件：當天投信扣被動是淨賣、近 3 日至少賣 2 天、收盤比近 40 日買超均價低 20% 以上。"""
    days = sorted(f[:-5] for f in os.listdir(os.path.join(ROOT, "institutional")) if re.fullmatch(r"\d{4}-\d\d-\d\d\.json", f))
    days = [x for x in days if x <= d][-(COST_DAYS + 1):]
    today = {x["code"]: x for x in rows if x["px"] and x["trust"] < x["pas"]}
    hist = {c: [] for c in today}                           # [(淨買賣股數, 收盤)]，由舊到新、不含 d
    for prev, day in zip(days, days[1:-1]):
        trust, _ = load_trust(day)
        pas = saved_passive(day, prev, inkind)
        for c in today:
            t = trust.get(c)
            if t and t["close"]:
                r = stock_splits.ratio(c, day, d)           # 換成 d 的基準，分割才不會像崩盤
                hist[c].append(((t["trust"] - pas.get(c, 0)) * r, t["close"] / r))
    out = {}
    for c, x in today.items():
        sold_days = 1 + sum(q < 0 for q, _ in hist[c][-(SELL_SPAN - 1):])
        buys = [(q, px) for q, px in hist[c] if q > 0]
        if sold_days < SELL_DAYS or not buys:
            continue
        cost = sum(q * px for q, px in buys) / sum(q for q, _ in buys)
        drop = x["px"] / cost - 1
        if drop <= -STOP_DROP:
            out[c] = (cost, drop)
    return out


# ---------------- 主程式 ----------------
def analyze(d, passive=True, inkind=()):
    """計算 d 這天每檔個股的 投信／主動 ETF／被動 ETF／殘留。回傳 dict（主控台與 Telegram 報告共用）。
    金額單位：億（股數 × 當日收盤價）；*_sh 是張（1000 股）。"""
    trust, summ = load_trust(d)
    act, covered, stale = active_deltas(d)
    notes = []
    pas = passive_deltas(d, notes, inkind) if passive else {}
    prevc = prev_close_map(d)
    names = {c: v[0] for c, v in ph.PASSIVE.items()}
    names.update(EXTRA_NAMES)

    rows, etf_rows, pas_moves = [], [], []
    for c, t in trust.items():
        a = sum(act.get(c, {}).values())
        p = sum(pas.get(c, {}).values())
        res = t["trust"] - a - p
        px = t["close"]
        pc = prevc.get(c)
        if pc and c in stock_splits.SPLITS:
            import tw_calendar
            prev_day = tw_calendar.prev_trading_day(datetime.strptime(d, "%Y-%m-%d").date()).isoformat()
            pc /= stock_splits.ratio(c, prev_day, d)
        chg = (px / pc - 1) * 100 if px and pc else None
        row = dict(code=c, name=t["name"], px=px, chg=chg, trust=t["trust"] * px / 1e8, act=a * px / 1e8,
                   pas=p * px / 1e8, res=res * px / 1e8, rs=res / 1000, ts=t["trust"] / 1000,
                   act_by=act.get(c, {}), pas_by=pas.get(c, {}))
        # 00 開頭是 ETF（被動 ETF 本身被投信買賣，不是個股），另列
        (etf_rows if re.match(r"^00\d", c) else rows).append(row)
        for etf, x in pas.get(c, {}).items():
            pas_moves.append(dict(etf=etf, etf_name=names.get(etf, etf), code=c, name=t["name"], sh=x / 1000,
                                  amt=x * px / 1e8))
    tot = {k: sum(r[k] for r in rows) for k in ("trust", "act", "pas", "res")}
    return dict(date=d, official=sum(summ[m]["trust"]["net"] for m in ("twse", "tpex")) / 1e8, tot=tot,
                notes=notes, covered=covered, stale=stale, missing=missing_active(d, covered), rows=rows,
                etf_rows=etf_rows, pas_moves=pas_moves, stops=stop_loss(d, rows, inkind) if passive else {})


def render_console(r, min_yi, top):
    say(f"# {r['date']} 投信買賣超殘留分析（投信現貨合計 {r['official']:+.1f} 億）")
    say(f"主動 ETF 有資料 {len(r['covered'])} 檔；台股型沒更新到當日：{', '.join(r['stale']) or '無'}")
    late = [e for e in r["missing"] if e not in r["stale"]]
    if late:
        say(f"海外／混合型尚未公布 {len(late)} 檔（它們的台股買賣暫時算在殘留裡）：{', '.join(late)}")
    for n in r["notes"]:
        say("  被動 " + n)
    rows, tot = r["rows"], r["tot"]
    say(f"合計：投信 {tot['trust']:+.1f}｜主動 ETF {tot['act']:+.1f}｜被動 ETF(已抓) {tot['pas']:+.1f}｜殘留 {tot['res']:+.1f}（億）")

    def show(title, sel):
        say(f"\n## {title}")
        say("代號 名稱 | 投信(億/張) | 主動ETF | 被動ETF | 殘留(億/張) 占投信 | 當日漲跌")
        for x in sel[:top]:
            share = f"{x['res'] / x['trust'] * 100:.0f}%" if abs(x["trust"]) > 0.05 else "-"
            chg = f"{x['chg']:+.1f}%" if x["chg"] is not None else "-"
            stop = r["stops"].get(x["code"])
            tag = f" | ✂停損? 買均 {stop[0]:,.0f}（套 {-stop[1]:.0%}）" if stop else ""
            say(f"{x['code']} {x['name']} | {x['trust']:+.1f}/{x['ts']:+.0f} | {x['act']:+.1f} | {x['pas']:+.1f} | "
                f"{x['res']:+.1f}/{x['rs']:+.0f} {share} | {chg}{tag}")

    say("（個股金額＝股數×收盤價，加總會和官方總額差約 10 億上下）")
    say(f"（✂停損?＝近 {SELL_SPAN} 日投信扣被動賣超 ≥{SELL_DAYS} 天、收盤比近 {COST_DAYS} 日買超均價低 {STOP_DROP:.0%} 以上，推估）")
    show(f"殘留賣超（<= -{min_yi} 億）", sorted((x for x in rows if x["res"] <= -min_yi), key=lambda x: x["res"]))
    show(f"殘留買超（>= +{min_yi} 億）", sorted((x for x in rows if x["res"] >= min_yi), key=lambda x: -x["res"]))
    mv = sorted((x for x in rows if x["chg"] is not None and abs(x["chg"]) >= 5 and abs(x["res"]) >= min_yi and (x["res"] > 0) == (x["chg"] > 0)),
                key=lambda x: -abs(x["res"]))
    show("大漲大跌（>=5%）且殘留方向同向 — 非主動 ETF 的資金在推", mv)
    big = sorted((x for x in r["etf_rows"] if abs(x["trust"]) >= min_yi), key=lambda x: x["trust"])
    if big:
        say("\n## 投信直接買賣的 ETF 本身（不列入個股）")
        for x in big:
            say(f"{x['code']} {x['name']} | {x['trust']:+.1f} 億 / {x['ts']:+.0f} 張")


def default_date():
    return sorted(f[:-5] for f in os.listdir(os.path.join(ROOT, "institutional")) if re.fullmatch(r"\d{4}-\d\d-\d\d\.json", f))[-1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD，預設最新一個有三大法人資料的日子")
    ap.add_argument("--min", type=float, default=1.0, help="殘留金額門檻（億），預設 1.0")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--no-passive", action="store_true")
    ap.add_argument("--inkind", default=INKIND_DEFAULT,
                    help="整份清單等比例變動時，按比例變動的個股視為實物申購、不計入扣除的 ETF（逗號分隔，空字串＝都計入），預設 " + INKIND_DEFAULT)
    args = ap.parse_args()
    d = args.date or default_date()
    r = analyze(d, not args.no_passive, tuple(x for x in args.inkind.split(",") if x))
    render_console(r, args.min, args.top)


if __name__ == "__main__":
    main()
