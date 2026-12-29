# -*- coding: utf-8 -*-
"""
sync_corp_actions.py — 從官方公告同步「股數會變」的公司行為 → stock_splits.json。

排程在爬蟲之前跑：爬蟲要靠它把前一日股數換成今天的基準（見 stock_splits.py）。

    python sync_corp_actions.py              # 每天只連線一次；有失敗下一輪重試
    python sync_corp_actions.py --force      # 不管今天跑過沒
    python sync_corp_actions.py --since 2026-04-01 --force   # 回補

來源（倍數＝新股數 / 舊股數；日期＝持股開始用新基準的那天）：
  除權（股票股利）  證交所 TWT49U＋TWT49UDetail、櫃買 exDailyQ ：1 + 每千股無償配股/1000，除權日
  變更股票面額      證交所 TWTB8U、櫃買 pvChgRslt           ：換股率，恢復買賣日
  減資              證交所 TWTAUU＋TWTAVUDetail、櫃買 revivt ：每千股換發新股/1000，恢復買賣日
  海外分割          yfinance（只查 data_*.json 裡出現過的海外代號）
現金增資認股不算（那是另外掏錢買的）。
"""
import glob
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone

import stock_splits as ss
from institutional import _get_json
from market_utils import known_market, yf_symbol

ROOT = os.path.dirname(os.path.abspath(__file__))
MARKER = os.path.join(ROOT, "price_cache", "corp_actions_synced.txt")   # 上次全部成功的日期
START = "2026-04-01"                                                    # 快照從 4/22 開始
LOOKBACK = 10                                                           # 天；晚公布／更正的補抓範圍
TWSE = "https://www.twse.com.tw/rwd/zh/"
TPEX = "https://www.tpex.org.tw/www/zh-tw/bulletin/"
DELAY = 2.5                                                             # 證交所明細頁連打會被擋


def num(s):
    return float(re.sub(r"[^\d.]", "", str(s)) or 0)


def roc_date(s):
    """'115年06月22日'／'115/06/11'／'1150630' → '2026-06-22'。"""
    n = re.findall(r"\d+", str(s))
    y, m, d = n if len(n) == 3 else (n[0][:-4], n[0][-4:-2], n[0][-2:])
    return f"{int(y) + 1911}-{int(m):02d}-{int(d):02d}"


def detail_value(html, label):
    """櫃買「詳細資料」欄是一小段 HTML 表格；取 label 那一格的數字。"""
    m = re.search(label + r"[:：]?</th>\s*<td>\s*([\d.,]+)", html)
    return num(m.group(1)) if m else 0


def cell(j, label):
    """證交所明細（單列）：欄名含 label 的那一格。"""
    i = next(i for i, f in enumerate(j["fields"]) if label in f)
    return num(j["data"][0][i])


def _twse_rows(path, start, end):
    j = _get_json(f"{TWSE}{path}?startDate={start:%Y%m%d}&endDate={end:%Y%m%d}&response=json")
    if j.get("stat") != "OK":
        if "沒有符合" in str(j.get("stat")):
            return []
        raise RuntimeError(f"{path} stat={j.get('stat')}")
    return j.get("data") or []


def _tpex_rows(name, start, end):
    j = _get_json(f"{TPEX}{name}?startDate={start:%Y/%m/%d}&endDate={end:%Y/%m/%d}&response=json")
    t = j["tables"][0]
    return [dict(zip([f.strip() for f in t["fields"]], r)) for r in t.get("data") or []]


# ---------------- 各來源：回傳 [(代號, 日期, 倍數)] ----------------
def twse_rights(start, end, known):
    out = []
    for r in _twse_rows("exRight/TWT49U", start, end):
        day, code = roc_date(r[0]), r[1].strip()
        if "權" not in r[6] or (code, day) in known:
            continue
        time.sleep(DELAY)
        j = _get_json(f"{TWSE}exRight/TWT49UDetail?STK_NO={code}&T1={day.replace('-', '')}&response=json")
        free = cell(j, "無償配股")
        if free:
            out.append((code, day, 1 + free / 1000))
    return out


def tpex_rights(start, end):
    return [(r["代號"].strip(), roc_date(r["除權息日期"]), 1 + num(r["每仟股無償配股"]) / 1000)
            for r in _tpex_rows("exDailyQ", start, end) if num(r["每仟股無償配股"])]


def twse_par(start, end):
    # 公式：恢復買賣參考價＝停牌前收盤 / 換股率
    return [(r[1].strip(), roc_date(r[0]), num(r[3]) / num(r[4]))
            for r in _twse_rows("change/TWTB8U", start, end) if num(r[4])]


def tpex_par(start, end):
    return [(r["證券代號"].strip(), roc_date(r["恢復買賣日期"]), detail_value(r["詳細資料"], "換股率"))
            for r in _tpex_rows("pvChgRslt", start, end)]


def twse_reduction(start, end, known):
    out = []
    for r in _twse_rows("reducation/TWTAUU", start, end):
        day, code = roc_date(r[0]), r[1].strip()
        if (code, day) in known:
            continue
        stk, filed = (x.strip() for x in r[-1].split(","))
        time.sleep(DELAY)
        j = _get_json(f"{TWSE}reducation/TWTAVUDetail?STK_NO={stk}&FILE_DATE={filed}&response=json")
        out.append((code, day, cell(j, "換發新股票") / 1000))
    return out


