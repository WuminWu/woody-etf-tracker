# -*- coding: utf-8 -*-
"""passive_holdings.py／passive_aum_watch.py 的純函式測試（不連網）。"""
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import passive_aum_watch as pw
import passive_holdings as ph

TPE = timezone(timedelta(hours=8))


def test_target_date_after_close_uses_today():
    # 2026-12-17（週四）盤後 → 今天；盤前 → 上一個交易日
    assert ph.target_date(datetime(2026, 12, 17, 21, 0, tzinfo=TPE)) == date(2026, 12, 17)
    assert ph.target_date(datetime(2026, 12, 17, 10, 0, tzinfo=TPE)) == date(2026, 12, 16)


def test_target_date_weekend_uses_friday():
    assert ph.target_date(datetime(2026, 12, 19, 21, 0, tzinfo=TPE)) == date(2026, 12, 18)


def test_validate_rejects_too_few_or_duplicate():
    ok = {"holdings": [{"code": str(2300 + i)} for i in range(6)]}
    ph.validate("X", ok)
    with pytest.raises(ValueError):
        ph.validate("X", {"holdings": [{"code": "2330"}]})
    with pytest.raises(ValueError):
        ph.validate("X", {"holdings": [{"code": "2330"}] * 6})


def test_is_stock_filters_non_stock_rows():
    assert ph._is_stock("2330") and ph._is_stock("00919") and ph._is_stock("6902A")
    assert not ph._is_stock("TWD") and not ph._is_stock("") and not ph._is_stock("TX202701")


def test_int_parsing():
    assert ph._int("NT$ 153,464,271,566") == 153464271566
    assert ph._int("13,524,000.00") == 13524000
    assert ph._int("") is None


def test_candidate_filter():
    base = {"type": "國內成分證券指數股票型基金", "returnType": "standard", "style": "passive"}
    assert pw.is_candidate(base)
    assert not pw.is_candidate({**base, "returnType": "leveraged"})
    assert not pw.is_candidate({**base, "style": "active"})
    assert not pw.is_candidate({**base, "type": "債券及固定收益ETF"})
    assert not pw.is_candidate({**base, "type": "國外成分證券指數股票型基金"})


def test_resolve_nuxt_payload():
    # devalue：索引 1 是 dict，欄位值指向索引 2、3
    arr = [["ShallowReactive", 1], {"code": 2, "n": 3}, "0050", 5, 7]
    out = pw._resolve(arr)(0)
    assert out == {"code": "0050", "n": 5}


def test_diff_flags_proportional_creation(tmp_path, monkeypatch, capsys):
    """單位數 +1%、所有持股也 +1% → 判定為實物申購，不是經理人買賣。"""
    monkeypatch.setattr(ph, "OUT_DIR", str(tmp_path))

    def day(units, k):
        hs = [{"code": str(2300 + i), "name": f"股{i}", "shares": int((1000 + i * 100) * 1000 * k), "weight": 2.0}
              for i in range(10)]
        return {"date": "x", "etfs": {"0050": {"name": "元大台灣50", "units": units, "aum": 1, "nav": 1,
                                               "holdings": hs}}}
    (tmp_path / "2026-12-16.json").write_text(json.dumps(day(1_000_000, 1.0)), encoding="utf-8")
    (tmp_path / "2026-12-17.json").write_text(json.dumps(day(1_010_000, 1.01)), encoding="utf-8")
    assert ph.diff_report("0050") == 0
    assert "實物交付" in capsys.readouterr().out


def test_diff_no_flag_for_real_trades(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ph, "OUT_DIR", str(tmp_path))
    hs0 = [{"code": str(2300 + i), "name": f"股{i}", "shares": 1_000_000, "weight": 2.0} for i in range(10)]
    hs1 = [dict(h, shares=1_000_000 - (50_000 if i < 2 else 0)) for i, h in enumerate(hs0)]
    for d, hs in (("2026-12-16", hs0), ("2026-12-17", hs1)):
        (tmp_path / f"{d}.json").write_text(json.dumps(
            {"date": d, "etfs": {"0056": {"name": "元大高股息", "units": 5_000_000, "holdings": hs}}}), encoding="utf-8")
    ph.diff_report("0056")
    out = capsys.readouterr().out
    assert "實物交付" not in out and "股數有變 2 檔" in out


