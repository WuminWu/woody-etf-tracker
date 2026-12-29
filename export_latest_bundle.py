# -*- coding: utf-8 -*-
"""
export_latest_bundle.py — 將全部追蹤 ETF 的最新持股檔（data_00*A.json）聚合為單一 latest_bundle.json。

為什麼：
  網頁「ETF持股交叉比對」「股票搜尋」「共同加碼/減碼」原本每次切換都連發 43 支 fetch('data_00xxxA.json')，
  在手機網路或頻繁切分頁時 RTT 累積明顯；聚合為單檔（Cloudflare Brotli 壓縮後 ~80 KB）後，
  前端只需 1 次請求且三個分頁共用記憶體快取，找不到此檔時仍可自動退回原本 43 支單檔。

用法：
    python export_latest_bundle.py
"""
import json
import os
import sys

import buyback as bb
import etf_registry

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "latest_bundle.json")


def build():
    etfs = {}
    dates = []
    for item in etf_registry.load():
        code = item["code"]
        data = bb._jload(os.path.join(ROOT, f"data_{code}.json"))
        if not isinstance(data, dict) or not isinstance(data.get("holdings"), list):
            continue
        meta = data.get("meta") or {}
        if meta.get("lastUpdate"):
            dates.append(meta["lastUpdate"])
        etfs[code] = {
            "meta": meta,
            "holdings": data["holdings"],
        }
    return {
        "updated": max(dates) if dates else None,
        "count": len(etfs),
        "etfs": etfs,
    }


def main():
    bundle = build()
    if not bundle["count"]:
        print("latest_bundle：找不到任何 data_*.json，跳過更新")
        return 1
    text = json.dumps(bundle, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    changed = bb._write(OUT, text)
    print(f"latest_bundle：{bundle['count']} 檔 ETF，{len(text) / 1024:.0f} KB"
          f"（{'已更新' if changed else '無變動'}）")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
