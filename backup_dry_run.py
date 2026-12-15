# -*- coding: utf-8 -*-
"""
backup_dry_run.py — 雲端備援試跑（.github/workflows/backup_dry_run.yml，每月第一個交易日 22:00）。

為什麼：雲端備援 daily_update.yml 從 2026-06-15 之後就沒跑過，之後新增了 8 支爬蟲、
Python 和不少爬蟲也改過；投信網站會不會擋 GitHub 的美國 IP 也不知道。
等電腦真的壞了才發現備援不能用就太晚了。

做法：每檔刪掉 repo 裡最新一天的持股檔，讓爬蟲重新下載、解析一次。
  - 爬蟲執行時拿不到任何憑證：不發持股通知、不寫試算表；也不 commit
    （另設 ETF_NO_SHEETS=1、ETF_NO_TELEGRAM=1：本機試跑時 google_sa.json 與 .env 會把憑證讀回來）
  - 有重新產生持股檔、而且結束碼 0 才算成功
  - 結果寫進 Actions 的 Summary；加 --report 時另外發一則 Telegram 摘要（只有這一則）

用法：
    python backup_dry_run.py                 # 不是每月第一個交易日就略過
    python backup_dry_run.py --force         # 不管日期，直接試跑
    python backup_dry_run.py --force --report --only 00981A 00988A
"""
import glob
import io
import os
import sys
import time
from datetime import datetime, timedelta, timezone

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from etf_registry import etfs          # noqa: E402
from run_step import run, TIMEOUT_EXIT  # noqa: E402
from tw_calendar import is_trading_day  # noqa: E402

TPE = timezone(timedelta(hours=8))
SECRETS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GOOGLE_SHEETS_CREDENTIALS", "ETF_QUEUE_NOTIFY")
TIMEOUT = 300


class _Tee(io.RawIOBase):
    """同時寫到 Actions 日誌與記憶體（失敗時摘要附最後幾行）。"""
    def __init__(self):
        self.buf = bytearray()
    def write(self, b):
        sys.stdout.buffer.write(b)
        self.buf += b
        return len(b)
    def flush(self):
        sys.stdout.buffer.flush()
    def tail(self, n=3):
        lines = [l for l in self.buf.decode("utf-8", "replace").splitlines() if l.strip()]
        return " / ".join(l.strip()[-120:] for l in lines[-n:])


def first_trading_day_of_month(day):
    return is_trading_day(day) and not any(
        is_trading_day(day.replace(day=d)) for d in range(1, day.day))


def holdings_files(code):
    return set(glob.glob(os.path.join("holdings", f"{code}_holdings_????-??-??.json")))


def try_one(entry, env):
    code = entry["code"]
    before = holdings_files(code)
    latest = max(before) if before else None
    if latest:
        os.remove(latest)                  # 讓爬蟲以為還沒抓過，重新下載最新一天
        before.discard(latest)
    print(f"::group::{code} {entry['script']}（刪掉 {os.path.basename(latest) if latest else '無'} 後重抓）", flush=True)
    tee = _Tee()
    t0 = time.time()
    rc = run([entry["script"]], TIMEOUT, env=env, out=tee)
    sec = round(time.time() - t0)
    print("::endgroup::", flush=True)
    new = sorted(holdings_files(code) - before)
    if rc == 0 and new:
        return code, True, f"{os.path.basename(new[-1])[-15:-5]}（{sec}s）"
    if rc == TIMEOUT_EXIT:
        why = f"逾時 {TIMEOUT}s"
    elif rc != 0:
        why = f"exit={rc}：{tee.tail()}"
    else:
        why = f"沒有產生持股檔：{tee.tail()}"
    return code, False, why


def report(results, send):
    ok = [r for r in results if r[1]]
    bad = [r for r in results if not r[1]]
    md = ["## 雲端備援試跑", "", f"成功 {len(ok)}/{len(results)}", "", "| ETF | 結果 | 說明 |", "|---|---|---|"]
    md += [f"| {c} | {'✅' if good else '❌'} | {why} |" for c, good, why in results]
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("\n".join(md) + "\n")
    print("\n".join(md))
    if send:
        from notify import send_telegram
        lines = [f"☁️ 雲端備援試跑：{len(ok)}/{len(results)} 檔能在 GitHub 上正常抓取"]
        if bad:
            lines.append("\n❌ 失敗（電腦停擺時這幾檔的雲端備援也會失敗）：")
            lines += [f"  • {c}：{why[:150]}" for c, _, why in bad]
        else:
            lines.append("全部正常：電腦停擺時可以到 GitHub Actions 手動執行 Daily ETF Update 頂著。")
        send_telegram("\n".join(lines))
    return 0 if not bad else 1


def main(argv):
    today = datetime.now(TPE).date()
    if "--force" not in argv and not first_trading_day_of_month(today):
        print(f"[dry-run] {today} 不是本月第一個交易日，略過")
        return 0
    only = set(argv[argv.index("--only") + 1:]) if "--only" in argv else None
    env = {k: v for k, v in os.environ.items() if k not in SECRETS}
    # 拿掉環境變數還不夠（本機試跑時兩者都會被讀回來），另設明確的關閉開關：
    env["ETF_NO_SHEETS"] = "1"      # sheets_helper 會退回讀 google_sa.json
    env["ETF_NO_TELEGRAM"] = "1"    # 爬蟲一開頭 load_dotenv(.env) 會讀回 TELEGRAM_*
    # 只設在子程序的 env：本程序 --report 的摘要照常發送
    results = [try_one(e, env) for e in etfs() if not only or e["code"] in only]
    return report(results, send="--report" in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
