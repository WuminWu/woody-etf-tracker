# -*- coding: utf-8 -*-
"""
jpm.py — 摩根投信 ETF（00401A 台股、00421A 日本、00422A 歐洲）的抓取／解析，三檔共用。

來源：摩根資產管理官網的產品資料 JSON（純 HTTP，無需 Playwright）
  GET https://am.jpmorgan.com/FundsMarketingHandler/product-data
      ?cusip={ISIN}&country=tw&role=twetf&language=zh&userLoggedIn=false
  - 官網 #/portfolio、#/pcf 分頁就是讀這支；cusip 其實是 ISIN：
        00401A TW00000401A1、00421A TW00000421A9、00422A TW00000422A7
    （全部基金清單：.../FundsMarketingHandler/autocomplete?country=tw&role=twetf&language=zh）
  - 不吃日期參數，永遠回最新一天
  - fundData.stringValueWrapper.holdingLatestDate：持股日（YYYY-MM-DD）
        .twEtfTPlusOneFund：True＝海外成分股、持股日是前一交易日（T+1）
  - fundData.holdings.pcfEquityHoldings.data：股票持股
        securityTicker、securityDescription（英文名，截斷在 28 字）、shares、marketValuePercent（佔淨資產 %）、
        securityIsin（前兩碼＝發行國）、tradingCcy（交易幣別）、securityPrice（當地幣別收盤）
  - fundData.shareClass.netGrossAssetClass／grossAssetClassEffectiveDate：淨資產（元）與其日期；
    sharesOutstanding：已發行單位數（股）。淨資產日期對不上持股日就不用（規模給 0，build_data_json 沿用前一日）
  - 同一份 JSON 還有 pcfFutureHoldings、pcfOptionsHoldings（掩護性買權）、pcfCashHoldings；
    與 00406A 一致，持股清單只放股票，期貨／選擇權不納入個股統計
  - 股名：台股官網給公司全名（台灣積體電路製造），其他投信是簡稱（台積電）→ 以其他 ETF 已有的簡稱統一

海外持股代號一律轉成專案慣用的「TICKER 市場」格式（見 market_utils）：市場先看 ISIN 發行國，
發行國不是主要交易所所在地（盧森堡、百慕達、澤西…）就看交易幣別。
"""

import json
import logging
import re
import time
import urllib.request

log = logging.getLogger(__name__)

URL = ("https://am.jpmorgan.com/FundsMarketingHandler/product-data"
       "?cusip={cusip}&country=tw&role=twetf&language=zh&userLoggedIn=false")

# ISIN 前兩碼 → 市場碼（market_utils 的 YF_SUFFIX／CCY 鍵）
COUNTRY_MARKET = {
    "JP": "JP", "GB": "LN", "DE": "GY", "FR": "FP", "NL": "NA", "CH": "SW", "IT": "IM",
    "ES": "SM", "SE": "SS", "NO": "NO", "DK": "DC", "FI": "FH", "BE": "BB", "AT": "AV",
    "PT": "PL", "IE": "ID", "US": "US",
}
# 發行國對不上時（LU、BM、JE、IL、CY…）改看交易幣別
CCY_MARKET = {"JPY": "JP", "GBP": "LN", "EUR": "NA", "CHF": "SW", "SEK": "SS",
              "NOK": "NO", "DKK": "DC", "USD": "US",
              # 2026-12-15 補：以前這些幣別的股票會被整筆略過（只記 warning）
              "CAD": "CT", "AUD": "AT", "NZD": "NZ", "HKD": "HK", "KRW": "KS", "SGD": "SG", "CNY": "CH"}


def fetch_product(cusip):
    """回傳 fundData dict；失敗（含 3 次重試）回 None。"""
    last = None
    for wait in (0, 5, 15):          # 摩根偶爾回 5xx／斷線
        time.sleep(wait)
        try:
            req = urllib.request.Request(URL.format(cusip=cusip), headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read()).get("fundData") or {}
        except Exception as e:
            last = e
            log.warning(f"Fetch attempt failed: {e}")
    log.error(f"Fetch failed: {last}")
    return None


def data_date_of(fd):
    d = str((fd.get("stringValueWrapper") or {}).get("holdingLatestDate") or "").strip()
    return d if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) else ""


def fund_size(fd, data_date):
    """(淨資產元, 單位數)。淨資產日期與持股日不同就給 (0, 0)。"""
    sc = fd.get("shareClass") or {}
    if str(sc.get("grossAssetClassEffectiveDate") or "") != data_date:
        log.warning(f"淨資產日期 {sc.get('grossAssetClassEffectiveDate')!r} 與持股日 {data_date} 不同，規模先給 0")
        return 0, 0
    return int(float(sc.get("netGrossAssetClass") or 0)), int(float(sc.get("sharesOutstanding") or 0))


def equity_rows(fd):
    return ((fd.get("holdings") or {}).get("pcfEquityHoldings") or {}).get("data") or []


def parse_tw(fd, names=None):
    """台股（00401A）：回傳 (holdings, aum_ntd, units, data_date)；抓不到持股日回空持股。"""
    names = names or {}
    data_date = data_date_of(fd)
    if not data_date:
        return [], 0, 0, ""
    holdings = []
    for row in equity_rows(fd):
        try:
            code = str(row.get("securityTicker") or "").strip()
            shares = int(row.get("shares") or 0)
            if not re.fullmatch(r"\d{4,6}[A-Z]?", code) or shares <= 0:
                continue
            holdings.append({
                "code": code,
                "name": names.get(code) or str(row.get("securityDescription") or "").strip(),
                "shares": shares,
                "weight": round(float(row.get("marketValuePercent") or 0), 2),
            })
        except Exception:
            log.warning(f"Skip row: {row}")
    return (holdings, *fund_size(fd, data_date), data_date)


def market_of(row):
    isin = str(row.get("securityIsin") or "")
    ccy = str(row.get("tradingCcy") or "").upper()
    # 美元計價一律當美股：愛爾蘭／荷蘭註冊但在美國掛牌（ACN 埃森哲、ESTC Elastic），
    # 開曼／加拿大／盧森堡籍的美股也一樣；ISIN 國別不等於上市地。
    # 例外是倫敦掛牌、美元報價（Compass）——摩根目前沒有，出現再像 ab.CODE_REMAP 個別處理
    if ccy == "USD":
        return "US"
    return COUNTRY_MARKET.get(isin[:2]) or CCY_MARKET.get(ccy)


def parse_overseas(fd, names=None):
    """海外（00421A 日本、00422A 歐洲）：代號轉成「TICKER 市場」。回傳 (holdings, aum_ntd, units, data_date)。"""
    names = names or {}
    data_date = data_date_of(fd)
    if not data_date:
        return [], 0, 0, ""
    holdings, skipped = [], []
    for row in equity_rows(fd):
        try:
            ticker = str(row.get("securityTicker") or "").strip().rstrip("/")
            shares = int(row.get("shares") or 0)
            market = market_of(row)
            if not ticker or shares <= 0:
                continue
            if not market:
                skipped.append((ticker, row.get("securityIsin"), row.get("tradingCcy")))
                continue
            code = f"{ticker} {market}"
            holdings.append({
                "code": code,
                "name": names.get(code) or str(row.get("securityDescription") or "").strip(),
                "shares": shares,
                "weight": round(float(row.get("marketValuePercent") or 0), 2),
            })
        except Exception:
            log.warning(f"Skip row: {row}")
    if skipped:
        log.warning(f"{len(skipped)} 檔對不到市場碼，未納入：{skipped[:10]}")
    return (holdings, *fund_size(fd, data_date), data_date)
