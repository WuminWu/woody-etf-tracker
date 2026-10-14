# -*- coding: utf-8 -*-
"""
cloud_heartbeat.py — 在 GitHub Actions 上檢查「本機排程今天有沒有跑」（.github/workflows/heartbeat.yml）。

為什麼：22:30 的看門狗和 18:00 的主排程在同一台電腦上。斷電、當機、斷網、睡眠、送修時，
兩個會一起停擺，不會有任何警報。這支跑在雲端，只看 repo 本身：
交易日到 23:00 都沒有本機排程推上來的 commit（"Auto-update ETF holdings <日期>"），就發 Telegram。
電腦有跑但個別基金沒更新的情況交給本機看門狗，這裡不重複提醒。

只用標準函式庫，雲端不必安裝套件。
用法：
    python cloud_heartbeat.py                    # 檢查今天（台灣時間；23:00 後延遲到隔天凌晨也算前一天）
    python cloud_heartbeat.py --date 2026-10-14  # 指定日期
    python cloud_heartbeat.py --dry-run          # 只印不發
"""
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from etf_registry import etfs, SITE_URL          # noqa: E402
from notify import send_telegram, safe_print    # noqa: E402
from tw_calendar import is_trading_day          # noqa: E402

TPE = timezone(timedelta(hours=8))


def target_date(now=None):
    """要檢查的交易日：台灣時間往前推 4 小時（GitHub 排程常延遲，23:00 的檢查拖到凌晨也算前一天）。"""
    now = now or datetime.now(timezone.utc)
    return (now.astimezone(TPE) - timedelta(hours=4)).date()


def pipeline_commits(day):
    """那一天本機排程推上來的 commit：[(時間, 標題)]。"""
    out = subprocess.run(
        ["git", "log", f"--since={day.isoformat()}T00:00:00+08:00", "--format=%cI|%s"],
        capture_output=True, text=True, encoding="utf-8", check=True).stdout
    rows = [line.split("|", 1) for line in out.splitlines() if "|" in line]
    return [(t, s) for t, s in rows if s.startswith(f"Auto-update ETF holdings {day.isoformat()}")]


def last_pipeline_commit():
    out = subprocess.run(["git", "log", "-1", "--grep=^Auto-update ETF holdings", "--format=%cI|%s"],
                         capture_output=True, text=True, encoding="utf-8").stdout.strip()
    return out.split("|", 1) if "|" in out else (None, None)


def tw_data_dates():
    dates = {}
    for e in etfs("tw"):
        try:
            dates[e["code"]] = json.load(open(f"data_{e['code']}.json", encoding="utf-8"))["meta"].get("dataDate")
        except Exception:
            dates[e["code"]] = None
    return dates


def build_alert(day):
    last_t, last_s = last_pipeline_commit()
    dates = tw_data_dates()
    fresh = sum(1 for d in dates.values() if d == day.isoformat())
    last_txt = (datetime.fromisoformat(last_t).astimezone(TPE).strftime("%m/%d %H:%M")
                if last_t else "找不到")
    return "\n".join([
        "☁️ 雲端檢查：今天沒有收到本機排程的更新",
        f"📅 {day.isoformat()}（交易日）到 23:00 都沒有自動更新的 commit",
        f"🕒 最後一次自動更新：{last_txt}",
        f"📊 台股組資料是今天的：{fresh}/{len(dates)} 檔",
        "",
        "可能原因：電腦沒開機、睡眠、斷網，或工作排程沒有執行。",
        "（電腦整台停擺時本機看門狗也不會響，所以由雲端檢查。）",
        "要先用雲端頂著：GitHub → Actions → Daily ETF Update → Run workflow。",
        "",
        SITE_URL,
    ])


def main(argv):
    dry = "--dry-run" in argv
    day = target_date()
    if "--date" in argv:
        day = date.fromisoformat(argv[argv.index("--date") + 1])
    if not is_trading_day(day):
        print(f"[heartbeat] {day} 不是交易日，略過")
        return 0
    commits = pipeline_commits(day)
    if commits:
        print(f"[heartbeat] OK — {day} 有 {len(commits)} 個本機排程 commit，最後一個 {commits[0][0]}")
        return 0
    msg = build_alert(day)
    if not dry:
        send_telegram(msg)
    safe_print(msg)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
