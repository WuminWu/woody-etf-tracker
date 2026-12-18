# -*- coding: utf-8 -*-
"""
passive_aum_watch.py — 每天檢查「有沒有新的被動式台股 ETF 規模突破 500 億」。

passive_holdings.py 只追蹤 PASSIVE 清單裡的 ETF。新 ETF 規模長大、或原本在門檻下的 ETF 突破 500 億時，
清單不會自己更新，這支腳本負責發現：
  1. 從 ETF資訊網（etfinfo.tw）的規模排行取全部 ETF 規模（頁面內嵌 Nuxt 資料，純 HTTP）
  2. 篩出「國內成分證券、非槓桿／反向、被動式」且規模 >= 門檻（預設 500 億）
  3. 不在 PASSIVE 清單的 → 發 Telegram 通知（每檔只通知一次），並印出要加到哪裡
  4. 另列「接近門檻（>= 80%）」的候選，以及已追蹤但掉到門檻下的（持續記錄，不自動移除）

狀態檔 passive_watch.json：已通知過的代號、上一次的規模（算日增減）。
規模是 ETF資訊網整理的第三方數字（資料日通常是前一個交易日），與投信公告值有 1~5% 差距；
已追蹤的 ETF 另有投信自己公布的規模（passive_snapshots/ 內的 aum），可交叉比對。

用法：
  python passive_aum_watch.py                  # 檢查並通知
  python passive_aum_watch.py --threshold 400  # 換門檻（億）
  python passive_aum_watch.py --no-telegram    # 只印出，不發通知、不寫狀態檔
排程每輪都會呼叫，但一天只真的檢查一次（狀態檔記著今天檢查過沒）。
結束碼：抓不到／解析不出排行 → 1（run_summary 會發 Telegram）；其餘 0。
"""

import argparse
import json
import logging
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

import passive_holdings as ph

TPE = timezone(timedelta(hours=8))
URL = "https://www.etfinfo.tw/ranking/etf/aum"
STATE = "passive_watch.json"
NEAR_RATIO = 0.8
MIN_ROWS = 50            # 排行少於這個數量視為解析失敗（正常約 400 筆，其中有規模的約 100 筆）

log = logging.getLogger("passive_aum_watch")


def _resolve(arr):
    """Nuxt payload（devalue）：陣列裡用整數當索引互相參照。展開成一般 dict／list。"""
    seen = {}

    def res(i, depth=0):
        if depth > 12:
            return None
        v = arr[i]
        if isinstance(v, list):
            if v and v[0] in ("Reactive", "ShallowReactive", "Ref", "EmptyRef", "ShallowRef"):
                return res(v[1], depth + 1)
            return [res(x, depth + 1) if isinstance(x, int) else x for x in v]
        if isinstance(v, dict):
            return {k: (res(x, depth + 1) if isinstance(x, int) else x) for k, x in v.items()}
        return v

    return res


def fetch_ranking():
    req = urllib.request.Request(URL, headers={"User-Agent": ph.UA, "Accept-Language": "zh-TW"})
    page = urllib.request.urlopen(req, timeout=45).read().decode("utf-8", "replace")
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        raise ValueError("找不到 __NUXT_DATA__（ETF資訊網版面可能改了）")
    arr = json.loads(m.group(1))
    res = _resolve(arr)
    rows = []
    for i, v in enumerate(arr):
        if isinstance(v, dict) and "code" in v and "latestMarket" in v:
            r = res(i)
            lm = r.get("latestMarket") or {}
            if not lm.get("aum"):
                continue
            rows.append({
                "code": r["code"], "name": r.get("name") or "", "type": r.get("type") or "",
                "returnType": r.get("returnType"), "style": r.get("managementStyle"),
                "aum_yi": lm["aum"] / 1e8, "date": str(lm.get("date") or "")[:10],
            })
    if len(rows) < MIN_ROWS:
        raise ValueError(f"只解析到 {len(rows)} 檔 ETF 規模，版面可能改了")
    return rows


def is_candidate(r):
    """國內成分證券（台股）、非槓桿／反向、被動式。主動式已全部在主系統追蹤，不在此列。"""
    return (r["type"].startswith("國內成分證券") and r["returnType"] == "standard"
            and r["style"] == "passive")


def load_state():
    if os.path.exists(STATE):
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    return {"alerted": {}, "last": {}}


def save_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, STATE)


