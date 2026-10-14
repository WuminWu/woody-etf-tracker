# -*- coding: utf-8 -*-
"""
etf_core.py — 19 支 check_and_update_XXXXXA.py 的共用核心。

## 為什麼有這個檔案
原本每支基金一個爬蟲，各自帶著自己的 generate_data_json / get_price /
get_previous_holdings / fmt_zhang…。這些函式 95% 相同，差異幾乎只是換行位置和
log 用字。後果是「同一個 bug 要改 17 次，而且每次都會漏掉幾支」：
  - 2026-09-14 海外持股價格 0：CH 市場沒對應、港股沒補零（market_utils 修掉）
  - 2026-09-13 假日表少 12 天：17/19 支漏更新，造成真實資料缺漏（tw_calendar 修掉）
  - NaN 防護：同一行 hist[hist["Close"].notna()] 要貼 50 次
  - load_prev_holdings 的 _temp 防護：重構前只有 11/19 支有

本檔把「所有基金都一樣的部分」收成單一實作，各爬蟲只留下真正因資料來源而異
的抓取／解析邏輯（download_xlsx、parse_*、fetch_*）。以後這類 bug 改一次就好。

## 使用方式
    from etf_core import FundConfig, build_data_json, get_price, fmt_zhang
    CFG = FundConfig(code="00980A", manager="游景德")
    wrapper = build_data_json(CFG, today_holdings, prev_holdings, data_date_str,
                              aum_ntd=aum_ntd, units=units)

## 相容性
build_data_json 的輸出與重構前 19 支各自的 generate_data_json 逐鍵比對相同，
以 golden-master 測試驗證（見交接文件「重構」段）。少數刻意統一的差異列在該處。
"""

import glob
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import yfinance as yf

from market_utils import yf_symbol, ccy_of, is_stock_code
from sanity import validate_holdings, is_allowed, reject, HoldingsRejected   # noqa: F401（爬蟲可 import）
# 休市日與交易日判斷只有 tw_calendar 一個來源（假日表曾在 17/19 支各存一份而漏更新）
from tw_calendar import is_trading_day, prev_trading_day, next_trading_day

log = logging.getLogger(__name__)

TPE = timezone(timedelta(hours=8))


def today_tw():
    """台灣時間的今天（伺服器時區不一定是 +8，一律顯式換算）。"""
    return datetime.now(TPE).date()


# ============================================================================
# 基金設定
# ============================================================================

class FundConfig:
    """一支基金的全部差異都收在這裡；行為分支一律用具名旗標，不用 if code == 判斷。

    code          ETF 代號，如 00980A
    name          中文名（部分爬蟲只在通知用）
    manager       經理人；build_data_json 的 manager 參數可覆寫（中信／安聯是動態抓的）
    holdings_dir  持股 JSON 目錄
    data_file     輸出檔；預設 data_{code}.json
    ipo_date/ipo_price
                  有設定時：掛牌當年度的 YTD 以發行價為基準。period="ytd" 的第一根
                  是掛牌日收盤、不是發行價，對年中掛牌的基金會低估漲幅。
                  其他情況以去年最後一個交易日的收盤為基準（prior_year_close）。
    units_are_zhang
                  True 表示呼叫端給的 units 已經是「張」（中信／安聯），否則是「股」。
    aum_yf_fallback
                  抓不到官方規模時，改用 yfinance 的 totalAssets 反推。
    aum_carry_prev
                  抓不到規模時沿用前一交易日數值。
    aum_derive_check
                  額外校驗：若官方張數與 aum/price 反推值差 50% 以上，改用反推值
                  （00987A 的來源張數偶爾是錯的）。
    has_asset_alloc
                  meta 要不要放 assetAllocation（統一 ezmoney 系列才有現金／期貨／附買回）。
    yf_suffix     ETF 自身報價的 yfinance 後綴。None＝先試 .TW 再試 .TWO；
                  上櫃掛牌的基金請明確填 ".TWO"（如 00411A），不要靠 fallback 猜：
                  萬一 .TW 回了殘留或錯誤資料，就會取到錯的價格。
    has_futures   持股清單可能含期貨部位（安聯 00993A 的台指期）。期貨不查價
                  （yfinance 沒有 TX），並標記 isFutures 讓 daily_digest 排除在個股統計外。
    """

    def __init__(self, code, name="", manager="", holdings_dir="holdings",
                 data_file=None, ipo_date=None, ipo_price=None,
                 units_are_zhang=False, aum_yf_fallback=False,
                 aum_carry_prev=True, aum_derive_check=False,
                 has_asset_alloc=False, has_futures=False, yf_suffix=None):
        self.code = code
        self.name = name
        self.manager = manager
        self.holdings_dir = holdings_dir
        self.data_file = data_file or f"data_{code}.json"
        self.ipo_date = ipo_date
        self.ipo_price = ipo_price
        self.units_are_zhang = units_are_zhang
        self.aum_yf_fallback = aum_yf_fallback
        self.aum_carry_prev = aum_carry_prev
        self.aum_derive_check = aum_derive_check
        self.has_asset_alloc = has_asset_alloc
        self.has_futures = has_futures
        self.yf_suffix = yf_suffix


