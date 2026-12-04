# -*- coding: utf-8 -*-
"""收盤價只用已收盤的交易日（etf_core._completed_sessions / _close_on）。

yfinance 盤中就會建立當天那一根日線（Close＝即時成交價）；美股 2026-12-07 起 23 小時交易，
排程時（台灣 18:00＝美東 05:00）可能已有夜盤成交的當天那一根。這些都不能當成收盤價。

用法（專案根目錄）：python -m pytest tests/test_close_on.py
合成資料，不連網。
"""
import os
import sys
from datetime import datetime, timezone

import pandas as pd
import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import etf_core   # noqa: E402
from etf_core import _completed_sessions   # noqa: E402


def bars(tz, days, closes):
    idx = pd.DatetimeIndex([pd.Timestamp(d).tz_localize(tz) for d in days])
    return pd.DataFrame({"Close": closes}, index=idx)


def utc(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


US = bars("America/New_York", ["2026-12-03", "2026-12-04", "2026-12-07"], [150.0, 151.0, 140.0])


def test_us_before_open_drops_today():
    # 台灣 12/7（一）18:00＝美東 05:00：夜盤已開但 12/7 還沒收盤 → 用 12/4（五）收盤
    out = _completed_sessions(US, now=utc("2026-12-07T10:00"))
    assert list(out["Close"]) == [150.0, 151.0]


def test_us_after_close_keeps_today():
    out = _completed_sessions(US, now=utc("2026-12-07T21:30"))   # 美東 16:30
    assert out["Close"].iloc[-1] == 140.0


def test_overnight_row_dated_next_day_dropped():
    # 美東 12/4 22:00（夜盤）若被記成 12/7 那一根：日期在當地今天之後 → 不算
    out = _completed_sessions(US, now=utc("2026-12-05T03:00"))
    assert out["Close"].iloc[-1] == 151.0


def test_asia_after_close_keeps_today():
    jp = bars("Asia/Tokyo", ["2026-12-03", "2026-12-04"], [1.0, 2.0])
    assert _completed_sessions(jp, now=utc("2026-12-04T10:00"))["Close"].iloc[-1] == 2.0   # 東京 19:00
    assert _completed_sessions(jp, now=utc("2026-12-04T03:00"))["Close"].iloc[-1] == 1.0   # 東京 12:00 盤中


def test_europe_midsession_drops_today():
    de = bars("Europe/Berlin", ["2026-12-03", "2026-12-04"], [1.0, 2.0])
    assert _completed_sessions(de, now=utc("2026-12-04T10:00"))["Close"].iloc[-1] == 1.0   # 柏林 11:00


def test_naive_index_untouched():
    naive = pd.DataFrame({"Close": [1.0]}, index=pd.date_range("2026-01-02", periods=1))
    assert _completed_sessions(naive, now=utc("2026-01-02T00:00")) is naive


class _Ticker:
    """period="1d" 只回當天那一根（盤中），"10d" 才有前幾天。"""
    calls = []

    def __init__(self, sym):
        self.sym = sym

    def history(self, period=None, **kw):
        _Ticker.calls.append((self.sym, period))
        today = pd.Timestamp.now(tz="America/New_York").normalize().tz_localize(None)
        days = [today - pd.Timedelta(days=i) for i in (3, 2, 1, 0)]
        df = bars("America/New_York", days, [10.0, 11.0, 12.0, 99.0])
        return df.tail(1) if period == "1d" else df


@pytest.fixture
def fake_yf(monkeypatch):
    _Ticker.calls = []
    monkeypatch.setattr(etf_core.yf, "Ticker", _Ticker)
    # 固定在「美東今天 05:00」（排程時間）：當天那一根尚未收盤
    pre_open = pd.Timestamp.now(tz="America/New_York").normalize() + pd.Timedelta(hours=5)
    monkeypatch.setattr(etf_core, "_completed_sessions",
                        lambda h, now=None: _completed_sessions(h, now=pre_open.to_pydatetime()))


def test_close_on_refetches_when_only_open_session(fake_yf):
    assert etf_core._close_on("NVDA") == 12.0                     # 不是盤中的 99
    assert ("NVDA", "10d") in _Ticker.calls


def test_fx_not_filtered(fake_yf):
    assert etf_core._close_on("USDTWD=X", period="5d", completed_only=False) == 99.0
