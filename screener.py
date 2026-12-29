# -*- coding: utf-8 -*-
"""
screener.py — 網頁「選股」分頁：全市場每檔股票符合哪些條件，以及每個條件過去的成績。

    python screener.py                 # 更新 screener.json；每週的新樣本進來時才重算 screener_history.json
    python screener.py --history       # 強制重算歷史樣本
    python screener.py --report        # 印每個條件單獨的歷史成績

做法
  每個條件都算成「日期 × 股票」的數值表，今天的清單和歷史成績用同一張表，定義只有一份（CONDS＋features）。
  門檻可以調，所以存的不是「符合不符合」，而是這個數值落在第幾級門檻（quantize），一檔一個條件一個字元。
  歷史樣本＝每週最後一個交易日。網頁勾選任意組合、任意門檻時，就在瀏覽器裡用這些樣本算「過去照這樣選會怎樣」。

不偷看未來
  條件只用當天晚上已經公布的資料，報酬從「隔一個交易日收盤」買進算起。
  海外型主動 ETF 的持股晚一天公布 → 往後挪一天；集保大戶資料週五結算、週六公布 → 下週才算數；
  月營收固定等次月 10 日公布期限過後的下一個交易日才換月（revenue.py）。

範圍與限制
  只列近 20 日平均成交值 1 千萬元以上的上市櫃普通股；今天已下市的公司不在名單裡，歷史成績會略偏樂觀。
  報酬是還原股價，未扣交易成本（來回約 0.585%）；買進那天鎖漲停的當作買不到，不算。

資料：price_cache/trust_hold/（還原股價、投信估計持股，trust_holding_rank.py 產生）、institutional/、snapshots/、
      buyback_history.json、公開資訊觀測站月營收、交易所處置股，以及另外兩個專案的網站資料（大戶籌碼、大股東申報；抓不到就用上一份）。
"""
import argparse
import bisect
import glob
import hashlib
import json
import os
import sys
import warnings
import zlib
from collections import namedtuple
from datetime import date, timedelta

import numpy as np
import pandas as pd
import requests

import buyback as bb
import disposal
import etf_registry
import revenue
import screener_live
import stock_splits as ss
import trust_holding_rank as th
import tw_prices
from tw_calendar import is_trading_day

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "screener.json")
HISTORY = os.path.join(ROOT, "screener_history.json")
CACHE = os.path.join(ROOT, "price_cache", "screener")
CHIPS = "https://tw-big-holder-chips.pages.dev/data.js"
INSIDER = "https://tw-insider-transfer.pages.dev/data.js"
CHIPS_LOCAL = os.environ.get("CHIPS_LOCAL_JS") or os.path.join(
    os.path.dirname(ROOT), "400張以上大戶籌碼觀察表", "site", "data.js")
INSIDER_LOCAL = os.environ.get("INSIDER_LOCAL_JS") or os.path.join(
    os.path.dirname(ROOT), "大股東申報交易", "ui", "data.js")
HASH_CACHE = os.path.join(CACHE, "hash_cache.json")
FP_FILE = os.path.join(CACHE, "screener_fp.json")
TWSE_INFO = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TPEX_INFO = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
MIN_VALUE = 1e7                 # 近 20 日平均成交值（元）
HORIZONS = (5, 20, 60)
SAMPLE_START = "2025-10-20"     # 股價快取從 2025-07 開始，季線要 60 天