def test_looks_proportional():
    was = {str(2300 + i): (1000 + i * 100) * 1000 for i in range(10)}
    scaled = {c: int(s * 1.01) for c, s in was.items()}
    assert ph.looks_proportional(scaled, was, 1_010_000, 1_000_000)
    # 單位沒變、或只有少數檔變動 → 不是縮放
    assert not ph.looks_proportional(scaled, was, 1_000_000, 1_000_000)
    few = dict(was, **{"2300": was["2300"] - 50_000, "2301": was["2301"] - 50_000})
    assert not ph.looks_proportional(few, was, 1_000_000, 1_000_000)
    assert not ph.looks_proportional(few, was, 1_010_000, 1_000_000)


def test_passive_deltas_inkind_is_per_stock(monkeypatch):
    import non_active_flow as naf
    was = {str(2300 + i): 1_000_000 for i in range(10)}
    was["DEL"] = 33_000
    now = {c: 1_010_000 for c in was if c != "DEL"}
    now["2300"] = 1_200_000                                 # 同一天另外加碼
    now["NEW"] = 5_000                                      # 同一天納入
    monkeypatch.setattr(naf, "_holdings", lambda etf, d: (now, 1_010_000) if d == "2026-12-17" else (was, 1_000_000))
    monkeypatch.setattr(ph, "PASSIVE", {"0050": ("元大台灣50", "yuanta", {})})
    monkeypatch.setattr(naf, "EXTRA", {})
    notes = []
    out = naf.passive_deltas("2026-12-17", notes, ("0050",))
    assert out == {"2300": {"0050": 200_000}, "DEL": {"0050": -33_000}, "NEW": {"0050": 5_000}}
    assert "9 檔持股按單位數比例變動" in notes[0] and "另 3 檔" in notes[0]
    assert len(naf.passive_deltas("2026-12-17", [], ())) == 12


# ---- non_active_report ----
def _fake_result():
    row = lambda code, name, trust, act, pas, res, chg: dict(
        code=code, name=name, px=100.0, chg=chg, trust=trust, act=act, pas=pas, res=res, rs=res * 10, ts=trust * 10,
        act_by={"00985A": 1} if act else {}, pas_by={"00927": 1} if pas else {})
    rows = [row("2344", "華邦電", 28.2, 0.0, 28.0, 0.2, 9.8), row("2345", "智邦", 20.8, 2.7, 0.0, 18.1, 7.6),
            row("3045", "台灣大", -4.1, 0.0, 0.0, -4.1, -1.9)]
    return dict(date="2026-12-17", official=201.3, tot=dict(trust=44.9, act=2.7, pas=28.0, res=14.2),
                notes=["略過（存檔與來源都沒有）：0050（缺前一日）", "00878：單位 1 → 2（+1），3 檔持股異動；整份清單等比例變動（…）"],
                covered=set(), stale=["00400A"], rows=rows, etf_rows=[],
                pas_moves=[dict(etf="00927", etf_name="群益半導體收益", code="2344", name="華邦電", sh=24796.0, amt=28.0)])


def test_report_message_contents(monkeypatch):
    import non_active_report as nr
    import passive_rebalance as pr
    monkeypatch.setattr(pr, "tags_for", lambda d: {"00927": "換股｜12/16公告"})      # 不讀真實的 passive_rebalances.json
    msg = nr.build_message(_fake_result(), waits=["被動 ETF 存檔 14/15"])
    assert "12/17（四）" in msg and "多空一覽" in msg
    # 判斷性資金＝主動＋基金（扣掉被動）：+2.7 + 14.2 = +16.9，在 ±30 內 → 中性
    assert "⬜中性" in msg and "淨買 +16.9 億" in msg and "被動 ETF +28.0 是指數換股／申購，不算多空" in msg
    # 偏多／偏空：一眼看得出方向（顏色＋「多／空」字樣＋色塊長度）
    assert "🟥多 智邦 2345　+20.8億 ███" in msg and "主動+2.7　基金+18.1　▲7.6%" in msg
    assert "🟩空 台灣大 3045　-4.1億 █" in msg and "▼1.9%" in msg
    # 華邦電的投信買超幾乎全是被動 ETF：不能出現在偏多，要放在「其實是被動」那區
    assert "🟥多 華邦電" not in msg
    assert "⚪ 華邦電 2344　投信+28.2 ＝ 被動+28.0（00927）" in msg
    assert "⚪ 00927 群益半導體收益［換股｜12/16公告］" in msg and "買 華邦電+24,796 張" in msg
    assert "主動 ETF 未更新到當日：00400A" in msg and "被動 ETF 存檔 14/15" in msg
    assert "等比例變動" in msg and "0050（缺前一日）" in msg
    assert len(msg) < 4000


