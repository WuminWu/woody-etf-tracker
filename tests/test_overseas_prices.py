# -*- coding: utf-8 -*-
"""海外股價平行查價（etf_core.prefetch_overseas）與未知市場警告。不連網。

用法（專案根目錄）：python -m pytest tests/test_overseas_prices.py
"""
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import etf_core  # noqa: E402
import notify  # noqa: E402

PRICES = {"NVDA": 100.0, "7203.T": 2000.0, "LYC.AX": 15.0, "SAP.DE": 200.0,
          "USDTWD=X": 32.0, "JPYTWD=X": 0.2, "AUDTWD=X": 21.0, "EURTWD=X": 36.0}


@pytest.fixture
def quotes(monkeypatch):
    """假報價：記錄每個代號被查幾次；fail_first 裡的第一次查會失敗。"""
    calls, fail_first, lock = [], set(), threading.Lock()

    def close_on(symbol, as_of=None, period="1d", completed_only=True):
        with lock:
            calls.append(symbol)
            if symbol in fail_first:
                fail_first.discard(symbol)
                return None
        return PRICES.get(symbol)
    monkeypatch.setattr(etf_core, "_close_on", close_on)
    monkeypatch.setattr(etf_core, "_FX_CACHE", {})
    return calls, fail_first


def test_prefetch_same_as_one_by_one(quotes):
    codes = ["NVDA US", "7203 JP", "LYC AU", "SAP GY", "2330", "NVDA US"]
    got = etf_core.prefetch_overseas(codes, "2026-12-22")
    assert set(got) == {"NVDA US", "7203 JP", "LYC AU", "SAP GY"}       # 台股不在這裡查
    assert got == {c: etf_core.get_price(c, "2026-12-22") for c in got}
    assert got["LYC AU"] == 315.0


def test_prefetch_retries_failed_price_and_rate(quotes):
    calls, fail_first = quotes
    fail_first |= {"NVDA", "JPYTWD=X"}
    got = etf_core.prefetch_overseas(["NVDA US", "7203 JP"], "2026-12-22")
    assert got == {"NVDA US": 3200.0, "7203 JP": 400.0}
    assert calls.count("NVDA") == 2


def test_unknown_market_is_zero_not_us_stock(quotes):
    calls, _ = quotes
    assert etf_core.get_price("NVDA ZZ", "2026-12-22") == 0.0           # 以前會查到美股 NVDA
    assert calls == []


def test_unknown_market_warned_once(monkeypatch, tmp_path):
    sent = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(notify, "send_telegram", lambda m, silent=False: sent.append(m) or True)
    rows = [{"code": "ABC ZZ"}, {"code": "2330"}, {"code": "NVDA US"}, {"code": "ES H7", "is_futures": True}]
    etf_core._warn_unknown_markets("00409A", rows)
    etf_core._warn_unknown_markets("00988A", rows)
    assert len(sent) == 1 and "ABC ZZ" in sent[0] and "ES H7" not in sent[0]


@pytest.mark.parametrize("code", ["00984A", "00993A", "00402A", "00412A"])
def test_allianz_skips_browser_when_already_saved(code, monkeypatch):
    """預期的持股日已存檔 → 不開瀏覽器；沒存 → 照常抓。"""
    m = __import__(f"check_and_update_{code}")
    asked, fetched = [], []
    monkeypatch.setattr(m, "fetch_fund_assets", lambda *a: fetched.append(1) or (None, None))
    monkeypatch.setattr(m, "send_telegram", lambda *a, **k: True)
    monkeypatch.setattr(m, "holdings_exist_for", lambda cfg, d: asked.append(d) or True)
    m.main()
    assert fetched == [] and len(asked) == 1
    monkeypatch.setattr(m, "holdings_exist_for", lambda cfg, d: False)
    m.main()
    assert fetched == [1]
