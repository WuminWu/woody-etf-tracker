# -*- coding: utf-8 -*-
"""資產配置：摩根、聯博、第一金、施羅德（數字取自 2026-12-23／24 官網，刪到剩必要欄位）。不連網。"""
import alloc_sources as A
import asset_allocation
import etf_core


def test_jpm_futures_use_notional_not_pnl():
    """官方期貨的 marketValuePercent（0.17%）是未實現損益；曝險要用 口數×指數×每點價值 算。"""
    row = lambda **k: {"marketValuePercent": 0, **k}            # noqa: E731
    a = A.parse_jpm({
        "stringValueWrapper": {"holdingLatestDate": "2026-12-24"}, "shareClass": {"netGrossAssetClass": 4234032335.0},
        "holdings": {
            "pcfEquityHoldings": {"data": [row(marketValuePercent=92.41)]},
            "pcfCashHoldings": {"data": [row(marketValuePercent=8.3796, marketValueBase=354793944.0)]},
            "pcfFutureHoldings": {"data": [row(securityTicker="FTF7", shares=39, securityPrice=38287.0, marketValue=7152600.0,
                                               marketValueBase=7152600.0, marketValuePercent=0.1689, finalLegalMaturityDate="2027-01-20")]},
            "pcfOptionsHoldings": {"data": [row(securityTicker="TWSE 01/20/27 C38100", shares=-480, marketValuePercent=-0.8956)]}}})
    assert (a["dataDate"], a["stockPct"], a["cashPct"]) == ("2026-12-24", 92.41, 8.38)
    assert a["futures"] == [{"code": "TX", "name": "台指期貨", "contracts": 39, "weight": 7.05, "month": "202701"}]
    assert a["options"][0]["name"] == "台指 27/01/20 38100 買權" and a["optionsPct"] == -0.9


def test_jpm_unknown_future_has_no_weight():
    a = A.parse_jpm({"shareClass": {"netGrossAssetClass": 1e9}, "holdings": {
        "pcfEquityHoldings": {"data": [{"marketValuePercent": 95}]},
        "pcfFutureHoldings": {"data": [{"securityTicker": "ESH7", "securityDescription": "S&P500 EMINI", "shares": 3, "securityPrice": 7000,
                                        "marketValue": 1, "marketValueBase": 33, "marketValuePercent": 0.1}]}}})
    assert a["futures"] == [{"code": "ES", "name": "S&P500 EMINI", "contracts": 3}]      # 不知道每點多少錢就不亂算
    assert "futuresNotionalPct" not in a


def ab_group(kind, *rows):
    return {"holdingCategory": f"holdings-section-{kind}", "asOfDate": "12/24/2026",
            "holdings": [dict(zip(("holding", "holdingCode", "holdingPerc", "holdingShares"), r)) for r in rows]}


def test_ab_futures_and_sold_calls_without_cash():
    a = A.parse_ab({"domesticHoldings": [
        ab_group("options", ("台指選擇權01/27 39500 買權", "", "-0.567", -436.0)),
        ab_group("equity", ("台積電", "2330", "90.14", 1.0)),
        ab_group("futures", ("臺股期貨01/27", "", "16.8232", 76.0))], "otherAsset": None}, 3459273769.0)
    assert (a["dataDate"], a["stockPct"], a["cashPct"], a["cashEstimated"]) == ("2026-12-24", 90.14, 9.86, True)
    assert a["futures"] == [{"code": "TX", "name": "台指期貨", "contracts": 76, "weight": 16.82, "month": "202701"}]
    assert a["options"] == [{"name": "台指選擇權01/27 39500 買權", "contracts": -436, "weight": -0.57}]


