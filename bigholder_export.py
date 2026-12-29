# -*- coding: utf-8 -*-
"""
bigholder_export.py — 大量持股申報（證交法 43-1，持股超過 5%）→ 網頁「大量持股申報」分頁的 bigholder.json。

    python bigholder_export.py             # 更新，有變才改寫
    python bigholder_export.py 6870        # 印某檔的申報（不寫檔）

資料不是這裡抓的。來源是本機另一個專案 top10_shareholders（前十大股東蒐尋器）的 data/bigholder.json：
它平日 9:00～18:00 每小時、每晚 22:00 向公開資訊觀測站查一次，並發「📈 大量持股申報」的 Telegram。
這支只做挑欄位、合計共同取得人、換算每股，不連網。路徑可用環境變數 BIGHOLDER_DB 指定。
那邊解析不出數字的（約 4%），再用第三個專案「大股東申報交易」的解析器試一次，驗算得過才補，見 rescue()。

- 找不到來源檔（例如雲端備援的機器）就保留現有的 bigholder.json，不當成錯誤。
- repo 與網站都是公開的：只輸出申報本身的公開內容。那個專案的追蹤名單（watchlist.json）是私人的，不讀也不輸出。
- 來源檔由對方用 os.replace 換檔，Windows 上有人開著就換不掉，所以一次讀完立刻關檔再解析。
"""
import csv
import glob
import html
import importlib.util
import json
import os
import re
import sys
import unicodedata
from datetime import date, timedelta

import buyback

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "bigholder.json")
RECENT_DAYS = 365
SOURCE = os.environ.get("BIGHOLDER_DB") or os.path.join(
    os.path.dirname(ROOT), "top10_shareholders", "data", "bigholder.json")
SECOND = os.environ.get("INSIDER_DIR") or os.path.join(os.path.dirname(ROOT), "大股東申報交易")

COLS = ["date", "code", "name", "mkt", "kind", "shares", "diff", "pct", "prevPct", "funds", "unit", "add",
        "from", "to", "method", "who", "control", "fix", "src"]
#  date 公告日；mkt 0 上市 1 上櫃 2 興櫃 3 公開發行；kind 見 classify()；
#  shares/diff 股、pct/prevPct %（共同取得人合計）；funds 申報的資金（元）；unit 這次買進的每股均價、
#  add 資金欄填的是累計時，這次增加的金額，兩者見 purchase()；from/to 交易期間；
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