def tpex_reduction(start, end):
    return [(r["股票代號"].strip(), roc_date(r["恢復買賣日期"]),
             detail_value(r["詳細資料"], "每壹仟股換發新股票") / 1000)
            for r in _tpex_rows("revivt", start, end)]


def overseas_codes(root=ROOT):
    """data_*.json 持股裡的海外代號（'285A JP'）。"""
    out = set()
    for p in glob.glob(os.path.join(root, "data_0*.json")):
        with open(p, encoding="utf-8") as f:
            out |= {str(h.get("code")) for h in json.load(f).get("holdings", []) if " " in str(h.get("code", ""))}
    return sorted(out)


def overseas(start, end):
    import yfinance as yf

    sym = {yf_symbol(*c.rsplit(" ", 1)): c for c in overseas_codes() if known_market(c.rsplit(" ", 1)[1])}
    if not sym:
        return []
    df = yf.download(list(sym), start=start.isoformat(), end=(end + timedelta(days=1)).isoformat(),
                     actions=True, progress=False, group_by="ticker")
    if df is None or df.empty:
        raise RuntimeError("yfinance 沒有回傳資料")
    out = []
    for s, code in sym.items():
        if (s, "Stock Splits") in df.columns:
            col = df[(s, "Stock Splits")].fillna(0)
            out += [(code, f"{d:%Y-%m-%d}", float(v)) for d, v in col[col != 0].items()]
    return out


# ---------------- 合併與寫檔 ----------------
def merge(actions, found, end):
    """found 併進 actions（{代號: {日期: 倍數}}），回傳新增／更正的筆數。未來日期、倍數 1 或不合理的丟掉。"""
    changed = []
    for code, day, r in found:
        r = round(r, 8)
        if day > end or r <= 0 or r == 1:
            continue
        if actions.get(code, {}).get(day) != r:
            actions.setdefault(code, {})[day] = r
            changed.append((code, day, r))
    return changed


def save(actions, path=ss.TABLE):
    """一檔一行，diff 才看得懂。"""
    lines = [f'  {json.dumps(c)}: {json.dumps(sorted(actions[c].items()))}' for c in sorted(actions)]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write('{"actions": {\n' + ",\n".join(lines) + "\n}}\n")
    os.replace(tmp, path)


def main(argv):
    import performance                              # 它也 import 這支的 roc_date，放檔頭會互相等
    today = datetime.now(timezone(timedelta(hours=8))).date()
    try:
        with open(MARKER, encoding="utf-8") as f:
            last = f.read().strip()
    except FileNotFoundError:
        last = ""
    if "--force" not in argv and last == today.isoformat():
        print("今天已同步過，略過。")
        return 0

    actions = {c: dict(v) for c, v in ss.load().items()}
    if "--since" in argv:
        start = date.fromisoformat(argv[argv.index("--since") + 1])
    else:
        base = last or max((d for v in actions.values() for d in v), default=START)
        start = date.fromisoformat(base) - timedelta(days=LOOKBACK)
    known = {(c, d) for c, v in actions.items() for d in v}          # 有明細要抓的來源，抓過的不重抓

    from concurrent.futures import ThreadPoolExecutor

    # 依網域分組並行：證交所串行一組（保留 DELAY 防封）、櫃買一組、海外 yfinance 一組、除息一組
    groups = [
        [("上市除權", lambda: twse_rights(start, today, known)),
         ("上市面額", lambda: twse_par(start, today)),
         ("上市減資", lambda: twse_reduction(start, today, known))],
        [("上櫃除權", lambda: tpex_rights(start, today)),
         ("上櫃面額", lambda: tpex_par(start, today)),
         ("上櫃減資", lambda: tpex_reduction(start, today))],
        [("海外分割", lambda: overseas(start, today))],
        [("ETF 除息", lambda: performance.refresh_div(today) or [])],
    ]

    def _run_group(items):
        g_found, g_failed = [], []
        for name, fetch in items:
            try:
                g_found.extend(fetch() or [])
            except Exception as e:                  # 一個來源掛掉不影響其他；下一輪重試
                print(f"{name} 抓取失敗：{type(e).__name__}: {e}")
                g_failed.append(name)
        return g_found, g_failed

    failed, changed = [], []
    with ThreadPoolExecutor(max_workers=len(groups)) as pool:
        for g_found, g_failed in pool.map(_run_group, groups):
            changed += merge(actions, g_found, today.isoformat())
            failed += g_failed

    if changed:
        save(actions)
    for code, day, r in changed:
        print(f"  {day} {code} 股數×{r:g}")
    print(f"公司行為同步 {start} ~ {today}：新增／更正 {len(changed)} 筆"
          + (f"；失敗：{'、'.join(failed)}" if failed else ""))
    if failed:
        return 1
    os.makedirs(os.path.dirname(MARKER), exist_ok=True)
    with open(MARKER, "w", encoding="utf-8") as f:
        f.write(today.isoformat())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
