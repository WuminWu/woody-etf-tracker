# -*- coding: utf-8 -*-
"""screener_live.py：上線後的成績用的規則要和長期回測一樣（買進日、鎖漲停、成本、還沒出關的不算），不連網。

用法（專案根目錄）：python -m pytest tests/test_screener_live.py
"""
import os
import sys
from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import revenue   # noqa: E402
import screener as sc   # noqa: E402
import screener_live as live   # noqa: E402
from tw_calendar import is_trading_day   # noqa: E402

DAYS = [d.isoformat() for k in range(213) if is_trading_day(d := date(2026, 3, 2) + timedelta(days=k))]
CODES = ["A", "B", "C", "D"]
PICK1, PICK2 = revenue.usable_from("202607"), revenue.usable_from("202608")
at = DAYS.index


def fake(**moves):
    """moves：{代號: [(日期位置, 漲跌), …]}，其他日子不動。"""
    r = pd.DataFrame(0.0, index=DAYS, columns=CODES)
    for c, m in moves.items():
        for i, v in m:
            r.iloc[i, CODES.index(c)] = v
    close = 100 * (1 + r).cumprod()
    return SimpleNamespace(days=DAYS, codes=CODES, last=DAYS[-1], close=close, value=close * 0 + 5e7, twii=pd.Series(100.0, index=DAYS))


def feats():
    return {"revAcc": pd.DataFrame(1.0, index=DAYS, columns=CODES)}


def test_monthly_buys_the_day_after_and_charges_turnover():
    i, j = at(PICK1), at(PICK2)
    x = fake(A=[(i + 1, .05), (i + 5, .10)], B=[(i + 1, .10), (i + 5, .20)], C=[(j + 1, .04), (j + 3, .10)])
    picks = {PICK1: ["A", "B"], PICK2: ["A", "C"]}
    v = live.monthly(x, feats(), lambda f, d: np.isin(CODES, picks[d]), PICK1)
    # 第 1 個月：B 買進那天鎖漲停買不到，只剩 A；買進當天的 5% 不算。第 2 個月：A 留著、C 是新的，扣半份成本
    first, second = 1 + .10 - live.COST, 1 + (0 + .10) / 2 - live.COST / 2
    assert v["n"] == 2 and v["from"] == DAYS[i + 1] and v["to"] == DAYS[-1]
    assert v["own"] == pytest.approx((first * second - 1) * 100, abs=.06)
    # 換股那天（j + 1）收盤才賣，C 當天的 4% 算在第 1 個月的「全部股票」裡
    assert v["all"] == pytest.approx(((1 + (.10 + .04) / 3) * (1 + .10 / 4) - 1) * 100, abs=.06) and v["mk"] == 0
    assert live.monthly(x, feats(), None, (date.fromisoformat(DAYS[-1]) + timedelta(days=1)).isoformat()) is None


def test_monthly_waits_for_complete_revenue():
    f = feats()
    f["revAcc"] = f["revAcc"].drop(index=PICK1)
    assert live.monthly(fake(), f, lambda f, d: np.array([True] * 4), PICK1) is None


def test_trades_enter_on_day_one_and_leave_on_the_last_day():
    i = at("2026-09-01")
    x = fake(A=[(i, .03), (i + 2, .08), (i + 5, .50)], B=[(i, .10), (i + 2, .30)])
    span = (DAYS[i - 1], DAYS[i], DAYS[i + 4])                               # 公布、第 1 天、最後一天
    rows = [["A", *span], ["B", *span], ["C", "2026-01-05", *span[1:]], ["D", DAYS[-2], DAYS[-1], "2026-12-31"]]
    v = live.trades(x, rows, "2026-08-10")                                   # B 鎖漲停、C 起算日以前公布、D 還沒出關
    assert v["n"] == 1 and v["from"] == DAYS[i]
    assert v["ex"] == pytest.approx((.08 - (.08 + .30) / 4 - live.COST) * 100, abs=.06)
    assert live.trades(x, rows[3:], "2026-08-10") is None


def test_wording_follows_the_rules_fixed_at_launch():
    new = {"n": 187, "ex": 1.2, "t": 1.3}
    say = lambda n, ex, t: live.say_trades({"n": n, "ex": ex, "t": t}, new, live.LIVE)     # noqa: E731
    assert "還沒有出關的" in live.say_trades(None, new, live.LIVE) and "187 次" in live.say_trades(None, new, live.LIVE)
    assert "滿 100 次才下結論" in say(99, 9.9, 9.9) and "看不出優勢" in say(100, 1.0, 1.9) and "看不出優勢" in say(300, -2.0, -3.0)
    assert "上線後也成立" in say(100, 1.0, 2.0)
    m = {"n": 11, "from": "2027-01-13", "to": "2027-12-01", "own": 5.0, "all": 1.0, "mk": 9.0}
    assert "滿 12 個月才下結論" in live.say_monthly(m, "") and "贏過" in live.say_monthly({**m, "n": 12}, "")
    assert "沒有優勢" in live.say_monthly({**m, "n": 12, "all": 6.0}, "") and "1/12" in live.say_monthly(None, "2027-01-12")


def test_matcher_uses_the_same_thresholds_as_the_page():
    f = {"revAcc": pd.DataFrame([[4.9, 5.0, np.nan, 50.0]], index=["d"]), "revCalm": pd.DataFrame([[1.0, 20.0, 1.0, 20.1]], index=["d"])}
    assert list(sc.matcher("revAcc:5,revCalm:20")(f, "d")) == [False, True, False, False]
