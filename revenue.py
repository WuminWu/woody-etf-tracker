# -*- coding: utf-8 -*-
"""
revenue.py — 上市櫃公司每月營收（公開資訊觀測站），給選股條件用。

    python revenue.py                 # 補齊最近 28 個月的快取
    python revenue.py 2383            # 印某檔最近 13 個月的營收與選股用的數值

資料：https://mopsov.twse.com.tw/nas/t21/{sii|otc}/t21sc03_{民國年}_{月}_{0 國內|1 國外}.html
  每家公司當月營收與「去年當月營收」。去年同月用這份報表自己附的，不拿去年的檔案來比：
  公司改合併口徑、更正去年數字時，兩邊才是同一把尺。
快取：price_cache/revenue/YYYYMM.json（不進 git，刪掉會自己重抓）。上個月的報表在公布期間會一直變，
  超過 REFRESH_HOURS 小時就重抓；更早的月份不再變，只抓一次。

★ 什麼時候算數：法定期限是次月 10 日（遇休市順延）。這裡固定從「期限後的下一個交易日」才換成新的月份，
  就算公司 3 號就公布也一樣。這樣每檔股票比的是同一個月，也和長期回測的規則一致（沒有偷看未來）。
"""
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import requests

from tw_calendar import is_trading_day, next_trading_day

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(ROOT, "price_cache", "revenue")
URL = "https://mopsov.twse.com.tw/nas/t21/{mk}/t21sc03_{y}_{m}_{z}.html"
PAGES = [(mk, z) for mk in ("sii", "otc") for z in (0, 1)]
KEEP = 28                # 歷史成績從 2025-10 起，每個月要往前看 12 個月
REFRESH_HOURS = 3
PAUSE = 1.5
MIN_ROWS = 1000          # 全市場約 2,000 家；低於這個數代表還在公布期間或抓壞了


def shift(ym, k):
    """'202611' 往前（後）k 個月。"""
    n = int(ym[:4]) * 12 + int(ym[4:]) - 1 + k
    return f"{n // 12}{n % 12 + 1:02d}"


def usable_from(ym):
    """這個月的營收從哪一天（收盤後）起可以拿來選股：次月 10 日，遇休市順延，再下一個交易日。"""
    nxt = shift(ym, 1)
    d = date(int(nxt[:4]), int(nxt[4:]), 10)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return next_trading_day(d).isoformat()


def month_for(day):
    """那一天收盤後，選股該用哪個月的營收。"""
    ym = shift(day[:4] + day[5:7], -1)
    return ym if day >= usable_from(ym) else shift(ym, -1)


def _num(s):
    s = re.sub(r"<[^>]+>|&nbsp;|[\s,]", "", s)
    return int(s) if re.fullmatch(r"-?\d+", s) else None


def parse(html):
    """報表 → {代號: [當月營收, 去年當月營收]}（千元）。欄位：代號、名稱、當月、上月、去年當月、…"""
    out = {}
    for tr in re.split(r"(?i)<tr[^>]*>", html):
        c = re.findall(r"(?is)<td[^>]*>(.*?)</td>", tr)
        if len(c) >= 10 and re.fullmatch(r"\d{4}", c[0].strip()):
            out[c[0].strip()] = [_num(c[2]), _num(c[4])]
    return out


