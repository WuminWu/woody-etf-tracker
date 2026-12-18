# -*- coding: utf-8 -*-
"""passive_holdings.py／passive_aum_watch.py 的純函式測試（不連網）。"""
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import passive_aum_watch as pw
import passive_holdings as ph

TPE = timezone(timedelta(hours=8))


def test_target_date_after_close_uses_today():
    # 2026-12-17（週四）盤後 → 今天；盤前 → 上一個交易日
    assert ph.target_date(datetime(2026, 12, 17, 21, 0, tzinfo=TPE)) == date(2026, 12, 17)
    assert ph.target_date(datetime(2026, 12, 17, 10, 0, tzinfo=TPE)) == date(2026, 12, 16)


def test_target_date_weekend_uses_friday():
    assert ph.target_date(datetime(2026, 12, 19, 21, 0, tzinfo=TPE)) == date(2026, 12, 18)


def test_validate_rejects_too_few_or_duplicate():
    ok = {"holdings": [{"code": str(2300 + i)} for i in range(6)]}
    ph.validate("X", ok)
    with pytest.raises(ValueError):
        ph.validate("X", {"holdings": [{"code": "2330"}]})
    with pytest.raises(ValueError):
        ph.validate("X", {"holdings": [{"code": "2330"}] * 6})


def test_is_stock_filters_non_stock_rows():
    assert ph._is_stock("2330") and ph._is_stock("00919") and ph._is_stock("6902A")
    assert not ph._is_stock("TWD") and not ph._is_stock("") and not ph._is_stock("TX202701")


def test_int_parsing():
    assert ph._int("NT$ 153,464,271,566") == 153464271566
    assert ph._int("13,524,000.00") == 13524000
    assert ph._int("") is None


def test_candidate_filter():
    base = {"type": "國內成分證券指數股票型基金", "returnType": "standard", "style": "passive"}
    assert pw.is_candidate(base)
    assert not pw.is_candidate({**base, "returnType": "leveraged"})
    assert not pw.is_candidate({**base, "style": "active"})
    assert not pw.is_candidate({**base, "type": "債券及固定收益ETF"})
    assert not pw.is_candidate({**base, "type": "國外成分證券指數股票型基金"})


def test_resolve_nuxt_payload():
    # devalue：索引 1 是 dict，欄位值指向索引 2、3
    arr = [["ShallowReactive", 1], {"code": 2, "n": 3}, "0050", 5, 7]
    out = pw._resolve(arr)(0)
    assert out == {"code": "0050", "n": 5}


def test_diff_flags_proportional_creation(tmp_path, monkeypatch, capsys):
    """單位數 +1%、所有持股也 +1% → 判定為實物申購，不是經理人買賣。"""
    monkeypatch.setattr(ph, "OUT_DIR", str(tmp_path))

    def day(units, k):
        hs = [{"code": str(2300 + i), "name": f"股{i}", "shares": int((1000 + i * 100) * 1000 * k), "weight": 2.0}
              for i in range(10)]
        return {"date": "x", "etfs": {"0050": {"name": "元大台灣50", "units": units, "aum": 1, "nav": 1,
                                               "holdings": hs}}}
    (tmp_path / "2026-12-16.json").write_text(json.dumps(day(1_000_000, 1.0)), encoding="utf-8")
    (tmp_path / "2026-12-17.json").write_text(json.dumps(day(1_010_000, 1.01)), encoding="utf-8")
    assert ph.diff_report("0050") == 0
    assert "實物交付" in capsys.readouterr().out


def test_diff_no_flag_for_real_trades(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ph, "OUT_DIR", str(tmp_path))
    hs0 = [{"code": str(2300 + i), "name": f"股{i}", "shares": 1_000_000, "weight": 2.0} for i in range(10)]
    hs1 = [dict(h, shares=1_000_000 - (50_000 if i < 2 else 0)) for i, h in enumerate(hs0)]
    for d, hs in (("2026-12-16", hs0), ("2026-12-17", hs1)):
        (tmp_path / f"{d}.json").write_text(json.dumps(
            {"date": d, "etfs": {"0056": {"name": "元大高股息", "units": 5_000_000, "holdings": hs}}}), encoding="utf-8")
    ph.diff_report("0056")
    out = capsys.readouterr().out
    assert "實物交付" not in out and "股數有變 2 檔" in out


def test_looks_proportional():
    was = {str(2300 + i): (1000 + i * 100) * 1000 for i in range(10)}
    scaled = {c: int(s * 1.01) for c, s in was.items()}
    assert ph.looks_proportional(scaled, was, 1_010_000, 1_000_000)
    # 單位沒變、或只有少數檔變動 → 不是縮放
    assert not ph.looks_proportional(scaled, was, 1_000_000, 1_000_000)
    few = dict(was, **{"2300": was["2300"] - 50_000, "2301": was["2301"] - 50_000})
    assert not ph.looks_proportional(few, was, 1_000_000, 1_000_000)
    assert not ph.looks_proportional(few, was, 1_010_000, 1_000_000)