Cond = namedtuple("Cond", "id group pre unit post hint dir steps default")
#  名稱＝pre＋門檻＋unit＋post。dir：ge＝數值 ≥ 門檻、le＝≤、lt＝<。steps 由小到大，網頁的選單就是這些。
#  steps 空的＝沒有門檻可調（是／不是）。順序＝網頁順序；改定義、門檻或順序，下次執行會自動重算歷史樣本（VER）。
PCT, FLOW = "%", (.1, .2, .3, .5, .75, 1, 1.5, 2, 3, 4, 5)
CONDS = [Cond(*c) for c in (
    ("bb", "庫藏股", "正在實施庫藏股", "", "", "董事會已決議、買回期間還沒結束", "ge", (), None),
    ("bbCancel", "庫藏股", "買回後註銷", "", "", "目的是註銷，股本會變小", "ge", (), None),
    ("bbBig", "庫藏股", "預定買回 ≥ 股本 ", PCT, "", "正在實施，而且規模夠大", "ge", (.25, .5, 1, 1.5, 2, 3, 4, 5), 1),
    ("etf", "主動 ETF", "主動 ETF 持有 ≥ ", " 檔", "", "只剩零頭的不算", "ge", (*range(1, 16), 18, 20, 25, 30), 1),
    ("etfUp", "主動 ETF", "近 20 日淨加碼 ≥ 股本 ", PCT, "", "全部主動 ETF 合計", "ge", (.05, *FLOW[:9]), .1),
    ("etfMore", "主動 ETF", "持有檔數增加 ≥ ", " 檔", "", "和 20 個交易日前比；新掛牌的 ETF 不算", "ge", (1, 2, 3, 4, 5, 8), 1),
    ("tr5", "法人", "投信持股 ≥ ", PCT, "", "券商估計的投信持股佔股本", "ge", tuple(range(1, 31)), 5),
    ("trUp", "法人", "投信近 20 日買超 ≥ 股本 ", PCT, "", "", "ge", FLOW, .5),
    ("tr3", "法人", "投信連買 ≥ ", " 天", "", "", "ge", (2, 3, 4, 5, 6, 7, 8, 10, 15, 20), 3),
    ("frUp", "法人", "外資近 20 日買超 ≥ 股本 ", PCT, "", "", "ge", (*FLOW, 7, 10), .5),
    ("fr3", "法人", "外資連買 ≥ ", " 天", "", "", "ge", (2, 3, 4, 5, 6, 7, 8, 10, 15, 20), 3),
    ("rev3", "營收", "近 3 月營收年增 ≥ ", PCT, "", "近 3 個月合計和去年同期比；每月 10 日公布期限後換成新的月份", "ge", (0, 5, 10, 15, 20, 30, 50, 100), 10),
    ("revAcc", "營收", "營收加速 ≥ ", " 個百分點", "", "近 3 月年增率比近 12 月年增率高多少，越高代表成長越來越快", "ge", (0, 3, 5, 8, 10, 15, 20), 5),
    ("rev6", "營收", "近 6 月營收年增 ≥ ", PCT, "", "", "ge", (0, 5, 10, 15, 20, 30, 50), 10),
    ("rev1", "營收", "單月營收年增 ≥ ", PCT, "", "最新一個月和去年同月比", "ge", (0, 10, 20, 30, 50, 100), 20),
    ("revCalm", "營收", "營收年增起伏 ≤ ", " 個百分點", "", "前 12 個月單月年增率的標準差；越小代表成長越穩定，不是單月衝高", "le", (10, 15, 20, 25, 30, 50), 20),
    ("disp", "處置股", "處置中，離出關還有 ≥ ", " 個交易日", "", "交易所公布的處置有價證券；當天晚上公布、隔天才開始的也算", "ge", tuple(range(1, 11)), 4),
    ("big", "大戶", "千張大戶增加 ≥ ", " 個百分點", "", "持股比例和 4 週前比", "ge", (.25, .5, 1, 1.5, 2, 3, 5, 10), 1),
    ("ma60", "股價", "高於季線 ≥ ", PCT, "", "收盤價和 60 日均線比；0% 就是站上季線", "ge", (0, 2, 5, 10, 15, 20, 30, 50), 0),
    ("strong", "股價", "近 60 日漲幅排前 ", PCT, "", "", "le", (5, 10, 15, 20, 25, 30, 40, 50), 30),
    ("high", "股價", "離 60 日高點 ", PCT, " 內", "", "le", (2, 5, 10, 15, 20, 30), 10),
    ("dip", "股價", "近 20 日跌 ≥ ", PCT, "", "", "ge", (5, 10, 15, 20, 25, 30, 40), 10),
    ("calm", "股價", "波動最低的 ", PCT, "", "近 60 日每日漲跌幅的標準差", "le", (10, 20, 30, 40, 50, 60, 70, 80), 50),
    ("cap", "規模", "市值 ≥ ", " 億", "", "", "ge", (30, 50, 100, 200, 300, 500, 1000, 2000, 5000), 100),
    ("liquid", "規模", "日均成交 ≥ ", " 億", "", "近 20 日平均成交值", "ge", (.2, .3, .5, 1, 2, 3, 5, 10, 20, 50), 1),
    ("notCrowded", "避開風險", "排除 ≥ ", " 檔", " ETF 的高波動股", "擁擠股：很多主動 ETF 持有，而且波動在前 30%", "lt", (3, 4, 5, 6, 8, 10, 15, 20), 6),
    ("noInsider", "避開風險", "近 ", " 天", "沒有大股東申報賣出", "董監、經理人、大股東申報轉讓；贈與和信託不算", "ge", (10, 20, 30, 45, 60), 30),
)]
VER = f"{zlib.crc32(repr(CONDS).encode()):08x}"      # screener.json 和歷史樣本要是同一版定義，網頁才會拿來算


def level(c, value=None):
    """門檻值 → 第幾級；沒給就用預設。沒有門檻的條件一律 0。"""
    if not c.steps:
        return 0
    return c.steps.index(c.default if value is None else value)


def text(c, j):
    return c.pre if not c.steps else f"{c.pre}{c.steps[j]:g}{c.unit}{c.post}"


def quantize(c, v):
    """數值陣列 → 級數：ge、lt 是「幾個門檻 ≤ 它」，le 是「第一個 ≥ 它的門檻」。沒有資料的給永遠不符合的那一級。"""
    v = np.asarray(v, float)
    steps = np.array(c.steps or (1,), float)
    q = np.searchsorted(steps, np.nan_to_num(v, nan=0.0), side="left" if c.dir == "le" else "right")
    return np.where(np.isnan(v), 0 if c.dir == "ge" else len(steps), q)


def passes(c, q, j):
    """級數 q 有沒有達到第 j 級門檻（網頁 app.js 的 scPass 同一套）。"""
    return q > j if c.dir == "ge" else q <= j


def encode(q):
    """級數 → 字元：35（#）起，避開 JSON 要跳脫的引號與反斜線。"""
    return "".join(chr(35 + int(k)) for k in q)


