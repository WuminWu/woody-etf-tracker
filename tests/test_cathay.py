# -*- coding: utf-8 -*-
"""國泰 cwapi（00400A 類型 J）：Akamai header 與 SearchDate 查歷史日（不連網）。

2026-12-11 起 cwapi 擋非瀏覽器請求（403）：沒 Accept 就擋，自稱 Chrome 還要帶齊
Accept-Language／Origin／Sec-Fetch-*。這裡鎖住 header 組合與歷史日查詢參數。

用法（專案根目錄）：python -m pytest tests/test_cathay.py -q
"""
import importlib
import json
import os
import sys
import urllib.parse

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
import pytest           # noqa: E402
import alloc_sources    # noqa: E402


@pytest.fixture(scope="module")
def mod():
    cwd = os.getcwd()
    try:
        return importlib.import_module("check_and_update_00400A")   # 模組 import 時會 chdir
    finally:
        os.chdir(cwd)


def test_header_set_passes_akamai_rules():
    h = alloc_sources.CATHAY_HDR
    assert h["Accept"].startswith("application/json")
    assert "Chrome/" in h["User-Agent"]
    for k in ("Accept-Language", "Origin", "Referer", "Sec-Fetch-Site", "Sec-Fetch-Mode", "Sec-Fetch-Dest"):
        assert h.get(k), k
    assert "Accept-Encoding" not in h      # urllib 不會自動解壓縮


class FakeResp:
    def __init__(self, payload):
        self.payload = payload
    def read(self):
        return json.dumps(self.payload).encode()
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False


def _fake_api(calls):
    def urlopen(req, timeout=30):
        calls.append(req)
        url = urllib.parse.urlparse(req.full_url)
        q = dict(urllib.parse.parse_qsl(url.query))
        if url.path.endswith("GetETFDetailStockList"):
            if q.get("SearchDate") == "2026/12/12":
                return FakeResp({"returnCode": "4005", "returnMessage": "查無資料", "result": None})
            return FakeResp({"returnCode": "2000", "result": [
                {"stockCode": "2330", "stockName": "台積電", "volumn": "1,378,000", "weights": "10.63"},
                {"stockCode": "現金", "stockName": "現金", "volumn": "0", "weights": "5"}]})
        if url.path.endswith("GetETFAssets"):
            d = q.get("SearchDate", "2026/12/15")
            return FakeResp({"returnCode": "2000", "result": {
                "preDate": d, "fundNav": "26,065,437,076", "fundOutstandingShares": "2,516,140,000"}})
        raise AssertionError(req.full_url)
    return urlopen


def test_fetch_day_uses_search_date_and_browser_headers(mod, monkeypatch):
    calls = []
    monkeypatch.setattr(mod.urllib.request, "urlopen", _fake_api(calls))
    holdings, aum, units = mod.fetch_day("2026-12-11")
    assert holdings == [{"code": "2330", "name": "台積電", "shares": 1378000, "weight": 10.63}]
    assert (aum, units) == (26065437076, 2516140000)
    assets = [c for c in calls if "GetETFAssets" in c.full_url][0]
    assert "SearchDate=2026%2F12%2F11" in assets.full_url
    for c in calls:   # urllib 會把 header 名稱轉成 Capitalize 形式
        assert c.get_header("Accept", "").startswith("application/json")
        assert c.get_header("Sec-fetch-mode") == "cors"


def test_fetch_day_no_data(mod, monkeypatch):
    monkeypatch.setattr(mod.urllib.request, "urlopen", _fake_api([]))
    assert mod.fetch_day("2026-12-12") == ([], 0, 0)
