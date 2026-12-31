# -*- coding: utf-8 -*-
"""digest_view.py：每日日報的判斷規則（合成資料，不連網、不發訊息）。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")))

import digest_view as dv   # noqa: E402
import etf_registry   # noqa: E402
from asset_allocation import attach_delta, format_alloc_lines   # noqa: E402

DAY = "2026-12-31"
HOUSE = {"A": "甲", "A2": "甲", "B": "乙", "C": "丙", "D": "丁"}


def hold(code, now, was, price=100.0, prev_price=100.0, name=None):
    """股數用張。"""
    return {"code": code, "name": name or f"股{code}", "shares": now * 1000, "prevShares": was * 1000, "price": price,
            "prevPrice": prev_price, "diffShares": (now - was) * 1000, "diffAmount": (now - was) * 1000 * price,
            "todayWeight": 5 if now else 0, "yestWeight": 5 if was else 0}


KEEP = [hold(c, 100, 100) for c in ("9001", "9002", "9003", "9004", "9005", "9006")]   # 沒動的持股，避免被當成首日資料


def fund(*holdings, units=1000, prev_units=1000, cap=100, **meta):
    return {"holdings": [*KEEP, *holdings], "meta": {"dataDate": DAY, "totalShares": units, "prevTotalShares": prev_units,
                                                    "totalMarketCap": cap, **meta}}


@pytest.fixture
def make(monkeypatch):
    def build(etf_data, snaps=(), files=None, volume=None, disposal=(), tw=True, contributors=()):
        monkeypatch.setattr(dv, "load_snaps", lambda before: list(snaps))
        monkeypatch.setattr(dv, "_jload", lambda name: (files or {}).get(name, {}))
        monkeypatch.setattr(dv.tw_prices, "volumes_for", lambda *a, **k: volume or {})
        monkeypatch.setattr(dv.disposal, "load", lambda: list(disposal))
        monkeypatch.setattr(dv.etf_registry, "houses", lambda: HOUSE)
        monkeypatch.setattr(dv.etf_registry, "codes", lambda *a: sorted(etf_data))
        monkeypatch.setattr(dv.redemption, "recent", lambda *a, **k: None)
        updated = [c for c in etf_data if c not in contributors]
        v = dv.View(DAY, etf_data, updated, contributors, updated, tw)
        return v, dv.render(v, "標題", "副標", "來源")
    return build


def test_same_house_counts_once_and_tiny_trades_do_not_count(make):
    v, msg = make({"A": fund(hold("2330", 700, 100)), "A2": fund(hold("2330", 700, 100)), "B": fund(hold("2330", 700, 100))})
    assert v.stocks["2330"].houses(1, HOUSE) == {"甲", "乙"}
    assert "一起買" not in msg
    v, _ = make({"A": fund(hold("2330", 700, 100)), "B": fund(hold("2330", 700, 100)), "C": fund(hold("2330", 101, 100))})
    assert v.stocks["2330"].houses(1, HOUSE) == {"甲", "乙"}          # C 只買 1 張（10 萬）
    _, msg = make({c: fund(hold("2330", 700, 100)) for c in "ABC"})
    assert "3 家買 1.8億（明細見上）" in msg


def test_inflow_explains_buying(make):
    # 申購 10 億、淨買 6 億 → 最多全部都是申購的錢；B 沒有申購，主動賣 1 億
    v, msg = make({"A": fund(hold("2330", 6100, 100), units=1000, prev_units=900), "B": fund(hold("2317", 100, 1100))})
    assert v.by_inflow == pytest.approx(6e8) and v.by_redeem == 0
    assert "申購最多解釋 6.0億買超、贖回最多解釋 0.0億賣超；扣掉後經理人主動淨 -1.0億" in msg
    assert "申贖較大：A 申購 10.0億（+11.1%）" in msg


def test_redemption_only_listed_when_it_matters(make):
    _, msg = make({"A": fund(hold("2330", 100, 6100), units=1000, prev_units=1000)})
    assert "被贖回逼的" not in msg
    _, msg = make({"A": fund(hold("2330", 100, 6100), units=900, prev_units=1000)})
    assert "A 今天賣 6.0億，今天的賣超最多 100% 是贖回造成→ 可能是贖回" in msg


def test_futures_total_across_months_and_hedge_note(make):
    prev = {"futures": [{"code": "TX", "contracts": 4970, "weight": 20.73, "month": "202701"},
                        {"code": "TX", "contracts": 830, "weight": 3.45, "month": "202612"}]}
    now = {"stockPct": 80, "netAsset": 2e11, "futures": [{"code": "TX", "name": "臺股期貨", "contracts": 5050, "weight": 20.13}],
           "options": [{"code": "TXO", "contracts": -100, "weight": -1}]}
    attach_delta(now, prev)
    assert now["delta"]["futuresContracts"] == {"TX": -750} and now["delta"]["futures"] == {"TX": -4.05}
    _, msg = make({"A": fund(hold("2330", 700, 100), assetAllocation=now)})
    assert "台指期（不在買賣超裡）：A 減 750 口（約 -59.8億）。A 同時有賣買權" in msg


def test_rolling_is_not_a_trade_and_closing_is():
    dec, jan = {"code": "TX", "name": "台指期貨", "contracts": 643, "weight": 1.98, "month": "2026/12"}, \
               {"code": "TX", "name": "台指期貨", "contracts": 890, "weight": 2.75, "month": "2027/01"}
    old = {"code": "TX", "name": "台指期貨", "contracts": 1533, "weight": 4.69, "month": "2026/12"}
    rolling = attach_delta({"stockPct": 90, "futures": [jan, dec]}, {"futures": [old]})
    assert rolling["delta"]["futuresContracts"] == {"TX": 0}
    line = next(x for x in format_alloc_lines(rolling) if "期貨曝險" in x)
    assert line.count("TX ") == 1 and "1,533 口" in line and "4.73%" in line
    assert attach_delta({"futures": []}, {"futures": [old]})["delta"]["futuresContracts"] == {"TX": -1533}
    assert "futuresContracts" not in (attach_delta({"stockPct": 1}, {"stockPct": 1, "futures": [old]}).get("delta") or {})


def snap(day, **etfs):
    return day, {e: {"meta": {"dataDate": day, "totalMarketCap": 100, "totalShares": 1000}, "holdings": hs} for e, hs in etfs.items()}


def test_streak_five_days_and_vanished_position(make):
    # 12/28 建立基準；12/29 買 1 億、12/30 整檔賣光（快照裡消失）→ 今天又買
    snaps = [snap("2026-12-28", A=[*KEEP, hold("2330", 1000, 1000)]), snap("2026-12-29", A=[*KEEP, hold("2330", 2000, 1000)]),
             snap("2026-12-30", A=KEEP)]
    v, msg = make({"A": fund(hold("2330", 1000, 0))}, snaps)
    assert v.past["2330"][0] == pytest.approx(-5e8) and v.past["2330"][1] == pytest.approx(1e8)      # 賣光用權重 5% × 100 億
    assert "前 4 日賣 4.0億，今天轉買" in msg and "A 新建倉 1,000張（占基金 1.0%）" in msg
    assert dv.streak(1, [2, 3, -1, 5]) == 3 and dv.streak(-1, [2]) == 1


def test_overseas_fund_does_not_count_todays_snapshot_twice(make):
    # 海外 ETF 資料日是前一天，那天的快照就是「今天這份」，不能再算進前幾天
    late = {"holdings": [*KEEP, hold("2330", 1100, 100)], "meta": {"dataDate": "2026-12-30", "totalMarketCap": 100}}
    snaps = [snap("2026-12-29", D=[*KEEP, hold("2330", 100, 100)]), snap("2026-12-30", D=[*KEEP, hold("2330", 1100, 100)])]
    v, _ = make({"A": fund(hold("2317", 700, 100)), "D": late}, snaps, contributors=("D",))
    assert v.stocks["2330"].net == pytest.approx(1e8) and not any(v.past.get("2330", [0]))


def test_stock_line_shows_cut_loss_volume_and_opposite_side(make):
    files = {"cost_basis.json": {"A": {"2330": {"avgCost": 200}}}, "price_cache/2026-12-30.json": {"2330": 111.0},
             "stock/index.json": {"2330": "台積電"}}
    _, msg = make({"A": fund(hold("2330", 1000, 4000)), "B": fund(hold("2330", 1100, 100))}, files=files,
                  volume={"2330": [10_000_000, False]}, disposal=[["2330", "2026-12-30", "2026-12-31", "2027-01-08"]])
    assert "1. 台積電 2330　-2.0億（股價 -9.9% 跌停）" in msg
    assert "A -3,000張（砍掉 75%，估虧 50%）、B +1,000張（持股多 1000%）｜占成交量 30%｜處置到 1/8" in msg


def test_no_price_change_on_ex_dividend_day(make):
    _, msg = make({"A": fund(hold("2330", 700, 100, 90))}, volume={"2330": [10 ** 9, True]})
    assert "股價" not in msg


def test_unknown_cost_is_left_out(make):
    snaps = [snap("2026-12-29", A=[*KEEP, hold("2330", 1000, 1000)]), snap("2026-12-30", A=[*KEEP, hold("2330", 1000, 1000)])]
    _, msg = make({"A": fund(hold("2330", 0, 1000, 50))}, snaps)
    assert "A 清倉 1,000張" in msg and "估" not in msg          # 追蹤前就持有，成本不明
    snaps = [snap("2026-12-29", A=KEEP), snap("2026-12-30", A=[*KEEP, hold("2330", 1000, 0)])]
    _, msg = make({"A": fund(hold("2330", 0, 1000, 50))}, snaps)
    assert "A 清倉 1,000張（估虧 50%）" in msg                   # 賣光後 cost_basis 沒紀錄，由快照推


def test_split_ranked_by_money_and_dividend_notice(make):
    big = [hold(f"80{i:02}", 9000 + i, 100) for i in range(12)]      # 把前幾名占滿，對作才會單獨列
    out = [hold(f"70{i:02}", 100, 9000 + i) for i in range(12)]
    files = {"performance.json": {"next": {"A": ["2027-01-04", 0.138], "B": ["2027-03-16", None]}}}
    _, msg = make({"A": fund(*big, hold("2383", 1100, 100), etfPrice=6.27), "B": fund(*out, hold("2383", 100, 1000))}, files=files)
    assert "- 股2383 2383　A 買 1.0億 ↔ B 賣 0.9億" in msg
    assert "快除息：A 1/4（0.138 元，約 2.2%）。" in msg and "3/16" not in msg


def test_every_etf_has_a_known_house():
    assert [c for c, h in etf_registry.houses().items() if h == c] == [], "新投信要加進 etf_registry.HOUSES"