def decode(t):
    return np.frombuffer(t.encode("ascii"), np.uint8).astype(int) - 35


# ── 讀資料 ──────────────────────────────────────────────────
def _parse_data_js(text):
    return json.loads(text[text.index("{"):text.rindex("}") + 1])


def remote(url, name, local_path=None):
    """另外兩個專案的 data.js：本機存在就優先讀本機檔（零外網流量、即時同步），
    找不到（例如雲端備援機器）才走 HTTPS + ETag 條件請求，失敗沿用上一份快取。"""
    path = os.path.join(CACHE, name)
    if local_path and os.path.exists(local_path):
        try:
            with open(local_path, encoding="utf-8") as f:
                return _parse_data_js(f.read())
        except (OSError, ValueError) as e:
            print(f"  {name} 本機檔讀取失敗（{type(e).__name__}），改查遠端")
    etag_path = path + ".etag"
    headers = {}
    if os.path.exists(etag_path) and os.path.exists(path):
        try:
            et = open(etag_path, encoding="utf-8").read().strip()
            if et:
                headers["If-None-Match"] = et
        except OSError:
            pass
    try:
        r = requests.get(url, headers=headers, timeout=60)
        if r.status_code == 304 and os.path.exists(path):
            return bb._jload(path)
        r.raise_for_status()
        r.encoding = "utf-8"
        d = _parse_data_js(r.text)
        os.makedirs(CACHE, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        if r.headers.get("ETag"):
            with open(etag_path, "w", encoding="utf-8") as f:
                f.write(r.headers["ETag"])
        return d
    except (requests.RequestException, ValueError) as e:
        print(f"  {name} 抓取失敗（{type(e).__name__}），用上一份")
        return bb._jload(path)


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _stat_sig(paths):
    """將檔案轉為內容雜湊清單（以 (size, mtime_ns) 作二級快取）：即使外部碰觸 mtime 但內容未變，指紋仍完全相同。"""
    cache = bb._jload(HASH_CACHE) or {}
    dirty = False
    items = []
    for p in paths:
        try:
            st = os.stat(p)
            try:
                rel = os.path.relpath(p, ROOT).replace("\\", "/")
            except ValueError:
                rel = os.path.abspath(p).replace("\\", "/")
            hit = cache.get(rel)
            if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
                digest = hit[2]
            else:
                digest = _file_sha256(p)
                cache[rel] = [st.st_size, st.st_mtime_ns, digest]
                dirty = True
            items.append((rel, st.st_size, digest))
        except OSError:
            items.append((str(p), -1, ""))
    if dirty:
        try:
            os.makedirs(CACHE, exist_ok=True)
            bb._write(HASH_CACHE, json.dumps(cache, ensure_ascii=False, separators=(",", ":")))
        except OSError:
            pass
    return items


def input_fingerprint(extra_paths=()):
    """計算選股／個股頁所有上游輸入的內容雜湊指紋（不含網路呼叫，快取命中約 10ms）。"""
    inst_files = sorted(glob.glob(os.path.join(ROOT, "institutional", "20*.json")))[-3:]
    snap_files = sorted(glob.glob(os.path.join(ROOT, "snapshots", "20*.json")))[-3:]
    px_files = sorted(glob.glob(os.path.join(th.CACHE, "px_*.pkl")))[-1:]
    rev_files = sorted(glob.glob(os.path.join(ROOT, "price_cache", "revenue", "*.json")))[-2:]
    scan_dirs = sorted(glob.glob(os.path.join(th.CACHE, "scan_*")))[-1:]
    core = [
        os.path.join(ROOT, "buyback_history.json"),
        os.path.join(ROOT, "trust_holding.json"),
        os.path.join(ROOT, "stock_splits.json"),
        os.path.join(ROOT, "etfs.json"),
        os.path.join(ROOT, "screener_longtest.json"),
        os.path.join(ROOT, "price_cache", "disposal.json"),
        CHIPS_LOCAL,
        INSIDER_LOCAL,
    ]
    payload = {
        "ver": VER,
        "core": _stat_sig(core + inst_files + snap_files + px_files + rev_files + scan_dirs + list(extra_paths)),
        "inst_n": len(glob.glob(os.path.join(ROOT, "institutional", "20*.json"))),
        "snap_n": len(glob.glob(os.path.join(ROOT, "snapshots", "20*.json"))),
    }
    raw = json.dumps(payload, sort_keys=True).encode("utf-8")
    return f"{zlib.crc32(raw):08x}:{len(raw)}"


def load_inst():
    """→ [(日期, {代號: (收盤, 外資, 投信, 自營商買賣超股數)})]，只留上市櫃都到齊的日子。"""
    out = []
    for path in sorted(glob.glob(os.path.join(ROOT, "institutional", "20*.json"))):
        rows = ((bb._jload(path) or {}).get("stocks") or {}).get("rows") or []
        if {r[2] for r in rows if r[5]} >= {0, 1}:
            out.append((os.path.basename(path)[:10], {r[0]: (r[3], r[4] or 0, r[5] or 0, r[6] or 0) for r in rows}))
    return out


def listed_since():
    """{代號: 掛牌日}，一週抓一次。Yahoo 會把興櫃時期的股價接在前面：興櫃沒有漲跌幅限制，
    而且「後來有掛牌」是事後才知道的，不排除的話歷史成績會偏樂觀。"""
    path = os.path.join(CACHE, "listed.json")
    old = bb._jload(path) or {}
    if old.get("date", "") > (date.today() - timedelta(days=7)).isoformat():
        return old["days"]
    try:
        out = {}
        for url, kc, kd in ((TWSE_INFO, "公司代號", "上市日期"), (TPEX_INFO, "SecuritiesCompanyCode", "DateOfListing")):
            for x in requests.get(url, headers=th.UA, timeout=60).json():
                d = str(x[kd]).strip()
                if len(d) == 8:
                    out[x[kc].strip()] = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        if len(out) < 1500:
            raise ValueError(f"只有 {len(out)} 家")
        os.makedirs(CACHE, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"date": date.today().isoformat(), "days": out}, f)
        return out
    except (requests.RequestException, ValueError, KeyError) as e:
        print(f"  掛牌日抓取失敗（{type(e).__name__}），用上一份")
        if not old:
            raise RuntimeError("沒有掛牌日資料") from e
        return old["days"]


