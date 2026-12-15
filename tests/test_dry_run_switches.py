# -*- coding: utf-8 -*-
"""backup_dry_run 試跑的關閉開關：ETF_NO_TELEGRAM 擋 Telegram（即使 .env 讀回 token）、
子程序 env 有設兩個開關、本程序的 --report 不受影響（不連網）。

用法（專案根目錄）：python -m pytest tests/test_dry_run_switches.py -q
"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
import notify   # noqa: E402


def _no_network(*a, **k):
    raise AssertionError("不該連到 Telegram")


def test_switch_blocks_send_even_with_token(monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "TEST")      # 模擬爬蟲 load_dotenv(.env) 讀回 token
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setenv("ETF_NO_TELEGRAM", "1")
    monkeypatch.setattr(notify.urllib.request, "urlopen", _no_network)
    assert notify.send_telegram("📊 試跑訊息") is False
    assert notify.send_update_notification("00400A", "📊 持股更新", 254.55) is False
    assert "試跑訊息" in capsys.readouterr().out


def test_backup_dry_run_child_env(monkeypatch):
    import backup_dry_run as b
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "TEST")
    monkeypatch.setenv("GOOGLE_SHEETS_CREDENTIALS", "{}")
    monkeypatch.delenv("ETF_NO_TELEGRAM", raising=False)
    seen = {}

    def fake_try_one(entry, env):
        seen.update(env)
        return entry["code"], True, "ok"

    monkeypatch.setattr(b, "try_one", fake_try_one)
    monkeypatch.setattr(b, "etfs", lambda: [{"code": "00400A", "script": "x.py"}])
    monkeypatch.setattr(b, "report", lambda results, send: 0)
    assert b.main(["--force"]) == 0
    assert seen["ETF_NO_TELEGRAM"] == "1" and seen["ETF_NO_SHEETS"] == "1"
    assert "TELEGRAM_BOT_TOKEN" not in seen and "GOOGLE_SHEETS_CREDENTIALS" not in seen
    assert os.environ.get("ETF_NO_TELEGRAM") is None          # 本程序（--report 摘要）不受影響