def test_report_verdict_and_divergence():
    import non_active_report as nr
    r = _fake_result()
    r["tot"] = dict(trust=80.0, act=40.0, pas=0.0, res=40.0)           # 淨 +80 → 偏多
    assert "🟥偏多" in nr.build_message(r)
    r["tot"] = dict(trust=-80.0, act=-40.0, pas=0.0, res=-40.0)        # 淨 −80 → 偏空，且文字要寫「賣」
    msg = nr.build_message(r)
    assert "🟩偏空" in msg and "淨賣 -80.0 億" in msg
    # 主動買、基金賣（反向）要標分歧
    x = dict(code="6805", name="富世達", px=1.0, chg=6.6, trust=-3.6, act=1.1, pas=0.0, res=-4.6, rs=-335, ts=-258,
             act_by={}, pas_by={})
    assert "⚡分歧（主動買、基金賣）" in nr._stock_line(x)


def test_report_official_trust_line():
    """被動 ETF 扣除量大時，個股要同時寫官方投信；方向相反標⚠（2026-12-28 瑞昱：官方賣超、扣被動後大買超）。"""
    import non_active_report as nr
    x = dict(code="2379", name="瑞昱", px=890.0, chg=7.2, trust=-3.3, act=4.0, pas=-23.7, res=16.4, rs=1844, ts=-373,
             act_by={}, pas_by={})
    line = nr._stock_line(x)
    assert "🟥多 瑞昱 2379　+20.4億" in line and "⚠官方投信是賣超 -3.3（被動ETF -23.7已扣）" in line
    same = nr._stock_line(dict(x, trust=30.0, pas=10.0))
    assert "官方投信 +30.0（被動ETF +10.0已扣）" in same and "⚠" not in same
    assert "官方投信" not in nr._stock_line(dict(x, trust=20.4, pas=0.3))


def test_report_bar_length():
    import non_active_report as nr
    assert nr._bar(0.4) == "█" and nr._bar(8) == "█" and nr._bar(30) == "█" * 4 and nr._bar(300) == "█" * 4


def test_report_zero_format():
    import non_active_report as nr
    assert nr._f(-0.04) == "0.0" and nr._f(1.26) == "+1.3" and nr._f(-2.0) == "-2.0"


def test_report_institutional_ready(tmp_path, monkeypatch):
    import non_active_report as nr
    monkeypatch.chdir(tmp_path)
    (tmp_path / "institutional").mkdir()
    ok, why = nr.institutional_ready("2026-12-17")
    assert not ok and "還沒產生" in why
    p = tmp_path / "institutional" / "2026-12-17.json"
    p.write_text(json.dumps({"parts": ["closes", "twse_sum"]}), encoding="utf-8")
    ok, why = nr.institutional_ready("2026-12-17")
    assert not ok and "tpex_stk" in why
    p.write_text(json.dumps({"parts": sorted(nr.REQUIRED_PARTS)}), encoding="utf-8")
    assert nr.institutional_ready("2026-12-17")[0]


def test_report_waits_for_final_trust(tmp_path, monkeypatch, capsys):
    """當天投信還是初版就不發（2026-12-28 瑞昱：初版 -373 張、定版 -173 張）。"""
    import non_active_report as nr
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(nr, "other_waits", lambda d: [])
    (tmp_path / "institutional").mkdir()
    p = tmp_path / "institutional" / "2026-12-28.json"
    day = {"parts": sorted(nr.REQUIRED_PARTS), "revised": {"twse": "2026-12-28 19:31"}}   # 只有上市定版
    p.write_text(json.dumps(day), encoding="utf-8")
    assert not nr.trust_final("2026-12-28")
    args = SimpleNamespace(date=None, force=False, dry_run=False, web_only=False)
    assert nr.send_today(args, {"sent": {}}, datetime(2026, 12, 28, 19, 0, tzinfo=nr.TPE)) == 0
    assert "初版" in capsys.readouterr().out and not os.path.exists(nr.WEB_FILE)
    day["revised"]["tpex"] = "2026-12-28 19:31"
    p.write_text(json.dumps(day), encoding="utf-8")
    assert nr.trust_final("2026-12-28")


def test_report_save_web_merges_and_sorts(tmp_path):
    import non_active_report as nr
    p = str(tmp_path / "digests_nonactive.json")
    nr.save_web("2026-12-18", "B", p)
    nr.save_web("2026-12-17", "A", p)
    nr.save_web("2026-12-18", "B2", p)                                  # 重跑以最新版覆蓋
    data = json.load(open(p, encoding="utf-8"))
    assert data == {"2026-12-17": "A", "2026-12-18": "B2"} and list(data) == sorted(data)