def official(d, inst_day):
    """官方收盤。三大法人檔只有當天有法人買賣的股票，少的用全市場收盤補。"""
    return {**tw_prices.closes_for(d), **{k: v[0] for k, v in inst_day.items() if v[0]}}


def load_prices(inst):
    """還原收盤、成交值（欄＝代號）、大盤。快取比三大法人舊時，用官方收盤的漲跌幅接上最新幾天。"""
    files = sorted(glob.glob(os.path.join(th.CACHE, "px_*.pkl")))
    if not files:
        raise RuntimeError("沒有股價快取，請先跑 python trust_holding_rank.py")
    px = pd.read_pickle(files[-1])
    c, v = px["Close"].copy(), px["Volume"].copy()
    # Yahoo 休市日偶爾也有報價（例：2026-10-23 颱風假），留著會讓 20／60 日多算一天，還可能被當成當週最後一個交易日
    c = c[[n > 500 and is_trading_day(d.date()) for d, n in c.notna().sum(axis=1).items()]]
    twii = c.pop("^TWII")
    c.index = [str(d.date()) for d in c.index]
    twii.index, v = c.index, v.loc[[d for d in v.index if str(d.date()) in set(c.index)]].drop(columns="^TWII", errors="ignore")
    v.index = c.index
    c = c.ffill(limit=5)
    for (d0, prev), (d1, now) in zip(inst, inst[1:]):
        if d1 <= c.index[-1]:
            continue
        base, p0, p1 = c.iloc[-1], official(d0, prev), official(d1, now)
        row = {k: base[k] * p1[k] * ss.ratio(k, d0, d1) / p0[k] for k in c.columns if p1.get(k) and p0.get(k) and base[k] == base[k]}
        c.loc[d1] = pd.Series(row).reindex(c.columns).fillna(base)
        v.loc[d1] = np.nan
        twii.loc[d1] = np.nan
    c, traded = clean(c, listed_since(), inst)
    return c, traded * v.reindex(columns=c.columns), twii


def clean(c, listed, inst):
    """去掉掛牌前的股價，並把沒還原的分割／減資接平。

    上市櫃一天最多漲跌 10%，掛牌滿 10 天後還出現超過 ±12% 的，不是真的漲跌（新股前 5 天沒有限制，不動）。
    回傳 (算報酬用的, 算成交值用的)：後者不接平，否則未來的分割會改到過去的成交值。
    """
    c = c.copy()
    seen = {}                                                       # 上櫃轉上市的，掛牌日是轉上市那天，但之前就能買
    for d, m in inst:
        for k in m:
            seen.setdefault(k, d)
    for k in c.columns:
        start = min(listed.get(k, ""), seen.get(k, "9999"))
        if start > c.index[0]:
            c.loc[c.index < start, k] = np.nan
    r = c / c.shift(1)
    fake = ((r - 1).abs() > .12) & (c.notna().cumsum() > 10)
    back = r.where(fake, 1.0)[::-1].cumprod()[::-1].shift(-1, fill_value=1.0)      # 該日之後（不含）所有假漲跌的乘積
    return c * back, c


def asof(days, dates):
    """每個 days 對應「嚴格早於它」的最後一個 dates 位置（沒有就 -1）。"""
    return [bisect.bisect_left(dates, d) - 1 for d in days]


