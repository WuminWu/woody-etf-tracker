"""
export_history.py
------------------
從 Google Sheets `holdings` 工作表讀取所有加減碼紀錄，
過濾出 diffShares != 0 的列，產出 history.json 供前端使用。

輸出格式（精簡為陣列，減少檔案大小）：
{
  "00981A": {
    "2330": [
      ["2026-05-11", -50000, -111750000.0],
      ["2026-05-08",  30000,   66900000.0]
    ],
    ...
  },
  ...
}

陣列順序：[日期, 加減碼股數, 加減碼金額]，依日期降序排列（最新在前）。

以本機持股檔校正（2026-12-28）：試算表的加減碼紀錄和每天實際持股對不上的情況有四種——
  ①清倉、砍到零星股數（權重 0.00%）沒有列（試算表只寫 todayWeight > 0 的列，快照／週報依賴這個語意，刻意不改）；
  ②整天沒寫進試算表；③同一筆變動兩天各記一次；④日期記晚一天。
網頁「加減碼紀錄」的淨加減、回推的期初持股因此算錯。現在每一對相鄰的持股檔（前一份, 當天]：
試算表在這段的加減碼合計 ≠ 持股檔的股數差，整段換成一筆「當天、持股檔差額」；一致的原樣保留。
  - 金額＝股數變動 × 當天收盤：台股 price_cache/{日期}.json（官方收盤）→ 同一天其他 ETF 列裡的同一檔股價
    → 這檔股票更早最近一筆股價（海外清倉多半落在這裡，約差一日漲跌）
  - 期貨等非個股代號（market_utils.is_stock_code）不動；早於第一份持股檔的紀錄沒得對照，原樣保留
"""

import glob
import json
import logging
import os
import re
from collections import defaultdict
from pathlib import Path

import stock_splits
from market_utils import is_stock_code

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

SHEET_ID = "1Wrz6y-DJSTM0oWMa0JRztryEiPwLB8QRU8HJYxHra00"
SHEET_TAB = "holdings"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
OUTPUT_FILE = "history.json"


def _get_service():
    # 憑證：環境變數，沒有就讀 google_sa.json（sheets_helper.credentials_json，手動執行也能用）
    from sheets_helper import get_service
    return get_service(SCOPES, "cannot export")


_HERE = os.path.dirname(os.path.abspath(__file__))


def _cached_close(date_str, code, _cache={}):
    """本機 price_cache 的台股官方收盤；沒有快取或沒有這檔回 None（不連網）。"""
    if date_str not in _cache:
        try:
            with open(os.path.join(_HERE, "price_cache", f"{date_str}.json"), encoding="utf-8") as f:
                _cache[date_str] = json.load(f)
        except (OSError, ValueError):
            _cache[date_str] = {}
    v = _cache[date_str].get(code)
    return float(v) if v else None


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _load_local(etf, holdings_dir, _cache={}):
    """本機持股檔 {日期: {代號: 股數}}（holdings/{etf}_holdings_{日期}.json）。"""
    key = (etf, holdings_dir)
    if key not in _cache:
        out = {}
        for f in glob.glob(os.path.join(holdings_dir, f"{etf}_holdings_*.json")):
            m = re.search(r"_holdings_(\d{4}-\d{2}-\d{2})\.json$", f)
            if not m:
                continue
            try:
                with open(f, encoding="utf-8") as fp:
                    out[m.group(1)] = {str(h.get("code")): int(str(h.get("shares") or 0).replace(",", "")) for h in json.load(fp)}
            except (OSError, ValueError):
                continue
        _cache[key] = out
    return _cache[key]


def split_adjusted_diff(code, date, shares, local):
    """配股／分割日：試算表的加減碼可能是拿未換算的前一日股數算的，改用本機持股檔重算。
    local＝該 ETF 的 {日期: {代號: 股數}}。回傳 (換算後前一日股數, 加減碼股數)；不用改回 None。"""
    if code not in stock_splits.SPLITS:
        return None
    prevs = [x for x in local if x < date]
    if not prevs:
        return None
    raw = local[max(prevs)].get(code, 0)
    if stock_splits.applied_ratio(code, max(prevs), date, raw, shares) == 1:
        return None
    prev = stock_splits.rebase(code, raw, max(prevs), date, shares)
    return prev, shares - prev


