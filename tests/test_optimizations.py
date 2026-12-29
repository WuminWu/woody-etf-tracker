# -*- coding: utf-8 -*-
"""跨專案整合與系統優化模組測試（不連網）：
- screener.remote() Local-First + HTTP ETag 304 fallback
- health.collect() 跨專案新鮮度與時間寬容度
- export_latest_bundle.build() 與各別 data_00*A.json 一致性
- bigholder_export.split_recent() 分層聯集完整性
- run_scrapers.provider_group() 同投信串行分組與互不衝突
- build_site._stamp_index() 自動 content-hash 破快取
"""
import json
import os
import sys
from datetime import datetime

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import bigholder_export as bx   # noqa: E402
import build_site             # noqa: E402
import export_latest_bundle as elb  # noqa: E402
import health                 # noqa: E402
import run_scrapers           # noqa: E402
import screener as sc         # noqa: E402


def test_screener_remote_prefers_local_file(tmp_path, monkeypatch):
    """本機 data.js 存在時直接讀取，絕不發外網請求。"""
    local = tmp_path / "data.js"
    local.write_text('window.CHIPS_DATA = {"dates":["20261224"],"stocks":[]};', encoding="utf-8")
    monkeypatch.setattr(sc, "CACHE", str(tmp_path / "cache"))

    def forbid(*args, **kwargs):
        raise AssertionError("本機存在時不該呼叫 requests.get")

    monkeypatch.setattr(sc.requests, "get", forbid)
    got = sc.remote("https://example.invalid/data.js", "chips.json", str(local))
    assert got == {"dates": ["20261224"], "stocks": []}