class Data:
    """所有特徵：DataFrame（日期 × 代號）。"""

    def __init__(self):
        inst = load_inst()
        folder = [d for d in th.scan_dirs() if d[2]][-1][1]
        self.uni, held = th.load_scan(folder)
        held = th.roll_forward(held, [(d, {k: x[2] for k, x in m.items() if x[2]}, "") for d, m in inst[-40:]])
        self.close, amount, self.twii = load_prices(inst)
        codes = [c for c in self.close.columns if c in self.uni]
        self.close, amount = self.close[codes], amount[codes]
        self.days, self.codes = list(self.close.index), codes
        self.last = self.days[-1]
        shares = pd.Series({c: self.uni[c]["shares"] for c in codes}, dtype=float)
        self.shares = shares
        self.adj = {c: [(d, k) for d, k in ss.SPLITS[c]] for c in codes if c in ss.SPLITS}
        # 股價
        c = self.close
        self.value = amount.rolling(20, min_periods=10).mean().ffill(limit=5)
        self.liquid = self.value >= MIN_VALUE
        self.ret20, self.ret60 = c / c.shift(20) - 1, c / c.shift(60) - 1
        self.ma60 = c / c.rolling(60, min_periods=60).mean() - 1
        self.high60 = c / c.rolling(60, min_periods=60).max() - 1
        day = c.pct_change(fill_method=None)
        self.vol60 = day.where(day.abs() < .35).rolling(60, min_periods=40).std()
        self.cap = c * shares / 1e8
        # 法人（佔股本 %）
        idx = [d for d, _ in inst]
        flow = lambda k: self.rebase(pd.DataFrame({d: {s: m[s][k] for s in m} for d, m in inst}).T.reindex(columns=codes).fillna(0))   # noqa: E731
        self.flows = {k: flow(i) for i, k in enumerate(("f", "t", "d"), 1)}            # 每日買賣超股數（個股頁也用）
        self.foreign, self.trust = (self.flows[k] / shares * 100 for k in "ft")
        assert list(self.foreign.index) == idx
        lots = pd.DataFrame({k: {r[0]: r[2] for r in rows} for k, rows in held.items() if k in shares.index})
        self.trust_pct = (self.rebase(lots.sort_index().reindex(columns=codes)) * 1000 / shares * 100).reindex(self.days).ffill(limit=5)
        self.load_etf()
        self.load_buyback()
        self.load_chips()
        self.load_insider()
        self.revenue = revenue.tables(self.days, codes)              # 月營收（revenue.py）；沒有快取時是空的，對應條件就不列出
        rows = disposal.load()["rows"]
        self.disposal = disposal.left(self.days, codes, rows) if rows else None
        self.disposal_now = disposal.ending(self.last, rows)         # {代號: 處置最後一天}

    def rebase(self, df):
        """各日股數換成最新基準（配股、分割前的股數乘倍數）。"""
        df = df.astype(float)
        for c, acts in self.adj.items():
            for d, k in acts:
                df.loc[df.index < d, c] *= k
        return df

    def load_etf(self):
        t1 = {e["code"] for e in etf_registry.load() if e.get("t1")}
        hold, net, first = {}, {}, {}
        self.etf_moves = []                                          # (ETF, 算數的日子, 代號, 增減股數)
        for etf, d, now, diff in bb.etf_changes():
            i = bisect.bisect_right(self.days, d) if etf in t1 else bisect.bisect_left(self.days, d)
            if i >= len(self.days):
                continue
            day = self.days[i]                                       # 這份持股公布後才算數的日子
            hold[etf, day] = now
            first.setdefault(etf, day)
            for c, n in (diff or {}).items():
                net[day, c] = net.get((day, c), 0) + n
                self.etf_moves.append((etf, day, c, n))
        start = min(first.values())
        days = [d for d in self.days if d >= start]
        cnt = {}
        for etf in first:
            m = pd.DataFrame({d: pd.Series(1.0, index=sorted(s)) for (e, d), s in hold.items() if e == etf}).T.fillna(0)
            cnt[etf] = m.reindex(columns=self.codes, fill_value=0).reindex(days).ffill(limit=5)
        self.etfs = sum(m.fillna(0) for m in cnt.values())
        old = sum(m.where(m.shift(20).notna()).fillna(0) for m in cnt.values())       # 20 天前就在的 ETF
        prev = sum(m.shift(20).fillna(0) for m in cnt.values())
        self.etf_more = (old - prev).where(pd.Series(range(len(days)), index=days) >= 20)
        n = pd.Series(net).unstack().reindex(index=days, columns=self.codes).fillna(0)
        self.etf_daily = self.rebase(n)                                               # 每日增減股數
        self.etf_net = self.etf_daily.rolling(20, min_periods=20).sum()

    def load_buyback(self):
        rows = [p for p in bb.load_history() if p["code"] in self.shares.index and p["end"] >= self.days[0]]
        table = {k: np.zeros((len(self.days), len(self.codes))) for k in ("bb", "bbCancel", "bbBig")}      # bbBig＝預定佔股本 %
        self.bb_now = {}
        for p in rows:
            i, j = bisect.bisect_left(self.days, p["board"]), bisect.bisect_right(self.days, p["end"])
            plan = p["shares"] / self.shares[p["code"]] * 100
            k = self.codes.index(p["code"])
            for name, v in (("bb", 1), ("bbCancel", int(p["purpose"] == 3)), ("bbBig", plan)):
                table[name][i:j, k] = np.maximum(table[name][i:j, k], v)
            if p["board"] <= self.last <= p["end"]:
                if p["done"]:                                        # 提前買完的，今天的清單不該再列
                    if not any(q["code"] == p["code"] and not q["done"] and q["board"] <= self.last <= q["end"] for q in rows):
                        for t in table.values():
                            t[-1, k] = 0
                else:
                    self.bb_now[p["code"]] = [p["purpose"], p["end"], round(plan, 2)]
        self.buyback = {k: pd.DataFrame(t, index=self.days, columns=self.codes) for k, t in table.items()}

    def load_chips(self):
        d = self.chips_raw = remote(CHIPS, "chips.json", CHIPS_LOCAL)
        self.chips = self.chips_chg = None
        if not d:
            return
        k = d["wk"].index("p1000")
        weeks = [f"{w[:4]}-{w[4:6]}-{w[6:]}" for w in d["dates"]]
        w = pd.DataFrame({s["c"]: [x[k] if x else np.nan for x in s["w"]] for s in d["stocks"] if len(s["w"]) == len(weeks)}, index=weeks)
        w = w.reindex(columns=self.codes)
        pos = asof(self.days, weeks)                                 # 結算日當天還沒公布，隔天起才算
        take = lambda m: pd.DataFrame([m.iloc[i] if i >= 0 and (date.fromisoformat(day) - date.fromisoformat(weeks[i])).days <= 14   # noqa: E731
                                       else pd.Series(np.nan, index=self.codes) for i, day in zip(pos, self.days)], index=self.days)
        self.chips, self.chips_chg = take(w), take(w - w.shift(4))

    def load_insider(self):
        d = self.insider_raw = remote(INSIDER, "insider.json", INSIDER_LOCAL)
        self.insider = None
        if not d:
            return
        # 距離上次申報賣出過了幾天（不含當天）；資料起點以前的查不到，所以條件要從「起點＋門檻天數」才算數（lag）
        last = pd.DataFrame(np.nan, index=self.days, columns=self.codes)
        for r in sorted((r for r in d["rows"] if r.get("sale") and r["c"] in self.shares.index), key=lambda r: r["d"]):
            i = bisect.bisect_left(self.days, r["d"])
            if i < len(self.days):
                last.iloc[i, self.codes.index(r["c"])] = date.fromisoformat(r["d"]).toordinal()
        today = np.array([date.fromisoformat(d).toordinal() for d in self.days])[:, None]
        since = min(r["d"] for r in d["rows"])
        self.insider = (today - last.ffill() - 1).fillna(9999)
        self.insider = self.insider[self.insider.index >= since]


