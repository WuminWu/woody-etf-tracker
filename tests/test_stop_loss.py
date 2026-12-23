# -*- coding: utf-8 -*-
"""非主動 ETF 日報的「疑似停損」標記（合成資料，不連網）。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import non_active_flow as naf
import non_active_report as nr
import passive_holdings as ph

DAYS = ["2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]


def setup(tmp_path, monkeypatch, flows, passive=None):
    """flows：每天 (投信淨買賣股數, 收盤)；passive：{日期: 被動 ETF 持有股數}。回傳最後一天的 analyze 列。"""
    (tmp_path / "institutional").mkdir(exist_ok=True)
    for d, (trust, close) in zip(DAYS, flows):
        doc = {"summary": {}, "stocks": {"rows": [["9999", "測試", "twse", close, 0, trust, 0]]}}
        (tmp_path / "institutional" / f"{d}.json").write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(naf, "ROOT", str(tmp_path))
    snaps = {d: {"etfs": {"0056": {"units": 1, "holdings": [{"code": "9999", "shares": n}]}}}
             for d, n in (passive or {}).items()}
    monkeypatch.setattr(ph, "load_day", snaps.get)
    trust, close = flows[-1]
    pas = 0 if not passive else passive[DAYS[-1]] - passive[DAYS[-2]]
    return [dict(code="9999", px=close, trust=trust * close / 1e8, pas=pas * close / 1e8)]


def test_flags_loss_after_repeated_selling(tmp_path, monkeypatch):
    # 第一天是基準日（只拿來比被動持股），之後在 100、120 各買 1000 股（均價 110），接著連兩天賣到 77
    rows = setup(tmp_path, monkeypatch, [(0, 100), (1000, 100), (1000, 120), (-500, 90), (-500, 77)])
    cost, drop = naf.stop_loss(DAYS[-1], rows)["9999"]
    assert (round(cost), round(drop, 2)) == (110, -0.30)


def test_no_flag_when_loss_small_or_single_sell_day(tmp_path, monkeypatch):
    rows = setup(tmp_path, monkeypatch, [(0, 100), (1000, 100), (1000, 100), (-500, 90), (-500, 85)])
    assert naf.stop_loss(DAYS[-1], rows) == {}                        # 只套 15%
    rows = setup(tmp_path, monkeypatch, [(0, 100), (1000, 100), (1000, 100), (1000, 90), (-500, 70)])
    assert naf.stop_loss(DAYS[-1], rows) == {}                        # 近 3 日只賣 1 天


def test_passive_selling_is_not_stop_loss(tmp_path, monkeypatch):
    held = {DAYS[0]: 5000, DAYS[1]: 5000, DAYS[2]: 5000, DAYS[3]: 4500, DAYS[4]: 4000}
    rows = setup(tmp_path, monkeypatch, [(0, 100), (1000, 100), (1000, 100), (-500, 70), (-500, 70)], held)
    assert naf.stop_loss(DAYS[-1], rows) == {}                        # 投信賣超全是被動 ETF 調倉


def test_report_marks_and_lists_beyond_top():
    rows = [dict(code=str(1000 + i), name=f"股{i}", px=70.0, chg=-9.9, trust=-20 + i, act=0.0, pas=0.0, res=-20 + i,
                 rs=-1, ts=-1, act_by={}, pas_by={}) for i in range(10)]
    r = dict(date="2026-12-23", official=-155.0, tot=dict(trust=-155.0, act=0.0, pas=0.0, res=-155.0), notes=[],
             covered=set(), stale=[], rows=rows, etf_rows=[], pas_moves=[],
             stops={"1000": (100.0, -0.3), "1009": (90.0, -0.22)})
    msg = nr.build_message(r)
    assert "｜✂疑似停損 2 檔" in msg and "✂停損? 買均100（套30%）" in msg
    assert "✂ 榜外疑似停損：股9" in msg and "收盤比投信近40日買超均價低20%以上" in msg
    r["stops"] = {}
    assert "✂" not in nr.build_message(r)
