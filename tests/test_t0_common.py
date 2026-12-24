# -*- coding: utf-8 -*-
"""t0_common.run_main 的日期規則，與陸股／美元計價的代號轉換（不連網）。

用法（專案根目錄）：python -m pytest tests/test_t0_common.py -q
"""
import json
import os
import sys
from datetime import date

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
import pytest        # noqa: E402
import t0_common     # noqa: E402
from etf_core import FundConfig   # noqa: E402

TODAY = date(2026, 12, 16)          # 週三；前一交易日 12/15
H = [{"code": "2330", "name": "台積電", "shares": 1000, "weight": 5.0}]


class Log:
    def info(self, *a, **k): pass
    def error(self, *a, **k): pass
    def warning(self, *a, **k): pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    """暫存目錄＋把對外動作（Telegram、試算表、寫 data json）換成記錄。"""
    os.makedirs(tmp_path / "holdings")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["x"])
    rec = {"tg": [], "built": [], "fetched": 0}
    monkeypatch.setattr(t0_common, "today_tw", lambda: TODAY)
    monkeypatch.setattr(t0_common, "send_telegram", lambda msg: rec["tg"].append(msg))
    monkeypatch.setattr(t0_common, "get_alloc", lambda *a, **k: None)
    monkeypatch.setattr(t0_common, "append_holdings_to_sheets", lambda *a, **k: None)
    monkeypatch.setattr(t0_common, "send_update_notification", lambda *a, **k: None)
    monkeypatch.setattr(t0_common, "notification_text", lambda *a, **k: "")
    monkeypatch.setattr(t0_common, "build_data_json",
                        lambda cfg, h, prev, d, **k: rec["built"].append(d) or {"meta": {"dataDate": d}, "holdings": h})
    cfg = FundConfig(code="00419A", name="測試", manager="x", ipo_date="2026-11-26", ipo_price=10.0)
    return cfg, rec


def saved(cfg, d):
    with open(os.path.join("holdings", f"{cfg.code}_holdings_{d}.json"), "w", encoding="utf-8") as f:
        json.dump(H, f)


def run(cfg, rec, data_date, t1=False, holdings=H):
    def fetch():
        rec["fetched"] += 1
        return holdings, 100, 10, data_date
    t0_common.run_main(cfg, fetch, Log(), t1=t1)


def test_expected_exists_skips_fetch(env):
    """今天的檔已存在就不連來源：來源晚上掛掉也不會發「尚未更新」假警報。"""
    cfg, rec = env
    saved(cfg, "2026-12-16")
    run(cfg, rec, "", holdings=[])
    assert rec["fetched"] == 0 and rec["tg"] == []


def test_today_saved(env):
    cfg, rec = env
    saved(cfg, "2026-12-15")
    run(cfg, rec, "2026-12-16")
    assert rec["built"] == ["2026-12-16"] and rec["tg"] == []


def test_late_previous_day_is_caught_up(env):
    """前一天公布太晚沒抓到：今天官網仍是前一天、且還沒存過 → 照官網日期補存。"""
    cfg, rec = env
    saved(cfg, "2026-12-14")
    run(cfg, rec, "2026-12-15")
    assert rec["built"] == ["2026-12-15"] and rec["tg"] == []
    assert os.path.exists("holdings/00419A_holdings_2026-12-15.json")


def test_already_saved_old_date_waits(env):
    """官網還是已存過的那天 → 只發尚未更新，不重寫。"""
    cfg, rec = env
    saved(cfg, "2026-12-15")
    run(cfg, rec, "2026-12-15")
    assert rec["built"] == [] and len(rec["tg"]) == 1 and "官網仍為 2026-12-15" in rec["tg"][0]


def test_newer_than_expected_not_saved(env):
    """T+1 基金官網日期比預期還新（不該發生）→ 不寫，等人看。"""
    cfg, rec = env
    saved(cfg, "2026-12-14")
    run(cfg, rec, "2026-12-16", t1=True)
    assert rec["built"] == [] and len(rec["tg"]) == 1


def test_t1_expected_is_prev_trading_day(env):
    cfg, rec = env
    saved(cfg, "2026-12-14")
    run(cfg, rec, "2026-12-15", t1=True)
    assert rec["built"] == ["2026-12-15"]


def test_no_holdings_notifies(env):
    cfg, rec = env
    run(cfg, rec, "", holdings=[])
    assert rec["built"] == [] and len(rec["tg"]) == 1


# ---- 代號轉換 ----

def test_australia_codes():
    """復華給 AU、聯博給 AT，都是澳洲；代號不能改寫，否則和前一天的持股檔對不上。"""
    from market_utils import ccy_of, is_stock_code, normalize_code, yf_symbol
    assert yf_symbol("LYC", "AU") == yf_symbol("LYC", "AT") == "LYC.AX"
    assert ccy_of("AU") == "AUD" and is_stock_code("LYC AU")
    assert normalize_code("LYC AU") == "LYC AU"


def test_normalize_code_china():
    from market_utils import normalize_code, is_stock_code, yf_symbol
    assert normalize_code("688256 C1") == "688256 CH"
    assert normalize_code("300750 C2") == "300750 CH"
    assert normalize_code("NVDA US") == "NVDA US" and normalize_code("2330") == "2330"
    assert is_stock_code("688256 CH") and yf_symbol("688256", "CH") == "688256.SS"


def test_ab_bloomberg_china():
    import ab
    assert ab.convert_code("600519 C1") == ("600519 CH", "CH")
    assert ab.convert_code("300750 C2") == ("300750 CH", "CH")


def test_jpm_market_of():
    import jpm
    m = lambda isin, ccy: jpm.market_of({"securityIsin": isin, "tradingCcy": ccy})
    assert m("IE00B4BNMY34", "USD") == "US"        # ACN：愛爾蘭籍、美國掛牌
    assert m("CA82509L1076", "USD") == "US"        # SHOP
    assert m("IE0001827041", "EUR") == "ID"        # 都柏林掛牌
    assert m("NL0010273215", "EUR") == "NA"        # ASML 阿姆斯特丹
    assert m("CA0000000000", "CAD") == "CT"        # 以前會被整筆略過
    assert m("KYG000000000", "HKD") == "HK"