def streak(f):
    """連續買超幾天。前 20 天還數不完，不算有資料。"""
    pos = (f > 0).to_numpy()
    out, run = np.zeros(pos.shape), np.zeros(pos.shape[1])
    for i, row in enumerate(pos):
        run = (run + 1) * row
        out[i] = run
    return pd.DataFrame(out, index=f.index, columns=f.columns).iloc[19:]


def features(x):
    """{條件代號: 數值表}，單位和 CONDS 的門檻相同。沒有資料的日子不放進索引；有資料但缺值的股票留 NaN。"""
    known = lambda f: f[f.notna().any(axis=1)]                       # noqa: E731
    rank = lambda f: f.where(x.liquid.reindex(f.index)).rank(axis=1, pct=True) * 100       # 只跟夠流動的股票排名   # noqa: E731
    roll = lambda f: known(f.rolling(20, min_periods=20).sum())      # noqa: E731
    out = {**x.buyback, "etf": x.etfs, "etfUp": known(x.etf_net) / x.shares * 100, "etfMore": known(x.etf_more),
           "tr5": known(x.trust_pct), "trUp": roll(x.trust), "frUp": roll(x.foreign), "tr3": streak(x.trust), "fr3": streak(x.foreign),
           "ma60": known(x.ma60) * 100, "strong": 100 - rank(known(x.ret60)), "high": -known(x.high60) * 100, "dip": -known(x.ret20) * 100,
           "cap": x.cap, "liquid": x.value / 1e8}
    if x.chips_chg is not None:
        out["big"] = known(x.chips_chg)
    out["calm"] = rank(known(x.vol60))
    etfs = x.etfs[x.etfs.index >= x.etfs.index[20]]
    out["notCrowded"] = etfs.where(out["calm"].reindex(etfs.index) > 70, 0)          # 波動不高的當成 0 檔，一定不擁擠
    if x.insider is not None:
        out["noInsider"] = x.insider
    if x.disposal is not None:
        out["disp"] = x.disposal
    out.update(x.revenue)
    return {k: f.round(9) for k, f in out.items()}                   # 去掉浮點誤差，剛好等於門檻的才不會忽上忽下


def levels(feats, day, codes):
    """每個條件一個字串，第 i 個字元是第 i 檔股票的級數。那天沒有資料的條件一律給「不符合」（網頁再用 from 擋掉）。"""
    out = []
    for c in CONDS:
        f = feats.get(c.id)
        v = f.loc[day].reindex(codes) if f is not None and day in f.index else np.full(len(codes), np.nan)
        out.append(encode(quantize(c, v)))
    return out


def matcher(sc):
    """'revAcc:5,rev6:10' → 函式 (feats, 日期) → 每檔股票是否全部符合。"""
    sel = [(c, level(c, float(v) if v else None)) for cid, _, v in (p.partition(":") for p in sc.split(",")) for c in CONDS if c.id == cid]
    return lambda feats, day: np.logical_and.reduce([passes(c, quantize(c, feats[c.id].loc[day]), j) for c, j in sel])


def default_mask(q):
    """一檔股票各條件的級數字串 → 用預設門檻符合哪些（第 i 個位元＝第 i 個條件）；個股頁用。"""
    return sum(1 << i for i, (c, k) in enumerate(zip(CONDS, decode(q))) if passes(c, k, level(c)))