# ============================================================================
# 股價 / 匯率
# ============================================================================

_FX_CACHE = {}       # (幣別, as_of) → 匯率

# 一輪排程 21 支爬蟲各自查價，台積電這類共同持股會被每一檔各查一次（18:00 那輪約 1,000 次、13–17 分鐘）。
# 同一輪內共用磁碟快取（20 分鐘內有效，下一輪重新查），每支爬蟲內再以 4 條執行緒並行查。
PRICE_CACHE_FILE = os.path.join("logs", "price_cache.json")
PRICE_TTL = 20 * 60
PRICE_WORKERS = 4
# 上櫃股票要用 .TWO：記住哪些代號是上櫃，下次直接查對的後綴，不必先試 .TW 失敗一次
SUFFIX_FILE = os.path.join("logs", "tw_suffix.json")
_SUFFIX = None
_SUFFIX_DIRTY = False


def _drop_nan(hist):
    """去掉 Close 為 NaN 的列。盤中抓 yfinance 會拿到當天還沒收盤的 NaN 列，
    直接用 iloc[-1] 會讓 NaN 流進 JSON，整個網頁會因非法 JSON 掛掉（2026-09 事故兩次）。"""
    return hist[hist["Close"].notna()] if not hist.empty else hist


def _upto(hist, as_of):
    """只留 as_of 當天（含）以前的列；時區不同的索引一律比日期字串。"""
    if hist.empty or as_of is None:
        return hist
    return hist[hist.index.strftime("%Y-%m-%d") <= as_of.isoformat()]


def _close_on(sym, as_of):
    """sym 在 as_of 當天（含）以前最後一個收盤；as_of 為 None 或今天時取最新收盤。抓不到丟例外或回空。"""
    if as_of is None or as_of >= today_tw():
        return _drop_nan(yf.Ticker(sym).history(period="1d", timeout=10))
    hist = yf.Ticker(sym).history(start=(as_of - timedelta(days=10)).isoformat(),
                                  end=(as_of + timedelta(days=1)).isoformat(), timeout=10)
    return _upto(_drop_nan(hist), as_of)


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as e:
        log.warning(f"寫入 {path} 失敗：{e}")


def fx_to_twd(ccy, as_of=None):
    """1 單位外幣 = ? 台幣（as_of 當天或之前最後一個收盤）。抓不到回 0 → 該股金額視為 0，不污染統計。"""
    if ccy == "TWD":
        return 1.0
    key = (ccy, as_of)
    if key in _FX_CACHE:
        return _FX_CACHE[key]
    rate = 0.0
    try:
        sym = f"{ccy}TWD=X"
        if as_of is None or as_of >= today_tw():
            hist = _drop_nan(yf.Ticker(sym).history(period="5d", timeout=10))
        else:
            hist = _upto(_drop_nan(yf.Ticker(sym).history(period="1mo", timeout=10)), as_of)
            if hist.empty:      # 一個月以前的補抓
                hist = _close_on(sym, as_of)
        if not hist.empty:
            rate = float(hist["Close"].iloc[-1])
    except Exception:
        pass
    _FX_CACHE[key] = rate
    return rate