# ── 第二套解析 ──────────────────────────────────────────────
def load_second():
    """「大股東申報交易」的 acquire.py（只用它的 Announcement 與 reparse）。載不到回 None。"""
    try:
        spec = importlib.util.spec_from_file_location("insider_acquire", os.path.join(SECOND, "acquire.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod                 # dataclass 要從 sys.modules 找得到自己
        spec.loader.exec_module(mod)
        mod.Announcement, mod.reparse
        return mod
    except Exception as e:                           # 別的專案改壞了，不能拖累這裡
        print(f"  大量持股申報：第二套解析器載入失敗（{type(e).__name__}），這輪沿用上次補好的內容")
        return None


def second_texts():
    """{(公告公司, 公告日): 取得人原文}。來源沒存到原文時用；同一天有兩則以上的分不出是哪則，不用。"""
    out = {}
    for path in glob.glob(os.path.join(SECOND, "data", "acquire", "*.csv")):
        with open(path, encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                out.setdefault((r["公司代號"], r["公告日期"]), []).append(r["取得人資料"])
    return {k: v[0] for k, v in out.items() if len(v) == 1}


_NUM = r"\d{1,3}(?:,\d{3})+|\d{4,}"
_NAME_END = re.compile(rf"[(（]?\s*[\d一二三四五]?\s*[)）]?\s*[.、]?\s*(?:原持有|前一次|前次|本次)|(?:{_NUM})\s*股")
_NAME_HEAD = re.compile(r"^(?:[(（]?[\d一二三四五]{1,2}[)）.、]+\s*|(?:共同)?取得人(?:資料)?|為(?:以下\d家公司)?|公司名稱|名稱|姓名|資料|[\s:：/])+")
# 名稱後面夾帶的證號一律從標籤處切掉：網站是公開的，個人的身分證字號不能帶出去
_NAME_ID = re.compile(r"[\s(（,，]*(?:身[分份]證|統一?編|FINI|基金編號|Business Reg|護照|ID\s*[:：]|\(?[A-Z]?\d{6,}).*$", re.I)
_NOT_NAME = re.compile(r"^(?:及|申報|不適用|未變動|份有限|股[)）])|oo|名義持有$|已發行|股份總額|持股總|\d{3}|%")
_CJK_GAP = re.compile(r"(?<=[^\x00-\x7f])\s+(?=[^\x00-\x7f])")


def _ints(text, pattern=_NUM):
    return [int(x.replace(",", "")) for x in re.findall(pattern, text)]


def _segments(text, words):
    """「前一次…／本次…」切段後，屬於 words 的那幾段。"""
    parts = re.split(r"(前一次|前次|本次)", text)
    return [seg for word, seg in zip(parts[1::2], parts[2::2]) if word in words]


def _shares(text, words, fits):
    """原文裡符合 fits(股數) 的那個數字；沒有的話，把 words 各段的股數加總再試（共同取得人分開列）。"""
    single = next((n for n in _ints(text) if fits(n)), None)
    if single is not None or re.search(r"累計|合\s*計|共計|總計|總取得|新增取得|(?:減少|增加)\s*[\d,]+股", text):
        return single                                # 夾著合計或增減股數時，加總會重複算
    nums = [n for seg in _segments(text, words) for n in _ints(seg, rf"({_NUM})股") if n]
    return sum(nums) if len(set(nums)) == len(nums) and nums and fits(sum(nums)) else None   # 同一份名單列兩次也不行


_TOTAL = re.compile(r"合\s*計|共計|總計|總持股|以上共同取得人")
NOW, PREV = ("本次",), ("前一次", "前次")


def stated_total(text, words, issued):
    """共同取得人的合計：(股數, 比例)，原文沒寫清楚就回 None。只認兩種寫法：

    1. 某個股數剛好等於其餘（兩個以上）股數相加；
    2. 「合計」後面的股數，而且除以股本等於後面寫的比例（前次因股本可能變動，容許差 10%）。
    """
    if not issued:
        return None
    ok = lambda n, pct: abs(n / issued * 100 - pct) <= (0.06 if words is NOW else pct * 0.1)
    segs = _segments(text, words)
    nums = [n for seg in segs for n in _ints(seg, rf"({_NUM})\s*股") if n]
    if len(nums) >= 3 and max(nums) * 2 == sum(nums):
        n = max(nums)
        near = [float(x) for seg in segs for x in re.findall(r"(\d{1,3}\.\d+)\s*%", seg)]
        pct = min(near, key=lambda x: abs(n / issued * 100 - x), default=None)
        if pct and ok(n, pct):
            return n, pct
    for m in reversed(list(_TOTAL.finditer(text))):
        tail = text[m.end():]
        k = re.search("|".join(words), tail)
        inside = re.findall(r"前一次|前次|本次", text[:m.start()])[-1:]
        if k:
            tail = tail[k.end():]
        elif not inside or inside[0] not in words:
            continue
        x = re.match(rf"(?!\D{{0,8}}(?:減少|增加|取得比))\D{{0,40}}?({_NUM})\s*股\D{{0,40}}?(\d{{1,3}}(?:\.\d+)?)\s*%", tail)
        if x and ok(int(x[1].replace(",", "")), float(x[2])):
            return int(x[1].replace(",", "")), float(x[2])
    return None


def recount(f, holders):
    """來源把「合計」當成一位取得人、或漏掉幾位時，改用原文寫的合計。

    回傳 (給畫面列的取得人, 給加總用的 holders)；沒有問題就原樣回傳。
    2026-12-24 起來源自己會存合計（total，已驗算過），有就直接用。
    """
    if f.get("total") and f["total"]["pct"] is not None:
        t = {"name": holders[0]["name"] if holders else "", **f["total"]}
        if t["prev_pct"] is None and t["prev_shares"] is None:                  # 來源沒把握的前次，這裡再找一次
            t["prev_shares"], t["prev_pct"] = stated_total((f.get("who_text") or "").replace("\n", ""), PREV, f.get("issued")) or (None, None)
        return holders, [t]
    text = (f.get("who_text") or "").replace("\n", "")
    now = stated_total(text, NOW, f.get("issued"))
    pct = _sum(h["pct"] for h in holders)
    if not now or pct is None or abs(now[1] - pct) <= 0.03:
        return holders, holders
    prev = stated_total(text, PREV, f["issued"]) or (None, None)
    listed = [h if h["shares"] != now[0] else {**h, "shares": None, "pct": None, "prev_shares": None, "prev_pct": None}
              for h in holders if not _TOTAL.match(h["name"])]                 # 合計被掛在某人名下：只留名字
    return listed, [{"name": holders[0]["name"], "shares": now[0], "pct": now[1],
                     "prev_shares": prev[0], "prev_pct": prev[1]}]


def _verified(text, pct, issued, words=NOW):
    """比例要能用原文裡的股數 ÷ 股本驗算出來，回傳那個股數；驗不出來回 None。"""
    return _shares(text, words, lambda n: abs(n / issued * 100 - pct) <= 0.06) if pct and issued else None


def _declared(text, pct):
    """股本沒寫、或股數打錯而無法驗算時：全文只有一個「本次」、後面只有一個比例，就照申報書寫的。"""
    parts = re.split(r"本次", text)
    return bool(pct) and len(parts) == 2 and "總額" in parts[1] and len(re.findall(r"\d\s*%", parts[1])) == 1


def _before(text, pct, issued):
    """前次比例可不可信。增資減資後股本變了，前次股數 ÷ 現在股本會差一些，所以放寬到 10%；
    差更多的是取得人與合計重複加總（1731 美吾華解成 81.53%）。"""
    if not pct or not issued:
        return pct if _declared(text.replace("本次", "").replace("前一次", "本次").replace("前次", "本次"), pct) else None
    return pct if _shares(text, PREV, lambda n: abs(n / issued * 100 / pct - 1) <= 0.1) else None


def _holder_name(f, text, acquirer):
    """取得人名稱：「前一次／本次」之前那段 → 主旨裡的「代取得人○○」 → 公告公司自己（取得別家公司的股份）。"""
    def clean(s):
        s = _NAME_ID.sub("", _NAME_HEAD.sub("", _CJK_GAP.sub("", s.strip())))
        s = re.sub(r"前述.*$|申報$", "", s).strip(" 　。.,，、:：;/")
        return s if 2 <= len(s) <= 120 and not _NOT_NAME.search(s) else ""
    m = _NAME_END.search(text)
    name = clean(text[:m.start()] if m else text)
    several = len(re.findall(r"本次[^前]*?持股", text)) > 2 or len(re.findall(rf"(?:{_NUM})股\s*\d", text)) > 2
    if name and several and not re.search(r"等|、|及", name):
        name += " 等"
    name = name or clean(acquirer)
    if not name and f["filer"] != f["target"] and "代" not in f["subject"]:
        name = f["filer_name"]
    return name


def rescue(f, second, texts):
    """來源解析不出數字的申報：換一套解析器，回傳 (一位合併的取得人, 是不是漏寫前次)。

    只收驗算得過的比例（股數 ÷ 股本對得上），或 _declared() 那種沒有歧義的寫法。實測 5,900 多則兩邊都解得出的申報：驗算得過的 99% 一致，
    驗不過的只有 86%，裡面有把累計數重複加總、把 5.o7% 讀成 7% 的，所以寧可留「無法解析」。
    名稱解得出、數字驗不過時，只回名稱。
    """
    raw = html.unescape((f.get("who_text") or texts.get((f["filer"], posted(f))) or "").replace("&#\n", "&#"))
    raw = unicodedata.normalize("NFKC", raw)
    raw = re.sub(r"\d[\d,.oO]*(?=\s*(?:股|%))", lambda m: re.sub("[oO]", "0", m.group(0)), raw)   # 把 0 打成英文 o
    a = second.Announcement(market="", announce_date=date.today(), company_id=f["filer"], company_name="",
                            subject=f["subject"], url="")
    a.holder_text = raw
    second.reparse(a)
    text = raw.replace("\n", "")
    name, issued = _holder_name(f, text, a.acquirer), f.get("issued")
    shares = _verified(text, a.pct_after, issued)
    if shares is None and not _declared(text, a.pct_after):
        return ([{"name": name, "shares": None, "pct": None, "prev_shares": None, "prev_pct": None}] if name else []), False
    before = _before(text, a.pct_before, issued)
    omitted = before is None and not a.first_time and re.search(r"前一次|前次", text) is not None
    return [{"name": name or "（請看原文）", "shares": shares, "pct": a.pct_after,
             "prev_shares": _verified(text, before, issued, PREV) if shares else None,
             "prev_pct": before}], omitted


def posted(f):
    """公告日（民國 115/12/18）→ 2026-12-18。date1 是申報書上的事實發生日，常比公告早一天，不能拿來當公告日。"""
    y, m, d = f["posted"].split("/")
    return f"{int(y) + 1911}-{m}-{d}"


def pct_of(holders):
    return _sum(h["pct"] for h in holders) or 100      # 沒有比例的不處理


def purchase(funds, bought, earlier, prices):
    """這次買進的（每股均價, 資金是累計時這次增加的金額）。prices 是交易期間每天的收盤價。

    資金欄有人填這次的金額，有人填累計（6870 劉興漢 6.27 億 → 8.07 億），申報書上看不出是哪一種。
    所以兩種都算，落在當期收盤價 ±10%（一根漲跌停）以內的才算數；都對不上（金額取整數、私募折價、
    填成基金規模）就不換算。以前除以全部持股，算出來常是那段期間不可能的價格。
    和 top10_shareholders 的 watch._funds()（Telegram）同一套，改的話兩邊要一起改。"""
    if not (funds and bought and bought > 0 and prices):
        return None, None
    fits = lambda amount: min(prices) * 0.9 <= amount / bought <= max(prices) * 1.1
    if fits(funds):
        return round(funds / bought, 1), None
    if earlier and fits(funds - earlier):
        return round((funds - earlier) / bought, 1), funds - earlier
    return None, None


def control_text(f):
    """經營權訊號那一欄的原文：計畫寫「無」、目的寫「參與經營」的要顯示目的。"""
    if not f.get("control"):
        return None
    plan, purpose = f.get("plan") or "", f.get("purpose") or ""
    return (plan if _CONTROL.search(plan) else f"目的：{purpose}")[:80]


def build(db, names, closes, fix=None):
    """來源資料庫 → bigholder.json 的內容。names {代號: (簡稱, 市場)}；closes {日期: {代號: 收盤}}；
    fix(申報) 給解析不出數字的申報第二次機會，見 rescue()。"""
    seen, rows, past = set(), {}, {}                 # past {代號: [(取得人, 持股, 資金)]}，舊的在前

    def earlier_funds(code, who, prev):
        """同一批人上一則申報的資金：那則的持股要剛好等於這則的前次持股，才能拿來相減。"""
        return next((funds for names, shares, funds in reversed(past.get(code, [])) if shares == prev and names & who), None)

    for f in sorted(db["filings"].values(), key=lambda f: (posted(f), f["date1"], int(f["skey"]), f["filer"])):
        code = f.get("target")
        if not code:
            continue
        holders = [{**h, "name": _NAME_ID.sub("", h["name"]) or h["name"]} for h in f.get("holders") or []]
        holders, total = recount(f, holders)
        kind, diff, before = classify(f, total, seen)
        if kind == "raw" and fix:
            found, omitted = fix(f)
            holders = total = found or holders
            kind, diff, before = classify(f, total, seen)
            kind = "na" if omitted and kind == "new" else kind
        elif fix and pct_of(total) < 5 and kind != "exit":
            # 申報門檻是 5%：加起來不到，要嘛是賣到門檻以下，要嘛是漏了共同取得人。第二套驗算得出 5% 以上就是後者
            found, omitted = fix(f)
            if found and (found[0]["pct"] or 0) >= 5:
                total = found
                kind, diff, before = classify(f, total, seen)
        if kind == "new" and any(
                _ints(seg, rf"({_NUM})\s*股") for seg in _segments((f.get("who_text") or "").replace("\n", ""), PREV)):
            kind = "na"                              # 有寫前次股數，只是合計對不起來，不能當成初次
        seen.update((code, h["name"]) for h in holders)
        ok = kind != "raw"
        shares = _sum(h["shares"] for h in total) if ok else None
        pct = _sum(h["pct"] for h in total) if ok else None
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
        funds, people = f.get("funds"), {h["name"] for h in holders}
        bought = shares if kind == "new" else diff if kind == "up" else None
        prices = [c[code] for d, c in closes.items() if start <= d <= end and code in c] if start and funds and bought else []
        unit, add = purchase(funds, bought, earlier_funds(code, people, shares - bought) if bought else None, prices)
        if funds and shares:
            past.setdefault(code, []).append((people, shares, funds))
        row = [day, code, name, mkt, kind, shares, diff, round(pct, 3) if pct is not None else None, before,
               funds, unit, add, start, end, f.get("method"), who, control_text(f), int("更正" in f["subject"]),
               f"{f['filer']}|{f['date1']}|{f['skey']}"]
        # 同一天重複上傳、內容一字不差的只留最後一則
        rows[(day, code, json.dumps(who), start, end) if ok else row[-1]] = row
    listed = db.get("listed_until") or max(posted(f) for f in db["filings"].values()).replace("-", "")
    return {"date": f"{listed[:4]}-{listed[4:6]}-{listed[6:]}", "cols": COLS,
            "rows": list(rows.values())[::-1]}              # 新的在前；同一天內，後發生的在前


def dump(data, extra=None):
    """一列一行，git 每天只存有變的那幾行。"""
    text = lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    meta = ""
    if extra:
        meta = "".join(f",{text(k)}:{text(v)}" for k, v in extra.items())
    return (f'{{"date":{text(data["date"])},"cols":{text(data["cols"])}{meta},"rows":[\n'
            + ",\n".join(map(text, data["rows"])) + "\n]}\n")


def split_recent(data, days=RECENT_DAYS):
    """將完整申報拆成近 N 天（網頁首載 ~180 KB）與更早歷史（按需懶載）。"""
    ref = date.fromisoformat(data["date"])
    cutoff = (ref - timedelta(days=days)).isoformat()
    recent = [r for r in data["rows"] if r[0] >= cutoff]
    archive = [r for r in data["rows"] if r[0] < cutoff]
    return (
        {"date": data["date"], "cols": data["cols"], "rows": recent},
        {"cutoff": cutoff, "totalCount": len(data["rows"]), "hasArchive": bool(archive)},
        {"date": data["date"], "cols": data["cols"], "rows": archive},
    )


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
    old = (buyback._jload("bigholder.json") or {}).get("rows") or []
    second = load_second()
    texts = second_texts() if second else {}
    data = build(db, *market_info({f.get("target") for f in db["filings"].values()}),
                 fix=(lambda f: rescue(f, second, texts)) if second else None)
    if not second:                                   # 第二套解析器暫時不能用：已經補過的不要退回「無法解析」
        kind, src = COLS.index("kind"), COLS.index("src")
        filled = {r[src]: r for r in old if r[kind] != "raw"}
        data["rows"] = [filled.get(r[src], r) if r[kind] == "raw" else r for r in data["rows"]]
    if argv:
        for r in data["rows"]:
            if r[1] == argv[0]:
                print(json.dumps(dict(zip(COLS, r)), ensure_ascii=False))
        return 0
    if len(data["rows"]) < len(old) * 0.9:
        print(f"⚠️ 大量持股申報：來源只剩 {len(data['rows'])} 筆（現有 {len(old)} 筆），疑似來源檔損壞，不更新")
        return 1
    changed = buyback._write(OUT, dump(data))
    out_dir = os.path.dirname(os.path.abspath(OUT))
    recent_data, recent_meta, archive_data = split_recent(data)
    buyback._write(os.path.join(out_dir, "bigholder_recent.json"), dump(recent_data, extra=recent_meta))
    buyback._write(os.path.join(out_dir, "bigholder_archive.json"), dump(archive_data))
    print(f"大量持股申報：{len(data['rows'])} 筆（近一年 {len(recent_data['rows'])} 筆），來源查到 {data['date']}，"
          f"無法解析 {sum(r[COLS.index('kind')] == 'raw' for r in data['rows'])} 筆" + ("" if changed else "，沒有變動"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
