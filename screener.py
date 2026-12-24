# -*- coding: utf-8 -*-
"""
screener.py — 網頁「選股」分頁：全市場每檔股票符合哪些條件，以及每個條件過去的成績。

    python screener.py                 # 更新 screener.json；每週的新樣本進來時才重算 screener_history.json
    python screener.py --history       # 強制重算歷史樣本
    python screener.py --report        # 印每個條件單獨的歷史成績

做法
  每個條件都算成「日期 × 股票」的真假表，今天的清單和歷史成績用同一張表，定義只有一份（CONDS）。
  歷史樣本＝每週最後一個交易日。網頁勾選任意組合時，就在瀏覽器裡用這些樣本算「過去照這樣選會怎樣」。

不偷看未來
  條件只用當天晚上已經公布的資料，報酬從「隔一個交易日收盤」買進算起。
  海外型主動 ETF 的持股晚一天公布 → 往後挪一天；集保大戶資料週五結算、週六公布 → 下週才算數。

範圍與限制
  只列近 20 日平均成交值 1 千萬元以上的上市櫃普通股；今天已下市的公司不在名單裡，歷史成績會略偏樂觀。
  報酬是還原股價，未扣交易成本（來回約 0.585%）。

資料：price_cache/trust_hold/（還原股價、投信估計持股，trust_holding_rank.py 產生）、institutional/、snapshots/、
      buyback_history.json，以及另外兩個專案的網站資料（大戶籌碼、大股東申報；抓不到就用上一份）。
"""
import argparse
import bisect
import glob
import json
import os
import sys
import warnings
from datetime import date, timedelta

import numpy as np
import pandas as pd
import requests

import buyback as bb
import etf_registry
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
TWSE_INFO = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TPEX_INFO = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
MIN_VALUE = 1e7                 # 近 20 日平均成交值（元）
HORIZONS = (5, 20, 60)
SAMPLE_START = "2025-10-20"     # 股價快取從 2025-07 開始，季線要 60 天

# (代號, 分組, 名稱, 說明)。順序＝網頁順序，也是 mask 的位元順序；改名稱沒關係，改定義或順序要重跑 --history
CONDS = [
    ("bb", "庫藏股", "正在實施庫藏股", "董事會已決議、買回期間還沒結束"),
    ("bbCancel", "庫藏股", "買回後註銷", "目的是註銷，股本會變小"),
    ("bbBig", "庫藏股", "預定買回 ≥ 股本 1%", "正在實施，而且規模夠大"),
    ("etf", "主動 ETF", "有主動 ETF 持有", "至少 1 檔"),
    ("etf3", "主動 ETF", "3 檔以上持有", ""),
    ("etfUp", "主動 ETF", "近 20 日淨加碼", "全部主動 ETF 合計增加超過股本 0.1%"),
    ("etfMore", "主動 ETF", "持有檔數增加", "比 20 個交易日前多；新掛牌的 ETF 不算"),
    ("tr5", "法人", "投信持股 ≥ 5%", "券商估計的投信持股佔股本"),
    ("trUp", "法人", "投信近 20 日加碼", "合計買超超過股本 0.5%"),
    ("tr3", "法人", "投信連買 3 天", ""),
    ("frUp", "法人", "外資近 20 日買超", "合計超過股本 0.5%"),
    ("fr3", "法人", "外資連買 3 天", ""),
    ("big", "大戶", "千張大戶增加", "持股比例比 4 週前多 1 個百分點以上"),
    ("ma60", "股價", "站上季線", "收盤價高於 60 日均線"),
    ("strong", "股價", "近 60 日漲幅前 30%", ""),
    ("high", "股價", "離 60 日高點 10% 內", ""),
    ("dip", "股價", "近 20 日跌超過 10%", ""),
    ("calm", "股價", "波動較低的一半", "近 60 日每日漲跌幅的標準差"),
    ("cap", "規模", "市值 ≥ 100 億", ""),
    ("liquid", "規模", "日均成交 ≥ 1 億", "近 20 日平均成交值"),
    ("notCrowded", "避開風險", "不是擁擠股", "排除 6 檔以上主動 ETF 持有、且波動在前 30% 的股票"),
    ("noInsider", "避開風險", "近 30 天無大股東申報賣出", "董監、經理人、大股東申報轉讓；贈與和信託不算"),
]