def _suffix_order(base):
    global _SUFFIX
    if _SUFFIX is None:
        _SUFFIX = _read_json(SUFFIX_FILE, {})
    return (".TWO", ".TW") if _SUFFIX.get(base) == ".TWO" else (".TW", ".TWO")


def _remember_suffix(base, suffix):
    global _SUFFIX_DIRTY
    if _SUFFIX.get(base) != suffix:
        _SUFFIX[base] = suffix
        _SUFFIX_DIRTY = True


def get_price(code_str, as_of=None):
    """as_of 當天（含）以前最後一個收盤價，統一換算為新台幣（diffAmount 才能跨幣別加總）。
    as_of 為 None 或今天時取最新收盤。

    as_of 用持股的資料日：T+1 海外基金的持股是前一天的，以前卻用今天的收盤計價；
    backfill_day 補抓舊日期時也一樣用了今天的價格。

    台股：無市場後綴，.TW／.TWO（上櫃，如 00411A）依記住的結果決定先試哪個。
    海外：TICKER＋市場 格式，交給 market_utils.yf_symbol 處理
          （CH→.SS/.SZ、HK 補零），再乘以同一天的匯率。
    抓不到一律回 0.0。
    """
    parts = str(code_str).strip().split()
    base = parts[0]
    if len(parts) == 1:
        for suffix in _suffix_order(base):
            try:
                hist = _close_on(f"{base}{suffix}", as_of)
                if not hist.empty:
                    _remember_suffix(base, suffix)
                    return float(hist["Close"].iloc[-1])
            except Exception:
                pass
        return 0.0
    market = parts[1].upper()
    try:
        hist = _close_on(yf_symbol(base, market), as_of)
        if hist.empty:
            return 0.0
        local_price = float(hist["Close"].iloc[-1])
    except Exception:
        return 0.0
    fx = fx_to_twd(ccy_of(market), as_of)
    return round(local_price * fx, 2) if fx > 0 else 0.0


def prefetch_prices(codes, as_of=None):
    """一次查好一串代號的價格：{代號: 新台幣價}。先看同一輪的磁碟快取，其餘並行查。"""
    global _SUFFIX_DIRTY
    tag = as_of.isoformat() if as_of else "latest"
    now = time.time()
    cache = {k: v for k, v in _read_json(PRICE_CACHE_FILE, {}).items()
             if isinstance(v, list) and now - v[1] < PRICE_TTL}
    out, todo = {}, []
    for c in dict.fromkeys(codes):
        hit = cache.get(f"{tag}|{c}")
        if hit:
            out[c] = hit[0]
        else:
            todo.append(c)
    if todo:
        with ThreadPoolExecutor(max_workers=PRICE_WORKERS) as ex:
            for c, p in zip(todo, ex.map(lambda c: get_price(c, as_of), todo)):
                out[c] = p
                if p > 0:
                    cache[f"{tag}|{c}"] = [p, now]
        _write_json(PRICE_CACHE_FILE, cache)
        if _SUFFIX_DIRTY:
            _write_json(SUFFIX_FILE, _SUFFIX)
            _SUFFIX_DIRTY = False
    log.info(f"查價 {len(out)} 檔：快取 {len(out) - len(todo)}、新查 {len(todo)}（{PRICE_WORKERS} 條並行）")
    return out


# ============================================================================
# 持股檔案
# ============================================================================

def holdings_path(cfg, date_str):
    return os.path.join(cfg.holdings_dir, f"{cfg.code}_holdings_{date_str}.json")


def holdings_exist_for(cfg, date_str):
    return os.path.exists(holdings_path(cfg, date_str))


def load_prev_holdings(cfg, exclude_date_str):
    """讀「排除指定日期後最新的一份」持股 JSON。

    排除 _temp 是必要的：下載中途的暫存檔若被當成前一日持股，
    整份加減碼統計都會錯。重構前只有 11/19 支有這個防護。
    """
    pattern = os.path.join(cfg.holdings_dir, f"{cfg.code}_holdings_*.json")
    prev_files = [f for f in sorted(glob.glob(pattern))
                  if exclude_date_str not in os.path.basename(f) and "_temp" not in f]
    if prev_files:
        log.info(f"Previous holdings: {os.path.basename(prev_files[-1])}")
        with open(prev_files[-1], "r", encoding="utf-8") as f:
            return json.load(f)
    log.warning("No previous holdings file found.")
    return []


