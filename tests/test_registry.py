# -*- coding: utf-8 -*-
"""etfs.json（ETF 清單單一來源）一致性檢查：新增／移除 ETF 時漏改的地方會在這裡失敗。

用法（專案根目錄）：python tests/test_registry.py
"""
import glob
import importlib
import json
import logging
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import etf_registry as reg   # noqa: E402

REQUIRED = ("code", "name", "fullName", "group", "tPlus1", "script", "dist")


def test_entries_complete_and_unique():
    codes = [e["code"] for e in reg.etfs()]
    assert len(codes) == len(set(codes)), "代號重複"
    for e in reg.etfs():
        missing = [k for k in REQUIRED if k not in e]
        assert not missing, f"{e.get('code')} 缺欄位 {missing}"
        assert re.fullmatch(r"00\d{3}A", e["code"]), e["code"]
        assert e["group"] in ("tw", "overseas"), e
        assert not (e["tPlus1"] and e["group"] == "tw"), f"{e['code']}：台股組不會是 T+1"
        months = e["dist"]["months"]
        assert months == sorted(months) and all(1 <= m <= 12 for m in months), e["code"]
        if e.get("ipo"):
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", e["ipo"]["date"]) and e["ipo"]["price"] > 0


def test_every_scraper_registered_and_config_matches():
    """每支爬蟲都在清單裡；爬蟲 FundConfig 的代號、掛牌日/發行價與清單一致。"""
    files = {os.path.basename(p) for p in glob.glob(os.path.join(ROOT, "check_and_update_00*.py"))}
    scripts = {e["script"] for e in reg.etfs()}
    assert files == scripts, f"未登錄：{sorted(files - scripts)}；清單有但檔案不存在：{sorted(scripts - files)}"
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GOOGLE_SHEETS_CREDENTIALS"):
        os.environ.pop(k, None)
    cwd = os.getcwd()
    try:
        for e in reg.etfs():
            m = importlib.import_module(e["script"][:-3])   # 爬蟲 import 時會 chdir 到專案根目錄
            logging.disable(logging.CRITICAL)
            cfg = m.CFG
            assert cfg.code == e["code"], (e["script"], cfg.code)
            want = (e["ipo"]["date"], float(e["ipo"]["price"])) if e.get("ipo") else (None, None)
            got = (cfg.ipo_date, float(cfg.ipo_price) if cfg.ipo_price else None)
            assert got == want, f"{e['code']} 掛牌日/發行價不一致：爬蟲 {got}，etfs.json {want}"
    finally:
        os.chdir(cwd)


def test_benchmarks_defined():
    """YTD 排名的對照指數：每檔都要對得到 benchmarks.symbols 裡的定義（名稱、幣別）。"""
    syms = reg.benchmark_symbols()
    for e in reg.etfs():
        b = reg.benchmark_of(e)
        assert b in syms, f"{e['code']} 的對照指數 {b} 沒有定義在 benchmarks.symbols"
        assert syms[b].get("name") and syms[b].get("ccy") in ("TWD", "USD"), b


def test_pipeline_scripts_exist():
    for s in reg.pipeline_scripts():
        assert os.path.exists(os.path.join(ROOT, s)), f"排程步驟不存在：{s}"


def test_no_hardcoded_lists_left():
    """網頁與排程不再自帶 ETF 清單（都讀 etfs.json）。"""
    for f in ("app.js", "index.html", "run_update.ps1", os.path.join(".github", "workflows", "daily_update.yml")):
        text = open(os.path.join(ROOT, f), encoding="utf-8-sig").read()
        # 註解裡提到一兩個代號沒關係；出現 3 個以上不同代號就是又有一份清單了
        found = set(re.findall(r"00\d{3}A", text))
        assert len(found) < 3, f"{f} 似乎又寫死了 ETF 清單：{sorted(found)}"


def test_data_files_match_registry():
    data = {re.match(r"data_(\w+)\.json", os.path.basename(p)).group(1)
            for p in glob.glob(os.path.join(ROOT, "data_00*A.json"))}
    assert data == set(reg.codes()), f"多出：{sorted(data - set(reg.codes()))}；缺少：{sorted(set(reg.codes()) - data)}"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok ", name)
    print("OK")
