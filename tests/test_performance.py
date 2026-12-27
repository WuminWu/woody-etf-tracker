# -*- coding: utf-8 -*-
"""performance.py：含息報酬的算法、期間、跨年、新 ETF 的配息回補。不連網。"""
from datetime import date

import pytest

import performance as pf

IPO = {"NEW": ["2026-04-15", 15.0]}


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    monkeypatch.setattr(pf.etf_registry, "get", lambda c: {"code": c, "ipo": IPO.get(c)})
    monkeypatch.setattr(pf.tw_prices, "closes_for", lambda d: {})


def rows(**px):
    """{'d2025_12_31': 10} → {'2025-12-31': [10]}"""
    return {k[1:].replace("_", "-"): [v] for k, v in px.items()}


def test_dividend_is_reinvested_at_reference_price():
    div = {"X": [["2026-06-16", 1.0, 11.0, 10.0]]}
    # 10 → 11（除息前）→ 參考價 10 → 收 10：股價沒漲，含息賺 10%
    assert pf.growth("X", "2025-12-31", "2026-06-30", div) == pytest.approx(1.1)
    assert pf.growth("X", "2026-06-16", "2026-06-30", div) == 1            # 除息日收盤才買，拿不到那次配息
    assert pf.growth("X", "2026-06-15", "2026-06-16", div) == pytest.approx(1.1)


def test_new_etf_starts_from_issue_price_and_counts_dividends():
    r = rows(d2026_04_15=15.2, d2026_12_17=15.0, d2026_12_24=15.31)
    div = {"NEW": [["2026-06-17", 0.404, 17.26, 16.86]]}
    out, from_ipo = pf.returns("NEW", r, div, pf.periods("2026-12-24"))
    assert from_ipo == ["ytd"] and out["ytd"] == round((15.31 * 17.26 / 16.86 / 15 - 1) * 100, 2)
    assert "1w" in out and "6m" not in out and "1y" not in out               # 6/24 沒有收盤價、一年前還沒掛牌


def test_period_before_listing_is_left_out():
    r = rows(d2026_12_10=10.0, d2026_12_17=10.1, d2026_12_24=10.2)
    out, _ = pf.returns("X", r, {}, pf.periods("2026-12-24"))
    assert "1w" in out and "1m" not in out


def test_periods_start_on_trading_days():
    p = {k: (a, b) for k, _t, a, b in pf.periods("2026-12-24")}
    assert p["ytd"] == ("2025-12-31", "2026-12-24") and p["1w"][0] == "2026-12-17" and p["3m"][0] == "2026-09-24"
    assert "y2025" not in p                                                  # 2024 年底的收盤價沒有存
    assert pf.months_back(date(2026, 3, 31), 1) == date(2026, 2, 28) and pf.months_back(date(2027, 1, 4), 1) == date(2026, 12, 4)


def test_first_trading_day_of_next_year():
    """2027/1/4：今年以來從 12/31 重算，2026 全年留下來（含年中掛牌的，從發行價算）。"""
    spans = pf.periods("2027-01-04")
    assert spans[-1][:2] == ("y2026", "2026 全年") and spans[-1][2:] == ("2025-12-31", "2026-12-31")
    out, from_ipo = pf.returns("NEW", rows(d2026_04_15=15.2, d2026_12_31=18.0, d2027_01_04=18.9), {}, spans)
    assert out["ytd"] == 5.0 and out["y2026"] == 20.0 and from_ipo == ["y2026"]   # 全年欄還是要標 *
    old, keys = pf.returns("OLD", rows(d2025_12_31=10.0, d2026_12_31=12.0, d2027_01_04=12.6), {}, spans)
    assert old["ytd"] == 5.0 and old["y2026"] == 20.0 and not keys


def test_every_finished_year_is_kept():
    years = {k: (a, b) for k, _t, a, b in pf.periods("2029-03-01") if k.startswith("y2")}
    assert list(years) == ["y2028", "y2027", "y2026"]
    assert years["y2026"] == ("2025-12-31", "2026-12-31") and years["y2027"] == ("2026-12-31", "2027-12-30")


