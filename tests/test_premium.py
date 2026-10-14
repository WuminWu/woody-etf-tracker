# -*- coding: utf-8 -*-
"""淨值與折溢價（build_data_json 的 meta.nav／meta.premium）。

用法（專案根目錄）：python tests/test_premium.py
不連網：查價用 price_fn，ETF 報價換成固定值。
"""
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
import pytest     # noqa: E402
import etf_core   # noqa: E402
import notify     # noqa: E402

QUOTE = {}


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """測試期間才替換（模組層級替換會在 pytest 收集階段就漏到其他測試）。"""
    monkeypatch.setattr(notify, "send_telegram", lambda *a, **k: True)
    monkeypatch.setattr(etf_core, "etf_quote",
                        lambda cfg, as_of=None, known_prev=None, close_on=None: dict(QUOTE))


def run(cfg, aum, units, close_on):
    d = tempfile.mkdtemp(prefix="prem_")
    os.makedirs(os.path.join(d, "holdings"))
    os.chdir(d)
    try:
        QUOTE.clear()
        QUOTE.update({"ytd": "1.00", "etfPrice": 31.19, "priceChange": 0.0, "prevPrice": 31.06,
                      "priceDate": "2026-10-14", "closeOn": close_on})
        h = [{"code": str(1000 + i), "name": f"S{i}", "shares": 1000, "weight": 2.0} for i in range(48)]
        w = etf_core.build_data_json(cfg, h, h, "2026-10-14", aum_ntd=aum, units=units,
                                     price_fn=lambda c: 10.0)
        return w["meta"]
    finally:
        os.chdir(ROOT)
        shutil.rmtree(d)


def test_official_units():
    # 00981A 10/14：規模 282,746,692,069、單位 9,066,709,000 → 淨值 31.185、收盤 31.19 → +0.02%
    m = run(etf_core.FundConfig(code="00981A"), 282_746_692_069, 9_066_709_000, 31.19)
    assert abs(m["nav"] - 31.185) < 0.001 and m["premium"] == 0.02, m


def test_units_in_zhang():
    m = run(etf_core.FundConfig(code="00993A", units_are_zhang=True), 10_056_000_000, 714_591, 14.06)
    assert m["nav"] and abs(m["premium"] - (14.06 / (10_056_000_000 / 714_591_000) - 1) * 100) < 0.01, m


def test_no_close_on_data_date():
    m = run(etf_core.FundConfig(code="00981A"), 282_746_692_069, 9_066_709_000, None)
    assert m["nav"] is None and m["premium"] is None, "Yahoo 缺當天日線時不算折溢價"


def test_derived_units_skipped():
    # 來源沒給單位數 → 用規模÷股價反推，折溢價必為 0，不顯示
    m = run(etf_core.FundConfig(code="00987A"), 2_366_000_000, 0, 17.12)
    assert m["premium"] is None, m
    # 來源張數與反推差太多被換掉的也一樣
    m = run(etf_core.FundConfig(code="00987A", aum_derive_check=True), 2_366_000_000, 13_819_500_000, 17.12)
    assert m["premium"] is None, m


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok ", name)
    print("OK")
