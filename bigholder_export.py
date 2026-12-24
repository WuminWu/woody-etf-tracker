# -*- coding: utf-8 -*-
"""
bigholder_export.py — 大量持股申報（證交法 43-1，持股超過 5%）→ 網頁「大量持股申報」分頁的 bigholder.json。

    python bigholder_export.py             # 更新，有變才改寫
    python bigholder_export.py 6870        # 印某檔的申報（不寫檔）

資料不是這裡抓的。來源是本機另一個專案 top10_shareholders（前十大股東蒐尋器）的 data/bigholder.json：
它平日 9:00～18:00 每小時、每晚 22:00 向公開資訊觀測站查一次，並發「📈 大量持股申報」的 Telegram。
這支只做挑欄位、合計共同取得人、換算每股，不連網。路徑可用環境變數 BIGHOLDER_DB 指定。

- 找不到來源檔（例如雲端備援的機器）就保留現有的 bigholder.json，不當成錯誤。
- repo 與網站都是公開的：只輸出申報本身的公開內容。那個專案的追蹤名單（watchlist.json）是私人的，不讀也不輸出。
- 來源檔由對方用 os.replace 換檔，Windows 上有人開著就換不掉，所以一次讀完立刻關檔再解析。
"""
import json
import os
import re
import sys
from datetime import date, timedelta

import buyback

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "bigholder.json")
SOURCE = os.environ.get("BIGHOLDER_DB") or os.path.join(
    os.path.dirname(ROOT), "top10_shareholders", "data", "bigholder.json")

COLS = ["date", "code", "name", "mkt", "kind", "shares", "diff", "pct", "prevPct", "funds", "unit",
        "from", "to", "method", "who", "control", "fix", "src"]
#  date 公告日；mkt 0 上市 1 上櫃 2 興櫃 3 公開發行；kind 見 classify()；
#  shares/diff 股、pct/prevPct %（共同取得人合計）；funds 申報的資金（元）；unit 估計每股成本；from/to 交易期間；
#  who [[取得人, 股數, %, 增減股數], …]；control 經營權訊號的原文（沒有＝null）；fix 1＝更正公告；
#  src 申報人代號|事實發生日|序號，網頁用來組公開資訊觀測站的原文網址
MKT = {"sii": 0, "otc": 1, "rotc": 2, "pub": 3}
_CONTROL = re.compile(r"競選董事|董事席次|參與(?:公司)?經營|經營權|改選董事|取得董事")   # 同 top10_shareholders
_FIRST = re.compile(r"初次|首次|不適用")


def _sum(values):
    """全部都有值才加總；缺一個就不算，免得合計看起來少一塊。"""
    values = list(values)
    return sum(values) if values and None not in values else None


def classify(f, holders, seen):
    """new 初次超過 5%｜up 增加｜down 減少｜same 不變｜exit 全數出清｜na 申報書沒寫前一次｜raw 解析不出數字。

    前一次股數空白不等於初次：有人只寫前次比例、有人整段漏寫，所以要另外看有沒有寫比例、原文用語、以前申報過沒有。
    回傳 (kind, 增減股數, 前次比例)。
    """
    now, pct = _sum(h["shares"] for h in holders), _sum(h["pct"] for h in holders)
    if not holders or (now is None and pct is None) or (pct or 0) > 100:
        return "raw", None, None
    prev = [h["prev_shares"] for h in holders]
    prev_pct = [h["prev_pct"] for h in holders]
    has_prev = any(v is not None for v in prev)
    before = round(sum(v or 0 for v in prev_pct), 3) if any(v is not None for v in prev_pct) else None
    diff = now - sum(v or 0 for v in prev) if has_prev and now is not None else None
    if now == 0:
        return "exit", diff, before
    if has_prev and not any(prev):                   # 前一次寫「0 股（初次取得不適用）」
        return "new", None, None
    if diff is not None:
        return ("up" if diff > 0 else "down" if diff < 0 else "same"), diff, before
    if before is not None and pct is not None:
        return ("up" if pct > before else "down" if pct < before else "same"), None, before
    known = any((f["target"], h["name"]) in seen for h in holders)
    return ("na" if known and not _FIRST.search(f.get("who_text") or "") else "new"), None, None


def posted(f):
    """公告日（民國 115/12/18）→ 2026-12-18。date1 是申報書上的事實發生日，常比公告早一天，不能拿來當公告日。"""
    y, m, d = f["posted"].split("/")
    return f"{int(y) + 1911}-{m}-{d}"


def unit_price(funds, shares, close):
    """申報資金 ÷ 持股。落在當時收盤價的 0.5～2 倍才當成買進成本，否則多半是只填這次的金額或基金規模。"""
    if not (funds and shares and close):
        return None
    unit = funds / shares
    return round(unit, 1) if 0.5 <= unit / close <= 2 else None


