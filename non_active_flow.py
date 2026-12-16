# -*- coding: utf-8 -*-
"""
non_active_flow.py — 找出「投信買賣超裡，不是主動式 ETF 造成」的個股。

背景：本專案只追蹤主動式 ETF，投信（證交所 T86）的買賣超裡還有「一般共同基金」與「被動 ETF」，
網頁看不到。這支腳本用「投信全體買賣超 − 已知 ETF 異動」得到殘留，殘留大的個股就是要另外留意的標的。

算法（單位：股；金額＝股數 × 當日收盤價，個股金額官方不公布）：
  殘留 = 投信買賣超（institutional/{日期}.json）
         − 主動式 ETF 當日淨異動（snapshots/{日期}.json 對前一個快照；持股消失視為清倉）
         − 可抓到的被動 ETF 淨異動（--passive，預設開）：
             國泰 00878/00881/00922/00701（cwapi，與 00400A 同一支 API）
             復華 00929（fhtrust assetsExcel ETF21）
             群益 00919/00923（官網 xlsx，需 Playwright，約 1 分鐘）
  殘留 ≈ 一般共同基金 ＋ 沒抓的被動 ETF（元大 0050/0056、富邦 006208 等只回最新一天，無前一日可比）。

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
import io
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

# 國泰 cwapi 的基金代碼（GetETFList 查得）
CATHAY = {"00878": "CN", "00881": "CR", "00922": "DO", "00701": "AD"}
CAPITAL = {"00919": 195, "00923": 365}   # 群益官網基金編號
FH_00929 = "https://www.fhtrust.com.tw/api/assetsExcel/ETF21/{ymd}"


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
def _cathay(fc, ymd_slash):
    from alloc_sources import CATHAY_HDR
    base = "https://cwapi.cathaysite.com.tw/api/ETF/"

    def g(p, q):
        req = urllib.request.Request(base + p + "?" + urllib.parse.urlencode(q), headers=CATHAY_HDR)
        return json.loads(urllib.request.urlopen(req, timeout=30).read())
    r = g("GetETFDetailStockList", {"FundCode": fc, "SearchDate": ymd_slash})
    if r.get("returnCode") != "2000":
        return None, 0
    h = {}
    for it in r["result"]:
        c = (it.get("stockCode") or "").strip()
        if re.fullmatch(r"\d{4,6}[A-Z]?", c):
            h[c] = int(it["volumn"].replace(",", ""))
    a = g("GetETFAssets", {"FundCode": fc, "SearchDate": ymd_slash})["result"]
    if a.get("preDate") != ymd_slash:       # 查無該日時會回別天，必須核對
        return None, 0
    return h, int(a["fundOutstandingShares"].replace(",", ""))


def _fh929(ymd):
    import pandas as pd
    raw = urllib.request.urlopen(urllib.request.Request(FH_00929.format(ymd=ymd), headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read()
    if raw[:2] != b"PK":
        return None, 0
    df = pd.read_excel(io.BytesIO(raw), header=None, dtype=str)
    units = int(df.iloc[6, 0].replace(",", ""))
    h = {}
    for _, r in df.iloc[11:].iterrows():
        c = str(r[0]).strip()
        if c and c[0].isdigit() and str(r[2]) != "nan":
            h[c] = int(str(r[2]).replace(",", ""))
    return h, units


def _capital(fid, input_date, tmp):
    """群益：輸入日期 D 拿到 D 前一個交易日的持股（見 capitalfund.py）。"""
    import pandas as pd
    from capitalfund import download_holdings_xlsx
    p = download_holdings_xlsx(f"https://www.capitalfund.com.tw/etf/product/detail/{fid}/portfolio", input_date, tmp)
    if not p:
        return None, 0
    df = pd.read_excel(p, sheet_name=1, header=0)
    h = {}
    for _, row in df.iterrows():
        c = str(row.iloc[0]).strip()
        try:
            h[c] = int(float(str(row.iloc[3]).replace(",", "")))
        except ValueError:
            pass
    d0 = pd.read_excel(p, sheet_name=0, header=None)
    units = 0
    for i in range(len(d0)):
        if "已發行受益權單位總數" in str(d0.iloc[i, 0]):
            units = int(float(str(d0.iloc[i, 1]).replace(",", "").replace("TWD", "").strip()))
    return h, units


def passive_deltas(d, notes):
    import tempfile
    import tw_calendar
    dt = datetime.strptime(d, "%Y-%m-%d").date()
    pd_ = tw_calendar.prev_trading_day(dt)
    nd = tw_calendar.next_trading_day(dt)
    out = {}     # 代號 -> {etf: Δ}

    def add(etf, a, b, ua, ub):
        if a is None or b is None:
            notes.append(f"{etf}：來源查無 {d} 或前一日資料，略過")
            return
        notes.append(f"{etf}：單位 {ub:,} → {ua:,}（{ua - ub:+,}），{sum(1 for c in set(a) | set(b) if a.get(c, 0) != b.get(c, 0))} 檔持股異動")
        for c in set(a) | set(b):
            x = a.get(c, 0) - b.get(c, 0)
            if x:
                out.setdefault(c, {})[etf] = x

    for etf, fc in CATHAY.items():
        try:
            a, ua = _cathay(fc, dt.strftime("%Y/%m/%d"))
            b, ub = _cathay(fc, pd_.strftime("%Y/%m/%d"))
            add(etf, a, b, ua, ub)
        except Exception as e:
            notes.append(f"{etf}：抓取失敗 {type(e).__name__}: {e}")
    try:
        a, ua = _fh929(dt.strftime("%Y%m%d"))
        b, ub = _fh929(pd_.strftime("%Y%m%d"))
        add("00929", a, b, ua, ub)
    except Exception as e:
        notes.append(f"00929：抓取失敗 {type(e).__name__}: {e}")
    tmp = os.path.join(tempfile.gettempdir(), "_nonactive_cap.xlsx")
    for etf, fid in CAPITAL.items():
        try:
            a, ua = _capital(fid, nd.strftime("%Y/%m/%d"), tmp)
            b, ub = _capital(fid, dt.strftime("%Y/%m/%d"), tmp)
            add(etf, a, b, ua, ub)
        except Exception as e:
            notes.append(f"{etf}：抓取失敗 {type(e).__name__}: {e}")
    return out


# ---------------- 主程式 ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD，預設最新一個有三大法人資料的日子")
    ap.add_argument("--min", type=float, default=1.0, help="殘留金額門檻（億），預設 1.0")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--no-passive", action="store_true")
    args = ap.parse_args()
    d = args.date or sorted(f[:-5] for f in os.listdir(os.path.join(ROOT, "institutional")) if re.fullmatch(r"\d{4}-\d\d-\d\d\.json", f))[-1]

    trust, summ = load_trust(d)
    act, covered, stale = active_deltas(d)
    notes = []
    pas = {} if args.no_passive else passive_deltas(d, notes)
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
