"""
tw_prices.py
------------
證交所／櫃買中心官方收盤價（上市＋上櫃，含 ETF），取代逐檔查 yfinance：
一次請求拿到全市場，不會有 NaN、新掛牌代號也查得到（yfinance 掛牌頭幾天常查無資料）。

  closes_for("2026-11-02")  → {"2330": 2330.0, "3081": 2415.0, ...}；當天尚未公布或休市 → {}
  close("2330", "2026-11-02") → 2330.0 或 None

來源（皆可指定日期）：
  上市 https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date=YYYYMMDD&type=ALLBUT0999&response=json
       未公布時 stat 不是 "OK"
  上櫃 https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php?l=zh-tw&d=ROC/MM/DD&o=json
       ★未公布或休市時會「默默回前一個交易日」的資料，一定要核對回傳的 date
兩邊都拿到才寫入 price_cache/{日期}.json（不進 git），同一天其他爬蟲直接讀快取；
沒拿到的結果也記在本程序記憶體，避免同一支爬蟲每檔持股各打一次 API。
"""

import json
import logging
import os
import urllib.request

log = logging.getLogger(__name__)

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "price_cache")
_MEMO = {}

TWSE_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={ymd}&type=ALLBUT0999&response=json"
TPEX_URL = ("https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/"
            "stk_quote_result.php?l=zh-tw&d={roc}&o=json")
TPEX_HIST_URL = ("https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/"
                 "stk_wn1430_result.php?l=zh-tw&d={roc}&se=EW&o=json")


def _get_json(url, tries=2):
    last = None
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except Exception as e:   # TPEx 檔案約 5MB，偶爾讀到一半斷線（IncompleteRead）
            last = e
    raise last


def _num(s):
    try:
        v = float(str(s).replace(",", "").strip())
        return v if v > 0 else None
    except ValueError:
        return None   # "--"（當日無成交）等


def _table(tables, code_field, close_field):
    for t in tables or []:
        f = [str(x).strip() for x in (t.get("fields") or [])]   # 櫃買部分欄名帶空白（"收盤 "）
        if code_field in f and close_field in f and t.get("data"):
            ci, pi = f.index(code_field), f.index(close_field)
            return {str(r[ci]).strip(): _num(r[pi]) for r in t["data"]}
    return {}


def _fetch_twse(date_str):
    d = _get_json(TWSE_URL.format(ymd=date_str.replace("-", "")))
    if d.get("stat") != "OK" or d.get("date") != date_str.replace("-", ""):
        return {}
    return _table(d.get("tables"), "證券代號", "收盤價")


def _fetch_tpex(date_str):
    y, m, dd = date_str.split("-")
    roc = f"{int(y) - 1911}/{m}/{dd}"
    d = _get_json(TPEX_URL.format(roc=roc))
    if d.get("date") == date_str.replace("-", ""):
        return _table(d.get("tables"), "代號", "收盤")
    # 上面的 API 查「過去的日子」也只回最新一天（回補時拿不到）；改用「每日收盤行情（不含定價）」，
    # 它會照指定日期回，未公布／休市時 data 為空（→ {}）。
    d = _get_json(TPEX_HIST_URL.format(roc=roc))
    t = (d.get("tables") or [{}])[0]
    if t.get("date") != roc:
        return {}
    return _table([t], "代號", "收盤")


def closes_for(date_str):
    if date_str in _MEMO:
        return _MEMO[date_str]
    path = os.path.join(CACHE_DIR, f"{date_str}.json")
    if os.path.exists(path):
        try:
            _MEMO[date_str] = json.load(open(path, encoding="utf-8"))
            return _MEMO[date_str]
        except Exception:
            pass
    prices = {}
    complete = True
    for name, fn in (("TWSE", _fetch_twse), ("TPEx", _fetch_tpex)):
        try:
            part = fn(date_str)
        except Exception as e:
            log.warning(f"{name} {date_str} 收盤價抓取失敗：{e}")
            part = {}
        if not part:
            complete = False
        prices.update({k: v for k, v in part.items() if v})
    if complete:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(prices, f, ensure_ascii=False)
        os.replace(tmp, path)
        log.info(f"官方收盤價 {date_str}：{len(prices)} 檔（已快取）")
    else:
        log.info(f"官方收盤價 {date_str} 尚未齊全（{len(prices)} 檔），缺的改用 yfinance")
    _MEMO[date_str] = prices
    return prices


def close(code, date_str):
    return closes_for(date_str).get(str(code).strip())


# ---------------- 成交量（日報算「買賣超占成交量多少」用） ----------------
VOL_DIR = os.path.join(CACHE_DIR, "volume")
_VOL_MEMO = {}


def _volume_table(tables, code_field, change_field):
    """→ {代號: [成交股數, 是否除權息日]}。除權息日的漲跌欄是「X」（上市）或「除息／除權」（上櫃），漲跌幅沒有意義。"""
    for t in tables or []:
        f = [str(x).strip() for x in (t.get("fields") or [])]
        if code_field in f and "成交股數" in f and change_field in f and t.get("data"):
            ci, vi, xi = f.index(code_field), f.index("成交股數"), f.index(change_field)
            return {str(r[ci]).strip(): [int(_num(r[vi]) or 0), "X" in str(r[xi]) or "除" in str(r[xi])]
                    for r in t["data"]}
    return {}


def volumes_for(date_str, fetch=True):
    """{代號: [成交股數, 是否除權息日]}；兩個市場都拿到才快取。fetch=False 只讀快取（測試、重算舊日報時不連網）。"""
    if date_str in _VOL_MEMO:
        return _VOL_MEMO[date_str]
    path = os.path.join(VOL_DIR, f"{date_str}.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            _VOL_MEMO[date_str] = json.load(f)
        return _VOL_MEMO[date_str]
    if not fetch:
        return {}
    y, m, dd = date_str.split("-")
    ymd, roc = date_str.replace("-", ""), f"{int(y) - 1911}/{m}/{dd}"
    try:
        d = _get_json(TWSE_URL.format(ymd=ymd))
        twse = _volume_table(d.get("tables"), "證券代號", "漲跌(+/-)") if d.get("date") == ymd else {}
        d = _get_json(TPEX_URL.format(roc=roc))
        if d.get("date") != ymd:                    # 查過去的日子要用另一支（同 _fetch_tpex）
            d = _get_json(TPEX_HIST_URL.format(roc=roc))
            if (d.get("tables") or [{}])[0].get("date") != roc:
                d = {}
        tpex = _volume_table(d.get("tables"), "代號", "漲跌")
    except Exception as e:
        log.warning(f"{date_str} 成交量抓取失敗：{e}")
        return {}
    if not twse or not tpex:
        return {}
    os.makedirs(VOL_DIR, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({**twse, **tpex}, f)
    os.replace(tmp, path)
    _VOL_MEMO[date_str] = {**twse, **tpex}
    return _VOL_MEMO[date_str]
