# -*- coding: utf-8 -*-
"""
market_utils.py — 海外持股代號 → yfinance 代號與計價幣別（各海外爬蟲共用）。

持股代號為「TICKER 市場」格式，例如 'NVDA US'、'285A JP'、'000660 KS'、
'300757 CH'、'992 HK'。台股代號無市場後綴，由各爬蟲自行處理（.TW / .TWO）。

特殊規則（2026-09-15 修正）：
  - CH（中國 A 股）：6/9 開頭為上海 → .SS，其餘（0/2/3 開頭）為深圳 → .SZ；幣別 CNY。
  - HK（港股）：yfinance 需補零成 4 位數（992 → 0992.HK）。
  先前各爬蟲沒有 CH、港股也沒補零，00988A 的 300757 CH / 992 HK 因此長期被當成股價 0，
  這兩檔的加減碼金額一直以 0 計入報告。
"""

import re as _re

YF_SUFFIX = {
    "US": "", "JP": ".T", "KS": ".KS", "KP": ".KS", "KQ": ".KQ",
    "HK": ".HK", "GY": ".DE", "GR": ".DE", "FP": ".PA", "LN": ".L",
    "SG": ".SI", "NA": ".AS",
    # 歐洲（2026-12 為摩根 00422A 新增；市場碼沿用 Bloomberg：SW 瑞士、IM 義大利、SM 西班牙、SS 瑞典、
    # NO 挪威、DC 丹麥、FH 芬蘭、BB 比利時、AV 奧地利、PL 葡萄牙、ID 愛爾蘭）
    "SW": ".SW", "IM": ".MI", "SM": ".MC", "SS": ".ST", "NO": ".OL", "DC": ".CO",
    "FH": ".HE", "BB": ".BR", "AV": ".VI", "PL": ".LS", "ID": ".IR",
    # 加拿大／澳洲／紐西蘭（2026-12 為聯博 00423A／00425A 新增）
    # AU＝澳洲的另一種寫法（復華 00409A 的 LYC AU）。刻意不轉成 AT：前一天的持股檔存的是 AU，轉了會變成一賣一買
    "CT": ".TO", "AT": ".AX", "AU": ".AX", "NZ": ".NZ",
    # LU＝倫敦掛牌但 Yahoo 報價是美元（不是便士）：目前只有 Compass（CPG.L）
    "LU": ".L",
    # 希臘；PERP＝美國掛牌的永續特別股（彭博沒有市場碼，'MS/PK PERP'→MS-PK）。2026-12 為復華 00998A 新增
    "GA": ".AT", "PERP": "",
}

CCY = {
    "US": "USD", "JP": "JPY", "KS": "KRW", "KP": "KRW", "KQ": "KRW",
    "HK": "HKD", "GY": "EUR", "GR": "EUR", "FP": "EUR", "NA": "EUR",
    "LN": "GBP", "SG": "SGD", "CH": "CNY",
    "SW": "CHF", "IM": "EUR", "SM": "EUR", "SS": "SEK", "NO": "NOK", "DC": "DKK",
    "FH": "EUR", "BB": "EUR", "AV": "EUR", "PL": "EUR", "ID": "EUR",
    "CT": "CAD", "AT": "AUD", "AU": "AUD", "NZ": "NZD", "LU": "USD",
    "GA": "EUR", "PERP": "USD",
}

# 北歐股別代號：來源不帶連字號（ERICB、NOVOB），Yahoo 要 ERIC-B.ST、NOVO-B.CO。
# 以「結尾是 A／B 且前面至少 3 碼」判斷；少數不是股別的例外列在 _NO_DASH。
_DASH_MARKETS = {"SS", "FH", "DC"}
_NO_DASH = {"ALFA", "TELIA", "PNDORA"}   # 結尾剛好是 A 但不是股別

# 照規則轉出來 Yahoo 仍查不到的個別代號：(市場, 代號) → 完整 yfinance 代號
_YF_OVERRIDE = {
    ("NA", "TEN"): "TEN.MI",          # Tenaris（盧森堡籍、米蘭掛牌）
    ("ID", "AIBG"): "A5G.IR",         # AIB Group
    ("FH", "NDA"): "NDA-FI.HE",       # Nordea（赫爾辛基）
    ("SS", "TIGO"): "TIGO-SDB.ST",    # Millicom 瑞典存託憑證
    ("SG", "DBS"): "D05.SI",          # 星展銀行（新加坡交易所代號 D05）
}


# 同一個市場的別名 → 專案統一碼。陸股 Bloomberg 交易所碼 C1（上海）／C2（深圳）一律轉成 CH：
# yf_symbol、is_stock_code、日報與跨 ETF 比對只認 CH（allianz.py 已這樣做；2026-12-15 野村 00420A 出現 688256 C1，
# 沒轉就查不到價、日報也不算它是個股）
MARKET_ALIAS = {"C1": "CH", "C2": "CH"}


def normalize_code(code):
    """'688256 C1' → '688256 CH'；其他代號原樣。"""
    parts = str(code or "").split()
    if len(parts) == 2 and parts[1].upper() in MARKET_ALIAS:
        return f"{parts[0]} {MARKET_ALIAS[parts[1].upper()]}"
    return str(code or "").strip()


def known_market(market):
    """市場碼有沒有對照。沒有的話 yf_symbol 會把它當成美股代號，可能抓到同名的另一家公司，
    所以查價前要先問這個（etf_core.get_price、sync_corp_actions）。"""
    return market.upper() in YF_SUFFIX or market.upper() in CCY


def yf_symbol(base, market):
    """'300757','CH' → '300757.SZ'；'992','HK' → '0992.HK'；'NVDA','US' → 'NVDA'。"""
    m = market.upper()
    if (m, base) in _YF_OVERRIDE:
        return _YF_OVERRIDE[(m, base)]
    if m in _DASH_MARKETS and base not in _NO_DASH and _re.fullmatch(r"[A-Z0-9]{3,}[AB]", base):
        base = f"{base[:-1]}-{base[-1]}"
    base = base.rstrip("/")           # 倫敦股票 BP/、RR/ → BP、RR
    if m == "PERP":
        return base.replace("/", "-")
    if m == "CH":
        return f"{base}.SS" if base[:1] in ("6", "9") else f"{base}.SZ"
    if m == "HK":
        return f"{base.zfill(4)}.HK" if base.isdigit() else f"{base}.HK"
    return f"{base}{YF_SUFFIX.get(m, '')}"


def ccy_of(market):
    """市場碼 → 計價幣別；未知市場預設 USD。"""
    return CCY.get(market.upper(), "USD")


# 非股票部位（期貨、現金等）不可混進個股統計。
# 00993A 的持股清單含一筆 'TX 台指期貨'（19 口、權重約 1~2%），yfinance 無此代號 → 價格 0；
# 2026-05-15 它口數變動時，日報把它當成「新建倉」的股票列出，
# 且 daily_digest._best_amount 會在 diffAmount=0 但股數有變動時用『權重×淨資產』回推金額，
# 可能報出憑空推算的巨額「台指期貨」交易。
_TW_STOCK = _re.compile(r'^[0-9]{4,6}[A-Z]?$')


def is_stock_code(code):
    """判斷是否為個股代號。台股為 4~6 碼數字(+英文)；海外為「TICKER 市場」且市場碼已知。

    期貨（TX）、現金等非股票部位一律回傳 False，不納入個股統計。
    """
    c = str(code or '').strip()
    if not c:
        return False
    parts = c.split()
    if len(parts) == 1:
        return bool(_TW_STOCK.match(c))
    if len(parts) == 2:
        return known_market(parts[1])
    return False