def save_holdings(cfg, date_str, holdings):
    """寫當日持股 JSON。os.replace 是原子操作，避免程式中途被砍留下半份檔案。"""
    path = holdings_path(cfg, date_str)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(holdings, f, ensure_ascii=False, indent=4)
    os.replace(tmp, path)
    log.info(f"Saved {os.path.basename(path)}（{len(holdings)} 檔）")
    return path


# ============================================================================
# 格式化
# ============================================================================

def fmt_zhang(shares):
    """股數 → 張（1 張 = 1000 股），帶正號。"""
    zhang = shares / 1000
    sign = "+" if zhang > 0 else ""
    if zhang == int(zhang):
        return f"{sign}{int(zhang):,}張"
    return f"{sign}{zhang:,.1f}張"


def fmt_money(amount):
    """元 → 「1.23億」或「8,400萬」（取絕對值，正負號由呼叫端決定）。"""
    a = abs(amount)
    if a < 5e3:            # 不到 0.5 萬就四捨五入成 0，別顯示成「0萬」
        return "0"
    return f"{a / 1e8:,.2f}億" if a >= 1e8 else f"{a / 1e4:,.0f}萬"


# ============================================================================
# 買賣超金額（單檔通知與台股/海外日報共用，兩邊數字才對得起來）
# ============================================================================

def trade_amount(h, meta):
    """該持股當日的變動金額（元，正=買、負=賣）。

    優先用 diffAmount；若為 0 但有股數變動，代表 yfinance 抓不到價（常見於上櫃/小型股）
    → 用官方權重×淨資產回推單價估算，修正金額被系統性低估的偏差。
    （原本是 daily_digest._best_amount，2026-09-18 搬來這裡讓單檔通知共用。）
    """
    ds = h.get("diffShares", 0)
    if ds == 0:
        return 0.0
    amt = h.get("diffAmount", 0) or 0
    if amt != 0:
        return float(amt)
    price = h.get("price", 0) or 0
    if price <= 0:
        aum_now = (meta.get("totalMarketCap") or 0) * 1e8
        aum_prev = (meta.get("prevTotalMarketCap") or 0) * 1e8
        if h.get("shares", 0) > 0 and h.get("todayWeight", 0) > 0 and aum_now > 0:
            price = (h["todayWeight"] / 100) * aum_now / h["shares"]
        elif h.get("prevShares", 0) > 0 and h.get("yestWeight", 0) > 0:
            base = aum_prev or aum_now
            if base > 0:
                price = (h["yestWeight"] / 100) * base / h["prevShares"]
    return ds * price


def is_first_day(holdings):
    """剛納入追蹤（或剛掛牌）的第一天：>80% 現有持股的前一日股數為 0。
    這天整份持股都會被當成「新增買入」，不能當成真的買超（與日報的判定相同）。"""
    active = [h for h in holdings if h.get("shares", 0) > 0]
    return bool(active) and sum(1 for h in active if h.get("prevShares", 0) == 0) / len(active) > 0.8


def trade_totals(holdings, meta):
    """(買超, 賣超) 元；賣超為負數。期貨（如 00993A 的 TX）與非股票部位不計入。"""
    buy = sell = 0.0
    for h in holdings:
        if h.get("isFutures") or not is_stock_code(h.get("code", "")):
            continue
        a = trade_amount(h, meta)
        if a > 0:
            buy += a
        elif a < 0:
            sell += a
    return buy, sell


