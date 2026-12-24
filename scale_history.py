# -*- coding: utf-8 -*-
"""
scale_history.py
----------------
每檔 ETF 的「每日收盤價＋基金規模」歷史 → scale_history/<代號>.json，
供網頁點「基金規模／市值」時畫近一年走勢圖（app.js 的 openScaleModal）。

一列一天：[日期, 收盤價, 單位數(張), 規模(億), 來源]
  來源 0＝投信每日公布（snapshots/、data_*.json）
      1＝估計值：集保每週單位數 × 當日收盤價，或 snapshots 裡標 estimated 的日子
  沒有的欄位是 null（只有股價的日子，後三欄都是 null）。

資料來源
  股價  tw_prices（證交所官方收盤，price_cache/）。未還原配息。
  規模  snapshots/<日>.json 的 meta（與網頁歷史日期同一份），再用 data_*.json 補最新一天。
  本專案 2026-04-21 才開始每日存檔（各檔更晚），更早的用集保結算所「股權分散表」：
        每週最後一個營業日的集保庫存股數＝流通在外單位數，只能回查一年。
        交割落後 1～2 天，平常與投信公布差 <0.1%，大量申購的那週差到 1～6%。
        規模用收盤價乘（不是淨值），多一個折溢價的誤差。所以一律標成估計。

每天跑（run_update.ps1，export_snapshots.py 之後）：只補最近缺的股價、重新合併規模；
內容沒變的檔不改寫。集保只在 --backfill 時連線，結果存在同一個檔裡，不必再抓。

用法
  python scale_history.py                       # 每日更新
  python scale_history.py --backfill            # 一次性／新接的 ETF：補一年股價與集保週資料
  python scale_history.py --backfill 00425A     # 只補指定幾檔
"""

import glob
import json
import logging
import os
import re
import statistics
import sys
import time
from datetime import date, timedelta

import etf_registry
import tw_calendar
import tw_prices

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(ROOT, "scale_history")

OFFICIAL, ESTIMATED = 0, 1
BACKFILL_DAYS = 366       # 集保只留一年
RECENT_DAYS = 10          # 每日更新時回頭檢查最近幾個交易日的股價有沒有漏
TDCC_NEAR_DAYS = 3        # 集保那天前後幾天內已有投信數字就不用集保的

TDCC_URL = "https://www.tdcc.com.tw/portal/zh/smWeb/qryStock"
TDCC_PAUSE = 0.6


# ── 檔案 ────────────────────────────────────────────────────────────────────

def load_rows(code):
    """{日期: [收盤價, 張, 億, 來源]}；沒有檔案 → {}"""
    try:
        with open(os.path.join(OUT_DIR, f"{code}.json"), encoding="utf-8") as f:
            return {r[0]: r[1:] for r in json.load(f)["rows"]}
    except FileNotFoundError:
        return {}


def dump(code, rows):
    """一列一天，每天只會多一行（git diff 小）。"""
    body = ",\n".join(json.dumps([d, *rows[d]], ensure_ascii=False) for d in sorted(rows))
    return f'{{"code": "{code}", "rows": [\n{body}\n]}}\n'


def save(code, rows):
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{code}.json")
    text = dump(code, rows)
    if os.path.exists(path) and open(path, encoding="utf-8").read() == text:
        return False
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return True


# ── 合併（純運算，tests/test_scale_history.py）─────────────────────────────

