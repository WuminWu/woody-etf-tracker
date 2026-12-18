# -*- coding: utf-8 -*-
"""
non_active_report.py — 每天把「投信買賣超扣掉主動／被動 ETF 之後的殘留」整理成 Telegram 訊息發出去。

殘留 ＝ 投信買賣超 − 主動 ETF 當日異動 − 被動 ETF 當日異動（算法與資料來源見 non_active_flow.py）。
殘留大的個股＝一般共同基金（或沒涵蓋到的被動 ETF）在買賣，是 ETF Tracker 網頁看不到的盲點。

排程：run_update.ps1（每 30 分鐘一輪，排在 institutional.py／passive_holdings.py 之後）與
run_institutional.ps1（22:15、22:45、23:15 的晚間補抓）都會呼叫；每天只會發一次，條件齊了才發：
  1. 三大法人當日資料已完整（institutional/{日}.json 的 parts 含收盤價、上市櫃總額與個股）
  2. snapshots/{日}.json 已匯出，且台股型主動 ETF 都更新到當日
  3. passive_snapshots/{日}.json 已存滿 15 檔
  22:00 之後（或補發前一天）條件 2、3 沒齊也照發，訊息裡註明缺哪幾檔。
已發過的日子記在 logs/non_active_sent.json（在 .gitignore 的 logs/ 裡，不進 git，避免弄髒工作目錄讓 git pull 失敗）。

用法：
  python non_active_report.py                  # 排程用：條件齊了、今天還沒發才發
  python non_active_report.py --date 2026-12-17 --force   # 指定日期、不管有沒有發過、不等條件
  python non_active_report.py --dry-run        # 只印出訊息，不發、不記錄
結束碼：計算或發送失敗 → 1（run_summary 會通知）；還沒到發送時機 → 0。
"""

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

import non_active_flow as naf
import passive_holdings as ph
import tw_calendar

TPE = timezone(timedelta(hours=8))
STATE = os.path.join("logs", "non_active_sent.json")
REQUIRED_PARTS = {"closes", "twse_sum", "tpex_sum", "twse_stk", "tpex_stk"}
LATE_HOUR = 22
TOP = 8
MIN_YI = 1.0
WEEKDAY = "一二三四五六日"


# --------------------------------------------------------------------------
# 發送時機
# --------------------------------------------------------------------------
def institutional_ready(d):
    p = os.path.join("institutional", f"{d}.json")
    if not os.path.exists(p):
        return False, "三大法人檔案還沒產生"
    with open(p, encoding="utf-8") as f:
        parts = set(json.load(f).get("parts") or [])
    miss = REQUIRED_PARTS - parts
    return (not miss), (f"三大法人缺 {'、'.join(sorted(miss))}" if miss else "")


def other_waits(d):
    """回傳還在等的原因清單（空＝都齊了）。"""
    waits = []
    if not os.path.exists(os.path.join("snapshots", f"{d}.json")):
        waits.append("主動 ETF 快照（snapshots）還沒匯出")
    else:
        _, _, stale = naf.active_deltas(d)
        if stale:
            waits.append(f"主動 ETF 未更新：{' '.join(stale)}")
    got = len(((ph.load_day(d) or {}).get("etfs")) or {})
    if got < len(ph.PASSIVE):
        waits.append(f"被動 ETF 存檔 {got}/{len(ph.PASSIVE)}")
    return waits


def load_state():
    if os.path.exists(STATE):
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    return {"sent": {}}


def save_state(st):
    os.makedirs("logs", exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, STATE)


# --------------------------------------------------------------------------
# 訊息
# --------------------------------------------------------------------------
def _line(x):
    chg = x["chg"]
    chgs = f"{chg:+.1f}%" if chg is not None else "-"
    fire = "🔥" if chg is not None and abs(chg) >= 5 and (x["res"] > 0) == (chg > 0) else ""
    share = f"{abs(x['res'] / x['trust']) * 100:.0f}%" if abs(x["trust"]) > 0.05 else "-"
    parts = [f"投信{x['trust']:+.1f}"]
    if abs(x["act"]) >= 0.05:
        parts.append(f"主動{x['act']:+.1f}")
    if abs(x["pas"]) >= 0.05:
        parts.append(f"被動{x['pas']:+.1f}")
    return (f"{x['name']} {x['code']}　{x['res']:+.1f}億（{x['rs']:+,.0f}張）占{share}\n"
            f"　{' '.join(parts)}｜{chgs}{fire}")


def _src(by):
    """哪幾檔 ETF 貢獻：最大的那檔代號，其餘併成「等N檔」。"""
    if not by:
        return ""
    ks = sorted(by, key=lambda k: -abs(by[k]))
    return f"（{ks[0]}" + (f" 等{len(ks)}檔" if len(ks) > 1 else "") + "）"


def _f(v):
    """帶正負號、一位小數；-0.0 顯示成 0.0。"""
    v = round(v, 1)
    return f"{(v if v else 0.0):+.1f}" if v else "0.0"


def _who(x):
    """投信買賣一檔個股的拆解：投信 ＝ 主動 ＋ 被動 ＋ 殘留。"""
    return (f"{x['name']} {x['code']}　{_f(x['trust'])} ＝ 主動{_f(x['act'])}{_src(x['act_by'])} "
            f"＋ 被動{_f(x['pas'])}{_src(x['pas_by'])} ＋ 殘留{_f(x['res'])}")