def format_trade_line(wrapper):
    """單檔通知的買賣超金額行，例：💹 買超 1.23億　賣超 8,400萬　淨 +3,900萬

    買超＝新增＋加碼、賣超＝減碼＋出清，以當日收盤價計（海外持股已換算新台幣）。
    基金有大額申購/贖回時，持股增減有一部分是被動的（通知的「基金規模」行會標示）。
    """
    hs, meta = wrapper.get("holdings", []), wrapper.get("meta", {})
    if is_first_day(hs):
        return "💹 買賣超：首日建倉（整份持股皆為新進），不列計"
    buy, sell = trade_totals(hs, meta)
    if not buy and not sell:
        return "💹 買賣超：今日無持股異動"
    net = buy + sell
    net_s = fmt_money(net)
    sign = "" if net_s == "0" else ("+" if net > 0 else "-")
    return f"💹 買超 {fmt_money(buy)}　賣超 {fmt_money(sell)}　淨 {sign}{net_s}"


# ============================================================================
# ETF 本身的報價 / YTD
# ============================================================================

def prior_year_close(symbol, year):
    """(收盤價, 日期) — year 前一年最後一個交易日的收盤，也就是 YTD 的基準；抓不到回 (None, None)。

    YTD＝最新收盤 ÷ 去年最後一個收盤 − 1。原本三處（etf_quote、check_and_update_index、
    update_prices）都拿 period="ytd" 的第一根（今年第一個交易日的收盤）當基準，
    漏掉第一個交易日的漲跌：2026/1/2 大盤 +1.33%，10/13 網站顯示大盤 YTD 64.71%，正確是 66.90%；
    每年第一個交易日也因為只有一根 K 棒而顯示 0%。
    """
    try:
        hist = _drop_nan(yf.Ticker(symbol).history(start=f"{year - 1}-12-01", end=f"{year}-01-01", timeout=10))
        if not hist.empty:
            return float(hist["Close"].iloc[-1]), hist.index[-1].strftime("%Y-%m-%d")
    except Exception:
        pass
    return None, None


def _etf_hist(code, pinned=None, as_of=None):
    """(今年的日線, 代號)。有 pinned（cfg.yf_suffix）就只用它；否則先試 .TW 再試 .TWO。
    上櫃掛牌的基金在 .TW 查無資料，若不處理，股價與 YTD 會整欄變 0（00411A 曾因此顯示 0 元）。
    as_of 早於今天（backfill_day 補抓）時只取到 as_of 為止，股價與 YTD 才是那一天的。"""
    for suffix in ((pinned,) if pinned else (".TW", ".TWO")):
        sym = f"{code}{suffix}"
        try:
            if as_of is None or as_of >= today_tw():
                hist = yf.Ticker(sym).history(period="ytd", timeout=10)
            else:
                hist = yf.Ticker(sym).history(start=f"{as_of.year}-01-01",
                                              end=(as_of + timedelta(days=1)).isoformat(), timeout=10)
            hist = _drop_nan(hist)
            if not hist.empty:
                return hist, sym
        except Exception:
            pass
    return None, None


