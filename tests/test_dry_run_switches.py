# -*- coding: utf-8 -*-
"""backup_dry_run 試跑：ETF_NO_TELEGRAM 擋 Telegram（即使 .env 讀回 token）、
子程序 env 有設兩個開關、本程序的 --report 不受影響；試跑在暫存複本裡、真 repo 不動（不連網）。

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

    def fake_try_one(entry, env, root):
        seen.update(env)
        seen["_root"] = root
        return entry["code"], True, "ok"

    def fake_sandbox(dest):
        os.makedirs(os.path.join(dest, "repo"))
        return os.path.join(dest, "repo")

    monkeypatch.setattr(b, "try_one", fake_try_one)
    monkeypatch.setattr(b, "make_sandbox", fake_sandbox)
    monkeypatch.setattr(b, "etfs", lambda: [{"code": "00400A", "script": "x.py"}])
    monkeypatch.setattr(b, "report", lambda results, send: 0)
    assert b.main(["--force"]) == 0
    assert seen["ETF_NO_TELEGRAM"] == "1" and seen["ETF_NO_SHEETS"] == "1"
    assert "TELEGRAM_BOT_TOKEN" not in seen and "GOOGLE_SHEETS_CREDENTIALS" not in seen
    assert os.environ.get("ETF_NO_TELEGRAM") is None          # 本程序（--report 摘要）不受影響
    assert "etf_dryrun_" in seen["_root"] and not os.path.exists(seen["_root"])   # 在暫存複本跑、跑完刪掉


def _fake_repo(tmp_path):
    src = tmp_path / "src"
    (src / "holdings").mkdir(parents=True)
    for d in ("2026-12-14", "2026-12-15"):
        (src / "holdings" / f"00400A_holdings_{d}.json").write_text("[]", encoding="utf-8")
    (src / "data_00400A.json").write_text('{"v": "orig"}', encoding="utf-8")
    (src / "check_and_update_00400A.py").write_text("# crawler", encoding="utf-8")
    for secret in (".env", "google_sa.json"):
        (src / secret).write_text("SECRET", encoding="utf-8")
    for junk in (".git", "venv", "logs"):
        (src / junk).mkdir()
        (src / junk / "x").write_text("x", encoding="utf-8")
    return src


def test_make_sandbox_skips_secrets_and_vcs(tmp_path):
    import backup_dry_run as b
    work = b.make_sandbox(str(tmp_path / "box"), src=str(_fake_repo(tmp_path)))
    names = set(os.listdir(work))
    assert {"holdings", "data_00400A.json", "check_and_update_00400A.py"} <= names
    assert not names & {".env", "google_sa.json", ".git", "venv", "logs"}


def test_try_one_only_touches_sandbox(tmp_path, monkeypatch):
    import backup_dry_run as b
    src = _fake_repo(tmp_path)
    work = b.make_sandbox(str(tmp_path / "box"), src=str(src))
    calls = {}

    def fake_run(cmd, timeout, env=None, out=None, cwd=None):
        calls.update(cmd=cmd, cwd=cwd)
        with open(os.path.join(cwd, "data_00400A.json"), "w", encoding="utf-8") as f:
            f.write('{"v": "rewritten"}')          # 爬蟲覆寫 data 檔：只能發生在複本
        return 1                                    # 重抓失敗

    monkeypatch.setattr(b, "run", fake_run)
    code, ok, why = b.try_one({"code": "00400A", "script": "check_and_update_00400A.py"}, {}, work)
    assert not ok
    assert calls["cwd"] == work and calls["cmd"][0] == os.path.join(work, "check_and_update_00400A.py")
    # 真 repo：最新持股檔還在、data 檔沒被改
    assert (src / "holdings" / "00400A_holdings_2026-12-15.json").exists()
    assert (src / "data_00400A.json").read_text(encoding="utf-8") == '{"v": "orig"}'
    # 複本：最新一天被刪掉重抓
    assert not os.path.exists(os.path.join(work, "holdings", "00400A_holdings_2026-12-15.json"))
