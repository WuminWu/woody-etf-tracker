# -*- coding: utf-8 -*-
"""
ab.py — 聯博投信 ETF（00423A 全球高息、00425A 未來龍頭；00404A 動能50 同一套 API）的抓取／解析。

來源：聯博官網的公開 JSON（純 HTTP，無需 Playwright）
  GET https://webapi.alliancebernstein.com/v2/funds/tw/zh-tw/investor/{ISIN}/holdings
  GET https://webapi.alliancebernstein.com/v2/funds/tw/zh-tw/investor/{ISIN}/basket
  - ISIN：00404A TW00000404A5、00423A TW00000423A5、00425A TW00000425A0（TW00000＋代號＋ISIN 檢查碼）
  - 不吃日期參數，永遠回最新一天
  - holdings.domesticHoldings：依 holdingCategory 分段，**只取 holdings-section-equity**
    （holdings-section-options／futures 是掩護性買權與 S&P 500 微型期貨，不納入個股統計，與 00406A 一致）
        asOfDate 是 MM/DD/YYYY（美式）＝持股日
        holding 英文名、holdingCode、holdingShares 股數、holdingPerc 佔淨資產 %、holdingValue（美元）
  - basket：navAsOfDate／asOfDate（YYYY-MM-DD）、aum（元）、shares（單位數，股）；
    日期須與持股日相同才用規模（否則給 0，build_data_json 沿用前一日）
  - **holdingCode 是 Bloomberg 格式**：美股 `EG UN`／`ZM UW`／`MU UQ`（UN 紐約、UW／UQ 那斯達克、UR…）、
    日股 `7550 JT`、加拿大 `WN CT`、澳洲 `QBE AT`、西班牙 `NTGY SQ`、瑞士 `RO SE`、新加坡 `DBS SP`、
    韓國 `005930 KP`、港股 `6 HK`；**台股沒有後綴**（`2330`）。轉成專案的「TICKER 市場」格式見 BBG_MARKET
  - 海外成分股 ETF：持股日是前一個交易日（T+1），etfs.json 的 t1 設 true

股名：官網只有英文名（EVEREST GROUP LTD ORD USD.010000000）。先用其他 ETF 已有的名稱（known_names），
查不到才用精簡英文名。
"""

import json
import logging
import re
import time
import urllib.request

log = logging.getLogger(__name__)

BASE = "https://webapi.alliancebernstein.com/v2/funds/tw/zh-tw/investor/{isin}"

# Bloomberg 交易所後綴 → 專案市場碼（market_utils.YF_SUFFIX／CCY 的鍵）
BBG_MARKET = {
    "UN": "US", "UW": "US", "UQ": "US", "UA": "US", "UR": "US", "UF": "US", "UP": "US", "UV": "US", "US": "US",
    "JT": "JP", "JP": "JP",
    "CT": "CT", "AT": "AT", "NZ": "NZ", "SP": "SG", "HK": "HK",
    "KP": "KS", "KS": "KS", "KQ": "KQ",
    "C1": "CH", "C2": "CH", "CH": "CH",   # 陸股（上海／深圳）一律 CH，見 market_utils.MARKET_ALIAS
    "LN": "LN", "FP": "FP", "GY": "GY", "NA": "NA", "IM": "IM", "SQ": "SM", "SM": "SM",
    "SE": "SW", "DC": "DC", "NO": "NO", "SS": "SS", "FH": "FH", "BB": "BB", "AV": "AV",
    "PL": "PL", "ID": "ID",
}


# Yahoo 報價單位與來源市場對不上的個案：Compass（CPG）的 CPG.L 報價是美元（與聯博 holdingValue／股數相同），
# 不是便士，照倫敦處理會少算 100 倍 → 用 LU（倫敦、美元報價，見 market_utils）
CODE_REMAP = {"CPG LN": "CPG LU"}


def _get_json(url):
    last = None
    for wait in (0, 5, 15):
        time.sleep(wait)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read())
        except Exception as e:
            last = e
            log.warning(f"Fetch attempt failed: {e}")
    log.error(f"Fetch failed: {last}")
    return None


def simplify_en_name(name):
    """精簡英文名：去掉 ORD USD.01…／COM NPV／SERIES C 等冗詞。"""
    n = re.sub(r"\s+(ORD|COM|COMMON|CL|CLASS|SERIES|NPV|SHS|ADR)\b.*$", "", str(name or "").strip(), flags=re.I)
    return n.strip() or str(name or "").strip()


def convert_code(holding_code):
    """Bloomberg 代號 → (專案代號, 說明)；對不上市場回 (None, 原因)。
    台股（無後綴，4~6 碼數字／英數）原樣；其餘 'TICKER 市場'。"""
    parts = str(holding_code or "").strip().split()
    if not parts:
        return None, "空代號"
    if len(parts) == 1:
        return (parts[0], "TW") if re.fullmatch(r"\d{4,6}[A-Z]?", parts[0]) else (None, f"無後綴且非台股：{parts[0]}")
    ticker, suffix = " ".join(parts[:-1]), parts[-1].upper()
    market = BBG_MARKET.get(suffix)
    if not market:
        return None, f"未知交易所 {suffix}"
    ticker = ticker.rstrip("/").replace("/", "-")      # BA/ → BA、BRK/B → BRK-B
    code = f"{ticker} {market}"
    return CODE_REMAP.get(code, code), market


def parse(holdings_json, basket_json, names=None):
    """回傳 (holdings, aum_ntd, units, data_date 'YYYY-MM-DD')；找不到股票段或日期 → 空持股。"""
    names = names or {}
    sec = next((s for s in holdings_json.get("domesticHoldings") or []
                if s.get("holdingCategory") == "holdings-section-equity"), None)
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", str((sec or {}).get("asOfDate") or ""))
    if not sec or not m:
        return [], 0, 0, ""
    data_date = f"{m.group(3)}-{m.group(1)}-{m.group(2)}"

    holdings, skipped = [], []
    for h in sec.get("holdings") or []:
        try:
            shares = int(float(h.get("holdingShares") or 0))
            if shares <= 0:
                continue
            code, info = convert_code(h.get("holdingCode"))
            if not code:
                skipped.append((h.get("holdingCode"), h.get("holding"), info))
                continue
            holdings.append({
                "code": code,
                "name": names.get(code) or simplify_en_name(h.get("holding")),
                "shares": shares,
                "weight": round(float(h.get("holdingPerc") or 0), 2),
            })
        except Exception:
            log.warning(f"Skip row: {h}")
    if skipped:
        log.warning(f"{len(skipped)} 檔對不到市場碼，未納入：{skipped[:10]}")

    aum_ntd, units = 0, 0
    if str((basket_json or {}).get("asOfDate") or "") == data_date:
        aum_ntd = int(float(basket_json.get("aum") or 0))
        units = int(float(basket_json.get("shares") or 0))
    else:
        log.warning(f"basket 日期 {(basket_json or {}).get('asOfDate')!r} 與持股日 {data_date} 不同，規模先給 0")
    return holdings, aum_ntd, units, data_date


def fetch(isin, names=None):
    """回傳 (holdings, aum_ntd, units, data_date)；網路失敗 → (None, 0, 0, "")。"""
    hj = _get_json(BASE.format(isin=isin) + "/holdings")
    if hj is None:
        return None, 0, 0, ""
    bj = _get_json(BASE.format(isin=isin) + "/basket")
    out = parse(hj, bj, names)
    log.info(f"Got {len(out[0])} stocks, date={out[3]}, AUM {out[1]:,} ({out[1] / 1e8:.2f}億), Units {out[2]:,}")
    return out