def own_aum_yi(code):
    """已追蹤 ETF 在最近一份 passive_snapshots 裡投信自己公布的規模（億）；沒有回 None。"""
    for d in reversed(ph.saved_dates()):
        e = (ph.load_day(d) or {}).get("etfs", {}).get(code)
        if e and e.get("aum"):
            return e["aum"] / 1e8, d
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--threshold", type=float, default=500, help="規模門檻（億），預設 500")
    ap.add_argument("--no-telegram", action="store_true", help="只印出，不發通知、不寫狀態檔")
    ap.add_argument("--force", action="store_true", help="今天已檢查過也重跑（排程預設一天只檢查一次）")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    st = load_state()
    today = datetime.now(TPE).date().isoformat()
    if not (args.force or args.no_telegram) and str(st.get("updated", ""))[:10] == today:
        print(f"今天（{today}）已檢查過，略過（要重跑加 --force）。")
        return 0

    try:
        rows = fetch_ranking()
    except Exception as e:
        print(f"!! 抓不到 ETF 規模排行：{type(e).__name__}: {e}")
        return 1
    cands = sorted((r for r in rows if is_candidate(r)), key=lambda r: -r["aum_yi"])
    th = args.threshold
    last = st.get("last", {})
    tracked = ph.PASSIVE

    above = [r for r in cands if r["aum_yi"] >= th]
    untracked = [r for r in above if r["code"] not in tracked]
    near = [r for r in cands if th * NEAR_RATIO <= r["aum_yi"] < th and r["code"] not in tracked]
    dropped = [r for r in cands if r["code"] in tracked and r["aum_yi"] < th]
    gone = [c for c in tracked if c not in {r["code"] for r in cands}]
    data_date = max((r["date"] for r in rows if r["date"]), default="?")

    print(f"# 被動式台股 ETF 規模檢查（門檻 {th:.0f} 億；資料日 {data_date}；來源 ETF資訊網）")
    print(f"規模 >= 門檻共 {len(above)} 檔；已追蹤 {len(tracked)} 檔")

    def delta(r):
        p = last.get(r["code"])
        return f"（前次 {p:,.0f}）" if p else ""

    if untracked:
        print(f"\n🆕 規模已達門檻、尚未追蹤（{len(untracked)} 檔）：")
        for r in untracked:
            print(f"  {r['code']:<8}{r['name']:<16}{r['aum_yi']:>9,.1f} 億 {delta(r)}")
    else:
        print("\n沒有新的 ETF 達到門檻。")
    if near:
        print(f"\n接近門檻（>= {th * NEAR_RATIO:.0f} 億）：")
        for r in near:
            print(f"  {r['code']:<8}{r['name']:<16}{r['aum_yi']:>9,.1f} 億 {delta(r)}")
    if dropped:
        print("\n已追蹤但目前低於門檻（持續記錄，不自動移除）：")
        for r in dropped:
            print(f"  {r['code']:<8}{r['name']:<16}{r['aum_yi']:>9,.1f} 億")
    if gone:
        print(f"\n!! 追蹤清單內但排行裡找不到（下市？分類改了？）：{' '.join(gone)}")

    print("\n已追蹤 ETF 規模（ETF資訊網 vs 投信公布）：")
    for r in cands:
        if r["code"] in tracked:
            o = own_aum_yi(r["code"])
            own = f"{o[0]:>9,.1f} 億（{o[1]}）" if o else "（尚無存檔）"
            print(f"  {r['code']:<8}{r['name']:<16}{r['aum_yi']:>9,.1f} 億 | 投信 {own}")

    if args.no_telegram:
        return 1 if gone else 0

    new = [r for r in untracked if r["code"] not in st["alerted"]]
    if new:
        from notify import send_telegram
        lines = [f"🆕 被動式台股 ETF 規模突破 {th:.0f} 億（尚未追蹤持股）"]
        for r in new:
            lines.append(f"• {r['code']} {r['name']}：{r['aum_yi']:,.0f} 億")
        lines.append("要追蹤的話，到 passive_holdings.py 的 PASSIVE 加一列（發行商與基金代號見檔頭說明）。")
        if send_telegram("\n".join(lines)):
            for r in new:
                st["alerted"][r["code"]] = {"date": today, "aum_yi": round(r["aum_yi"], 1)}
        else:
            print("（Telegram 沒送出，下一輪會再試）")
    st["last"] = {r["code"]: round(r["aum_yi"], 1) for r in cands if r["aum_yi"] >= th * 0.6}
    st["updated"] = datetime.now(TPE).isoformat(timespec="seconds")
    save_state(st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