def control_text(f):
    """經營權訊號那一欄的原文：計畫寫「無」、目的寫「參與經營」的要顯示目的。"""
    if not f.get("control"):
        return None
    plan, purpose = f.get("plan") or "", f.get("purpose") or ""
    return (plan if _CONTROL.search(plan) else f"目的：{purpose}")[:80]


def build(db, names, closes):
    """來源資料庫 → bigholder.json 的內容。names {代號: (簡稱, 市場)}；closes {日期: {代號: 收盤}}。"""
    days, seen, rows = sorted(closes), set(), {}

    def close_on(code, day):
        """交易截止日（含）以前 10 天內最近的收盤價。"""
        oldest = (date.fromisoformat(day) - timedelta(days=10)).isoformat()
        return next((closes[d][code] for d in reversed(days) if oldest <= d <= day and code in closes[d]), None)

    for f in sorted(db["filings"].values(), key=lambda f: (posted(f), f["date1"], int(f["skey"]), f["filer"])):
        code = f.get("target")
        if not code:
            continue
        holders = f.get("holders") or []
        kind, diff, before = classify(f, holders, seen)
        seen.update((code, h["name"]) for h in holders)
        ok = kind != "raw"
        shares = _sum(h["shares"] for h in holders) if ok else None
        pct = _sum(h["pct"] for h in holders) if ok else None
        day = posted(f)
        start, end = f.get("date_from"), f.get("date")
        # 原文裡抓到的日期有時是公司設立日之類的，離公告超過一年就不當交易日
        if not end or not (date.fromisoformat(day) - timedelta(days=366)).isoformat() <= end <= day:
            start = end = None
        own = f["filer"] == code
        name, mkt = names.get(code) or (
            f["filer_name"] if own else re.sub(r"股份有限公司$", "", f.get("target_name") or "") or code,
            MKT.get(f["market"]) if own else None)
        who = [[h["name"], h["shares"], h["pct"],
                h["shares"] - h["prev_shares"] if None not in (h["shares"], h["prev_shares"]) else None]
               for h in holders] if ok else [[h["name"], None, None, None] for h in holders]
        row = [day, code, name, mkt, kind, shares, diff, round(pct, 3) if pct is not None else None, before,
               f.get("funds"), unit_price(f.get("funds"), shares, close_on(code, end or day)),
               start, end, f.get("method"), who, control_text(f), int("更正" in f["subject"]),
               f"{f['filer']}|{f['date1']}|{f['skey']}"]
        # 同一天重複上傳、內容一字不差的只留最後一則
        rows[(day, code, json.dumps(who), start, end) if who else row[-1]] = row
    listed = db.get("listed_until") or max(posted(f) for f in db["filings"].values()).replace("-", "")
    return {"date": f"{listed[:4]}-{listed[4:6]}-{listed[6:]}", "cols": COLS,
            "rows": list(rows.values())[::-1]}              # 新的在前；同一天內，後發生的在前


def dump(data):
    """一列一行，git 每天只存有變的那幾行。"""
    text = lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    return (f'{{"date":{text(data["date"])},"cols":{text(data["cols"])},"rows":[\n'
            + ",\n".join(map(text, data["rows"])) + "\n]}\n")


def market_info(codes):
    """({代號: (簡稱, 市場)}, {日期: {代號: 收盤}})，都讀 institutional/，不連網。"""
    closes = buyback.closes(codes, "2000-01-01")
    names = {}
    for d in sorted(closes)[-20:]:                   # 當天沒有法人進出的股票不在檔案裡，往前多看幾天
        for r in ((buyback._jload(os.path.join("institutional", d + ".json")) or {}).get("stocks") or {}).get("rows") or []:
            if r[0] in codes:
                names[r[0]] = (r[1], r[2])
    return names, closes


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        with open(SOURCE, "rb") as fh:
            raw = fh.read()
    except OSError as e:
        print(f"大量持股申報：讀不到來源（{type(e).__name__}：{SOURCE}），保留現有 bigholder.json")
        return 0
    db = json.loads(raw)
    if not db.get("filings"):
        print("大量持股申報：來源是空的，保留現有 bigholder.json")
        return 0
    data = build(db, *market_info({f.get("target") for f in db["filings"].values()}))
    if argv:
        for r in data["rows"]:
            if r[1] == argv[0]:
                print(json.dumps(dict(zip(COLS, r)), ensure_ascii=False))
        return 0
    old = (buyback._jload("bigholder.json") or {}).get("rows") or []
    if len(data["rows"]) < len(old) * 0.9:
        print(f"⚠️ 大量持股申報：來源只剩 {len(data['rows'])} 筆（現有 {len(old)} 筆），疑似來源檔損壞，不更新")
        return 1
    changed = buyback._write(OUT, dump(data))
    print(f"大量持股申報：{len(data['rows'])} 筆，來源查到 {data['date']}" + ("" if changed else "，沒有變動"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