# ── 輸出 ────────────────────────────────────────────────────
ROW_COLS = ["code", "name", "mkt", "q", "close", "ret20", "high60", "value", "cap", "etfs", "etfNet",
            "trustPct", "trust20", "foreign20", "big", "bigChg", "bb", "disp"]
#  q 各條件的級數（一個條件一個字元）；ret20/high60 %；value 日均成交（億）；cap 億；etfNet 近 20 日張；trust20/foreign20 佔股本 %；bb [目的, 期滿日, 預定佔股本%]；disp 處置最後一天


def today_rows(x, feats):
    d, inst = x.last, dict(load_inst()[-1:])
    codes = [c for c in x.codes if x.liquid.loc[d, c]]
    close = official(d, inst.get(d) or {})
    q = ["".join(t) for t in zip(*levels(feats, d, codes))]
    num = lambda v, n: None if v is None or not np.isfinite(v) else round(float(v), n)     # noqa: E731
    at = lambda f, c: f.loc[d, c] if f is not None and d in f.index else None              # noqa: E731
    t20, f20 = x.trust.tail(20).sum(), x.foreign.tail(20).sum()
    return [[c, x.uni[c]["name"], int(x.uni[c]["market"] != "上市"), k, close.get(c) or num(x.close.loc[d, c], 2),
             num(at(x.ret20, c) * 100, 1), num(at(x.high60, c) * 100, 1), num(at(x.value, c) / 1e8, 2), num(at(x.cap, c), 0),
             int(at(x.etfs, c) or 0), num((at(x.etf_net, c) or 0) / 1000, 0), num(at(x.trust_pct, c), 1), num(t20[c], 2), num(f20[c], 2),
             num(at(x.chips, c), 1), num(at(x.chips_chg, c), 1), x.bb_now.get(c), x.disposal_now.get(c)] for c, k in zip(codes, q)]


def sample_days(days):
    """每週最後一個交易日（最後一週還沒結束也算進來沒關係：報酬還沒出來的會被略過）。"""
    out = [a for a, b in zip(days, days[1:]) if date.fromisoformat(a).isocalendar()[:2] != date.fromisoformat(b).isocalendar()[:2]]
    return [d for d in out if d >= SAMPLE_START]


def build_history(x, feats):
    """每週一列：[日期, 大盤報酬, 各條件的級數字串, 各股報酬]；報酬單位 0.1%，從隔一個交易日收盤買進起算。"""
    px, idx = x.close.to_numpy(), x.twii.to_numpy()
    rows = []
    for d in sample_days(x.days):
        i = x.days.index(d) + 1
        if i + HORIZONS[0] >= len(x.days):
            continue
        ok = x.liquid.loc[d].to_numpy() & (px[i] / px[i - 1] - 1 < screener_live.LOCK)      # 買進那天鎖漲停的買不到，算進去會虛高
        codes = [c for c, k in zip(x.codes, ok) if k]
        r, w = [], []
        for h in HORIZONS:
            if i + h < len(x.days):
                f = np.round((px[i + h] / px[i] - 1) * 1000)[ok]
                r.append([None if not np.isfinite(v) else int(v) for v in f])
                b = (idx[i + h] / idx[i] - 1) * 1000
                w.append(int(round(b)) if np.isfinite(b) else None)
            else:
                r.append(None)
                w.append(None)
        rows.append([d, w, levels(feats, d, codes), r])
    return rows


def dump_history(rows):
    head = json.dumps({"horizons": HORIZONS, "ver": VER})[:-1]
    body = ",\n".join(json.dumps(r, separators=(",", ":")) for r in rows)
    return f'{head}, "rows": [\n{body}\n]}}\n'


def first_day(meta, j):
    """這個條件用第 j 級門檻時，從哪一天起才有資料。"""
    if not meta["from"] or not meta.get("lag"):
        return meta["from"]
    return (date.fromisoformat(meta["from"]) + timedelta(days=meta["steps"][j])).isoformat()