def test_delisted_etf_keeps_its_years(monkeypatch):
    """2028/6 下市、從 etfs.json 拿掉：2027 全年照留，2028 留到最後交易日。"""
    saved = {}
    data = {"A": rows(d2025_12_31=10, d2026_12_31=12, d2027_12_30=15), "D": rows(d2025_12_31=10, d2026_12_31=8, d2027_12_30=6)}
    pf.keep_years(saved, pf.build({"div": {}}, data, {}), data)
    data["D"].update(rows(d2028_06_30=3.0))
    data["A"].update(rows(d2028_06_30=18.0))
    pf.keep_years(saved, pf.build({"div": {}}, data, {}), data)

    monkeypatch.setattr(pf.etf_registry, "get", lambda c: None if c == "D" else {"code": c, "name": c})
    later = {"A": {**data["A"], **rows(d2028_12_29=21.0, d2029_01_02=21.0)}}
    out = pf.build({"div": {}}, later, {})
    pf.keep_years(saved, out, later)
    assert out["gone"] == {"D": "D"}
    assert out["r"]["D"] == {"y2027": -25.0, "y2026": -20.0, "y2028": -50.0}
    assert out["cut"] == {"y2028": {"D": "2028-06-30"}}                        # 完整的年度不標
    assert saved["2028"]["A"][:2] == [40.0, "2028-12-29"]                     # 還在追蹤的照常更新
    assert pf.json.loads(pf.dump_years(saved)) == saved


def test_liquidation_payout_replaces_the_last_close(tmp_path, monkeypatch):
    """最後收盤 8、清算每單位實拿 7.8：-20% → -22%；只換下市那年，重跑不會重複乘。"""
    data = {"A": rows(d2025_12_31=10, d2026_12_31=12, d2027_06_30=12),
            "D": rows(d2025_12_31=10, d2026_12_31=10, d2027_06_30=8)}
    saved = {}
    pf.keep_years(saved, pf.build({"div": {}}, data, {}), data)
    kept = pf.dump_years(saved)

    (tmp_path / "liq.json").write_text('{"D": 7.8, "A": 11, "X": 5}', encoding="utf-8")
    monkeypatch.setattr(pf, "LIQUID", str(tmp_path / "liq.json"))
    monkeypatch.setattr(pf.etf_registry, "get", lambda c: {"code": c, "name": c} if c == "A" else None)
    monkeypatch.setattr(pf.scale_history, "load_rows", lambda c: data.get(c, {}))
    final = pf.liquidated()
    assert list(final) == ["D"]                                              # 還在清單的、查無收盤價的不套用

    later = {"A": {**data["A"], **rows(d2028_01_03=12)}}
    for _ in range(2):
        out = pf.build({"div": {}}, later, {})
        pf.keep_years(saved, out, later, final)
    assert out["r"]["D"] == {"y2027": -22.0, "y2026": 0.0} and out["liq"] == {"y2027": ["D"]}
    assert saved["2027"]["D"][0] == -20.0 and '"D": [-20.0' in kept          # 存檔維持收盤價版本


def test_liquidation_typo_is_ignored(tmp_path, monkeypatch, capsys):
    """填成總金額、字串、壞掉的 JSON 都不套用。"""
    monkeypatch.setattr(pf, "LIQUID", str(tmp_path / "liq.json"))
    monkeypatch.setattr(pf.etf_registry, "get", lambda c: None)
    monkeypatch.setattr(pf.scale_history, "load_rows", lambda c: rows(d2027_06_30=8))
    for body in ('{"D": 78000}', '{"D": "7.8"}', '{"D": 7.8,}'):
        (tmp_path / "liq.json").write_text(body, encoding="utf-8")
        assert pf.liquidated() == {}
    assert capsys.readouterr().out.count("\n") == 3


def test_broken_archive_is_not_overwritten(tmp_path, monkeypatch):
    (tmp_path / "years.json").write_text("<<<<<<< HEAD", encoding="utf-8")
    monkeypatch.setattr(pf, "YEARS", str(tmp_path / "years.json"))
    with pytest.raises(ValueError):
        pf.load_years()


