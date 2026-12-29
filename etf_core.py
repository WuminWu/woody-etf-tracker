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
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dtime, timedelta, timezone

import yfinance as yf

import etf_registry
import stock_splits
import tw_prices

from market_utils import yf_symbol, ccy_of, is_stock_code, known_market
from sanity import validate_holdings, is_allowed, reject, HoldingsRejected   # noqa: F401（爬蟲可 import）
from sanity import _prev_holdings_file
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
                  未設定時改用 etfs.json 的 ipo；兩邊都沒有則以去年最後一個交易日的收盤為基準
                  （prior_year_close）。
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
    notify_name   持股更新通知標題用的名稱；None＝用 name。
    notify_top_n  通知裡加碼／減碼明細最多列幾檔；None＝全部（持股上百檔的基金設 10）。
    """

    def __init__(self, code, name="", manager="", holdings_dir="holdings",
                 data_file=None, ipo_date=None, ipo_price=None,
                 units_are_zhang=False, aum_yf_fallback=False,
                 aum_carry_prev=True, aum_derive_check=False,
                 has_asset_alloc=False, has_futures=False, yf_suffix=None,
                 notify_name=None, notify_top_n=None):
        self.code = code
        self.name = name
        self.manager = manager
        self.holdings_dir = holdings_dir
        self.data_file = data_file or f"data_{code}.json"
        if ipo_date is None:
            reg = etf_registry.get(code)
            if reg and reg.get("ipo"):
                ipo_date, ipo_price = reg["ipo"]
        self.ipo_date = ipo_date
        self.ipo_price = ipo_price
        self.units_are_zhang = units_are_zhang
        self.aum_yf_fallback = aum_yf_fallback
        self.aum_carry_prev = aum_carry_prev
        self.aum_derive_check = aum_derive_check
        self.notify_name = notify_name
        self.notify_top_n = notify_top_n
        self.has_asset_alloc = has_asset_alloc
        self.has_futures = has_futures
        self.yf_suffix = yf_suffix


# ============================================================================
# 股價 / 匯率
# ============================================================================

_FX_CACHE = {}


def _drop_nan(hist):
    """去掉 Close 為 NaN 的列。盤中抓 yfinance 會拿到當天還沒收盤的 NaN 列，
    直接用 iloc[-1] 會讓 NaN 流進 JSON，整個網頁會因非法 JSON 掛掉（2026-09 事故兩次）。"""
    return hist[hist["Close"].notna()] if not hist.empty else hist


# 各交易所「當地今天那一根日線已是收盤價」的時間（收盤後留一點緩衝；鍵＝yfinance 日線索引的時區）。
# yfinance 盤中就會建立當天那一根、Close 是即時成交價；美股 2026-12-07 起有 23 小時交易
# （美東 21:00–04:00 夜盤＝台灣 10:00–17:00），排程時（台灣 18:00–21:00＝美東 05:00–08:00）
# 也可能已經有當天那一根。沒收盤前一律不採用，改用前一個交易日的收盤。
_SESSION_DONE = {
    "America/New_York": dtime(16, 15),   # 正規盤 16:00 收盤競價定官方收盤
    "Asia/Taipei": dtime(14, 0),
    "Asia/Tokyo": dtime(15, 45),
    "Asia/Seoul": dtime(16, 0),
    "Asia/Hong_Kong": dtime(16, 30),
    "Asia/Shanghai": dtime(15, 15),
    "Asia/Singapore": dtime(17, 30),
}
_SESSION_DONE_DEFAULT = dtime(17, 45)    # 歐洲各交易所約 17:30 收盤


def _completed_sessions(hist, now=None):
    """只留已收盤的日線：當地今天那一根要過了收盤時間才算，日期在當地今天之後的一律不算
    （夜盤成交可能被記在下一個交易日）。索引沒有時區（測試用的假資料）時原樣回傳。"""
    tz = getattr(hist.index, "tz", None)
    if hist.empty or tz is None:
        return hist
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    done = _SESSION_DONE.get(str(tz), _SESSION_DONE_DEFAULT)
    last_ok = now.date() if now.time() >= done else now.date() - timedelta(days=1)
    return hist[[d <= last_ok for d in hist.index.date]]


def _close_on(symbol, as_of=None, period="1d", completed_only=True):
    """symbol 的收盤價。as_of（YYYY-MM-DD）早於今天時取那一天（含）以前最後一根，
    否則取最新一根（period）。completed_only：只用已收盤的交易日（見 _completed_sessions）；
    匯率是 24 小時報價，沒有「收盤」，傳 False。抓不到回 None。"""
    try:
        if as_of and as_of < today_tw().isoformat():
            d = date.fromisoformat(as_of)
            hist = yf.Ticker(symbol).history(start=(d - timedelta(days=10)).isoformat(),
                                             end=(d + timedelta(days=1)).isoformat(), timeout=10)
        else:
            hist = yf.Ticker(symbol).history(period=period, timeout=10)
        hist = _drop_nan(hist)
        if completed_only and not hist.empty:
            done = _completed_sessions(hist)
            if done.empty:   # period="1d" 只有尚未收盤的當天那一根 → 往前多抓幾天取上一個收盤
                done = _completed_sessions(_drop_nan(yf.Ticker(symbol).history(period="10d", timeout=10)))
            hist = done
        if not hist.empty:
            return float(hist["Close"].iloc[-1])
    except Exception:
        pass
    return None


def fx_to_twd(ccy, as_of=None):
    """1 單位外幣 = ? 台幣（as_of 那天的匯率，預設最新）。抓不到回 0 → 該股金額視為 0，不污染統計。"""
    if ccy == "TWD":
        return 1.0
    key = (ccy, as_of if as_of and as_of < today_tw().isoformat() else None)
    if key not in _FX_CACHE:
        rate = _close_on(f"{ccy}TWD=X", key[1], period="5d", completed_only=False)
        if rate is None:
            # Yahoo 沒有 SEK／NOK／DKK 對台幣的直接匯率（2026-12 摩根 00422A 才用到）→ 經美元換算
            usd = _close_on(f"{ccy}USD=X", key[1], period="5d", completed_only=False)
            twd = _close_on("USDTWD=X", key[1], period="5d", completed_only=False)
            rate = usd * twd if usd and twd else None
        _FX_CACHE[key] = rate or 0.0
    return _FX_CACHE[key]


def get_price(code_str, as_of=None):
    """收盤價，統一換算為新台幣（diffAmount 才能跨幣別加總）。

    as_of＝持股資料日（YYYY-MM-DD）。T+1 的海外基金資料日是前一個交易日，
    以前一律拿「今天」的收盤去算前一天的買賣超金額；backfill_day 補抓也一樣。
    現在取資料日當天的收盤（含匯率）；as_of 是今天或沒給時與原本相同（最新收盤）。

    台股：無市場後綴。先查證交所／櫃買那一天的官方收盤（tw_prices，收盤公布後才有），
          沒有再用 yfinance，先試 .TW 再試 .TWO（上櫃，如 00411A）。
    海外：TICKER＋市場 格式，交給 market_utils.yf_symbol 處理
          （CH→.SS/.SZ、HK 補零），再乘以當日匯率。
    抓不到一律回 0.0。
    """
    parts = str(code_str).strip().split()
    base = parts[0]
    day = as_of or today_tw().strftime("%Y-%m-%d")
    if len(parts) == 1:
        # 台指／電子／金融期貨契約代碼（如 TX、MTX、WTX202701）非股票，直接略過避免打 yfinance 噴 404
        if re.fullmatch(r"(?:W?M?TX|TE|TF)\d*", base.upper()):
            return 0.0
        official = tw_prices.close(base, day)
        if official:
            return official
        for suffix in (".TW", ".TWO"):
            p = _close_on(f"{base}{suffix}", as_of)
            if p is not None:
                return p
        return 0.0
    market = parts[1].upper()
    if not known_market(market):
        return 0.0   # 不認得的市場不能硬查：會被當成美股，抓到同名的另一家公司（通知見 _warn_unknown_markets）
    local_price = _close_on(yf_symbol(base, market), as_of)
    if local_price is None and market == "KS":
        # 來源把韓國股票一律標 KS，但 KOSDAQ 掛牌的（如 095340 ISC）Yahoo 要用 .KQ
        local_price = _close_on(yf_symbol(base, "KQ"), as_of)
    if local_price is None:
        return 0.0
    if market == "LN":
        local_price /= 100   # Yahoo 倫敦掛牌（.L）報價單位是便士（GBp），匯率是英鎊
    fx = fx_to_twd(ccy_of(market), as_of)
    return round(local_price * fx, 2) if fx > 0 else 0.0


PRICE_WORKERS = 8   # 同時查幾檔；yfinance 自己的 download(threads=True) 也是用執行緒


def prefetch_overseas(codes, as_of=None):
    """海外持股平行查價 → {代號: 台幣收盤價}。

    逐檔查每檔約 0.35 秒，摩根／聯博那四檔各有 108～210 檔，首輪要花 200 多秒。
    每一檔仍走 get_price（已收盤判斷、匯率、韓股 KQ 備援都相同），只是同時查。
    台股不放進來：tw_prices 的官方收盤是整天一份快取，本來就快，也不必考慮多執行緒寫快取。
    平行時萬一被 Yahoo 擋掉幾檔（_close_on 會回 None → 0），最後再逐檔補查一次，不會比逐檔查差。
    """
    codes = [c for c in dict.fromkeys(codes) if len(str(c).split()) == 2 and known_market(str(c).split()[1])]
    if len(codes) < 2:
        return {}
    ccys = sorted({ccy_of(str(c).split()[1]) for c in codes})
    with ThreadPoolExecutor(PRICE_WORKERS) as pool:
        rates = list(pool.map(lambda c: fx_to_twd(c, as_of), ccys))     # 先備好匯率，免得每個執行緒各查一次
        for ccy, rate in zip(ccys, rates):
            if not rate:      # 查不到會被記成 0，整個幣別的股價都會是 0 → 清掉重查一次
                for key in [k for k in _FX_CACHE if k[0] == ccy]:
                    del _FX_CACHE[key]
                fx_to_twd(ccy, as_of)
        prices = dict(zip(codes, pool.map(lambda c: get_price(c, as_of), codes)))
    missing = [c for c, p in prices.items() if not p]
    for c in missing:
        prices[c] = get_price(c, as_of)
    if missing:
        log.info(f"平行查價有 {len(missing)} 檔沒拿到，逐檔補查後仍缺：{[c for c in missing if not prices[c]] or '無'}")
    return prices


UNKNOWN_MARKETS_FILE = os.path.join("logs", "unknown_markets.json")


def _warn_unknown_markets(etf_code, holdings):
    """持股出現沒對照的市場碼 → 股價會是 0、買賣金額也是 0。每個市場碼只發一次 Telegram。
    （00409A 的 LYC AU 從 2026-12-15 起股價一直是 0，只有日誌看得出來，沒人發現。）"""
    bad = sorted({str(h["code"]) for h in holdings
                  if len(str(h["code"]).split()) == 2 and not (h.get("is_futures") or h.get("isFutures"))
                  and not known_market(str(h["code"]).split()[1])})
    if not bad:
        return
    log.warning(f"沒對照的市場碼（股價當 0）：{'、'.join(bad)} → 請補 market_utils.YF_SUFFIX／CCY")
    try:
        with open(UNKNOWN_MARKETS_FILE, encoding="utf-8") as f:
            told = set(json.load(f))
    except (OSError, ValueError):
        told = set()
    markets = {c.split()[1].upper() for c in bad}
    if markets <= told:
        return
    from notify import send_telegram
    if send_telegram(f"⚠️ {etf_code} 有不認得的市場代碼：{'、'.join(bad)}\n"
                     "這幾檔的股價與買賣金額會是 0，請在 market_utils.py 補上對照。"):
        os.makedirs(os.path.dirname(UNKNOWN_MARKETS_FILE), exist_ok=True)
        with open(UNKNOWN_MARKETS_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(told | markets), f)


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


def fmt_qty(h, shares):
    """數量顯示：台股用「張」，海外持股（代號含市場後綴，如 "AMD US"）直接用股數。"""
    if " " not in str(h.get("code", "")).strip():
        return fmt_zhang(shares)
    n = round(shares)
    return f"{'+' if n > 0 else ''}{n:,}股"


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



# ============================================================================
# 依比例 vs 主動調整（2026-11-20）
#   基金有申購/贖回時，經理人常「整個投資組合同步加減碼」，這部分是被動的。
#   基準＝當日所有原持股（前一日有、非期貨）股數變動率的中位數：
#     · 中位數接近 0 → 沒有同步調整，所有加減碼都是主動（平常日子）
#     · |中位數| ≥ FLOW_MIN_PCT → 每檔與中位數比較：
#         prop   依比例（差距在容忍範圍內）
#         over   ⭐超比例（同方向、幅度明顯更大）
#         contra ⭐逆勢（方向相反）
#         under  少於比例（同方向但幅度小，含完全沒動）
#   不直接用「淨申購 %」當基準：實測 00981A/00980A 7/31 淨申購約 8.7%，
#   但多數持股股數完全沒動（資金先放現金），用申購比例會把正常日誤判成主動減碼。
# ============================================================================

FLOW_MIN_PCT = 1.0
FLOW_TAGS = {"prop": "依比例", "over": "⭐超比例", "contra": "⭐逆勢", "under": "少於比例"}


def _flow_eligible(h):
    return (h.get("prevShares", 0) > 0 and not (h.get("isFutures") or h.get("is_futures"))
            and is_stock_code(h.get("code", "")))


def flow_baseline(holdings):
    """當日原持股股數變動率（%）的中位數；資料不足或首日建倉回傳 None。"""
    if is_first_day(holdings):
        return None
    rs = sorted((h.get("shares", 0) - h["prevShares"]) / h["prevShares"] * 100
                for h in holdings if _flow_eligible(h))
    if len(rs) < 5:
        return None
    n = len(rs)
    med = rs[n // 2] if n % 2 else (rs[n // 2 - 1] + rs[n // 2]) / 2
    return round(med, 2)


def flow_class(h, base):
    """回傳 prop/over/contra/under；基準不足 FLOW_MIN_PCT、新增、出清、期貨回傳 None。"""
    if base is None or abs(base) < FLOW_MIN_PCT or not _flow_eligible(h) or h.get("shares", 0) <= 0:
        return None
    prev = h["prevShares"]
    r = (h["shares"] - prev) / prev * 100
    lot = 1000 if str(h.get("code", "")).strip().isdigit() else 1   # 台股 1 張＝1000 股的取整誤差
    tol = max(0.35 * abs(base), 0.5, lot / prev * 100)
    if abs(r - base) <= tol:
        return "prop"
    if r * base < 0:
        return "contra"
    return "over" if abs(r) > abs(base) else "under"


def format_flow_line(wrapper):
    """大額申購/贖回或全面同步調整的日子，說明哪些加減碼是被動的；平常日回傳 ""。"""
    hs, meta = wrapper.get("holdings", []), wrapper.get("meta", {})
    base = meta.get("flowBaseline")
    ts, pts = meta.get("totalShares") or 0, meta.get("prevTotalShares") or 0
    flow = (ts - pts) / pts * 100 if ts and pts else 0
    flow_s = f"淨{'申購' if flow > 0 else '贖回'} {abs(flow):.1f}%" if abs(flow) >= 0.05 else ""
    if base is None or abs(base) < FLOW_MIN_PCT:
        if abs(flow) >= 2 and base is not None:
            # 新資金不一定在「現金」：大額申購日多半是尚未入帳的申購款，落在資產配置的「未列項目」
            aa = meta.get("assetAllocation") or {}
            un = None if aa.get("unlistedGap") else aa.get("unlistedPct")
            if flow > 0:
                why = "新資金尚未投入股票"
                if isinstance(un, (int, float)) and un >= 1:
                    why += f"；資產配置的未列項目 {un:.1f}% 多半是尚未入帳的申購款"
            else:
                why = "贖回款未以賣股支應"
            return f"🔀 今日{flow_s}，但持股股數大多沒有同步調整（{why}），所列加減碼皆為主動"
        return ""
    cnt = {k: 0 for k in FLOW_TAGS}
    for h in hs:
        c = flow_class(h, base)
        if c:
            cnt[c] += 1
    label = dict(FLOW_TAGS, under="少於比例(含未動)")
    parts = [f"{label[k]} {cnt[k]}" for k in ("prop", "over", "contra", "under") if cnt[k]]
    word = "加碼" if base > 0 else "減碼"
    head = f"🔀 持股普遍同步{word}（中位數 {base:+.1f}%" + (f"，{flow_s}" if flow_s else "") + "）"
    return head + "：" + "｜".join(parts) + "\n　　↳ 標 ⭐ 的才是經理人主動多買／少賣；依比例的是跟著資金進出"


def sort_by_amount(items, meta):
    """持股異動依變動金額絕對值由大到小排序（張數會被股價誤導，金額才看得出誰買最多）。"""
    return sorted(items, key=lambda h: -abs(trade_amount(h, meta)))


def change_text(h, meta, kind):
    """單檔通知／週報的明細尾段：金額為主，張數與權重變化放括號。

    kind: "added" 新增、"removed" 出清、"up" 加碼、"down" 減碼。
    例：+11.52億（+483張，10.84% → 11.34%）
    """
    amt = trade_amount(h, meta)
    s = fmt_money(amt)
    amt_s = s if s == "0" else f"{'+' if amt > 0 else '-'}{s}"
    fc = flow_class(h, meta.get("flowBaseline")) if kind in ("up", "down") else None
    tag = f"　{FLOW_TAGS[fc]}" if fc else ""
    if kind == "added":
        return f"{amt_s}（{fmt_qty(h, h['shares'])}，0% → {h['todayWeight']}%）"
    if kind == "removed":
        return f"{amt_s}（{fmt_qty(h, -h.get('prevShares', 0))}）"
    return f"{amt_s}（{fmt_qty(h, h['diffShares'])}，{h['yestWeight']}% → {h['todayWeight']}%）{tag}"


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
    line = f"💹 買超 {fmt_money(buy)}　賣超 {fmt_money(sell)}　淨 {sign}{net_s}"
    fl = format_flow_line(wrapper)
    return line + ("\n" + fl if fl else "")


# ============================================================================
# 持股更新通知（Telegram）
# ============================================================================

def notification_text(cfg, wrapper, first_day=False):
    """單檔持股更新通知。原本 28 支爬蟲各寫一份 build_notification（14 種寫法，差異只有
    標題名稱、新增／出清標題有沒有 emoji、明細是否只列前 10、期貨怎麼處理），現在都呼叫這裡。

    first_day：首次揭露持股（還沒有前一日可比），只列前十大權重。
    期貨（isFutures）不是個股：單位是「口」、沒有股價，不列入加減碼／新增統計；
    資產配置沒有期貨曝險行時，才用持股裡的期貨列補一行（00984A 原本兩行重複）。
    """
    from asset_allocation import format_scale_line, format_alloc_lines   # 延後 import：該模組較重
    meta, holdings = wrapper["meta"], wrapper["holdings"]
    title = cfg.notify_name or cfg.name
    scale = [*format_scale_line(meta), *format_alloc_lines(meta.get("assetAllocation"))]

    if first_day:
        top = sorted([h for h in holdings if h["shares"] > 0], key=lambda x: -x.get("todayWeight", 0))
        lines = [
            f"🆕 {cfg.code} {title} 首次揭露持股",
            f"📅 資料日期：{meta['dataDate']}",
            f"💰 ETF 股價：{meta['etfPrice']}",
            f"📦 持股數量：{len(top)} 檔（成本以當日收盤建立，明天起比較加減碼）",
            *scale,
            "",
            "前十大：",
        ] + [f"  • {h['code']} {h['name']}　{h.get('todayWeight', 0):.2f}%" for h in top[:10]]
        lines.append(f"\n🕐 更新時間：{meta['lastUpdate']} (台灣時間)")
        lines.append(etf_registry.site_link(cfg.code))
        return "\n".join(lines)

    futures = [h for h in holdings if h.get("isFutures")]
    holdings = [h for h in holdings if not h.get("isFutures")]
    by_amount = lambda x: -abs(trade_amount(x, meta))
    added     = [h for h in holdings if h.get("prevShares", 0) == 0 and h["shares"] > 0]
    removed   = [h for h in holdings if h["shares"] == 0 and h.get("prevShares", 0) > 0]
    increased = sorted([h for h in holdings if h["shares"] > 0 and h.get("diffShares", 0) > 0 and h.get("prevShares", 0) > 0], key=by_amount)
    decreased = sorted([h for h in holdings if h["shares"] > 0 and h.get("diffShares", 0) < 0], key=by_amount)
    ytd_sign = "+" if float(meta["ytd"]) >= 0 else ""
    lines = [
        f"📊 {cfg.code} {title} 持股更新",
        f"📅 資料日期：{meta['dataDate']}",
        f"💰 ETF 股價：{meta['etfPrice']}　　YTD：{ytd_sign}{meta['ytd']}%",
        f"📦 持股數量：{len([h for h in holdings if h['shares'] > 0])} 檔",
        *scale,   # 📈 基金規模（淨申購/淨贖回）＋💵 市值、🧩 資產配置＋⚡ 期貨曝險
        "",
        f"🔴 加碼：{len(increased)} 檔　🟢 減碼：{len(decreased)} 檔",
        f"🟣 新增：{len(added)} 檔　🟠 出清：{len(removed)} 檔",
        format_trade_line(wrapper),   # 💹 當日買超/賣超/淨額（與日報同一套算法）
    ]
    if futures and not (meta.get("assetAllocation") or {}).get("futures"):
        fl = "、".join(f"{h['code']} {h['name']} {h['shares']} 口（{h['todayWeight']}%）" for h in futures)
        lines.insert(4, f"⚡ 期貨部位：{fl}")
    top_n = cfg.notify_top_n
    for heading, rows, kind in (("✨ 新增持股：", added, "added"), ("🚫 出清持股：", removed, "removed"),
                                ("🔴 加碼明細：", increased[:top_n], "up"), ("🟢 減碼明細：", decreased[:top_n], "down")):
        if rows:
            lines.append("\n" + heading)
            lines += [f"  • {h['code']} {h['name']}　{change_text(h, meta, kind)}" for h in rows]
    lines.append(f"\n🕐 更新時間：{meta['lastUpdate']} (台灣時間)")
    lines.append(etf_registry.site_link(cfg.code))   # 網址單一來源，直接開到這一檔
    return "\n".join(lines)


# ============================================================================
# ETF 本身的報價 / YTD
# ============================================================================

def prior_year_close(symbol, year):
    """(收盤價, 日期) — year 前一年最後一個交易日的收盤，也就是 YTD 的基準；抓不到回 (None, None)。

    YTD＝最新收盤 ÷ 去年最後一個收盤 − 1。原本三處（etf_quote、大盤指數、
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
        if as_of is None or as_of >= today_tw():
            # 掛牌頭幾天 Yahoo 只接受 1d/5d（period='ytd' 回錯誤、空表），股價會變 0 → 退回 5d（00416A）
            queries = ({"period": "ytd"}, {"period": "5d"})
        else:
            queries = ({"start": f"{as_of.year}-01-01", "end": (as_of + timedelta(days=1)).isoformat()},)
        for q in queries:
            try:
                hist = _drop_nan(yf.Ticker(sym).history(timeout=10, **q))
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
    import performance                 # 用到才 import：它會連帶設定 logging，放檔頭會搶在爬蟲的日誌設定之前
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
            # 含息的期初價（官方收盤或發行價，扣掉期間配息），和網頁的績效排名同一個算法。
            # 用「最後一根的年份」：年初還沒有新收盤時，顯示的是去年全年，不是 0%
            base = performance.year_base(cfg.code, last_date)
            if base is None and cfg.ipo_date and cfg.ipo_price and last_date.year == int(cfg.ipo_date[:4]):
                base = float(cfg.ipo_price)
            prior = None
            if base is None or len(hist) < 2:    # 年度第一個交易日也要用去年底收盤當「昨收」
                prior, _ = prior_year_close(sym, last_date.year)
            if base is None:
                # 查無官方收盤才用 Yahoo 的去年底收盤；去年還沒掛牌（又沒設發行價）退回今年第一根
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

    price_fn 只為測試保留；正式執行一律用本模組的 get_price。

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

    price_of = price_fn or (lambda c: get_price(c, data_date_str))   # 取持股資料日當天的收盤
    # 配股／分割：前一份的股數先換成今天的基準，不然整包新股會被當成大加碼
    prev_date = _prev_holdings_file(cfg.code, data_date_str, cfg.holdings_dir)[1]
    prev_holdings = stock_splits.rebase_holdings(prev_holdings, prev_date, data_date_str, today_holdings)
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
    prev_price_date = prev_file.get("meta", {}).get("dataDate") or prev_date or data_date_str
    for ph in prev_file.get("holdings", []):
        if ph.get("price", 0) > 0:
            r = stock_splits.ratio(ph["code"], prev_price_date, data_date_str)
            prev_prices_map[ph["code"]] = ph["price"] if r == 1 else round(ph["price"] / r, 2)

    final_output = []
    total = len(today_holdings)
    log.info(f"Fetching prices for {total} holdings...")
    _warn_unknown_markets(cfg.code, today_holdings)
    # 海外持股先平行查好（含今日已出清的，下面算賣出金額要用）；其餘逐檔查
    batch = {} if price_fn else prefetch_overseas(
        [h["code"] for h in list(today_holdings) + list(prev_holdings)
         if not (h.get("is_futures") or h.get("isFutures"))], data_date_str)

    def _price(code, is_futures):
        # 期貨（如安聯的 TX 台指期）yfinance 查不到 → 一律 0，且不可混進個股統計。
        if is_futures:
            return 0.0
        return batch[code] if code in batch else price_of(code)

    for i, h in enumerate(today_holdings):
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
        if (i + 1) % 10 == 0:
            log.info(f"  Progress: {i + 1}/{total}")

    # 今日清單裡消失的 → 視為出清，股數 0、權重 0
    today_codes = {h["code"] for h in today_holdings}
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
    data_day = datetime.strptime(data_date_str, "%Y-%m-%d").date()   # 折溢價用持股資料日當天的收盤
    q = etf_quote(cfg, known_prev=(_price_date_of(prev_meta), prev_meta.get("etfPrice")), close_on=data_day)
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
    # 統一系（has_asset_alloc）一律寫；其他投信由 alloc_sources 取得，有資料才寫
    if cfg.has_asset_alloc or asset_alloc:
        meta["assetAllocation"] = asset_alloc or {}
    # 依比例 vs 主動：基準存 meta，每檔分類存 flowTag（網站直接用，不必在 JS 重算）
    _base = flow_baseline(final_output)
    if _base is not None:
        meta["flowBaseline"] = _base
        for h in final_output:
            fc = flow_class(h, _base)
            if fc:
                h["flowTag"] = fc

    wrapper = {"meta": meta, "holdings": final_output}
    tmp = cfg.data_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(wrapper, f, ensure_ascii=False, indent=4)
    os.replace(tmp, cfg.data_file)
    log.info(f"{cfg.data_file} updated: {len(final_output)} holdings, "
             f"{total_shares_zhang:,}張, {total_market_cap}億")
    return wrapper
