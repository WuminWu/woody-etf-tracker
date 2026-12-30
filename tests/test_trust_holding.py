# -*- coding: utf-8 -*-
"""trust_holding_rank.py 的解析與累加（不連網）。"""
import os
import sys

import pandas as pd

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import trust_holding_rank as t   # noqa: E402


def test_parse_rows_reads_trust_columns_oldest_first():
    cells = lambda *v: "<tr>" + "".join(f'<td class="x">{c}</td>' for c in v) + "</tr>"
    html = (cells("115/12/23", "-3,411", "-67", "438", "-3,040", "17,474,049", "1,043,235",
                  "456,962", "18,974,246", "67.38%", "73.17%")
            + cells("115/12/22", "-6,570", "343", "745", "-5,482", "17,477,401", "1,043,302",
                    "456,524", "18,977,227", "67.39%", "73.17%")
            + cells("合計買賣超", "2,051"))
    assert t.parse_rows(html) == [["2026-12-22", 343, 1043302], ["2026-12-23", -67, 1043235]]


def test_roll_forward_only_adds_days_after_last_row():
    data = {"2330": [["2026-12-23", 0, 1000]], "1101": [["2026-12-23", 0, 1]]}
    days = [("2026-12-23", {"2330": 999000}, ""),          # 已含在掃描裡，不能重複加
            ("2026-12-24", {"2330": 5000, "1101": -9000}, ""),
            ("2026-12-28", {"2330": -2000}, "")]
    out = t.roll_forward(data, days)
    assert out["2330"][-1] == ["2026-12-28", -2.0, 1003.0]
    assert out["1101"][-1][2] == 0                          # 不會累加成負的
    assert data["2330"] == [["2026-12-23", 0, 1000]]        # 不改到原本的快取


def test_episodes_finds_drawdowns_over_threshold():
    idx = pd.Series([100, 110, 95, 90, 120, 115, 130, 100],
                    index=pd.date_range("2026-01-01", periods=8))
    got = [(p.day, q.day, round(d * 100)) for p, q, d in t.episodes(idx, idx.index[0])]
    assert got == [(2, 4, -18), (7, 8, -23)]


def test_write_json_skips_when_only_timestamp_would_change(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "OUT_JSON", str(tmp_path / "trust_holding.json"))
    assert t.write_json({"date": "2026-12-23", "rows": []})
    assert not t.write_json({"date": "2026-12-23", "rows": []})
    assert t.write_json({"date": "2026-12-24", "rows": []})


def test_scan_stops_at_budget_and_resumes(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(t, "universe", lambda: {"1101": {}, "2330": {}})
    monkeypatch.setattr(t, "fetch", lambda code, start, end: calls.append(code) or [])
    folder = str(tmp_path)
    assert not t.scan(folder, deadline=1) and calls == []      # 時間用完：不抓、不算完成
    assert t.scan(folder, deadline=0) and sorted(calls) == ["1101", "2330"]
    assert t.scan(folder, deadline=0) and len(calls) == 2      # 抓過的不重抓

def test_fill_missing_refetches_only_the_gaps(monkeypatch):
    """漏抓的要補回來、抓到的不能被動到；一直抓不到的（停牌）留空，不能無限重試。"""
    days = pd.date_range("2026-12-21", periods=3)
    frame = lambda d: pd.DataFrame({(f, c): v for f in ("Close", "Volume") for c, v in d.items()}, index=days)   # noqa: E731
    px = frame({"2330": [1.0, 2.0, 3.0], "5274": [None] * 3, "9999": [None] * 3})
    calls = []

    class FakeYF:
        @staticmethod
        def download(tickers, **kw):
            calls.append(list(tickers))
            hit = [7.0, 8.0, 9.0] if len(calls) == 2 else [None] * 3        # 第一次重抓還是漏，第二次才有
            return frame({x: hit if x == "5274.TWO" else [None] * 3 for x in tickers})

    monkeypatch.setitem(sys.modules, "yfinance", FakeYF)
    sym = {"2330.TW": "2330", "5274.TWO": "5274", "9999.TW": "9999"}
    out, filled = t.fill_missing(px, sym, "", "", wait=0)
    assert calls == [["5274.TWO", "9999.TW"]] * 2 + [["9999.TW"]] * 2 and filled      # 連續兩輪沒進展就停
    assert out["Close"]["5274"].tolist() == [7, 8, 9] and out["Volume"]["5274"].tolist() == [7, 8, 9]
    assert out["Close"]["2330"].tolist() == [1, 2, 3] and out["Close"]["9999"].isna().all()
    assert sorted(out["Close"].columns) == ["2330", "5274", "9999"]         # 不能留下重複欄

    calls.clear()
    same, filled = t.fill_missing(out[[c for c in out.columns if c[1] != "9999"]], {"2330.TW": "2330", "5274.TWO": "5274"}, "", "", wait=0)
    assert calls == [] and not filled                                       # 沒缺就不連線


class _Reply:
    def __init__(self, status, text):
        self.ok, self.text, self.content = status == 200, text, text.encode("utf-8")


def _serve(monkeypatch, replies):
    """replies: {網站: (狀態碼, 內容)}。回傳依序打過的網站。"""
    hit = []

    def get(url, **kw):
        hit.append(url.split("/")[2])
        return _Reply(*replies.get(hit[-1], (410, "")))

    monkeypatch.setattr(t.requests, "get", get)
    monkeypatch.setattr(t.time, "sleep", lambda s: None)
    monkeypatch.setattr(t, "_zcl_current", 0)
    monkeypatch.setattr(t, "blocked_by", "")
    return hit


def test_fetch_moves_to_next_host_when_one_is_dead(monkeypatch):
    a, b = t.ZCL_HOSTS[:2]
    hit = _serve(monkeypatch, {b: (200, "估計持股")})
    assert t.fetch("2330", "2026-12-01", "2026-12-30") == []
    assert t.fetch("2317", "2026-12-01", "2026-12-30") == []
    assert hit == [a, b, b]


def test_fetch_stops_at_captcha_without_trying_other_hosts(monkeypatch):
    a = t.ZCL_HOSTS[0]
    hit = _serve(monkeypatch, {a: (200, "<title>安全驗證</title>")})
    assert t.fetch("2330", "2026-12-01", "2026-12-30") is None
    assert t.fetch("2317", "2026-12-01", "2026-12-30") is None
    assert hit == [a] and t.blocked_by == a
