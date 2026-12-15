# -*- coding: utf-8 -*-
"""sheets_helper.credentials_json：環境變數 → google_sa.json 後備 → ETF_NO_SHEETS 關閉（不連網）。

用法（專案根目錄）：python -m pytest tests/test_sheets_creds.py -q
"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
import pytest          # noqa: E402
import sheets_helper   # noqa: E402


@pytest.fixture
def sa(tmp_path, monkeypatch):
    p = tmp_path / "google_sa.json"
    p.write_text('{"from": "file"}', encoding="utf-8")
    monkeypatch.setattr(sheets_helper, "SA_FILE", str(p))
    monkeypatch.delenv("GOOGLE_SHEETS_CREDENTIALS", raising=False)
    monkeypatch.delenv("ETF_NO_SHEETS", raising=False)
    return p


def test_env_wins(sa, monkeypatch):
    monkeypatch.setenv("GOOGLE_SHEETS_CREDENTIALS", '{"from": "env"}')
    assert sheets_helper.credentials_json() == '{"from": "env"}'


def test_falls_back_to_file(sa):
    # 手動跑爬蟲沒載環境變數：以前回空字串 → 試算表靜默跳過
    assert sheets_helper.credentials_json() == '{"from": "file"}'


def test_no_file_no_env(sa):
    sa.unlink()
    assert sheets_helper.credentials_json() == ""
    assert sheets_helper.get_service() is None


def test_no_sheets_switch_blocks_both(sa, monkeypatch):
    monkeypatch.setenv("GOOGLE_SHEETS_CREDENTIALS", '{"from": "env"}')
    monkeypatch.setenv("ETF_NO_SHEETS", "1")
    assert sheets_helper.credentials_json() == ""
    assert sheets_helper.get_service() is None


def test_backup_dry_run_sets_switch():
    src = open(os.path.join(ROOT, "backup_dry_run.py"), encoding="utf-8").read()
    assert 'env["ETF_NO_SHEETS"] = "1"' in src