def test_report_missing_overseas_warning():
    import non_active_report as nr
    r = _fake_result()                                                  # stale=["00400A"]
    r["missing"] = ["00400A", "00988A", "00990A"]
    msg = nr.build_message(r)
    assert "海外／混合型主動 ETF 2 檔未公布" in msg and "補算版" not in msg
    r["missing"] = []
    msg = nr.build_message(r, refreshed=True)
    assert "未公布" not in msg and "補算版" in msg


def test_missing_active_skips_not_yet_listed(tmp_path, monkeypatch):
    import non_active_flow as naf
    (tmp_path / "etfs.json").write_text(json.dumps([
        {"code": "00AAA"}, {"code": "00BBB"}, {"code": "00CCC", "ipo": ["2026-12-30", 10.0]}]), encoding="utf-8")
    monkeypatch.setattr(naf, "ROOT", str(tmp_path))
    assert naf.missing_active("2026-12-21", {"00AAA"}) == ["00BBB"]


def test_report_refresh_web_when_institutional_revised(tmp_path, monkeypatch):
    import non_active_report as nr
    import non_active_flow as naf
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(nr, "other_waits", lambda d: [])
    calls = []

    def fake_analyze(d, *a):
        calls.append(d)
        r = _fake_result()
        r.update(date=d, stale=[], missing=[])
        return r

    monkeypatch.setattr(naf, "analyze", fake_analyze)
    (tmp_path / "institutional").mkdir()
    p = tmp_path / "institutional" / "2026-12-21.json"
    p.write_text(json.dumps({"stocks": {"rows": [["6223", 1]]}}), encoding="utf-8")
    st = {"sent": {}}
    nr.publish_web(fake_analyze("2026-12-21"), "初版", st)
    calls.clear()
    nr.refresh_web(st)                                                  # 沒更正 → 不動
    assert not calls
    p.write_text(json.dumps({"stocks": {"rows": [["6223", 2]]}}), encoding="utf-8")
    nr.refresh_web(st)
    nr.refresh_web(st)                                                  # 只重算一次
    assert calls == ["2026-12-21"]


def test_report_refresh_web_only_when_etfs_arrive(tmp_path, monkeypatch):
    import non_active_report as nr
    import non_active_flow as naf
    import notify
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(notify, "send_telegram", lambda *a, **k: pytest.fail("補算不可以發 Telegram"))
    monkeypatch.setattr(nr, "other_waits", lambda d: [])
    covered = set()
    monkeypatch.setattr(naf, "active_deltas", lambda d: ({}, covered, []))
    calls = []
    def fake_analyze(d, *a):
        calls.append(d)
        r = _fake_result()
        r.update(date=d, stale=[], missing=sorted({"00988A", "00990A"} - covered))
        return r
    monkeypatch.setattr(naf, "analyze", fake_analyze)
    st = {"sent": {}, "missing": {"2026-12-21": ["00988A", "00990A"]}}

    nr.refresh_web(st)                                                  # 還沒到 → 不動
    assert not calls and not os.path.exists(nr.WEB_FILE)
    covered.add("00988A")
    nr.refresh_web(st)                                                  # 到一檔 → 重算，還記著另一檔
    assert st["missing"] == {"2026-12-21": ["00990A"]}
    covered.add("00990A")
    nr.refresh_web(st)
    assert st["missing"] == {} and len(calls) == 2
    msg = json.load(open(nr.WEB_FILE, encoding="utf-8"))["2026-12-21"]
    assert "補算版" in msg and "未公布" not in msg


def test_fetch_yuanta_uses_next_day_and_checks_data_date(monkeypatch):
    seen = []
    payload = {"PCF": {"trandate": "20261216", "osunit": 1000, "issuesdiff": 100, "totalav": 5000, "nav": 5.0},
               "FundWeights": {"StockWeights": [{"code": "2330", "name": "台積電", "qty": 3000.0, "weights": 1.5},
                                                {"code": "TX", "name": "臺股期貨", "qty": 1.0, "weights": 0.1}]}}
    monkeypatch.setattr(ph, "_json", lambda url, *a, **k: seen.append(url) or payload)
    r = ph.fetch_yuanta("0056", {}, date(2026, 12, 16))
    assert "date=20261217" in seen[0]
    assert ph.basket_units(r) == 900 and ph.basket_units({"units": 7}) == 7
    assert r["units"] == 1000 and r["holdings"] == [{"code": "2330", "name": "台積電", "shares": 3000, "weight": 1.5}]
    assert ph.fetch_yuanta("0056", {}, date(2026, 12, 15)) is None      # 回來的資料日不是要的那天