# ── 讀資料 ──────────────────────────────────────────────────
def remote(url, name):
    """另外兩個專案的 data.js；抓不到就用上一份快取，都沒有回 None（對應條件就不列出）。"""
    path = os.path.join(CACHE, name)
    try:
        r = requests.get(url, timeout=60)
        r.raise_for_status()
        r.encoding = "utf-8"
        t = r.text
        d = json.loads(t[t.index("{"):t.rindex("}") + 1])
        os.makedirs(CACHE, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        return d
    except (requests.RequestException, ValueError) as e:
        print(f"  {name} 抓取失敗（{type(e).__name__}），用上一份")
        return bb._jload(path)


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
        self.etf_more = (old > prev).where(pd.Series(range(len(days)), index=days) >= 20)
        n = pd.Series(net).unstack().reindex(index=days, columns=self.codes).fillna(0)
        self.etf_daily = self.rebase(n)                                               # 每日增減股數
        self.etf_net = self.etf_daily.rolling(20, min_periods=20).sum()

    def load_buyback(self):
        rows = [p for p in bb.load_history() if p["code"] in self.shares.index and p["end"] >= self.days[0]]
        self.buyback = {k: pd.DataFrame(False, index=self.days, columns=self.codes) for k in ("bb", "bbCancel", "bbBig")}
        self.bb_now = {}
        for p in rows:
            i, j = bisect.bisect_left(self.days, p["board"]), bisect.bisect_right(self.days, p["end"])
            plan = p["shares"] / self.shares[p["code"]] * 100
            k = self.codes.index(p["code"])
            for name, ok in (("bb", True), ("bbCancel", p["purpose"] == 3), ("bbBig", plan >= 1)):
                if ok:
                    self.buyback[name].iloc[i:j, k] = True
            if p["board"] <= self.last <= p["end"]:
                if p["done"]:                                        # 提前買完的，今天的清單不該再列
                    if not any(q["code"] == p["code"] and not q["done"] and q["board"] <= self.last <= q["end"] for q in rows):
                        for name in self.buyback:
                            self.buyback[name].iloc[-1, k] = False
                else:
                    self.bb_now[p["code"]] = [p["purpose"], p["end"], round(plan, 2)]

    def load_chips(self):
        d = self.chips_raw = remote(CHIPS, "chips.json")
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
        d = self.insider_raw = remote(INSIDER, "insider.json")
        self.insider = None
        if not d:
            return
        self.insider = pd.DataFrame(0.0, index=self.days, columns=self.codes)
        rows = [r for r in d["rows"] if r.get("sale") and r["c"] in self.shares.index]
        for r in rows:
            i = bisect.bisect_left(self.days, r["d"])
            j = bisect.bisect_right(self.days, (date.fromisoformat(r["d"]) + timedelta(days=30)).isoformat())
            self.insider.iloc[i:j, self.codes.index(r["c"])] = 1
        since = (date.fromisoformat(min(r["d"] for r in d["rows"])) + timedelta(days=30)).isoformat()
        self.insider = self.insider[self.insider.index >= since]


def conditions(x):
    """{代號: 真假表}。沒有資料的日子不放進索引；有資料但缺值的股票算不符合。"""
    liq = lambda f: f.where(x.liquid.reindex(f.index))               # 排名只跟夠流動的股票比   # noqa: E731
    top = lambda f, q: liq(f).rank(axis=1, pct=True) > q             # noqa: E731
    known = lambda f: f[f.notna().any(axis=1)]                       # noqa: E731
    roll = lambda f, n: f.rolling(n, min_periods=n).sum()            # noqa: E731
    out = {**x.buyback}
    out["etf"], out["etf3"] = x.etfs >= 1, x.etfs >= 3
    out["etfUp"] = known(x.etf_net) / x.shares * 100 >= .1
    out["etfMore"] = known(x.etf_more).fillna(0).astype(bool)
    out["tr5"] = known(x.trust_pct) >= 5
    out["trUp"], out["frUp"] = known(roll(x.trust, 20)) >= .5, known(roll(x.foreign, 20)) >= .5
    out["tr3"], out["fr3"] = (known(roll((f > 0).astype(float), 3)) == 3 for f in (x.trust, x.foreign))
    if x.chips_chg is not None:
        out["big"] = known(x.chips_chg) >= 1
    out["ma60"], out["high"] = known(x.ma60) > 0, known(x.high60) >= -.1
    out["strong"], out["dip"] = top(known(x.ret60), .7), known(x.ret20) <= -.1
    vol = known(x.vol60)
    out["calm"] = liq(vol).rank(axis=1, pct=True) <= .5
    out["cap"], out["liquid"] = x.cap >= 100, x.value >= 1e8
    etfs = x.etfs[x.etfs.index >= x.etfs.index[20]]
    out["notCrowded"] = ~((etfs >= 6) & top(vol, .7).reindex(etfs.index))
    if x.insider is not None:
        out["noInsider"] = x.insider == 0
    return out


def mask(conds, day, codes):
    """每檔股票的條件位元。那天沒有資料的條件位元為 0（網頁用 from 擋掉）。"""
    m = np.zeros(len(codes), dtype=np.int64)
    for i, (cid, *_) in enumerate(CONDS):
        f = conds.get(cid)
        if f is not None and day in f.index:
            m |= f.loc[day].reindex(codes).fillna(False).to_numpy(bool).astype(np.int64) << i
    return m


# ── 輸出 ────────────────────────────────────────────────────
ROW_COLS = ["code", "name", "mkt", "mask", "close", "ret20", "high60", "value", "cap", "etfs", "etfNet",
            "trustPct", "trust20", "foreign20", "big", "bigChg", "bb"]
#  ret20/high60 %；value 日均成交（億）；cap 億；etfNet 近 20 日張；trust20/foreign20 佔股本 %；bb [目的, 期滿日, 預定佔股本%]


def today_rows(x, conds):
    d, inst = x.last, dict(load_inst()[-1:])
    codes = [c for c in x.codes if x.liquid.loc[d, c]]
    close = official(d, inst.get(d) or {})
    m = mask(conds, d, codes)
    num = lambda v, n: None if v is None or not np.isfinite(v) else round(float(v), n)     # noqa: E731
    at = lambda f, c: f.loc[d, c] if f is not None and d in f.index else None              # noqa: E731
    t20, f20 = x.trust.tail(20).sum(), x.foreign.tail(20).sum()
    return [[c, x.uni[c]["name"], int(x.uni[c]["market"] != "上市"), int(k), close.get(c) or num(x.close.loc[d, c], 2),
             num(at(x.ret20, c) * 100, 1), num(at(x.high60, c) * 100, 1), num(at(x.value, c) / 1e8, 2), num(at(x.cap, c), 0),
             int(at(x.etfs, c) or 0), num((at(x.etf_net, c) or 0) / 1000, 0), num(at(x.trust_pct, c), 1), num(t20[c], 2), num(f20[c], 2),
             num(at(x.chips, c), 1), num(at(x.chips_chg, c), 1), x.bb_now.get(c)] for c, k in zip(codes, m)]


def sample_days(days):
    """每週最後一個交易日（最後一週還沒結束也算進來沒關係：報酬還沒出來的會被略過）。"""
    out = [a for a, b in zip(days, days[1:]) if date.fromisoformat(a).isocalendar()[:2] != date.fromisoformat(b).isocalendar()[:2]]
    return [d for d in out if d >= SAMPLE_START]


def build_history(x, conds):
    """每週一列：[日期, 大盤報酬, 條件位元, 各股報酬]；報酬單位 0.1%，從隔一個交易日收盤買進起算。"""
    px, idx = x.close.to_numpy(), x.twii.to_numpy()
    rows = []
    for d in sample_days(x.days):
        i = x.days.index(d) + 1
        if i + HORIZONS[0] >= len(x.days):
            continue
        ok = x.liquid.loc[d].to_numpy() & np.isfinite(px[i])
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
        rows.append([d, w, [int(v) for v in mask(conds, d, codes)], r])
    return rows


def dump_history(rows):
    head = json.dumps({"horizons": HORIZONS, "conds": [c[0] for c in CONDS]}, ensure_ascii=False)[:-1]
    body = ",\n".join(json.dumps(r, separators=(",", ":")) for r in rows)
    return f'{head}, "rows": [\n{body}\n]}}\n'


def score(rows, bits, first="", h=1):
    """勾選 bits 的歷史成績（和網頁 app.js 的 scScore 同一套算法，測試會互相核對）。

    回傳 (週數, 平均檔數, 平均報酬, 比同一天全部股票多, 比大盤多, t, 前半段, 後半段)，單位 %。
    t 用 Newey-West：相鄰幾週的持有期間重疊，不是獨立樣本。
    """
    ex, own, mk, n = [], [], [], []
    for d, w, m, r in rows:
        if d < first or r[h] is None:
            continue
        v = np.array([np.nan if a is None else a for a in r[h]], float)
        pick = (np.array(m) & bits) == bits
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
    a = ap.parse_args(argv)
    warnings.filterwarnings("ignore", category=RuntimeWarning)       # 全空的列取平均
    try:
        x = Data()
    except (RuntimeError, IndexError, FileNotFoundError) as e:
        print(f"選股資料更新失敗，保留上一份：{type(e).__name__} {e}")
        return 1
    conds = conditions(x)
    old = bb._jload(HISTORY) or {}
    need = [d for d in sample_days(x.days) if x.days.index(d) + 1 + HORIZONS[0] < len(x.days)]
    stale = [c[0] for c in CONDS] != old.get("conds") or not old.get("rows") or old["rows"][-1][0] < need[-1]
    rows = old.get("rows")
    if stale or a.history:
        rows = build_history(x, conds)
        bb._write(HISTORY, dump_history(rows))
    meta = [{"id": cid, "group": g, "label": lab, "hint": hint, "from": str(conds[cid].index[0]) if cid in conds else None}
            for cid, g, lab, hint in CONDS]
    out = {"date": x.last, "conds": meta, "cols": ROW_COLS, "rows": today_rows(x, conds)}
    changed = bb._write(OUT, json.dumps(out, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    print(f"選股：{x.last}，{len(out['rows'])} 檔，{sum(c['from'] is not None for c in meta)} 個條件"
          f"（{'已更新' if changed else '無變動'}）；歷史樣本 {len(rows)} 週，到 {rows[-1][0]}{'，已重算' if stale or a.history else ''}")
    if a.report:
        print(f"{'條件':<16}今天  起算日      週數 平均檔數  20日報酬  比全部股票  比大盤   t   前半／後半")
        for i, c in enumerate(meta):
            if c["from"]:
                k, n, own, ex, mk, t, a1, b1 = score(rows, 1 << i, c["from"])
                print(f"{c['label']:<16}{sum(r[3] >> i & 1 for r in out['rows']):>4}  {c['from']} {k:>4} {n:>6.0f} "
                      + (f"{own:>+8.1f} {ex:>+9.2f} {mk:>+8.1f} {t or 0:>+6.1f} {a1 or 0:>+6.1f} {b1:>+6.1f}" if k else ""))


if __name__ == "__main__":
    sys.exit(main())
