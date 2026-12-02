# -*- coding: utf-8 -*-
"""
cleanup_logs.py — 刪除 logs/ 裡超過保留天數的每日日誌（排程每輪最後一步；只刪檔名帶日期的檔）。

logs/ 每天新增 run_／watchdog_／institutional_ 三個 _YYYYMMDD.log，從不清理（已 200 多個、約 19MB）；
logs/rejected/ 是持股檢查沒通過而移走的持股檔（sanity.py），也只留同樣天數。
爬蟲日誌（logs/check_and_update_*.log）由 log_setup.py 自己輪替，這裡不碰。

用法：
    python cleanup_logs.py              # 保留 60 天
    python cleanup_logs.py --days 90
    python cleanup_logs.py --dry-run    # 只列出會刪哪些
"""
import argparse
import os
import re
import sys
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(ROOT, "logs")
DATED = re.compile(r"^(run|watchdog|institutional)_(\d{8})\.log$")
REJECTED = re.compile(r"_(\d{4}-\d{2}-\d{2})\.json$")


def expired(keep_days, today=None):
    """回傳超過保留天數的檔案路徑（依檔名裡的日期判斷，不看修改時間）。"""
    cutoff = (today or date.today()) - timedelta(days=keep_days)
    out = []
    if os.path.isdir(LOG_DIR):
        for f in os.listdir(LOG_DIR):
            m = DATED.match(f)
            if m and date(int(m[2][:4]), int(m[2][4:6]), int(m[2][6:])) < cutoff:
                out.append(os.path.join(LOG_DIR, f))
    rej = os.path.join(LOG_DIR, "rejected")
    if os.path.isdir(rej):
        for f in os.listdir(rej):
            m = REJECTED.search(f)
            if m and date.fromisoformat(m[1]) < cutoff:
                out.append(os.path.join(rej, f))
    return sorted(out)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    files = expired(a.days)
    for p in files:
        if a.dry_run:
            print("would delete", os.path.relpath(p, ROOT))
        else:
            try:
                os.remove(p)
            except OSError as e:
                print(f"無法刪除 {p}：{e}", file=sys.stderr)
    print(f"{'將刪除' if a.dry_run else '已刪除'} {len(files)} 個超過 {a.days} 天的日誌")
    return 0


if __name__ == "__main__":
    sys.exit(main())