def reconcile_with_local(history, rows, holdings_dir=None, close_on=_cached_close):
    """用本機持股檔校正 history（{etf: {code: [[日期, 股數, 金額]]}}，就地修改）。
    rows＝已去表頭的 A:J 列（取股價用）。回傳校正的（股票, 日期區間）數。"""
    px_on = {}                                          # (date, code) -> 任一 ETF 當天記錄的股價
    px_hist = defaultdict(list)                         # code -> [(date, price)]
    etfs = set(history)
    for r in rows:
        r = r + [""] * (10 - len(r))
        d, etf, code = r[0], r[1], r[2]
        if not (d and etf and code):
            continue
        etfs.add(etf)
        p = _f(r[7])
        if p > 0:
            px_on.setdefault((d, code), p)
            px_hist[code].append((d, p))
    for v in px_hist.values():
        v.sort()

    def price(code, d):
        if " " not in code:
            c = close_on(d, code)
            if c:
                return c
        if (d, code) in px_on:
            return px_on[(d, code)]
        earlier = [p for (dd, p) in px_hist.get(code, []) if dd <= d]
        return earlier[-1] if earlier else 0.0

    fixed = 0
    for etf in sorted(etfs):
        local = _load_local(etf, holdings_dir or os.path.join(_HERE, "holdings"))
        dates = sorted(local)
        stocks = history.get(etf, {})
        for pd, d in zip(dates, dates[1:]):
            prev, cur = local[pd], local[d]
            recorded = {}
            for code, v in stocks.items():
                got = [r for r in v if pd < r[0] <= d]
                if got:
                    recorded[code] = got
            for code in sorted(set(prev) | set(cur) | set(recorded)):
                if not is_stock_code(code):
                    continue
                was = stock_splits.rebase(code, prev.get(code, 0), pd, d, cur.get(code, 0))
                ds = cur.get(code, 0) - was
                if sum(r[1] for r in recorded.get(code, ())) == ds:
                    continue
                keep = [r for r in stocks.get(code, []) if not pd < r[0] <= d]
                if ds:
                    keep.append([d, ds, round(ds * price(code, d), 2)])
                if keep:
                    stocks[code] = keep
                else:
                    stocks.pop(code, None)
                fixed += 1
        if stocks:
            history[etf] = stocks
    return fixed


def main():
    service = _get_service()
    if service is None:
        return

    log.info("Fetching holdings sheet...")
    try:
        # Cols: A=日期 B=ETF代號 C=股票代號 D=股票名稱 E=股數 F=今日比例 G=昨日比例 H=股價 I=加減碼股數 J=加減碼金額
        result = service.spreadsheets().values().get(
            spreadsheetId=SHEET_ID,
            range=f"{SHEET_TAB}!A:J",
        ).execute(num_retries=5)
        rows = result.get("values", [])
    except Exception as e:
        log.error(f"Failed to read sheet: {e}")
        return

    if not rows or len(rows) < 2:
        log.warning("No data rows found.")
        return

    # history[etf_code][stock_code] = list of [date, diffShares, diffAmount]
    history = defaultdict(lambda: defaultdict(list))
    skipped = 0
    kept = 0

    for row in rows[1:]:  # skip header
        # Sheets API 省略 row 尾端空值，補齊到 10 欄
        padded = row + [""] * (10 - len(row))
        if len(padded) < 4 or not padded[0] or not padded[1] or not padded[2]:
            skipped += 1
            continue
        date, etf, stock_code, _name, shares, _tw, _yw, price, diff_shares, diff_amount = padded[:10]
        try:
            ds = int(float(diff_shares)) if diff_shares not in ("", None) else 0
        except (ValueError, TypeError):
            ds = 0
        fixed = split_adjusted_diff(stock_code, date, int(_f(shares)),
                                    _load_local(etf, os.path.join(_HERE, "holdings")))
        if fixed:
            ds = fixed[1]
            diff_amount = ds * _f(price)
        if ds == 0:
            skipped += 1
            continue
        try:
            da = float(diff_amount) if diff_amount not in ("", None) else 0.0
        except (ValueError, TypeError):
            da = 0.0
        history[etf][stock_code].append([date, ds, round(da, 2)])
        kept += 1

    log.info(f"以本機持股檔校正 {reconcile_with_local(history, rows[1:])} 筆（清倉、漏寫、重複、日期偏移）")

    # 依日期降序排列（最新在前）
    for etf in history:
        for code in history[etf]:
            history[etf][code].sort(key=lambda r: r[0], reverse=True)

    # 轉成一般 dict
    out = {etf: dict(stocks) for etf, stocks in history.items()}

    Path(OUTPUT_FILE).write_text(
        json.dumps(out, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    size_kb = Path(OUTPUT_FILE).stat().st_size / 1024
    log.info(
        f"Wrote {OUTPUT_FILE}: {len(out)} ETFs, "
        f"{sum(len(s) for s in out.values())} stock entries, "
        f"{kept} rows kept / {skipped} skipped ({size_kb:.1f} KB)."
    )


if __name__ == "__main__":
    main()