def drop_bad(official, rows):
    """剔掉快照裡明顯錯的規模，畫出來會變成假的暴跌暴漲。實際遇過：
      * 日期落在休市日（群益、台新 2026-05-01、06-21）
      * 單位數抓成「每一申購基數」（00987A 2026-04-23、06-22～07-09 只有 500 張）
        → 規模÷單位數和收盤價對不上；規模也跟著錯的那幾天，則和前後比差 5 倍以上
      * 單日突變、下一筆又回來（00988A 2026-04-21 少 39%）
    最後一筆沒有「下一筆」可比，真的大量申贖不會被誤刪。"""
    good = {}
    for d, v in official.items():
        price = rows[d][0] if d in rows else None
        if tw_calendar.is_trading_day(date.fromisoformat(d)) and \
                (not price or 0.8 < v[1] * 1e5 / v[0] / price < 1.25):
            good[d] = v
    units = {d: r[1] for d, r in rows.items() if r[3] == ESTIMATED and d not in official}
    units.update({d: v[0] for d, v in good.items()})
    days = sorted(units)
    for i, d in enumerate(days):
        around = [units[x] for x in days[max(0, i - 10):i] + days[i + 1:i + 11]]
        if d not in good or not around:
            continue
        u, before, after = units[d], units[days[i - 1]] if i else None, units[days[i + 1]] if i + 1 < len(days) else None
        far = not 0.2 < u / statistics.median(around) < 5
        spike = before and after and abs(before / after - 1) < 0.1 and min(abs(u / before - 1), abs(u / after - 1)) > 0.25
        if far or spike:
            del good[d]
    return good


def merge_prices(rows, prices):
    """prices: {日期: 收盤價}"""
    for d, p in prices.items():
        if p:
            rows.setdefault(d, [None, None, None, None])[0] = p
    return rows


def merge_official(rows, official):
    """official: {日期: (張, 億, 是否估計)}。投信數字蓋掉同一天與前後 TDCC_NEAR_DAYS 天的集保估計。"""
    for d, (units, cap, est) in official.items():
        if units and cap:
            rows.setdefault(d, [None, None, None, None])[1:] = [units, cap, ESTIMATED if est else OFFICIAL]
    for d in list(rows):
        if d not in official and rows[d][3] == ESTIMATED and near(d, official):
            rows[d][1:] = [None, None, None]
            if rows[d][0] is None:
                del rows[d]
    return rows


def near(d, days, span=TDCC_NEAR_DAYS):
    d0 = date.fromisoformat(d)
    return any((d0 + timedelta(i)).isoformat() in days for i in range(-span, span + 1))


def merge_tdcc(rows, tdcc):
    """tdcc: {日期: 張}。規模＝張 × 當天（沒有就最近一個交易日）收盤價；沒有股價（還沒掛牌）就不收。"""
    priced = sorted(d for d in rows if rows[d][0])
    for d, units in tdcc.items():
        if units and (rows.get(d) or [None] * 4)[3] != OFFICIAL:
            before = [p for p in priced if p <= d]
            if before and (date.fromisoformat(d) - date.fromisoformat(before[-1])).days <= 7:
                cap = round(units * 1000 * rows[before[-1]][0] / 1e8, 2)
                rows.setdefault(d, [None, None, None, None])[1:] = [units, cap, ESTIMATED]
    return rows


# ── 來源 ────────────────────────────────────────────────────────────────────

def official_scale():
    """{代號: {持股日: (張, 億, 是否估計)}}"""
    out = {}

    def add(code, meta):
        d, units, cap = meta.get("dataDate"), meta.get("totalShares"), meta.get("totalMarketCap")
        if d and units and cap:
            out.setdefault(code, {})[d] = (units, cap, bool(meta.get("estimated")))

    for path in sorted(glob.glob(os.path.join(ROOT, "snapshots", "????-??-??.json"))):
        with open(path, encoding="utf-8") as f:
            for code, block in json.load(f).items():
                add(code, block.get("meta") or {})
    for path in glob.glob(os.path.join(ROOT, "data_00*A.json")):
        with open(path, encoding="utf-8") as f:
            add(os.path.basename(path)[5:-5], json.load(f).get("meta") or {})
    return out


def trading_days(start, end):
    d = start
    while d <= end:
        if tw_calendar.is_trading_day(d):
            yield d.isoformat()
        d += timedelta(1)