def test_ab_cash_by_currency(monkeypatch):
    monkeypatch.setattr(A, "_fx_to_twd", lambda c: {"usd": 33.0, "twd": 1.0}.get(c))
    asset = lambda kind, ccy, v: {"allocationObjSecType": f"holdings-section-{kind}",      # noqa: E731
                                  "allocationObjCCY": f"fundinfo-basecurrency-{ccy}" if ccy else "", "allocationObjValue": v}
    a = A.parse_ab({"domesticHoldings": [ab_group("equity", ("X", "X UN", "89.12", 1.0)),
                                         ab_group("futures", ("SP500 MIC EMIN FUTMAR27 19-MAR-2027", "", "17.15", 46.0))],
                    "otherAsset": {"allocationObjSecType": [
                        asset("cash", "usd", 251953.65), asset("cash", "twd", 10218054.0), asset("cash", "", 1167.2),
                        asset("margin", "usd", 666185.04), asset("redemption", "twd", -5034296.0)]}}, 330315248.0)
    assert (a["cashPct"], a["futuresMarginPct"], a["netReceivablePct"]) == (5.61, 6.66, -1.52)
    assert a["futures"][0]["code"] == "MES" and a["futures"][0]["month"] == "202703"


def test_fsitc_and_schroders():
    a = A.parse_fsitc([{"sdate": "2026-12-24", "A": "2330", "B": "台積電", "C": "16.89"},
                       {"A": "現金/存款", "B": "TWD 141,546,541", "C": "5.87"}, {"A": "股票", "B": "88.84%"}, {"A": "其他+負債", "B": "5.87%"}],
                      [{"A": "基金淨資產價值(元)", "B": "TWD 2,411,256,754"}, {"A": "每受益權單位淨資產價值(元)-台幣交易", "B": "10.93"}])
    assert (a["dataDate"], a["stockPct"], a["cashPct"]) == ("2026-12-24", 88.84, 5.87)
    cell = lambda x: f'<span class="percentage">{x}</span>'      # noqa: E731
    b = A.parse_schroders({"fxPcfSubscriptionRedemptionSection": {
        "subscriptionRedemption": {"items": [{"attribute": "netAssets", "value": "224,673,304", "asOfDate": "24.12.2026"}]},
        "holdings": {"groups": [{"title": "&#32929;&#31080;", "rows": [["1", "a", "1", "1", cell("60.99%")], ["2", "b", "1", "1", cell("31.00%")]]},
                                {"title": "&#29694;&#37329;&#21450;&#20445;&#35657;&#37329;", "rows": [["c", "TWD", "18,018,799", cell("8.02%")]]}]}}})
    assert (b["dataDate"], b["stockPct"], b["cashPct"], b["cashAmount"]) == ("2026-12-24", 91.99, 8.02, 18018799)


def test_gap_is_labelled_but_not_called_pending_subscription(monkeypatch, tmp_path):
    """第一金只列到 94.7%：標「未列項目」，但不能說成未入帳的申購款。"""
    monkeypatch.setattr(A, "HOLDINGS_DIR", str(tmp_path))
    monkeypatch.setitem(A.REGISTRY, "T", ("fetch", lambda d: A.make_alloc(1e9, "t", d, stock_pct=88.84, cash_pct=5.87), False))
    a = A.get_alloc("T", "2026-12-24")
    assert a["unlistedPct"] == 5.29 and a["unlistedGap"]
    meta = {"totalShares": 1050, "prevTotalShares": 1000, "flowBaseline": 0.0, "assetAllocation": a}
    line = etf_core.format_flow_line({"holdings": [], "meta": meta})
    assert "新資金尚未投入股票" in line and "申購款" not in line


def test_ctbc_option_exposure_is_not_part_of_nav(monkeypatch, tmp_path):
    """中信的選擇權 −17.29% 是曝險，其他項目加起來已經是 100.8%：不能因此算出 16% 的「未列項目」（00406A 2026-12-24）。"""
    monkeypatch.setattr(A, "HOLDINGS_DIR", str(tmp_path))
    monkeypatch.setitem(A.REGISTRY, "T", ("fetch", lambda d: A.make_alloc(
        1e9, "ctbc", d, stock_pct=77.03, cash_pct=13.96, margin_pct=10.12, recv_pct=-0.32,
        options=[{"name": "買權", "contracts": -17322, "weight": -17.29}]), False))
    assert "unlistedPct" not in A.get_alloc("T", "2026-12-24")


def test_long_option_list_is_shortened():
    a = {"stockPct": 93.2, "optionsPct": -0.34, "options": [{"name": f"買權{i}", "contracts": -i, "weight": -i / 100} for i in range(1, 6)]}
    line = asset_allocation.format_alloc_lines(a)[-1]
    assert "買權5" in line and "買權1 " not in line and "等 5 種" in line
