# -*- coding: utf-8 -*-
"""00998A 復華金融股息：希臘市場、美國特別股的查價代號；檔尾「ETF代號」區也要收進來。"""
import importlib
import io

import pandas as pd

from market_utils import ccy_of, is_stock_code, yf_symbol


def test_greek_and_preferred_symbols():
    assert yf_symbol("EUROB", "GA") == "EUROB.AT" and ccy_of("GA") == "EUR"
    assert yf_symbol("MS/PK", "PERP") == "MS-PK" and ccy_of("PERP") == "USD"
    assert yf_symbol("AV/", "LN") == "AV.L"
    assert is_stock_code("EUROB GA") and is_stock_code("MS/PK PERP")


def test_parse_reads_both_sections():
    m = importlib.import_module("check_and_update_00998A")
    df = pd.DataFrame([["日期: 2026/12/3"], ["基金資產淨值"], ["6,520,156,524"], ["基金在外流通單位數"], ["425,609,000"],
                       ["證券代號", "證券名稱", "股數", "金額", "權重(%)"],
                       ["UCG IM", "裕信銀行", "180,000", "1", "7.986%"], [None], ["ETF代號", "ETF名稱", "單位數", "金額", "權重(%)"],
                       ["REM US", "iShares", "190,000", "1", "1.515%"]])
    buf = io.BytesIO()
    df.to_excel(buf, header=False, index=False)
    day, aum, units, h = m.parse_xlsx(buf.getvalue())
    assert (day, aum, units) == ("2026-12-03", 6520156524, 425609000)
    assert [(x["code"], x["shares"], x["weight"]) for x in h] == [("UCG IM", 180000, 7.986), ("REM US", 190000, 1.515)]


def test_fhtrust_quotes_gbp_and_aud_the_other_way_round():
    """復華匯率表：歐元、日圓是「1 美元換多少」，英鎊、澳幣是「1 單位換多少美元」。數字取自 00409A 2026-12-23，官網其他資產 −4.620%。"""
    import alloc_sources
    row = lambda name, amt: {"ftype": "其他資產", "itemName": name, "tot_mvalue": amt}      # noqa: E731
    cash = "扣除應付買入證券款後現金餘額"
    a = alloc_sources.parse_fhtrust({
        "pcf_FundNav": "10,485,042,441", "dDate": "2026/12/23",
        "summary": [{"ftype": "股票", "totRatio": "97.526%"}],
        "result": [row(f"{cash}(AUD)", "-5,487,427"), row(f"{cash}(NTD)", "103,250,253"),
                   row(f"{cash}(USD)", "-12,424,143"), row("應付買回款(NTD)", "-58,103,446")],
        "rate": [{"i_cur": "AUD", "price": "0.6492"}, {"i_cur": "NTD", "price": "33.1130"}, {"i_cur": "EUR", "price": "0.9360"}]})
    assert round(a["cashPct"] + a["netReceivablePct"], 1) == -4.6
