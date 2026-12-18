# -*- coding: utf-8 -*-
"""
non_active_flow.py — 找出「投信買賣超裡，不是主動式 ETF 造成」的個股。

背景：本專案只追蹤主動式 ETF，投信（證交所 T86）的買賣超裡還有「一般共同基金」與「被動 ETF」，
網頁看不到。這支腳本用「投信全體買賣超 − 已知 ETF 異動」得到殘留，殘留大的個股就是要另外留意的標的。

算法（單位：股；金額＝股數 × 當日收盤價，個股金額官方不公布）：
  殘留 = 投信買賣超（institutional/{日期}.json）
         − 主動式 ETF 當日淨異動（snapshots/{日期}.json 對前一個快照；持股消失視為清倉）
         − 被動 ETF 淨異動（預設開，--no-passive 關閉）：
             passive_snapshots/ 每天存的 15 檔（規模 >= 500 億，元大／富邦也在內，從存檔起算的隔天才有前一日可比）
             ＋ 00701、00923（沒存檔，即時向來源抓當日與前一日；只有有日期參數的來源能補過去）
             存檔缺當日或前一日、且來源只有最新一天（元大、富邦）的 ETF 會略過並列出
             --inkind（預設 0050,006208）：這幾檔整份清單等比例放大時視為實物申購，不計入扣除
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
            was = {h["code"]: h["shares"] for h in old[e]["holdings"]}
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


# ---------------- 被動 ETF ----------------
# passive_snapshots/ 每天存的 15 檔（規模 >= 500 億，見 passive_holdings.PASSIVE）＋ 兩檔額外即時抓的小檔
EXTRA = {"00701": ("cathay", {"fund": "AD"}), "00923": ("capital", {"fund": "365"})}
# 這幾檔若整份清單等比例放大／縮小，視為實物申購／買回（股票沒經過市場、不進投信買賣超），不計入扣除。
# 推測：0050、006208 是自營商以股票籃實物申購；12/17 的 0050（台積電 +2,498 張＝單位 +0.363%）符合，尚未用更多天驗證
INKIND_DEFAULT = "0050,006208"


def _holdings(etf, d):
    """(持股 {代號: 股數}, 單位數) 或 None。先讀 passive_snapshots；沒有再向來源補（只有支援日期參數的來源）。"""
    e = ((ph.load_day(d) or {}).get("etfs") or {}).get(etf)
    if e:
        return {h["code"]: h["shares"] for h in e["holdings"]}, e.get("units")
    issuer, params = ph.PASSIVE[etf][1:3] if etf in ph.PASSIVE else EXTRA[etf]
    if issuer in ("yuanta", "fubon"):
        return None                       # 來源只有最新一天，補不了過去
    res = ph.FETCHERS[issuer](etf, params, date.fromisoformat(d))
    if not res:
        return None
    return {h["code"]: h["shares"] for h in res["holdings"]}, res["units"]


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
        changed = [c for c in set(sa) | set(sb) if sa.get(c, 0) != sb.get(c, 0)]
        units = f"單位 {ub:,} → {ua:,}（{ua - ub:+,}）" if ua and ub else "單位不明"
        if etf in inkind and ph.looks_proportional(sa, sb, ua, ub):
            notes.append(f"{etf}：{units}，{len(changed)} 檔持股等比例放大 → 視為實物申購，不計入扣除")
            continue
        flag = "；整份清單等比例變動（若為實物申購，殘留會被多扣）" if ph.looks_proportional(sa, sb, ua, ub) else ""
        notes.append(f"{etf}：{units}，{len(changed)} 檔持股異動{flag}")
        for c in changed:
            out.setdefault(c, {})[etf] = sa.get(c, 0) - sb.get(c, 0)
    if missing:
        notes.append("略過（存檔與來源都沒有）：" + "、".join(missing))
    return out


# ---------------- 主程式 ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD，預設最新一個有三大法人資料的日子")
    ap.add_argument("--min", type=float, default=1.0, help="殘留金額門檻（億），預設 1.0")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--no-passive", action="store_true")
    ap.add_argument("--inkind", default=INKIND_DEFAULT,
                    help="整份清單等比例變動時視為實物申購、不計入扣除的 ETF（逗號分隔，空字串＝都計入），預設 " + INKIND_DEFAULT)
    args = ap.parse_args()
    d = args.date or sorted(f[:-5] for f in os.listdir(os.path.join(ROOT, "institutional")) if re.fullmatch(r"\d{4}-\d\d-\d\d\.json", f))[-1]

    trust, summ = load_trust(d)
    act, covered, stale = active_deltas(d)
    notes = []
    pas = {} if args.no_passive else passive_deltas(d, notes, tuple(x for x in args.inkind.split(",") if x))
    prevc = prev_close_map(d)

    tn = sum(summ[m]["trust"]["net"] for m in ("twse", "tpex")) / 1e8
    say(f"# {d} 投信買賣超殘留分析（投信現貨合計 {tn:+.1f} 億）")
    say(f"主動 ETF 有資料 {len(covered)} 檔；台股型沒更新到當日：{', '.join(stale) or '無'}")
    for n in notes:
        say("  被動 " + n)

    rows, etf_rows = [], []
    for c, t in trust.items():
        a = sum(act.get(c, {}).values())
        p = sum(pas.get(c, {}).values())
        res = t["trust"] - a - p
        px = t["close"]
        pc = prevc.get(c)
        chg = (px / pc - 1) * 100 if px and pc else None
        row = dict(code=c, name=t["name"], px=px, chg=chg, trust=t["trust"] * px / 1e8, act=a * px / 1e8,
                   pas=p * px / 1e8, res=res * px / 1e8, rs=res / 1000, ts=t["trust"] / 1000)
        # 00 開頭是 ETF（被動 ETF 本身被投信買賣，不是個股），另列
        (etf_rows if re.match(r"^00\d", c) else rows).append(row)
    tot = lambda k: sum(r[k] for r in rows)
    say(f"合計：投信 {tot('trust'):+.1f}｜主動 ETF {tot('act'):+.1f}｜被動 ETF(已抓) {tot('pas'):+.1f}｜殘留 {tot('res'):+.1f}（億）")

    def show(title, sel):
        say(f"\n## {title}")
        say("代號 名稱 | 投信(億/張) | 主動ETF | 被動ETF | 殘留(億/張) 占投信 | 當日漲跌")
        for r in sel[: args.top]:
            share = f"{r['res'] / r['trust'] * 100:.0f}%" if abs(r["trust"]) > 0.05 else "-"
            chg = f"{r['chg']:+.1f}%" if r["chg"] is not None else "-"
            say(f"{r['code']} {r['name']} | {r['trust']:+.1f}/{r['ts']:+.0f} | {r['act']:+.1f} | {r['pas']:+.1f} | "
                f"{r['res']:+.1f}/{r['rs']:+.0f} {share} | {chg}")

    say("（個股金額＝股數×收盤價，加總會和官方總額差約 10 億上下）")
    show(f"殘留賣超（<= -{args.min} 億）", sorted((r for r in rows if r["res"] <= -args.min), key=lambda r: r["res"]))
    show(f"殘留買超（>= +{args.min} 億）", sorted((r for r in rows if r["res"] >= args.min), key=lambda r: -r["res"]))
    mv = sorted((r for r in rows if r["chg"] is not None and abs(r["chg"]) >= 5 and abs(r["res"]) >= args.min and (r["res"] > 0) == (r["chg"] > 0)),
                key=lambda r: -abs(r["res"]))
    show("大漲大跌（>=5%）且殘留方向同向 — 非主動 ETF 的資金在推", mv)
    big = sorted((r for r in etf_rows if abs(r["trust"]) >= args.min), key=lambda r: r["trust"])
    if big:
        say("\n## 投信直接買賣的 ETF 本身（不列入個股）")
        for r in big:
            say(f"{r['code']} {r['name']} | {r['trust']:+.1f} 億 / {r['ts']:+.0f} 張")


if __name__ == "__main__":
    main()
