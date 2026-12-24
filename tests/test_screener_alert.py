# -*- coding: utf-8 -*-
"""screener_alert.py：條件解析、什麼算新符合、發送失敗要重試、私人清單不能進 git（不連網、不發 Telegram）。

用法（專案根目錄）：python -m pytest tests/test_screener_alert.py
"""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import build_site   # noqa: E402
import screener as sc   # noqa: E402
import screener_alert as sa   # noqa: E402

CONDS = [{"id": i, "label": f"條件{i}", "from": "2026-01-02"} for i in ("bb", "etf", "ma60")]
D = [f"2026-12-{d:02d}" for d in (14, 15, 16, 17, 18, 21, 22, 23)]


def data(day, **masks):
    row = dict.fromkeys(sc.ROW_COLS)
    row.update(close=100.0, value=1.0, etfs=2, ret20=3.21, trustPct=0.0, bb=[3, "2027-02-23", 1.0])
    # 9999 三個條件都符合但代號不會出現在被檢查的組合以外；讓「整個市場都沒有」不成立
    rows = [{**row, "code": c[1:], "name": "股" + c[1:], "mask": m} for c, m in masks.items()]
    return {"date": day, "conds": CONDS, "cols": sc.ROW_COLS, "rows": [[r[k] for k in sc.ROW_COLS] for r in rows]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(sa, "WATCH", str(tmp_path / "w.json"))
    monkeypatch.setattr(sa.screener, "OUT", str(tmp_path / "screener.json"))
    monkeypatch.setattr(sa, "record", lambda *a: "")
    monkeypatch.delenv(sa.NO_TELEGRAM_ENV, raising=False)
    monkeypatch.setattr(sa, "send_telegram", lambda m: sent.append(m) or True)

    def run(day, *args, **masks):
        (tmp_path / "screener.json").write_text(json.dumps(data(day, **masks)), encoding="utf-8")
        n = len(sent)
        code = sa.main(list(args))
        return code, sent[n:]
    run.sent, run.monkeypatch = sent, monkeypatch
    return run


def test_parse_conds():
    ids = ["bb", "etf", "ma60"]
    for text in ("https://x.dev/#tab=screen&sc=ma60.bb", "https://x.dev/#sc=ma60%2Ebb&tab=screen", "ma60.bb", "bb, ma60"):
        assert sa.parse_conds(text, ids) == ["bb", "ma60"]
    for text in ("https://x.dev/#tab=screen", "bb.xyz", ""):
        with pytest.raises(RuntimeError):
            sa.parse_conds(text, ids)


def test_only_new_matches_are_sent_once(env):
    assert env(D[0], "--add", "bb.etf", _1101=3, _2330=1) == (0, [])          # 存的當下已符合的不通知
    code, sent = env(D[1], _1101=3, _2330=3)
    assert code == 0 and len(sent) == 1 and "2330" in sent[0] and "1101" not in sent[0]
    assert "新符合 1 檔（共 2 檔）" in sent[0] and "sc=bb.etf" in sent[0]
    assert env(D[1], _1101=3, _2330=3, _2454=3) == (0, [])                    # 同一天不發第二次
    code, sent = env(D[2], _1101=3, _2330=3, _2454=3)                         # 前一天發送後才符合的，隔天補通知
    assert len(sent) == 1 and "2454" in sent[0] and "2330" not in sent[0]
    assert env(D[1], _1301=3) == (0, [])                                      # 資料倒退回舊日期：不處理


def test_flapping_stock_is_not_repeated(env):
    env(D[0], "--add", "ma60", _1101=4, _2330=4)
    assert env(D[1], _1101=4)[1] == []
    assert env(D[2], _1101=4, _2330=4)[1] == []                               # 一天沒符合又回來：不算新的
    for day in D[3:8]:
        assert env(day, _1101=4)[1] == []
    assert "2330" in env("2026-12-24", _1101=4, _2330=4)[1][0]                # 離開超過 5 次檢查才算新的
    assert len(json.load(open(sa.WATCH, encoding="utf-8"))["watches"][0]["runs"]) == sa.KEEP


def test_failed_send_is_retried(env):
    env(D[0], "--add", "bb", _1101=1)
    env.monkeypatch.setattr(sa, "send_telegram", lambda m: False)
    assert env(D[1], _1101=1, _2330=1)[0] == 1
    env.monkeypatch.setattr(sa, "send_telegram", lambda m: env.sent.append(m) or True)
    assert "2330" in env(D[1], _1101=1, _2330=1)[1][0]


def test_dry_run_and_no_telegram_do_not_record(env):
    env(D[0], "--add", "bb", _1101=1)
    before = open(sa.WATCH, encoding="utf-8").read()
    assert env(D[1], "--dry-run", _1101=1, _2330=1) == (0, [])
    env.monkeypatch.setenv(sa.NO_TELEGRAM_ENV, "1")
    assert env(D[1], _1101=1, _2330=1) == (0, [])
    assert open(sa.WATCH, encoding="utf-8").read() == before


def test_missing_source_is_not_treated_as_no_match(env):
    """某個來源當天沒抓到 → 整個市場都不符合。照算的話，隔天全部的股票都會變成「新符合」。"""
    env(D[0], "--add", "etf", _1101=2)
    for day in D[1:7]:
        assert env(day, _1101=0) == (0, [])
    assert env(D[7], _1101=2) == (0, [])


def test_two_sets_and_long_list(env):
    env(D[0], "--add", "bb", "--name", "我的組合", _1=1, _2=2)
    env(D[0], "--add", "etf", _1=1, _2=2)
    many = {f"_{c}": 3 for c in range(1000, 1025)}
    code, sent = env(D[1], **many)
    assert len(sent) == 1 and sent[0].count("【") == 2 and "【我的組合】" in sent[0] and "另有 5 檔" in sent[0]
    assert env(D[1], "--remove", "1", **many)[0] == 0 and env(D[1], "--remove", "9", **many)[0] == 1
    assert [w["conds"] for w in sa.load_watch()] == [["etf"]]


def test_broken_file_is_never_overwritten(env):
    with open(sa.WATCH, "w", encoding="utf-8") as f:
        f.write("{oops")
    assert env(D[0], "--add", "bb", _1101=1)[0] == 1 and env(D[0], _1101=1)[0] == 1
    assert open(sa.WATCH, encoding="utf-8").read() == "{oops"


def test_watch_list_stays_private():
    name = "screener_watch.json"
    assert subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT).returncode == 0
    assert not subprocess.run(["git", "ls-files", name], cwd=ROOT, capture_output=True, text=True).stdout
    assert name not in build_site.files_to_publish()[0]
    for f in ("run_update.ps1", "run_institutional.ps1"):
        text = open(os.path.join(ROOT, f), encoding="utf-8-sig").read()
        assert not [x for x in text.splitlines() if name in x and not x.lstrip().startswith("#")], f
    late = open(os.path.join(ROOT, "run_institutional.ps1"), encoding="utf-8-sig").read()
    assert late.index("screener.py 2>&1") < late.index("git add $paths 2>&1", late.index("screener.py 2>&1")) < late.index("screener_alert.py 2>&1")