def test_month_cached_halfway_is_refetched(tmp_path, monkeypatch):
    """12 月的快取停在月中、跨月後才再跑：年底那天要補得回來。"""
    (tmp_path / "tr.json").write_text('{"2027-12-01": 1.0}', encoding="utf-8")
    monkeypatch.setattr(pf, "TR_CACHE", str(tmp_path / "tr.json"))
    monkeypatch.setattr(pf.tw_prices, "_get_json", lambda url: {"data": [["116/12/30", "2.00"]]})
    assert pf.index_levels({"2027-12-30", "2028-01-03"})["2027-12-30"] == 2.0


def test_no_close_yet_in_new_year_still_shows_full_year():
    """年初還沒有新收盤：YTD 的年份跟著收盤價走，顯示去年全年，不是 0%。"""
    price, start, ipo = pf.year_start("OLD", 2026, rows(d2025_12_31=10.0, d2026_12_31=12.0))
    assert (price, start, ipo) == (10.0, "2025-12-31", False)


def test_build_uses_the_day_most_etfs_have_and_marks_benchmark():
    doc = {"div": {}}
    data = {"A": rows(d2025_12_31=10, d2026_12_24=11), "B": rows(d2025_12_31=10, d2026_12_24=9),
            "C": rows(d2025_12_31=10, d2026_12_23=9)}
    out = pf.build(doc, data, {"2025-12-31": 100, "2026-12-24": 130})
    assert out["asof"] == "2026-12-24" and out["bench"]["ytd"] == 30.0
    assert out["r"]["A"]["ytd"] == 10.0 and out["r"]["C"]["ytd"] == -10.0    # 停牌一天的用最近收盤


def test_new_code_refetches_all_dividends(monkeypatch):
    seen = []
    monkeypatch.setattr(pf, "fetch_div", lambda s, e, c: seen.append(s) or {"B": {"2026-06-17": [0.4, 17.26, 16.86]}})
    doc = {"div": {"A": [["2026-03-17", 0.41, 20.27, 19.86]]}}
    pf.sync_div(doc, date(2026, 12, 24), ["A", "B"])
    assert seen == [pf.DIV_FROM]                                             # 清單有新的 ETF → 從頭抓
    assert doc["div"] == {"A": [["2026-03-17", 0.41, 20.27, 19.86]], "B": [["2026-06-17", 0.4, 17.26, 16.86]]}
    pf.sync_div(doc, date(2026, 12, 25), ["A", "B"])
    assert seen[-1] == date(2026, 12, 15)                                    # 之後只回頭看 10 天


def test_guess_next_follows_last_ex_date():
    dist = lambda f, m=(), d=0: {"freq": f, "months": list(m), "day": d}                 # noqa: E731
    paid = lambda *ds: [[d, 0.1, 10, 9.9] for d in ds]                                   # noqa: E731
    today = "2026-12-25"
    assert pf.guess_next(dist("半年配"), paid("2026-10-19"), today) == "2027-04-19"
    assert pf.guess_next(dist("季配息"), paid("2026-06-18", "2026-09-18"), today) == "2027-03-18"   # 12 月沒配，跳到下一季
    assert pf.guess_next(dist("月配息"), paid("2026-12-14"), today) == "2027-01-14"
    assert pf.guess_next(dist("年配息", [1], 19), [], today) == "2027-01-19"               # 沒配過：看設定的月份
    assert pf.guess_next(dist("季配息", [2, 5, 8, 11], 17), [], today) == "2027-02-17"
    assert pf.guess_next(dist("季配息", [3, 6, 9, 12], 20), [], today) == "2027-03-22"     # 遇週末順延
    assert pf.guess_next(dist("年配息"), [], today) is None and pf.guess_next(dist("不配息"), [], today) is None


def test_missing_source_raises(monkeypatch):
    """證交所回錯誤時要丟例外、沿用舊資料，不能當成「沒有人除息」。"""
    monkeypatch.setattr(pf.tw_prices, "_get_json", lambda u: {"stat": "系統忙碌"})
    with pytest.raises(RuntimeError):
        pf.fetch_div(date(2026, 12, 1), date(2026, 12, 24), {"A"})