def _fetch(ym, end=float("inf")):
    """一個月四頁；有任何一頁抓不到、或到了 end（time.time()）還沒抓完，就整個月不算，回 None（下一輪再試）。"""
    out = {}
    for mk, z in PAGES:
        if time.time() > end:
            return None
        try:
            r = requests.get(URL.format(mk=mk, y=int(ym[:4]) - 1911, m=int(ym[4:]), z=z), headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
        except requests.RequestException as e:
            print(f"  {ym} 營收抓取失敗（{type(e).__name__}）")
            return None
        if r.status_code != 200:
            return None
        r.encoding = "big5hkscs"
        out.update(parse(r.text))
        time.sleep(PAUSE)
    return out


def _path(ym):
    return os.path.join(CACHE, f"{ym}.json")


def read(ym):
    try:
        with open(_path(ym), encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def refresh(today=None, budget=60):
    """補齊快取。budget 秒內做不完的留給下一輪（第一次要抓 28 個月，約 5 分鐘，可手動跑 python revenue.py）。"""
    today = today or date.today()
    end, latest = time.time() + budget, shift(f"{today:%Y%m}", -1)
    os.makedirs(CACHE, exist_ok=True)
    for k in range(KEEP):
        ym, old = shift(latest, -k), read(shift(latest, -k))
        if old is not None:
            age = (datetime.now() - datetime.fromtimestamp(os.path.getmtime(_path(ym)))).total_seconds() / 3600
            if k or age < REFRESH_HOURS or today.day > 20 and len(old) >= MIN_ROWS:
                continue
        if time.time() > end:
            print(f"  營收快取還缺 {ym} 以前，下一輪再補")
            return
        new = _fetch(ym, end)
        if new and (not old or len(new) >= len(old) * .9):          # 抓到明顯比較少的不覆蓋
            with open(_path(ym) + ".tmp", "w", encoding="utf-8") as f:
                json.dump(new, f)
            os.replace(_path(ym) + ".tmp", _path(ym))


def features(rev, last, k):
    """rev、last：月 × 股票的當月營收與去年同月；k：第幾列是「最新可用」。單位 %（起伏是百分點）。"""
    grow = lambda n: (rev[k - n + 1:k + 1].sum(0) / last[k - n + 1:k + 1].sum(0) - 1) * 100        # noqa: E731
    one = (rev / last - 1) * 100
    past = one[k - 12:k]                                            # 不含最新一個月
    ok = np.isfinite(past).sum(0) >= 10                             # 12 個月裡至少 10 個月有去年同期可比
    calm = np.full(past.shape[1], np.nan)
    calm[ok] = np.nanstd(past[:, ok], 0)
    return {"rev1": one[k], "rev3": grow(3), "rev6": grow(6), "revAcc": grow(3) - grow(12), "revCalm": calm}


def tables(days, codes):
    """{條件代號: 日期 × 代號}。那個月的報表還沒齊（或沒快取）的日子不放進去。"""
    need = {d: month_for(d) for d in days}
    yms = [shift(min(need.values()), k) for k in range(-12, 0)]
    yms += sorted(set(need.values()))
    data = [read(ym) or {} for ym in yms]
    pick = lambda i: np.array([[(d.get(c) or (None, None))[i] for c in codes] for d in data], float)      # None → NaN；營收 0 是真的 0   # noqa: E731
    rev, last = pick(0), pick(1)
    rev[rev < 0], last[last <= 0] = np.nan, np.nan
    rows, idx = {}, []
    for d in days:
        k = yms.index(need[d])
        if min(len(x) for x in data[k - 12:k + 1]) < MIN_ROWS:
            continue
        idx.append(d)
        for name, v in features(rev, last, k).items():
            rows.setdefault(name, []).append(v)
    return {n: pd.DataFrame(v, index=idx, columns=codes) for n, v in rows.items()}


def main(argv):
    if not argv:
        refresh(budget=600)
        have = [ym for k in range(KEEP) if read(ym := shift(f"{date.today():%Y%m}", -1 - k))]
        print(f"營收快取 {len(have)} 個月（{have[-1]}～{have[0]}）" if have else "沒有營收快取")
        return
    code, today = argv[0], date.today().isoformat()
    while not is_trading_day(date.fromisoformat(today)):
        today = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
    ym = month_for(today)
    for k in range(12, -1, -1):
        r, y = (read(shift(ym, -k)) or {}).get(code) or (None, None)
        print(shift(ym, -k), "無資料" if not r or not y else f"{r / 1e5:>10,.2f} 億　年增 {(r / y - 1) * 100:+.1f}%")
    t = tables([today], [code])
    print({k: round(float(v.iloc[0, 0]), 1) for k, v in t.items()} or "資料不足")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