def build_message(r, waits=None):
    d = datetime.strptime(r["date"], "%Y-%m-%d")
    rows, tot = r["rows"], r["tot"]
    buys = sorted((x for x in rows if x["res"] >= MIN_YI), key=lambda x: -x["res"])
    sells = sorted((x for x in rows if x["res"] <= -MIN_YI), key=lambda x: x["res"])
    L = [f"📊 {d.month}/{d.day}（{WEEKDAY[d.weekday()]}）非主動 ETF 買賣超",
         f"投信現貨 {r['official']:+.1f} 億（個股加總 {tot['trust']:+.1f}）",
         f"├ 主動 ETF {tot['act']:+.1f}",
         f"├ 被動 ETF {tot['pas']:+.1f}",
         f"└ 殘留 {tot['res']:+.1f}（一般基金＋沒涵蓋的被動 ETF）",
         "", "🏆 投信買超前 5 名，誰買的（億）"]
    L += [_who(x) for x in sorted(rows, key=lambda x: -x["trust"])[:5]]
    L += ["", "💧 投信賣超前 5 名，誰賣的（億）"]
    L += [_who(x) for x in sorted(rows, key=lambda x: x["trust"])[:5]]
    L += ["", f"🟢 殘留買超 前{min(TOP, len(buys))}／共{len(buys)}檔（>= {MIN_YI:g} 億）"]
    L += [f"{i}. {_line(x)}" for i, x in enumerate(buys[:TOP], 1)] or ["（無）"]
    L += ["", f"🔴 殘留賣超 前{min(TOP, len(sells))}／共{len(sells)}檔"]
    L += [f"{i}. {_line(x)}" for i, x in enumerate(sells[:TOP], 1)] or ["（無）"]

    # 被動 ETF 主要動作：依 ETF 彙總，列金額最大的幾檔與其最大的個股
    by_etf = {}
    for m in r["pas_moves"]:
        by_etf.setdefault(m["etf"], []).append(m)
    ranked = sorted(by_etf.items(), key=lambda kv: -sum(abs(m["amt"]) for m in kv[1]))
    ranked = [(e, ms) for e, ms in ranked if sum(abs(m["amt"]) for m in ms) >= MIN_YI]
    if ranked:
        L += ["", "🧩 被動 ETF 主要動作（已從殘留扣掉）"]
        try:
            import passive_rebalance as pr
            tags = pr.tags_for(r["date"])
        except Exception:
            tags = {}
        for etf, ms in ranked[:4]:
            top = sorted(ms, key=lambda m: -abs(m["amt"]))[:3]
            tag = f"［{tags[etf]}］" if etf in tags else ""
            L.append(f"{etf} {ms[0]['etf_name']}{tag}：" + "、".join(f"{m['name']}{m['sh']:+,.0f}張" for m in top))
    big = sorted((x for x in r["etf_rows"] if abs(x["trust"]) >= MIN_YI), key=lambda x: -abs(x["trust"]))[:3]
    if big:
        L += ["", "📦 投信直接買賣的 ETF：" + "、".join(f"{x['name']}{x['trust']:+.1f}億" for x in big)]

    # 資料缺口與提醒
    warn = []
    skip = next((n for n in r["notes"] if n.startswith("略過")), None)
    if skip:
        warn.append("被動" + skip.replace("（存檔與來源都沒有）", ""))
    prop = [n.split("：")[0] for n in r["notes"] if "等比例變動" in n]
    if prop:
        warn.append("等比例變動（若為實物申購，殘留會被多扣）：" + " ".join(prop))
    fail = [n for n in r["notes"] if "抓取失敗" in n]
    warn += fail
    if r["stale"]:
        warn.append("主動 ETF 未更新到當日：" + " ".join(r["stale"]))
    warn += waits or []
    if warn:
        L += [""] + [f"⚠ {w}" for w in warn]
    L += ["", "🔥＝漲跌 ≥5% 且與殘留同向｜金額＝股數×收盤價估算，加總與官方差約 10 億"]
    return "\n".join(L)


# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--date", help="指定資料日 YYYY-MM-DD（預設：最近一個已收盤交易日）")
    ap.add_argument("--force", action="store_true", help="不管發過沒、條件齊不齊都發（要搭配 --date 或最新一天）")
    ap.add_argument("--dry-run", action="store_true", help="只印出訊息，不發送、不記錄")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    now = datetime.now(TPE)
    d = args.date or ph.target_date(now).isoformat()
    st = load_state()
    if not args.force and not args.dry_run and d in st["sent"]:
        print(f"[{d}] 已發過（{st['sent'][d]}），略過。")
        return 0

    ok, why = institutional_ready(d)
    if not ok and not args.force:
        print(f"[{d}] 還沒到發送時機：{why}")
        return 0

    late = now.date() > date.fromisoformat(d) or now.hour >= LATE_HOUR
    waits = other_waits(d)
    if waits and not (late or args.force):
        print(f"[{d}] 還沒到發送時機：{'；'.join(waits)}")
        return 0
    if not os.path.exists(os.path.join("snapshots", f"{d}.json")):
        print(f"[{d}] 沒有主動 ETF 快照，無法計算。")
        return 1 if (late or args.force) else 0

    r = naf.analyze(d, True, tuple(x for x in naf.INKIND_DEFAULT.split(",") if x))
    msg = build_message(r, waits)
    if args.dry_run:
        print(msg)
        return 0
    from notify import send_telegram
    if not send_telegram(msg):
        print(f"[{d}] Telegram 沒送出（下一輪會再試）。")
        return 1
    st["sent"][d] = now.isoformat(timespec="seconds")
    st["sent"] = dict(sorted(st["sent"].items())[-60:])
    save_state(st)
    print(f"[{d}] 已發送（{len(msg)} 字）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
