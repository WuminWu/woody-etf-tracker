# -*- coding: utf-8 -*-
"""排程步驟的先後順序（run_update.ps1 與雲端備援）。順序錯了不會報錯，只會悄悄送出舊的或錯的資料。

用法（專案根目錄）：python -m pytest tests/test_pipeline_order.py
"""
import os
import re

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8-sig") as f:
        return f.read()


PS1 = read("run_update.ps1")
STEPS = re.findall(r'^\s*"(\w+\.py)"', PS1[PS1.index("$scripts = @("):PS1.index("$stepTimeout")], re.M)


def test_site_is_published_before_notifications():
    send = STEPS.index("send_queued_notifications.py")
    for s in ("update_cost_basis.py", "export_history.py", "export_snapshots.py", "etf_reports.py", "scale_history.py"):
        assert STEPS.index(s) < send, f"{s} 的輸出要在發通知前就上網站"
    assert send < STEPS.index("daily_digest.py") < STEPS.index("weekly_digest.py")     # 先明細、後總結
    assert '$publishBefore = "send_queued_notifications.py"' in PS1


def test_nan_is_cleaned_before_both_publishes():
    early = PS1[PS1.index("if ($s -eq $publishBefore"):]
    assert early.index('"sanitize_data.py"') < early.index("Publish-Site 90")
    assert STEPS.index("sanitize_data.py") > STEPS.index("sheets_reconcile.py")


def test_corp_actions_synced_before_crawlers():
    assert re.search(r'\$scripts = @\([^)]*"sync_corp_actions\.py"\) \+ \$etfScripts', PS1)
    for wf, crawler in (("daily_update.yml", "etf_registry.py"), ("daily_update_00988A.yml", "check_and_update_00988A.py")):
        y = read(".github", "workflows", wf)
        assert y.index("python sync_corp_actions.py") < y.index(f"python {crawler}"), wf
    assert re.search(r"git add .*stock_splits\.json", read(".github", "workflows", "daily_update.yml"))


def test_ps1_has_bom():
    with open(os.path.join(ROOT, "run_update.ps1"), "rb") as f:
        assert f.read(3) == b"\xef\xbb\xbf", "PowerShell 5.1 沒有 BOM 會把中文當 ANSI"
