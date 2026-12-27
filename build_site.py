# -*- coding: utf-8 -*-
"""
build_site.py — 只把網頁需要的檔案複製到 dist/，作為 Cloudflare Pages 的部署內容。

為什麼：Pages 目前直接部署 repo 根目錄，任何人都能從網站讀到 /交接文件.md、/run_update.ps1、
所有 .py（實測 HTTP 200）。repo 本身是公開的，所以不算外洩，但網站沒有理由提供這些檔案；
改成白名單後，網站只剩網頁本身與它讀的資料檔，部署也小很多。

★ 需要到 Cloudflare 後台改一次設定才會生效（Workers & Pages → woody-etf-tracker →
  Settings → Builds & deployments → Build configuration）：
    Build command:          python3 build_site.py
    Build output directory: dist
  沒改之前這支不會被執行，網站照舊部署根目錄，不受影響。
  只用標準函式庫，建置環境不必安裝任何套件。

缺必要檔案時以非 0 結束 → Cloudflare 建置失敗、保留上一版網站，而不是發布壞掉的版本。

本機檢查：python build_site.py && python -m http.server 8767 --directory dist
"""
import glob
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "dist")

# 網頁（index.html / app.js）會讀的檔案；新增 fetch 的檔案要加在這裡（tests/test_build_site.py 會檢查）
REQUIRED = ["index.html", "app.js", "style.css", "etfs.json"]
OPTIONAL = [
    "favicon.svg", "manager_00981A.jpg", "manager_00981A_thumb.webp",
    "performance.json", "cost_basis.json", "history.json",
    "stock_splits.json",    # 網頁加減碼紀錄的累計股數換算
    "digests.json", "digests_overseas.json", "digests_weekly.json", "digests_weekly_overseas.json",
    "digests_nonactive.json",
    "trust_holding.json",   # 投信持股比例排行（trust_holding_rank.py）
    "buyback.json", "buyback_history.json",   # 庫藏股（buyback.py）
    "screener.json", "screener_history.json", "screener_longtest.json",   # 選股（screener.py）
    "bigholder.json",       # 大量持股申報（bigholder_export.py）
    "chip.json",            # 主力買賣超占比（chip_export.py）
]
GLOBS = [
    "data_00*A.json",
    os.path.join("snapshots", "*.json"),
    os.path.join("institutional", "*.json"),   # 三大法人（institutional/_raw/ 是暫存，不發布）
    os.path.join("etf_reports", "*.json"),    # 個別 ETF 日報／週報（etf_reports.py 產生）
    os.path.join("stock", "*.json"),          # 個股頁（stock_pages.py 產生；依代號末兩碼分包）
    os.path.join("scale_history", "*.json"),  # 近一年股價＋基金規模走勢（scale_history.py 產生）
]


def files_to_publish():
    files = list(REQUIRED)
    missing_required = [f for f in REQUIRED if not os.path.exists(os.path.join(ROOT, f))]
    missing_optional = [f for f in OPTIONAL if not os.path.exists(os.path.join(ROOT, f))]
    files += [f for f in OPTIONAL if f not in missing_optional]
    for pattern in GLOBS:
        files += sorted(os.path.relpath(p, ROOT).replace(os.sep, "/") for p in glob.glob(os.path.join(ROOT, pattern)))
    try:
        reg = json.load(open(os.path.join(ROOT, "etfs.json"), encoding="utf-8"))
        assert isinstance(reg, list) and reg
    except Exception as e:
        print(f"etfs.json 讀取失敗或格式錯誤：{e}")
        missing_required.append("etfs.json（格式錯誤）")
    return files, missing_required, missing_optional


def main():
    files, missing_required, missing_optional = files_to_publish()
    if missing_required:
        print("缺少必要檔案，停止建置：", missing_required)
        return 1
    if not any(f.startswith("data_00") for f in files):
        print("找不到任何 data_*.json，停止建置")
        return 1
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    total = 0
    for rel in files:
        src = os.path.join(ROOT, rel)
        dst = os.path.join(OUT, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        total += os.path.getsize(src)
    if missing_optional:
        print("提醒：以下檔案不存在，網頁對應功能會顯示無資料：", missing_optional)
    print(f"dist/：{len(files)} 個檔案，{total / 1024 / 1024:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
