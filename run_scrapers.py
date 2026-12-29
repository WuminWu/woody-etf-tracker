# -*- coding: utf-8 -*-
"""
run_scrapers.py — 依投信來源分組並行執行全部 ETF 爬蟲，並預熱當日官方收盤價快取。

為什麼：
  43 檔爬蟲原本完全串行執行需 11+ 分鐘，加上後續步驟與通知讓 18:00 主輪跑了 19.6 分鐘，
  貼近 Windows 工作排程器 20 分鐘上限。
  本腳本：
    1. 開跑前先單次呼叫 tw_prices.closes_for() 暖好今日／前一日官方收盤價快取，
       消除首支爬蟲獨扛 100 秒與多爬蟲重複查價。
    2. 依共用投信模組或來源網域分組：**同投信內串行**（避免同官網觸發 WAF／限流），
       **跨投信並行**（預設 5 worker），每支仍經 run_step.run() 獨立子行程與逾時保護。

用法：
    python run_scrapers.py [--workers 5] [--timeout 240] [--budget 15] [--results-out logs/scrapers_results.json]
"""
import argparse
import concurrent.futures
import io
import json
import os
import re
import sys
import threading
import time
from collections import defaultdict
from datetime import date
from urllib.parse import urlparse

import etf_registry
import run_step
import tw_calendar
import tw_prices

ROOT = os.path.dirname(os.path.abspath(__file__))
SHARED_MODS = ("capitalfund", "tsit", "fsitc", "jpm", "ab", "allianz")
_HOST_ALIAS = (
    ("allianz", "mod:allianz"),
    ("ctbcinvestments", "host:ctbc"),
    ("nomurafunds", "host:nomura"),
)
_PRINT_LOCK = threading.Lock()


def _log(msg):
    with _PRINT_LOCK:
        print(msg, flush=True)


def provider_group(script_path):
    """將一支爬蟲歸到所屬投信群組（同組串行、跨組並行）。"""
    try:
        src = open(script_path, encoding="utf-8").read()
    except OSError:
        return os.path.basename(script_path)
    for mod in SHARED_MODS:
        if re.search(rf"(?:^|\n)\s*(?:import\s+{mod}\b|from\s+{mod}\s+import\b)", src):
            return f"mod:{mod}"
    for url in re.findall(r"https?://[^\s'\"`)]+", src):
        host = (urlparse(url).hostname or "").lower()
        if not host or any(skip in host for skip in ("twse.com", "tpex.org", "yahoo", "pages.dev", "github", "telegram", "googleapis", "w3.org")):
            continue
        for kw, alias in _HOST_ALIAS:
            if kw in host:
                return alias
        parts = host.split(".")
        root = ".".join(parts[-3:]) if host.endswith((".com.tw", ".org.tw")) and len(parts) >= 3 else ".".join(parts[-2:])
        return f"host:{root}"
    return f"solo:{os.path.basename(script_path)}"


def group_scripts(scripts, root=ROOT):
    """回傳 [(group_name, [script, ...]), ...]；大組排前面，讓最慢的投信提早開跑（LPT 排程）。"""
    buckets = defaultdict(list)
    for s in scripts:
        buckets[provider_group(os.path.join(root, s))].append(s)
    return sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))


def prewarm_prices(today=None):
    """開跑前預熱當日與前一交易日官方收盤價快取（失敗不中斷）。"""
    today = today or date.today()
    ltd = tw_calendar.last_trading_day(today)
    prev = tw_calendar.prev_trading_day(ltd)
    for d in (ltd.isoformat(), prev.isoformat()):
        try:
            t0 = time.monotonic()
            px = tw_prices.closes_for(d)
            _log(f"[prewarm] 官方收盤價 {d}：{len(px)} 檔（{time.monotonic() - t0:.1f}s）")
        except Exception as e:
            _log(f"[prewarm] 官方收盤價 {d} 失敗（{e}），留待各爬蟲自行補抓")


def _run_bucket(group_name, scripts, timeout, deadline):
    out = []
    skipped = []
    for s in scripts:
        if time.monotonic() > deadline:
            skipped.append(s)
            continue
        buf = io.BytesIO()
        t0 = time.monotonic()
        code = run_step.run([os.path.join(ROOT, s)], timeout=timeout, out=buf, cwd=ROOT)
        sec = round(time.monotonic() - t0, 1)
        note = f"逾時 {timeout} 秒，已強制結束" if code == run_step.TIMEOUT_EXIT else None
        text = buf.getvalue().decode("utf-8", errors="replace").strip()
        summary = f"[{group_name}] {s} exit={code} ({sec}s)" + (f" — {note}" if note else "")
        with _PRINT_LOCK:
            print(summary, flush=True)
            if text and (code != 0 or sec >= 3.0):
                for line in text.splitlines()[-12:]:
                    print(f"    {line}", flush=True)
        out.append({"script": s, "exit": code, "sec": sec, "note": note})
    return out, skipped


def main(argv=None):
    ap = argparse.ArgumentParser(description="依投信分組並行執行 ETF 爬蟲")
    ap.add_argument("--workers", type=int, default=5, help="最大並行投信組數（預設 5）")
    ap.add_argument("--timeout", type=int, default=240, help="單支爬蟲逾時秒數（預設 240）")
    ap.add_argument("--budget", type=float, default=16.0, help="整體爬蟲階段時間預算（分鐘，預設 16）")
    ap.add_argument("--no-prewarm", action="store_true", help="略過官方收盤價預熱")
    ap.add_argument("--results-out", default="", help="將各爬蟲結果寫成 JSON（供 run_update.ps1 併入失敗回報）")
    ap.add_argument("--dry-run-groups", action="store_true", help="只印分組，不執行")
    a = ap.parse_args(argv)

    scripts = [f"check_and_update_{c}.py" for c in etf_registry.codes()]
    buckets = group_scripts(scripts)
    if a.dry_run_groups:
        for g, items in buckets:
            print(f"{g:24s} ({len(items):2d}): {', '.join(items)}")
        return 0

    t_start = time.monotonic()
    if not a.no_prewarm:
        prewarm_prices()

    deadline = t_start + a.budget * 60.0
    _log(f"[scrapers] 共 {len(scripts)} 檔、分 {len(buckets)} 組，並行度 {a.workers}，預算 {a.budget:g} 分鐘")
    results, skipped = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, a.workers)) as pool:
        futs = [pool.submit(_run_bucket, g, items, a.timeout, deadline) for g, items in buckets]
        for fut in concurrent.futures.as_completed(futs):
            r, sk = fut.result()
            results.extend(r)
            skipped.extend(sk)

    order = {s: i for i, s in enumerate(scripts)}
    results.sort(key=lambda r: order.get(r["script"], 9999))
    if skipped:
        _log(f"  !! 爬蟲階段超過 {a.budget:g} 分鐘，略過 {len(skipped)} 支、留給下一輪：{', '.join(skipped)}")
        results.append({"script": "時間不足", "exit": 1, "sec": 0,
                        "note": f"略過 {len(skipped)} 支爬蟲，下一輪補跑"})

    if a.results_out:
        os.makedirs(os.path.dirname(os.path.abspath(a.results_out)), exist_ok=True)
        with open(a.results_out, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False)

    failed = sum(1 for r in results if r["exit"] != 0)
    _log(f"[scrapers] 完成：{len(scripts) - len(skipped)}/{len(scripts)} 支，失敗 {failed}，共 {time.monotonic() - t_start:.1f}s")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