def etf_quote(cfg, as_of=None, known_prev=None, close_on=None):
    """ETF 自己的報價與 YTD。回傳 dict：ytd（字串）、etfPrice、priceChange、prevPrice、
    priceDate（etfPrice 是哪一天的收盤）；有給 close_on 時另回 closeOn＝那一天的收盤（沒有就是 None；
    折溢價要用持股資料日當天的股價）。任何失敗都回預設值。
    as_of 預設為今天（補抓時 today_tw() 會被 backfill_day 換成補抓日）。

    known_prev＝(日期, 收盤)：上一份 data JSON 記下的股價。Yahoo 偶爾整天缺資料
    （2026-10-13 所有 .TW 的 ETF 都缺，大盤卻有），這時倒數第二根其實是兩天前，
    漲跌會變成兩天的變化（10/14 的 00981A 顯示 −3.44%，實際 +0.42%）→ 改用 known_prev。
    """
    q = {"ytd": "0.00", "etfPrice": 0.0, "priceChange": 0.0, "prevPrice": 0.0, "priceDate": None, "closeOn": None}
    as_of = as_of or today_tw()
    try:
        hist, sym = _etf_hist(cfg.code, cfg.yf_suffix, as_of)
        if hist is not None and len(hist) >= 1:
            closes = hist["Close"]
            last = float(closes.iloc[-1])
            last_date = hist.index[-1].date()
            q["etfPrice"] = round(last, 2)
            q["priceDate"] = last_date.isoformat()
            if close_on:
                # 只認「剛好是那一天」的收盤：Yahoo 偶爾整天缺資料（10/13），拿前一天的價格會算出錯的折溢價
                same_day = hist[hist.index.strftime("%Y-%m-%d") == close_on.isoformat()]
                if not same_day.empty:
                    q["closeOn"] = float(same_day["Close"].iloc[-1])
            base = None
            if cfg.ipo_date and cfg.ipo_price and as_of.year == int(cfg.ipo_date[:4]):
                base = float(cfg.ipo_price)      # 掛牌當年度以發行價為基準
            prior = None
            if base is None or len(hist) < 2:    # 年度第一個交易日也要用去年底收盤當「昨收」
                prior, _ = prior_year_close(sym, as_of.year)
            if base is None:
                # 去年底收盤；去年還沒掛牌（又沒設發行價）才退回今年第一根
                base = prior or (float(closes.iloc[0]) if len(hist) >= 2 else None)
            want = prev_trading_day(last_date)
            if len(hist) >= 2 and hist.index[-2].date() == want:
                prev = float(closes.iloc[-2])
            elif known_prev and known_prev[0] == want.isoformat() and known_prev[1]:
                prev = float(known_prev[1])
                log.info(f"Yahoo 缺 {want} 的日線，昨收改用上一份資料記下的 {prev}")
            else:
                prev = float(closes.iloc[-2]) if len(hist) >= 2 else prior
            if prev:
                q["prevPrice"] = round(prev, 2)
                q["priceChange"] = round((last - prev) / prev * 100, 2)
            if base:
                q["ytd"] = f"{(last - base) / base * 100:.2f}"
            log.info(f"ETF Price: {q['etfPrice']} ({q['priceDate']}), YTD: {q['ytd']}% (base {base})")
    except Exception as e:
        log.warning(f"ETF price/YTD fetch failed: {e}")
    return q


def _price_date_of(meta):
    """上一份 data JSON 的 etfPrice 是哪一天的收盤。新檔有 priceDate；舊檔只有在
    lastUpdate 與 dataDate 同一天（台股組當天抓到當天收盤）時才確定是 dataDate。"""
    if meta.get("priceDate"):
        return meta["priceDate"]
    if meta.get("dataDate") and str(meta.get("lastUpdate", ""))[:10] == meta["dataDate"]:
        return meta["dataDate"]
    return None


# ============================================================================
# 主體：產生 data_XXXXXA.json
# ============================================================================

