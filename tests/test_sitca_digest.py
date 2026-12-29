# -*- coding: utf-8 -*-
"""sitca_digest.py：公會新月份的 Telegram 摘要——排序、只發一次、沒發成功要重試（合成資料，不連網、不發訊息）。"""
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import sitca_digest as sd   # noqa: E402

FUNDS = {"ends": {"202610": "2026-10-30", "202611": "2026-11-30"},
         "stocks": {"1111": {"202610": [1000, 5], "202611": [3000, 9]},      # +2000 張 × 100 元 = +2 億
                    "2222": {"202610": [100, 2], "202611": [200, 3]},        # +100 張 × 5000 元 = +5 億：金額大的排前面
                    "3333": {"202610": [4000, 7]},                           # 整個掉出前十大
                    "4444": {"202610": [500, 1], "202611": [500, 1]}}}       # 沒變不列
QUOTES = {"1111": ("甲", 100.0), "2222": ("乙", 5000.0), "3333": ("丙", 50.0), "4444": ("丁", 10.0)}


def text():
    return sd.message(FUNDS, QUOTES, after=lambda code, end: (-7, "2026-12-28") if code == "1111" else (None, None))


def test_message_ranks_by_amount_and_shows_what_happened_since():
    body = text()
    buys, sells = body.split("🟩")
    assert buys.index("2222 乙 +5.0億（+100張，2→3檔）") < buys.index("1111 甲 +2.0億（+2,000張，5→9檔）｜月底後 -7")
    assert "3333 丙 -2.0億（-4,000張，7→0檔）" in sells
    assert "4444" not in body and "11/30 之後到 12/28" in body and body.splitlines()[0].startswith("📊 一般基金持股月報 2026/11")


def setup(tmp_path, monkeypatch, marker, ok=True):
    (tmp_path / "sitca_funds.json").write_text(json.dumps(FUNDS), encoding="utf-8")
    monkeypatch.setattr(sd, "ROOT", str(tmp_path))
    monkeypatch.setattr(sd, "MARKER", str(tmp_path / "marker.txt"))
    monkeypatch.setattr(sd, "quotes_on", lambda day: QUOTES)
    monkeypatch.setattr(sd, "load_dotenv", lambda *a, **k: None)
    if marker:
        (tmp_path / "marker.txt").write_text(marker, encoding="utf-8")
    outbox = []
    monkeypatch.setattr(sd, "send_telegram", lambda m: outbox.append(m) or ok)
    return outbox, tmp_path / "marker.txt"


def test_sends_a_new_month_once(tmp_path, monkeypatch):
    outbox, marker = setup(tmp_path, monkeypatch, "202610")
    assert sd.main([]) == 0 and len(outbox) == 1 and marker.read_text(encoding="utf-8") == "202611"
    assert sd.main([]) == 0 and len(outbox) == 1


def test_failed_send_is_retried_and_preview_never_sends(tmp_path, monkeypatch):
    outbox, marker = setup(tmp_path, monkeypatch, "202610", ok=False)
    assert sd.main([]) == 1 and marker.read_text(encoding="utf-8") == "202610"
    assert sd.main(["--preview"]) == 0 and len(outbox) == 1


def test_scheduler_runs_it_after_stock_pages_and_keeps_the_marker():
    daily = open(os.path.join(ROOT, "run_update.ps1"), encoding="utf-8-sig").read()
    assert daily.index('"sitca_funds.py"') < daily.index('"screener.py"') < daily.index('"sitca_digest.py"')
    assert "--with-stock-pages" in daily
    assert "git add last_sitca_digest.txt" in daily
