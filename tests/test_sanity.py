# -*- coding: utf-8 -*-
"""持股合理性檢查（sanity.py）與 build_data_json 的擋下流程。

用法（專案根目錄）：python tests/test_sanity.py
不連網：查價用 price_fn、ETF 報價換成固定值、Telegram 換成計數器。
"""
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

sent = []
import pytest   # noqa: E402
import notify   # noqa: E402


@pytest.fixture(autouse=True)
def _capture_telegram(monkeypatch):
    """每個測試期間才把 notify.send_telegram 換成記錄用的假函式。
    （在模組層級替換會在 pytest 收集階段就生效，連帶讓 test_notify 等其他測試拿到假函式。）"""
    monkeypatch.setattr(notify, "send_telegram", lambda msg, *a, **k: sent.append(msg) or True)
    # 與 etf_core.etf_quote 同格式；不連網
    monkeypatch.setattr(etf_core, "etf_quote", lambda cfg, as_of=None, known_prev=None: {
        "ytd": "1.00", "etfPrice": 10.0, "priceChange": 0.0, "prevPrice": 10.0, "priceDate": "2026-10-14"})

import etf_core   # noqa: E402
import sanity     # noqa: E402



def holdings(n, weight=1.9, start=1000):
    return [{"code": str(start + i), "name": f"S{i}", "shares": 1000 * (i + 1), "weight": weight} for i in range(n)]


def setup_dir():
    d = tempfile.mkdtemp(prefix="sanity_")
    os.makedirs(os.path.join(d, "holdings"))
    json.dump(holdings(50), open(os.path.join(d, "holdings", "00981A_holdings_2026-10-13.json"), "w"))
    os.chdir(d)
    sent.clear()
    return d


def run(today):
    cfg = etf_core.FundConfig(code="00981A")
    json.dump(today, open(etf_core.holdings_path(cfg, "2026-10-14"), "w"))   # 爬蟲先存當天持股檔
    return etf_core.build_data_json(cfg, today, holdings(50), "2026-10-14",
                                    aum_ntd=1e10, units=1e9, price_fn=lambda c: 10.0)


def expect_rejected(today, needle):
    try:
        run(today)
    except sanity.HoldingsRejected as e:
        assert needle in str(e), str(e)
    else:
        raise AssertionError("應該被擋下")
    assert not os.path.exists("data_00981A.json"), "被擋下時不可寫網站資料"
    assert not os.path.exists(os.path.join("holdings", "00981A_holdings_2026-10-14.json")), "當天持股檔要移走，下一輪才會重抓"
    assert os.listdir(os.path.join("logs", "rejected")), "移走的檔案要留在 logs/rejected/ 供檢查"


def test_normal_passes():
    d = setup_dir()
    try:
        w = run(holdings(48))
        assert len(w["holdings"]) == 50 and os.path.exists("data_00981A.json") and not sent
    finally:
        os.chdir(ROOT); shutil.rmtree(d)


def test_count_drop_rejected_and_alerted_once():
    d = setup_dir()
    try:
        expect_rejected(holdings(12, weight=8.0), "驟降")
        expect_rejected(holdings(12, weight=8.0), "驟降")      # 下一輪又抓到同樣的壞資料
        assert len(sent) == 1, f"同一天只通知一次，實際 {len(sent)} 次"
        assert "sanity.py --allow 00981A 2026-10-14" in sent[0]
    finally:
        os.chdir(ROOT); shutil.rmtree(d)


def test_weight_sum_duplicate_negative():
    for today, needle in ((holdings(50, weight=0.019), "權重合計"),
                          (holdings(49) + holdings(1), "代號重複"),
                          ([dict(h, shares=-5) if i == 3 else h for i, h in enumerate(holdings(50))], "股數為負"),
                          ([], "0 檔")):
        d = setup_dir()
        try:
            expect_rejected(today, needle)
        finally:
            os.chdir(ROOT); shutil.rmtree(d)


def test_allow_overrides():
    d = setup_dir()
    try:
        sanity.allow("00981A", "2026-10-14")
        w = run(holdings(12, weight=8.0))
        assert len(w["holdings"]) == 50 and os.path.exists("data_00981A.json") and not sent
    finally:
        os.chdir(ROOT); shutil.rmtree(d)


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok ", name)
    print("OK")