def score(rows, sel, first="", h=1):
    """sel＝[(第幾個條件, 第幾級門檻), …] 的歷史成績（和網頁 app.js 的 scScore 同一套算法，測試會互相核對）。

    回傳 (週數, 平均檔數, 平均報酬, 比同一天全部股票多, 比大盤多, t, 前半段, 後半段)，單位 %。
    t 用 Newey-West：相鄰幾週的持有期間重疊，不是獨立樣本。
    """
    ex, own, mk, n = [], [], [], []
    for d, w, q, r in rows:
        if d < first or r[h] is None:
            continue
        v = np.array([np.nan if a is None else a for a in r[h]], float)
        pick = np.logical_and.reduce([passes(CONDS[i], decode(q[i]), j) for i, j in sel])
        if not np.isfinite(v[pick]).any():
            continue
        own.append(np.nanmean(v[pick]))
        ex.append(own[-1] - np.nanmean(v))
        mk.append(own[-1] - w[h] if w[h] is not None else np.nan)
        n.append(int(pick.sum()))
    k = len(ex)
    if not k:
        return (0, 0) + (None,) * 6
    e = np.array(ex)
    u = e - e.mean()
    lag = min(HORIZONS[h] // 5, k - 1)
    var = (u @ u + 2 * sum((1 - j / (lag + 1)) * (u[j:] @ u[:-j]) for j in range(1, lag + 1))) / k
    t = e.mean() / np.sqrt(var / k) if k > 2 and var > 0 else None
    half = [e[:k // 2].mean() / 10 if k > 1 else None, e[k // 2:].mean() / 10]
    return k, np.mean(n), np.mean(own) / 10, e.mean() / 10, np.nanmean(mk) / 10, t, *half


def main(argv=None):
    ap = argparse.ArgumentParser(description="選股條件")
    ap.add_argument("--history", action="store_true", help="強制重算歷史樣本")
    ap.add_argument("--report", action="store_true", help="印每個條件單獨的歷史成績")
    ap.add_argument("--if-changed", action="store_true", help="上游輸入無變動時直接略過（排程用）")
    ap.add_argument("--with-stock-pages", action="store_true", help="同行程接著產生個股頁（免寫 248 MB pickle）")
    a = ap.parse_args(argv)
    warnings.filterwarnings("ignore", category=RuntimeWarning)       # 全空的列取平均
    try:
        revenue.refresh()
        disposal.refresh()
        fp = input_fingerprint()
        if_changed = a.if_changed or os.environ.get("ETF_IF_CHANGED") == "1"
        sc_skip = (if_changed and not a.history and not a.report
                   and os.path.exists(OUT) and os.path.exists(HISTORY)
                   and (bb._jload(FP_FILE) or {}).get("fp") == fp)
        sp_mod = None
        sp_skip = not a.with_stock_pages
        if a.with_stock_pages:
            import stock_pages as sp_mod
            sp_fp = sp_mod._page_fingerprint()
            sp_skip = (if_changed and os.path.exists(os.path.join(sp_mod.FOLDER, "index.json"))
                       and os.path.exists(os.path.join(sp_mod.FOLDER, "99.json"))
                       and (bb._jload(sp_mod.FP_FILE) or {}).get("fp") == sp_fp)
        if sc_skip and sp_skip:
            print("選股：上游資料無變動，略過重算")
            if a.with_stock_pages:
                print("個股頁：上游資料無變動，略過重算")
            return 0
        x = Data()
    except (RuntimeError, IndexError, FileNotFoundError) as e:
        print(f"選股資料更新失敗，保留上一份：{type(e).__name__} {e}")
        return 1
    feats = features(x)
    if sc_skip:
        print("選股：上游資料無變動，略過重算")
    else:
        old = bb._jload(HISTORY) or {}
        need = [d for d in sample_days(x.days) if x.days.index(d) + 1 + HORIZONS[0] < len(x.days)]
        stale = old.get("ver") != VER or not old.get("rows") or old["rows"][-1][0] < need[-1]
        rows = old.get("rows")
        if stale or a.history:
            rows = build_history(x, feats)
            bb._write(HISTORY, dump_history(rows))
        meta = [{**{k: v for k, v in c._asdict().items() if k != "default"}, "def": level(c),
                 "from": str(feats[c.id].index[0]) if c.id in feats else None} for c in CONDS]
        for m in meta:
            if m["id"] == "noInsider":
                m["lag"] = 1
        out = {"date": x.last, "ver": VER, "conds": meta, "cols": ROW_COLS, "rows": today_rows(x, feats)}
        sets = (bb._jload("screener_longtest.json") or {"sets": []})["sets"]
        if x.revenue and x.disposal is not None:                         # 「長期驗證過的組合」上線後的成績；資料不齊就不列，網頁只顯示回測
            out["live"] = screener_live.build(x, feats, sets, matcher, disposal.load()["rows"])
        changed = bb._write(OUT, json.dumps(out, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
        os.makedirs(CACHE, exist_ok=True)
        bb._write(FP_FILE, json.dumps({"fp": fp, "date": x.last}))
        print(f"選股：{x.last}，{len(out['rows'])} 檔，{sum(c['from'] is not None for c in meta)} 個條件"
              f"（{'已更新' if changed else '無變動'}）；歷史樣本 {len(rows)} 週，到 {rows[-1][0]}{'，已重算' if stale or a.history else ''}")
        if a.report:
            print(f"{'條件':<16}今天  起算日      週數 平均檔數  20日報酬  比全部股票  比大盤   t   前半／後半")
            for i, (c, m) in enumerate(zip(CONDS, meta)):
                if m["from"]:
                    j = level(c)
                    k, n, own, ex, mk, t, a1, b1 = score(rows, [(i, j)], first_day(m, j))
                    now = sum(bool(passes(c, decode(r[3])[i], j)) for r in out["rows"])
                    print(f"{text(c, j):<16}{now:>4}  {first_day(m, j)} {k:>4} {n:>6.0f} "
                          + (f"{own:>+8.1f} {ex:>+9.2f} {mk:>+8.1f} {t or 0:>+6.1f} {a1 or 0:>+6.1f} {b1:>+6.1f}" if k else ""))
    if a.with_stock_pages:
        if sp_skip:
            print("個股頁：上游資料無變動，略過重算")
        else:
            rc = sp_mod.run_with(x, feats, if_changed=False)
            if rc:
                return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
