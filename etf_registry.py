# -*- coding: utf-8 -*-
"""
etf_registry.py — ETF 清單（etfs.json）與網站網址的單一來源。

為什麼：同一份 ETF 清單原本散在十幾處（app.js 兩份、index.html、run_update.ps1、
雲端備援 workflow、daily_digest、record_common_actions、update_prices、check_managers…），
每加一檔要改 10 個地方，而且已經實際漏改：
  - record_common_actions 少了 00407A/00409A/00411A/00990A（試算表的共同加減碼只有 17 檔，
    網頁卻是 21 檔）
  - 災難復原用的 daily_update.yml 只有 14 支爬蟲，真的要「讓雲端先頂著」會悄悄少跑 6 檔
  - check_managers 只檢查 7 檔；配息設定也曾整批漏加（commit 36b297e）
現在 Python 端讀這裡、PowerShell 與網頁直接讀 etfs.json。

網址（2026-10-14）：Telegram 訊息原本寫死已停用的 GitHub Pages 網址（404），改在這裡定義一次。
"""
import json
import os
from urllib.parse import urlencode

SITE_URL = "https://woody-etf-tracker.pages.dev/"
REGISTRY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "etfs.json")

_cache = None


def load():
    """整份 etfs.json（dict）。"""
    global _cache
    if _cache is None:
        with open(REGISTRY_FILE, encoding="utf-8") as f:
            _cache = json.load(f)
    return _cache


def etfs(group=None):
    """ETF 設定 list（依 etfs.json 的順序）；group = "tw" / "overseas" / None（全部）。"""
    return [e for e in load()["etfs"] if group is None or e["group"] == group]


def codes(group=None):
    return [e["code"] for e in etfs(group)]


def digest_name(e):
    return e.get("digestName") or e["name"]


def tw_etfs():
    """[(代號, 日報用名)] 純台股組。"""
    return [(e["code"], digest_name(e)) for e in etfs("tw")]


def overseas_etfs():
    """[(代號, 日報用名)] 海外／混合組。"""
    return [(e["code"], digest_name(e)) for e in etfs("overseas")]


def ipo_baseline():
    """{代號: (掛牌日, 發行價)}：掛牌當年的 YTD 以發行價為基準。"""
    return {e["code"]: (e["ipo"]["date"], float(e["ipo"]["price"])) for e in etfs() if e.get("ipo")}


def benchmark_symbols():
    """{指數代號: {name, ccy}}：YTD 排名的對照指數。"""
    return {k: v for k, v in load()["benchmarks"]["symbols"].items()}


def benchmark_of(e):
    """這檔 ETF 的對照指數代號（etfs.json 的 benchmark，省略用該組預設）。"""
    return e.get("benchmark") or load()["benchmarks"]["default"][e["group"]]


def pipeline_scripts():
    """排程依序執行的腳本：before → 各 ETF 爬蟲 → after。"""
    p = load()["pipeline"]
    return ([s["script"] for s in p["before"]] + [e["script"] for e in etfs()]
            + [s["script"] for s in p["after"]])


def site_link(etf=None, prefix="🔗 ", **params):
    """網站連結。帶 etf 或其他參數時加上 #etf=…&tab=…，網頁會直接打開該 ETF／分頁。

    site_link("00981A")                                   → 🔗 …/#etf=00981A
    site_link(tab="digest", dtype="tw_daily", ddate="2026-10-13", prefix="")
    """
    q = {"etf": etf} if etf else {}
    q.update({k: v for k, v in params.items() if v})
    return prefix + SITE_URL + ("#" + urlencode(q) if q else "")


if __name__ == "__main__":
    # 給 shell / workflow 用：python etf_registry.py scripts → 每行一個要執行的腳本
    import sys
    if sys.argv[1:] == ["scripts"]:
        print("\n".join(pipeline_scripts()))
    else:
        for e in etfs():
            print(e["code"], e["group"], e["name"])
