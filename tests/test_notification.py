# -*- coding: utf-8 -*-
"""單檔持股更新通知（etf_core.notification_text）：28 支爬蟲共用的格式。

用法（專案根目錄）：python -m pytest tests/test_notification.py
合成資料，不讀正式檔、不連網。
"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

from etf_core import FundConfig, notification_text   # noqa: E402


def h(code, shares, prev, price=100.0, futures=False):
    row = {"code": code, "name": f"N{code}", "shares": shares, "prevShares": prev, "diffShares": shares - prev,
           "price": price, "prevPrice": price, "yestWeight": 1.0, "todayWeight": 1.5,
           "diffAmount": (shares - prev) * price}
    if futures:
        row.update(isFutures=True, price=0, diffAmount=0)
    return row


def wrapper(holdings, alloc=None):
    meta = {"dataDate": "2026-12-01", "etfPrice": 10.0, "ytd": "5.00", "lastUpdate": "2026-12-01 18:00",
            "totalShares": 0, "prevTotalShares": 0, "totalMarketCap": 0}
    if alloc is not None:
        meta["assetAllocation"] = alloc
    return {"meta": meta, "holdings": holdings}


def test_counts_headings_and_link():
    w = wrapper([h("1101", 2000, 1000), h("2330", 500, 1000), h("2454", 1000, 0), h("3008", 0, 1000)])
    msg = notification_text(FundConfig(code="00981A", name="統一台股增長"), w)
    lines = msg.split("\n")
    assert lines[0] == "📊 00981A 統一台股增長 持股更新"
    assert "🔴 加碼：1 檔　🟢 減碼：1 檔" in msg and "🟣 新增：1 檔　🟠 出清：1 檔" in msg
    assert "✨ 新增持股：" in msg and "🚫 出清持股：" in msg
    assert "📦 持股數量：3 檔" in msg
    assert lines[-1].endswith("#etf=00981A")


def test_notify_name_and_top_n():
    rows = [h(str(1000 + i), 2000 + i, 1000) for i in range(15)]
    msg = notification_text(FundConfig(code="00988A", name="統一全球創新", notify_name="主動統一全球創新",
                                       notify_top_n=10), wrapper(rows))
    assert msg.startswith("📊 00988A 主動統一全球創新 持股更新")
    detail = msg.split("🔴 加碼明細：")[1].split("\n\n")[0].strip().split("\n")
    assert len(detail) == 10
    assert "🔴 加碼：15 檔" in msg            # 統計仍是全部


def test_futures_excluded_and_not_duplicated():
    rows = [h("2330", 2000, 1000), h("TX", 30, 20, futures=True)]
    msg = notification_text(FundConfig(code="00993A", name="主動安聯台灣"), wrapper(rows))
    assert "📦 持股數量：1 檔" in msg and "🔴 加碼：1 檔" in msg
    assert "⚡ 期貨部位：TX NTX 30 口（1.5%）" in msg
    assert "  • TX " not in msg               # 不列在加碼明細
    # 資產配置已有期貨曝險行時，不再重複列持股裡的期貨
    msg2 = notification_text(FundConfig(code="00993A", name="主動安聯台灣"),
                             wrapper(rows, alloc={"futures": {"contracts": 30}}))
    assert "⚡ 期貨部位" not in msg2


def test_first_day():
    rows = [h(str(1000 + i), 1000, 1000) for i in range(12)]
    msg = notification_text(FundConfig(code="00418A", name="主動復華台灣新星"), wrapper(rows), first_day=True)
    assert msg.startswith("🆕 00418A 主動復華台灣新星 首次揭露持股")
    assert msg.count("\n  • ") == 10
