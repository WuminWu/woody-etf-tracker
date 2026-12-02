# -*- coding: utf-8 -*-
"""etfs.json（ETF 清單單一來源）一致性檢查：新增／移除 ETF 時漏改的地方會在這裡失敗。

用法（專案根目錄）：python -m pytest tests/test_registry.py
"""
import glob
import json
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import etf_registry as reg   # noqa: E402

REQUIRED = ("code", "name", "fullName", "shortName", "group", "t1", "dist", "risk")


def test_entries_complete_and_unique():
    entries = reg.load()
    codes = [e["code"] for e in entries]
    assert len(codes) == len(set(codes)), "代號重複"
    for e in entries:
        missing = [k for k in REQUIRED if k not in e]
        assert not missing, f"{e.get('code')} 缺欄位 {missing}"
        assert re.fullmatch(r"00\d{3}A", e["code"]), e["code"]
        assert e["group"] in ("tw", "overseas"), e["code"]
        assert not (e["t1"] and e["group"] == "tw"), f"{e['code']}：台股組不會是 T+1"
        months = e["dist"]["months"]
        assert months == sorted(months) and all(1 <= m <= 12 for m in months), e["code"]
        if e.get("ipo"):
            d, p = e["ipo"]
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) and p > 0, e["code"]
        if e.get("managerUrl"):
            assert e["managerUrl"].startswith("https://"), e["code"]


def test_every_scraper_registered():
    """每支爬蟲都在清單裡、清單裡的每一檔都有爬蟲。"""
    files = {re.match(r"check_and_update_(\w+)\.py", os.path.basename(p)).group(1)
             for p in glob.glob(os.path.join(ROOT, "check_and_update_00*A.py"))}
    codes = set(reg.codes())
    assert files == codes, f"未登錄：{sorted(files - codes)}；清單有但沒有爬蟲：{sorted(codes - files)}"


def test_scraper_config_matches_registry():
    """爬蟲裡 FundConfig 的代號要和檔名一致（不 import 爬蟲：import 會 chdir、開 log 檔）。"""
    for code in reg.codes():
        src = open(os.path.join(ROOT, f"check_and_update_{code}.py"), encoding="utf-8").read()
        m = re.search(r'FundConfig\(\s*code\s*=\s*"(\w+)"', src)
        assert m, f"{code}：找不到 FundConfig"
        assert m.group(1) == code, f"check_and_update_{code}.py 的 FundConfig 代號寫成 {m.group(1)}"


def test_data_files_match_registry():
    data = {re.match(r"data_(\w+)\.json", os.path.basename(p)).group(1)
            for p in glob.glob(os.path.join(ROOT, "data_00*A.json"))}
    codes = set(reg.codes())
    assert data == codes, f"多出：{sorted(data - codes)}；缺少：{sorted(codes - data)}"


def test_registry_is_valid_json_list():
    with open(reg.REGISTRY_FILE, encoding="utf-8") as f:
        assert isinstance(json.load(f), list)