class Tdcc:
    """集保結算所「集保戶股權分散表查詢」（每次送出都要帶上一頁給的 token）。"""

    def __init__(self):
        import requests
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "Mozilla/5.0"
        self._open()

    def _open(self):
        self.html = self._ok(self.s.get(TDCC_URL, timeout=30))
        self.dates = re.findall(r'<option value="(\d{8})"', self.html)   # 新 → 舊，約 51 週
        if not self.dates:
            raise RuntimeError("集保查詢頁沒有日期選項（改版？）")

    @staticmethod
    def _ok(r):
        r.raise_for_status()
        return r.text

    def units(self, code, ymd):
        """該週集保庫存（張）；查無資料（還沒掛牌）→ None；頁面不對 → 例外"""
        for attempt in range(3):
            try:
                time.sleep(TDCC_PAUSE)
                token = re.search(r'name="SYNCHRONIZER_TOKEN" value="([^"]+)"', self.html).group(1)
                self.html = self._ok(self.s.post(TDCC_URL, timeout=30, data={
                    "SYNCHRONIZER_TOKEN": token, "SYNCHRONIZER_URI": "/portal/zh/smWeb/qryStock",
                    "method": "submit", "firDate": self.dates[0], "scaDate": ymd,
                    "sqlMethod": "StockNo", "stockNo": code, "stockName": ""}))
                got = parse_tdcc(self.html)
                if got is not False:
                    return got
                raise RuntimeError("看不懂回傳的頁面")
            except Exception as e:
                if attempt == 2:
                    raise RuntimeError(f"集保 {code} {ymd}：{e}") from e
                time.sleep(5)
                self._open()


def parse_tdcc(html):
    """合計股數 → 張；查無資料 → None；兩者都不是 → False"""
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    m = re.search(r"合 ?計 ([\d,]+) ([\d,]+) 100", text)
    if m:
        return round(int(m.group(2).replace(",", "")) / 1000)
    return None if "查無" in text else False


def tdcc_needed(ymd_list, official):
    """要向集保查的週（新 → 舊）：附近沒有投信數字的才查。"""
    days = [f"{y[:4]}-{y[4:6]}-{y[6:]}" for y in ymd_list]
    return [d for d in days if not near(d, official)]


# ── 主流程 ──────────────────────────────────────────────────────────────────

def main(argv):
    codes = etf_registry.codes()
    backfill = "--backfill" in argv
    picked = [a for a in argv if not a.startswith("--")]
    if unknown := set(picked) - set(codes):
        log.error(f"etfs.json 沒有：{sorted(unknown)}")
        return 1
    if picked:
        codes = [c for c in codes if c in picked]

    official = official_scale()
    data = {c: load_rows(c) for c in codes}

    # 股價：每天只看最近 RECENT_DAYS 個交易日裡「有任何一檔缺」的日子（closes_for 有快取，不會重抓）
    today = date.today()
    days = list(trading_days(today - timedelta(BACKFILL_DAYS), today))
    if not backfill:
        days = days[-RECENT_DAYS:]
    for d in days:
        if backfill or any(d not in rows or rows[d][0] is None for rows in data.values()):
            closes = tw_prices.closes_for(d)
            for c, rows in data.items():
                merge_prices(rows, {d: closes.get(c)})

    good = {c: drop_bad(official.get(c, {}), rows) for c, rows in data.items()}

    failed = []
    if backfill:
        tdcc = Tdcc()
        for c in codes:
            got = {}
            try:
                for d in tdcc_needed(tdcc.dates, good[c]):
                    units = tdcc.units(c, d.replace("-", ""))
                    if units is None:
                        break          # 由新到舊查，查無＝那時還沒掛牌
                    got[d] = units
            except RuntimeError as e:
                log.error(e)
                failed.append(c)
            merge_tdcc(data[c], got)
            good[c] = drop_bad(official.get(c, {}), data[c])   # 有集保的數字可比，再檢查一次
            log.info(f"{c} 集保補 {len(got)} 週")

    changed = 0
    for c, rows in data.items():
        bad = set(official.get(c, {})) - set(good[c])
        for d in bad & set(rows):
            if rows[d][3] == OFFICIAL:      # 之前存進來的錯誤數字
                rows[d][1:] = [None, None, None]
                if rows[d][0] is None:
                    del rows[d]
        if bad:
            log.info(f"{c} 略過 {len(bad)} 筆異常規模：{sorted(bad)}")
        merge_official(rows, good[c])
        if rows:
            changed += save(c, rows)
    log.info(f"scale_history：{len(codes)} 檔，改寫 {changed} 檔")
    return 1 if failed else 0


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.exit(main(sys.argv[1:]))
