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

清倉與零星部位（2026-12-15 補）：試算表只寫 todayWeight > 0 的列（sheets_helper；快照／週報依賴這個語意，刻意不改），
被濾掉的有兩種：①整檔賣光；②砍到只剩零星股數、權重四捨五入成 0.00%（例：00981A／00403A 常留 1 張）。
history.json 因此完全沒有清倉，也漏了「砍到剩 1 張」那天的大額減碼，網頁「加減碼紀錄」的累計股數／金額都偏多。
現在補推算：試算表某天**沒有列**的股票，照管線自己的比法（本機持股檔：當天 vs 前一份）算股數變動，有變動就補一筆。
  - 只推算試算表有這檔 ETF 資料的日期（沒寫進試算表的日子不推，例如上線基準日、被 sanity 擋下的日子）
  - 金額＝股數變動 × 當天收盤：台股 price_cache/{日期}.json（官方收盤）→ 同一天其他 ETF 列裡的同一檔股價
    → 這檔股票更早最近一筆股價（海外清倉多半落在這裡，約差一日漲跌）
  - 期貨等非個股代號（market_utils.is_stock_code）不補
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
                    out[m.group(1)] = {str(h.get("code")): int(h.get("shares") or 0) for h in json.load(fp)}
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


def infer_missing_events(rows, holdings_dir=None, close_on=_cached_close):
    """試算表沒寫到的股數變動（清倉、砍到零星股數）。rows＝已去表頭的 A:J 列。
    回傳 [(etf, code, date, diffShares, diffAmount)]。"""
    in_sheet = defaultdict(lambda: defaultdict(set))   # etf -> date -> {code}
    px_on = {}                                          # (date, code) -> 任一 ETF 當天記錄的股價
    px_hist = defaultdict(list)                         # code -> [(date, price)]
    for r in rows:
        r = r + [""] * (10 - len(r))
        d, etf, code = r[0], r[1], r[2]
        if not (d and etf and code):
            continue
        in_sheet[etf][d].add(code)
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

    out = []
    for etf, by_date in in_sheet.items():
        local = _load_local(etf, holdings_dir or os.path.join(_HERE, "holdings"))
        ldates = sorted(local)
        for d in sorted(by_date):
            if d not in local:
                continue
            prevs = [x for x in ldates if x < d]
            if not prevs:
                continue
            cur, prev = local[d], local[prevs[-1]]
            for code in sorted(set(cur) | set(prev)):
                if code in by_date[d] or not is_stock_code(code):
                    continue
                was = stock_splits.rebase(code, prev.get(code, 0), prevs[-1], d, cur.get(code, 0))
                ds = cur.get(code, 0) - was
                if ds:
                    out.append((etf, code, d, ds, round(ds * price(code, d), 2)))
    return out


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

    extra = infer_missing_events(rows[1:])
    for etf, code, d, ds, da in extra:
        history[etf][code].append([d, ds, da])
    log.info(f"補推算試算表沒寫到的變動 {len(extra)} 筆（清倉 {sum(1 for e in extra if e[3] < 0)}、"
             f"零星部位加碼 {sum(1 for e in extra if e[3] > 0)}）")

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
