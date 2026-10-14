# -*- coding: utf-8 -*-
"""
build_site.py — 只把網頁需要的檔案複製到 dist/，作為 Cloudflare Pages 的部署內容。

為什麼：Pages 原本直接部署 repo 根目錄，任何人都能讀到 /交接文件.md（試算表 ID、
服務帳戶 email、機密檔備份位置）、/run_update.ps1、所有 .py。改成白名單後，
網站只剩網頁本身與它讀的資料檔。

Cloudflare Pages 設定（Settings → Builds & deployments）：
    Build command:          python3 build_site.py
    Build output directory: dist
（只用標準函式庫，建置環境不必裝任何套件。）

本機檢查：python build_site.py && python -m http.server 8767 --directory dist
"""
import glob
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "dist")

REQUIRED = ["index.html", "app.js", "style.css", "etfs.json"]
OPTIONAL = [
    "favicon.svg", "data_index.json", "cost_basis.json", "history.json", "fund_scale.json",
    "digests.json", "digests_overseas.json", "digests_weekly.json", "digests_weekly_overseas.json",
]
GLOBS = ["data_00*A.json", os.path.join("snapshots", "*.json")]


def files_to_publish():
    files = list(REQUIRED)
    missing_required = [f for f in REQUIRED if not os.path.exists(os.path.join(ROOT, f))]
    missing_optional = [f for f in OPTIONAL if not os.path.exists(os.path.join(ROOT, f))]
    files += [f for f in OPTIONAL if f not in missing_optional]
    for pattern in GLOBS:
        files += sorted(os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, pattern)))
    # 經理人卡等圖檔：etfs.json 有引用才發布
    try:
        reg = json.load(open(os.path.join(ROOT, "etfs.json"), encoding="utf-8"))
        for e in reg.get("etfs", []):
            if e.get("managerCard"):
                files.append(e["managerCard"])
    except Exception as e:
        print(f"讀取 etfs.json 失敗：{e}")
        missing_required.append("etfs.json（格式錯誤）")
    return files, missing_required, missing_optional


def main():
    files, missing_required, missing_optional = files_to_publish()
    if missing_required:
        # 讓建置失敗：Cloudflare 會保留上一版網站，而不是發布一個壞掉的版本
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
        if not os.path.exists(src):
            print(f"  略過（不存在）：{rel}")
            continue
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
