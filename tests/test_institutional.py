# -*- coding: utf-8 -*-
"""institutional.py 的官方盤後更正核對（不連網）。"""
import json
import os
import sys
from datetime import date, datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import institutional as I

D = date(2026, 12, 22)


def _party(net):
    return {"buy": 0, "sell": 0, "net": net}


def _summary(net):
    return {"trust": _party(net)}


def _day():
    return {"date": "2026-12-22", "parts": sorted(I.PARTS),
            "summary": {"twse": _summary(1), "tpex": _summary(2)},
            "stocks": {"fields": ["code", "name", "mkt", "close", "foreign", "trust", "dealer"],
                       "rows": [["2330", "台積電", 0, 1000.0, 1, 2, 3], ["6223", "旺矽", 1, 3295.0, 1, -224700, 3]]}}


def _official(trust=-334700):
    return {"twse_sum": _summary(1), "tpex_sum": _summary(2),
            "twse_stk": [["2330", "台積電", 0, 1, 2, 3]], "tpex_stk": [["6223", "旺矽", 1, 1, trust, 3]]}


@pytest.mark.parametrize("ds, last, hour, due", [
    ("2026-12-21", "", 18, True),                    # 過去的日子沒核對過
    ("2026-12-21", "2026-12-21 22:15", 18, True),    # 昨晚核對過，今天再一次
    ("2026-12-21", "2026-12-22 18:00", 21, False),   # 今天核對過就不重複
    ("2026-12-22", "2026-12-22 21:01", 21, False),   # 當天 22:00 前不核對
    ("2026-12-22", "2026-12-22 18:17", 22, True),
    ("2026-12-22", "2026-12-22 22:15", 23, False),
])
def test_recheck_due(ds, last, hour, due):
    assert I.recheck_due(ds, last, datetime(2026, 12, 22, hour, 30)) is due


@pytest.mark.parametrize("hour, newest", [
    (18, date(2026, 12, 21)),     # 傍晚的投信是初版：當天不抓
    (20, date(2026, 12, 21)),
    (21, date(2026, 12, 22)),     # 21:00 那輪起才抓當天
])
def test_today_only_after_fetch_hour(hour, newest):
    assert I.recent_trading_days(2, datetime(2026, 12, 22, hour, 1))[0] == newest


def test_apply_revision_overwrites_changed_values():
    day, off = _day(), _official()
    off["tpex_sum"] = _summary(-9)
    assert I.apply_revision(day, off, {}) == ["上櫃總額", "個股 1 檔"]     # 收盤價沿用原存檔
    assert day["summary"]["tpex"] == _summary(-9)
    assert day["stocks"]["rows"][1] == ["6223", "旺矽", 1, 3295.0, 1, -334700, 3]
    assert I.apply_revision(day, off, {}) == []


def test_apply_revision_rejects_partial_official():
    day, off = _day(), _official()
    off["tpex_stk"] = []
    with pytest.raises(ValueError):
        I.apply_revision(day, off, {})
    assert day["stocks"]["rows"][1][5] == -224700


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(I, "OUT_DIR", str(tmp_path))
    monkeypatch.setattr(I, "STATE", str(tmp_path / "logs" / "checked.json"))
    monkeypatch.setattr(I.tw_prices, "closes_for", lambda ds: {})
    with open(I._path(D), "w", encoding="utf-8") as f:
        json.dump(_day(), f)
    for part, v in _official().items():
        monkeypatch.setattr(I, f"fetch_{part}", lambda d, v=v: v)
    return monkeypatch


def test_recheck_day_writes_and_records(sandbox):
    assert I.recheck_day(D) == ["個股 1 檔"]
    assert I.load_day(D)["stocks"]["rows"][1][5] == -334700
    assert "2026-12-22" in I.load_checked()
    assert list(I.load_day(D)["revised"]) == ["tpex"]      # 只有上櫃的個股投信被更新


def test_recheck_day_keeps_old_when_source_missing(sandbox):
    sandbox.setattr(I, "fetch_tpex_stk", lambda d: None)
    assert I.recheck_day(D) is None
    assert I.load_day(D)["stocks"]["rows"][1][5] == -224700
    assert I.load_checked() == {}


def test_update_issued_shares_writes_and_skips_same_day(tmp_path, monkeypatch):
    p = tmp_path / "issued_shares.json"
    monkeypatch.setattr(I, "SHARES_PATH", str(p))
    monkeypatch.setattr(I, "MIN_SHARES_COUNT", 2)
    calls = []

    def fake_fetch():
        calls.append(1)
        return {"2330": 25932733242, "4540": 115186724}

    monkeypatch.setattr(I, "fetch_issued_shares", fake_fetch)
    assert I.update_issued_shares(today="2026-12-29") is True
    assert len(calls) == 1
    saved = json.loads(p.read_text(encoding="utf-8"))
    assert saved == {"updated": "2026-12-29", "shares": {"2330": 25932733242, "4540": 115186724}}
    # 同一天不重複抓取
    assert I.update_issued_shares(today="2026-12-29") is False
    assert len(calls) == 1
    # 隔天重新抓取
    assert I.update_issued_shares(today="2026-12-30") is True
    assert len(calls) == 2


def test_update_issued_shares_rejects_partial_response(tmp_path, monkeypatch):
    p = tmp_path / "issued_shares.json"
    p.write_text(json.dumps({"updated": "2026-12-28", "shares": {"2330": 100, "2317": 200}}), encoding="utf-8")
    monkeypatch.setattr(I, "SHARES_PATH", str(p))
    monkeypatch.setattr(I, "MIN_SHARES_COUNT", 2)
    monkeypatch.setattr(I, "fetch_issued_shares", lambda: {"2330": 100})
    assert I.update_issued_shares(today="2026-12-29") is False
    saved = json.loads(p.read_text(encoding="utf-8"))
    assert saved["updated"] == "2026-12-28"
    assert saved["shares"] == {"2330": 100, "2317": 200}