def test_screener_remote_uses_etag_304_when_local_missing(tmp_path, monkeypatch):
    """雲端無本機檔時走 ETag 條件請求，304 直接沿用快取。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "chips.json").write_text('{"dates":["20261224"],"ok":1}', encoding="utf-8")
    (cache / "chips.json.etag").write_text('"abc123"', encoding="utf-8")
    monkeypatch.setattr(sc, "CACHE", str(cache))
    seen_headers = {}

    class Resp:
        status_code = 304
        headers = {}

    def fake_get(url, headers=None, timeout=60):
        seen_headers.update(headers or {})
        return Resp()

    monkeypatch.setattr(sc.requests, "get", fake_get)
    got = sc.remote("https://example.invalid/data.js", "chips.json", str(tmp_path / "missing.js"))
    assert seen_headers.get("If-None-Match") == '"abc123"'
    assert got == {"dates": ["20261224"], "ok": 1}


def test_bigholder_split_recent_preserves_all_rows():
    data = {
        "date": "2026-12-29",
        "cols": ["date", "code"],
        "rows": [
            ["2026-12-28", "2330"],
            ["2026-01-05", "2317"],
            ["2025-12-28", "2454"],   # 剛好超過 365 天
            ["2024-06-01", "2308"],
        ],
    }
    recent, meta, archive = bx.split_recent(data, days=365)
    assert [r[1] for r in recent["rows"]] == ["2330", "2317"]
    assert [r[1] for r in archive["rows"]] == ["2454", "2308"]
    assert meta["totalCount"] == 4 and meta["hasArchive"] is True
    assert recent["rows"] + archive["rows"] == data["rows"]


def test_latest_bundle_matches_individual_data_files():
    bundle = elb.build()
    assert bundle["count"] >= 40
    sample = next(iter(bundle["etfs"]))
    indiv = json.load(open(os.path.join(ROOT, f"data_{sample}.json"), encoding="utf-8"))
    assert bundle["etfs"][sample]["meta"] == indiv["meta"]
    assert len(bundle["etfs"][sample]["holdings"]) == len(indiv["holdings"])


def test_run_scrapers_groups_same_provider_together():
    g_allianz = {run_scrapers.provider_group(os.path.join(ROOT, f"check_and_update_{c}.py"))
                 for c in ("00993A", "00984A", "00412A", "00402A")}
    assert len(g_allianz) == 1, f"安聯四檔應串行在同一組：{g_allianz}"
    g_ctbc = {run_scrapers.provider_group(os.path.join(ROOT, f"check_and_update_{c}.py"))
              for c in ("00995A", "00406A", "00983A")}
    assert len(g_ctbc) == 1, f"中信三檔應串行在同一組：{g_ctbc}"
    g_ez = {run_scrapers.provider_group(os.path.join(ROOT, f"check_and_update_{c}.py"))
            for c in ("00981A", "00403A", "00988A", "00411A")}
    assert len(g_ez) == 1, f"統一四檔應串行在同一組：{g_ez}"


def test_health_collect_structure_and_stale_detection(monkeypatch):
    # 固定時間在 2026-12-29 16:30（傍晚開跑前），確認回傳結構完整
    d = health.collect(now=datetime(2026, 12, 29, 16, 30))
    assert d["ltd"] == "2026-12-29"
    expected_tabs = {"holdings", "inst", "trust", "buyback", "screen", "bigholder", "mainforce", "insider", "chips", "bias"}
    assert set(d["tabs"]) == expected_tabs
    assert d["staleCount"] == sum(not v["ok"] for v in d["tabs"].values())


def test_build_site_stamps_content_hash_and_headers():
    assert build_site.main() == 0
    html = open(os.path.join(ROOT, "dist", "index.html"), encoding="utf-8").read()
    assert "?v=40" not in html and "?v=1\"" not in html
    import re
    m_css = re.search(r'assets/([0-9a-f]{8})/style\.css', html)
    m_js = re.search(r'assets/([0-9a-f]{8})/js/main\.js', html)
    assert m_css and m_js, "dist/index.html 應指向內容雜湊目錄 /assets/<hash>/"
    assert os.path.exists(os.path.join(ROOT, "dist", "assets", m_css.group(1), "style.css"))
    assert os.path.exists(os.path.join(ROOT, "dist", "assets", m_js.group(1), "js", "core", "api.js"))
    headers = open(os.path.join(ROOT, "dist", "_headers"), encoding="utf-8").read()
    assert "/assets/*" in headers and "immutable" in headers and "X-Content-Type-Options: nosniff" in headers
    assert not os.path.exists(os.path.join(ROOT, "dist", "bigholder.json")), "不應重複打包舊 bigholder.json"
    assert os.path.exists(os.path.join(ROOT, "dist", "latest_bundle.json"))
    assert os.path.exists(os.path.join(ROOT, "dist", "bigholder_recent.json"))
    assert os.path.exists(os.path.join(ROOT, "dist", "health.json"))


def test_export_snapshots_write_if_changed_preserves_mtime(tmp_path):
    import export_snapshots as es
    p = tmp_path / "2026-12-29.json"
    assert es._write_if_changed(p, '{"a":1}') is True
    os.utime(p, (1_700_000_000, 1_700_000_000))
    assert es._write_if_changed(p, '{"a":1}') is False
    assert int(p.stat().st_mtime) == 1_700_000_000
    assert es._write_if_changed(p, '{"a":2}') is True


def test_screener_fingerprint_ignores_mtime_only_touch(tmp_path, monkeypatch):
    f = tmp_path / "sample.json"
    f.write_text('{"k":1}', encoding="utf-8")
    monkeypatch.setattr(sc, "HASH_CACHE", str(tmp_path / "hash_cache.json"))
    sig1 = sc._stat_sig([str(f)])
    # 只碰觸 mtime 不改內容，內容雜湊指紋必須維持一致
    os.utime(f, (f.stat().st_atime + 60, f.stat().st_mtime + 60))
    sig2 = sc._stat_sig([str(f)])
    assert sig1 == sig2
    f.write_text('{"k":2}', encoding="utf-8")
    sig3 = sc._stat_sig([str(f)])
    assert sig3 != sig1


def test_etf_core_skips_futures_codes(monkeypatch):
    import etf_core
    called = []
    monkeypatch.setattr(etf_core, "_close_on", lambda *a, **kw: called.append(a))
    monkeypatch.setattr(etf_core.tw_prices, "close", lambda *a, **kw: None)
    assert etf_core.get_price("WTX202701") == 0.0
    assert etf_core.get_price("TX") == 0.0
    assert etf_core.get_price("MTX202701") == 0.0
    assert called == []


def test_notify_send_gap_private_vs_group(monkeypatch):
    import notify
    monkeypatch.setattr(notify, "_MIN_SEND_GAP", 4.0)
    assert notify._send_gap("123456789") == notify._PRIVATE_SEND_GAP
    assert notify._send_gap("-100123456789") == notify._GROUP_SEND_GAP
    monkeypatch.setattr(notify, "_MIN_SEND_GAP", 0.0)
    assert notify._send_gap("123456789") == 0.0


def test_stock_pages_mainforce_table_merges_market_and_chip(tmp_path, monkeypatch):
    import stock_pages as sp
    (tmp_path / "price_cache").mkdir()
    (tmp_path / "price_cache" / "chip_market.json").write_text(json.dumps({
        "date": "2026-12-29",
        "stocks": {
            "2330": [0.12, -0.45, -0.8, -1.25, -5000, -18000, 7, 20, 20000000],
            "2383": [1.5, 3.2, 4.1, 6.8, 1200, 3500, 14, 20, 120000],
        },
    }), encoding="utf-8")
    (tmp_path / "chip.json").write_text(json.dumps({
        "date": "2026-12-29",
        "cols": ["code", "name", "pct", "lots", "up", "days", "max1", "turn", "chg", "float"],
        "rank": {"20": {"rows": [["2383", "台光電", 6.8, 3500, 14, 20, 22, 12.1, 1.2, 120000]]}},
        "digest": {"new": [], "all": [{"code": "2383"}], "quiet": [{"code": "2383"}]},
    }), encoding="utf-8")
    monkeypatch.setattr(sp, "ROOT", str(tmp_path))
    d, tbl = sp.mainforce_table()
    assert d == "2026-12-29"
    # 負數賣壓個股也有全市場吃貨%
    assert tbl["2330"]["p"] == [0.12, -0.45, -0.8, -1.25]
    assert tbl["2330"]["l"] == [-5000, -18000]
    # 上榜股同時帶有榜單名次與摘要標籤
    assert tbl["2383"]["r"] == {"20": 1}
    assert set(tbl["2383"]["t"]) == {"all", "quiet"}
