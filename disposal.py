# -*- coding: utf-8 -*-
"""
disposal.py — 處置股（交易所公布的處置有價證券）：現在誰在處置、還有幾個交易日出關，給選股條件用。

    python disposal.py                 # 更新快取並列出處置中的股票
    python disposal.py 2383            # 印某檔最近的處置紀錄

資料：證交所 announcement/punish、櫃買中心 bulletin/disposal，都可指定日期範圍。只留四碼普通股。
快取：price_cache/disposal.json（不進 git，刪掉會自己重抓）。每次重查最近 RECHECK 天，更早的不再變。

處置期間可能中途延長（停止買賣順延、處置中又被加重處置），以最新一次公布的為準。
★ 處置當天晚上才公布，隔天開始；起迄日在公布時就知道，所以「還有幾天出關」沒有偷看未來。
★ 2026-08-10 起處置期間由 10 個交易日縮短為 5 個。
"""
import bisect
import json
import os
import re
import sys
import time
from datetime import date, timedelta

import numpy as np
import pandas as pd
import requests

from sync_corp_actions import roc_date
from tw_calendar import is_trading_day

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(ROOT, "price_cache", "disposal.json")
CHECKED_FILE = os.path.join(ROOT, "price_cache", "disposal_checked.txt")
TWSE = "https://www.twse.com.tw/rwd/zh/announcement/punish?startDate={a:%Y%m%d}&endDate={b:%Y%m%d}&response=json"
TPEX = "https://www.tpex.org.tw/www/zh-tw/bulletin/disposal?startDate={a:%Y/%m/%d}&endDate={b:%Y/%m/%d}&response=json"
FIRST = "2025-07-01"      # 選股頁的歷史成績從 2025-10 起
RECHECK = 40              # 每次重查最近幾天
REFRESH_HOURS = 1


def parse(fields, rows):
    """→ [[代號, 公布日, 起日, 迄日], …]。兩個市場欄位順序不同，用欄名找；「處置起迄時間」「處置起訖時間」兩種寫法都有。"""
    if not rows:
        return []
    f = [re.sub(r"\s", "", str(x)) for x in fields]
    code, ann = f.index("證券代號"), f.index("公布日期")
    span = next(i for i, x in enumerate(f) if re.fullmatch("處置起[迄訖]時間", x))
    out = []
    for r in rows:
        c, d = str(r[code]).strip(), re.findall(r"\d{2,3}/\d{2}/\d{2}", str(r[span]))
        if re.fullmatch(r"[1-9]\d{3}", c) and len(d) == 2:
            out.append([c, roc_date(str(r[ann]).strip()), roc_date(d[0]), roc_date(d[1])])
    return out


def _get(url):
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    r.raise_for_status()
    return r.json()


def _fetch(a, b):
    """兩個市場都成功才算；任一邊失敗就丟例外，由 refresh 保留上一份。"""
    j = _get(TWSE.format(a=a, b=b))
    rows = parse(j.get("fields") or [], j.get("data") or [])
    j = _get(TPEX.format(a=a, b=b))
    if j.get("stat") != "ok" or j.get("date") != f"{a:%Y%m%d}~{b:%Y%m%d}":      # 日期不對時櫃買會默默回別的範圍
        raise ValueError(f"櫃買處置日期不符：{j.get('date')}")
    t = (j.get("tables") or [{}])[0]
    return rows + parse(t.get("fields") or [], t.get("data") or [])


def load():
    try:
        with open(CACHE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {"checked": "", "rows": []}


def refresh(today=None):
    """更新快取，回傳全部紀錄；抓不到就用上一份。內容未變時不覆寫 disposal.json，避免破壞上游指紋。"""
    today = today or date.today()
    old = load()
    for probe in (CHECKED_FILE, CACHE):
        try:
            if time.time() - os.path.getmtime(probe) < REFRESH_HOURS * 3600 and old["checked"] == today.isoformat():
                return old["rows"]
        except FileNotFoundError:
            pass
    start = max(date.fromisoformat(FIRST), date.fromisoformat(old["checked"]) - timedelta(days=RECHECK)) if old["checked"] else date.fromisoformat(FIRST)
    try:
        new, a = [], start
        while a <= today:                                           # 一次查一季，範圍太大官網會漏
            b = min(a + timedelta(days=90), today)
            new += _fetch(a, b)
            a = b + timedelta(days=1)
            time.sleep(2)
    except (requests.RequestException, ValueError, StopIteration) as e:
        print(f"  處置股抓取失敗（{type(e).__name__}），用上一份")
        return old["rows"]
    keep = [r for r in old["rows"] if r[1] < start.isoformat()]
    rows = sorted({tuple(r) for r in keep + new}, key=lambda r: (r[1], r[0], r[3]))
    rows_list = [list(r) for r in rows]
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    # 僅在資料列有實際變化或檔案尚不存在時才覆寫 disposal.json
    if not os.path.exists(CACHE) or rows_list != old.get("rows") or old.get("checked") != today.isoformat():
        if rows_list != old.get("rows") or not os.path.exists(CACHE):
            tmp = f"{CACHE}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"checked": today.isoformat(), "rows": rows_list}, f)
            os.replace(tmp, CACHE)
    try:
        with open(CHECKED_FILE, "w", encoding="utf-8") as f:
            f.write(today.isoformat())
    except OSError:
        pass
    return rows_list


def left(days, codes, rows):
    """日期 × 代號：那天收盤後，離出關還有幾個交易日（處置最後一天也算一天）；已公布、隔天才開始的也算。沒有處置＝NaN。

    出關日之後的日子用交易日曆往後數，所以最新一天也算得出來。
    """
    d = date.fromisoformat(days[-1])
    cal = list(days)
    while len(cal) < len(days) + 30:
        d += timedelta(days=1)
        if is_trading_day(d):
            cal.append(d.isoformat())
    col = {c: k for k, c in enumerate(codes)}
    out = np.full((len(days), len(codes)), np.nan)
    for c, ann, _, end in sorted(rows, key=lambda r: r[1]):         # 後公布的蓋掉先公布的
        if c in col:
            i, j = bisect.bisect_left(cal, ann), bisect.bisect_right(cal, end)       # 公布日（含）～ 最後一天的前一天
            for k in range(i, min(j - 1, len(days))):
                out[k, col[c]] = j - 1 - k
    return pd.DataFrame(out, index=days, columns=codes)


def ending(day, rows):
    """{代號: 迄日}：那天收盤後還在處置（或隔天開始處置）的。"""
    return {c: end for c, ann, _, end in sorted(rows, key=lambda r: r[1]) if ann <= day < end}


def main(argv):
    rows, today = refresh(), date.today().isoformat()
    if argv:
        for r in rows:
            if r[0] == argv[0]:
                print(f"{r[1]} 公布，處置 {r[2]}～{r[3]}")
        return
    now = ending(today, rows)
    print(f"處置紀錄 {len(rows)} 筆；{today} 處置中 {len(now)} 檔：" + "、".join(f"{c}（到 {e[5:]}）" for c, e in sorted(now.items(), key=lambda x: x[1])))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
