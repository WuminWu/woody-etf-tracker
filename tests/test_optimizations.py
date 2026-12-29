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


def test_build_site_stamps_content_hash():
    assert build_site.main() == 0
    html = open(os.path.join(ROOT, "dist", "index.html"), encoding="utf-8").read()
    assert "?v=40" not in html and "?v=1\"" not in html
    assert "style.css?v=" in html and "js/main.js?v=" in html
    assert os.path.exists(os.path.join(ROOT, "dist", "js", "core", "api.js"))
    assert os.path.exists(os.path.join(ROOT, "dist", "latest_bundle.json"))
    assert os.path.exists(os.path.join(ROOT, "dist", "bigholder_recent.json"))
    assert os.path.exists(os.path.join(ROOT, "dist", "health.json"))