def build_data_json(cfg, today_holdings, prev_holdings, data_date_str,
                    aum_ntd=0, units=0, asset_alloc=None, manager=None,
                    price_fn=None):
    """比較今日與前一日持股、查價、寫出 data_{code}.json，回傳 wrapper dict。

    price_fn 只為測試保留；正式執行一律用 prefetch_prices（快取＋並行的 get_price）。

    一開始先做合理性檢查（sanity.validate_holdings）：沒通過就不寫任何檔、不查價，
    當天持股檔移到 logs/rejected/、通知一次，並丟 HoldingsRejected 讓爬蟲以失敗結束
    （原本只在寫試算表時檢查，網站與 Telegram 照樣送出錯的內容）。
    """
    problems = validate_holdings(cfg.code, today_holdings, data_date_str, cfg.holdings_dir)
    if problems:
        if is_allowed(cfg.code, data_date_str):
            log.warning(f"持股檢查未通過，但已手動放行：{'；'.join(problems)}")
        else:
            log.error(f"持股檢查未通過：{'；'.join(problems)}")
            reject(cfg.code, data_date_str, problems, holdings_path(cfg, data_date_str))

    prev_dict = {h["code"]: h for h in prev_holdings}

    # 上一份 data JSON（寫出新檔前讀一次）：昨收、前一交易日規模、ETF 昨收備援都從這裡來
    prev_file = {}
    if os.path.exists(cfg.data_file):
        try:
            with open(cfg.data_file, "r", encoding="utf-8") as f:
                prev_file = json.load(f)
        except Exception:
            prev_file = {}

    # 前一次的收盤價：網頁要顯示昨收，而查價當下拿不到歷史價，只能沿用上一份 JSON。
    prev_prices_map = {}
    for ph in prev_file.get("holdings", []):
        if ph.get("price", 0) > 0:
            prev_prices_map[ph["code"]] = ph["price"]

    # 股價取持股資料日當天的收盤（T+1 海外基金是前一天；補抓舊日期時是那一天）
    as_of = date.fromisoformat(data_date_str)
    today_codes = {h["code"] for h in today_holdings}
    is_fut_of = lambda h: bool(h.get("is_futures") or h.get("isFutures"))   # noqa: E731
    wanted = [h["code"] for h in today_holdings if not is_fut_of(h)] + \
             [h["code"] for h in prev_holdings if h["code"] not in today_codes and not is_fut_of(h)]
    if price_fn:
        prices = {c: price_fn(c) for c in dict.fromkeys(wanted)}
    else:
        prices = prefetch_prices(wanted, as_of)

    def _price(code, is_futures):
        # 期貨（如安聯的 TX 台指期）yfinance 查不到 → 一律 0，且不可混進個股統計。
        return 0.0 if is_futures else prices.get(code, 0.0)

    final_output = []

    for h in today_holdings:
        code = h["code"]
        prev_data = prev_dict.get(code, {})
        shares_prev = prev_data.get("shares", 0)
        diff_shares = h["shares"] - shares_prev
        # 來源解析階段用 is_futures（底線），寫進 JSON 後叫 isFutures（駝峰），兩種都要認
        is_fut = bool(h.get("is_futures") or h.get("isFutures"))
        price = _price(code, is_fut)
        row = {
            "code": code, "name": h["name"],
            "shares": h["shares"], "prevShares": shares_prev,
            "price": round(price, 2),
            "prevPrice": prev_prices_map.get(code, 0),
            "yestWeight": prev_data.get("weight", 0.0), "todayWeight": h["weight"],
            "diffShares": diff_shares, "diffAmount": round(diff_shares * price, 2),
        }
        if cfg.has_futures:
            row["isFutures"] = is_fut
        final_output.append(row)

    # 今日清單裡消失的 → 視為出清，股數 0、權重 0
    for prev_h in prev_holdings:
        if prev_h["code"] in today_codes:
            continue
        code = prev_h["code"]
        is_fut = bool(prev_h.get("is_futures") or prev_h.get("isFutures"))
        price = _price(code, is_fut)
        diff_shares = -prev_h["shares"]
        row = {
            "code": code, "name": prev_h["name"],
            "shares": 0, "prevShares": prev_h["shares"],
            "price": round(price, 2),
            "prevPrice": prev_prices_map.get(code, 0),
            "yestWeight": prev_h.get("weight", 0.0), "todayWeight": 0.0,
            "diffShares": diff_shares, "diffAmount": round(diff_shares * price, 2),
        }
        if cfg.has_futures:
            row["isFutures"] = is_fut
        final_output.append(row)

    final_output.sort(key=lambda x: x["todayWeight"], reverse=True)
    for idx, item in enumerate(final_output):
        item["rank"] = idx + 1

    prev_meta = prev_file.get("meta", {})
    q = etf_quote(cfg, known_prev=(_price_date_of(prev_meta), prev_meta.get("etfPrice")), close_on=as_of)
    ytd_val, etf_price, price_change, prev_price = q["ytd"], q["etfPrice"], q["priceChange"], q["prevPrice"]

    # ---- 基金規模 ----
    total_market_cap = round(aum_ntd / 1e8, 2) if aum_ntd > 0 else 0.0
    # 規模與單位數都是來源給的（不是用股價反推、也不是沿用前一天）才能算淨值與折溢價：
    # 用股價反推的單位數，算出來的折溢價一定是 0
    official_units = aum_ntd > 0 and units > 0
    if cfg.units_are_zhang:
        total_shares_zhang = units if units > 0 else 0
    else:
        raw = units if units > 0 else (round(aum_ntd / etf_price) if aum_ntd > 0 and etf_price > 0 else 0)
        if cfg.aum_derive_check and aum_ntd > 0 and etf_price > 0:
            # 來源張數偶爾是錯的：與 規模/淨值 反推值差 50% 以上就不信它
            derived = round(aum_ntd / etf_price)
            if raw <= 0 or abs(raw - derived) / derived > 0.5:
                raw = derived
                official_units = False
        total_shares_zhang = raw // 1000

    if total_shares_zhang == 0 and cfg.aum_yf_fallback:
        try:
            assets = float(yf.Ticker(f"{cfg.code}{cfg.yf_suffix or '.TW'}").info.get("totalAssets") or 0)
            if assets > 0 and etf_price > 0:
                total_shares_zhang = round(assets / etf_price) // 1000
                total_market_cap = round(assets / 1e8, 2)
                official_units = False
        except Exception:
            pass

    # 只跟前一個交易日比，避免腳本跳日造成跨多天誤差
    prev_total_shares, prev_total_market_cap = 0, 0.0
    if prev_meta:
        try:
            ptd = prev_trading_day(datetime.strptime(data_date_str, "%Y-%m-%d").date()).strftime("%Y-%m-%d")
            if prev_meta.get("dataDate", "") == ptd:
                prev_total_shares = prev_meta.get("totalShares", 0)
                prev_total_market_cap = prev_meta.get("totalMarketCap", 0.0)
            else:
                log.info(f"規模比較跳過：JSON dataDate={prev_meta.get('dataDate')} 非前一交易日({ptd})")
        except Exception:
            pass

    # 合理性驗證：與前一交易日差距過大視為來源解析異常，捨棄新值
    if total_shares_zhang > 0 and prev_total_shares > 0:
        ratio = total_shares_zhang / prev_total_shares
        if ratio < 0.1 or ratio > 5.0:
            log.warning(f"規模異常：totalShares={total_shares_zhang} 與前一交易日 "
                        f"{prev_total_shares} 相差 {ratio:.1%}，改用前一交易日數值")
            total_shares_zhang, total_market_cap = prev_total_shares, prev_total_market_cap
            official_units = False

    if total_shares_zhang == 0 and prev_total_shares > 0 and cfg.aum_carry_prev:
        total_shares_zhang = prev_total_shares
        total_market_cap = (round(etf_price * prev_total_shares * 1000 / 1e8, 2)
                            if etf_price > 0 else prev_total_market_cap)
        official_units = False

    # ---- 淨值與折溢價（㉗）：淨值≈規模÷單位數，股價取持股資料日當天的收盤 ----
    # 台股組 14 檔試算都在 ±0.5% 內；海外 T+1 若用今天的股價會偏 −1% 到 −2%，所以一定要同一天。
    nav = premium = None
    close_on_date = q.get("closeOn")
    if official_units and total_shares_zhang > 0 and aum_ntd > 0 and close_on_date:
        nav = aum_ntd / (total_shares_zhang * 1000)
        premium = round((close_on_date / nav - 1) * 100, 2)
        nav = round(nav, 4)

    meta = {
        "manager": manager or cfg.manager,
        "ytd": ytd_val, "etfPrice": etf_price,
        "priceChange": price_change, "prevPrice": prev_price,
        "priceDate": q["priceDate"],
        "nav": nav, "premium": premium,
        "dataDate": data_date_str,
        "lastUpdate": datetime.now(TPE).strftime("%Y-%m-%d %H:%M"),
        "totalShares": total_shares_zhang,
        "prevTotalShares": prev_total_shares,
        "totalMarketCap": total_market_cap,
        "prevTotalMarketCap": prev_total_market_cap,
    }
    if cfg.has_asset_alloc:
        meta["assetAllocation"] = asset_alloc or {}

    wrapper = {"meta": meta, "holdings": final_output}
    tmp = cfg.data_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(wrapper, f, ensure_ascii=False, indent=4)
    os.replace(tmp, cfg.data_file)
    log.info(f"{cfg.data_file} updated: {len(final_output)} holdings, "
             f"{total_shares_zhang:,}張, {total_market_cap}億")
    return wrapper
