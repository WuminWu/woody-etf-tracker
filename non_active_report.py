# -*- coding: utf-8 -*-
"""
non_active_report.py — 每天把「投信買賣超扣掉主動／被動 ETF 之後的殘留」整理成 Telegram 訊息發出去。

殘留 ＝ 投信買賣超 − 主動 ETF 當日異動 − 被動 ETF 當日異動（算法與資料來源見 non_active_flow.py）。
殘留大的個股＝一般共同基金（或沒涵蓋到的被動 ETF）在買賣，是 ETF Tracker 網頁看不到的盲點。
偏空名單裡符合「連著賣、又套牢 20% 以上」的標 ✂疑似停損（條件與限制見 non_active_flow.stop_loss）。

排程：run_update.ps1（每 30 分鐘一輪，排在 institutional.py／passive_holdings.py 之後）與
run_institutional.ps1（22:15、22:45、23:15 的晚間補抓）都會呼叫；每天只會發一次，條件齊了才發：
  1. 三大法人當日資料已完整（institutional/{日}.json 的 parts 含收盤價、上市櫃總額與個股）
  2. snapshots/{日}.json 已匯出，且台股型主動 ETF 都更新到當日
  3. passive_snapshots/{日}.json 已存滿 15 檔
  4. 當天的投信已是定版（institutional/{日}.json 的 revised 上市、上櫃都有）：傍晚第一版少一部分投信成交
  22:00 之後（或補發前一天）條件 2～4 沒齊也照發，訊息裡註明缺什麼。
已發過的日子記在 logs/non_active_sent.json（在 .gitignore 的 logs/ 裡，不進 git，避免弄髒工作目錄讓 git pull 失敗）。

晚到的主動 ETF：海外／混合型的持股隔一個交易日才公布，當天的報告只能把它們的台股買賣算在一般基金（訊息裡有 ⚠）。
之後每輪排程發現缺的那幾檔到了，就重算那天的網頁版（不重發 Telegram）。缺哪幾檔記在同一個狀態檔的 missing，只追最近 5 天。
三大法人被官方盤後更正（institutional.py 會覆蓋存檔）時同樣重算網頁版；用狀態檔 sig 記算的時候那份個股資料的指紋。

用法：
  python non_active_report.py                  # 排程用：條件齊了、今天還沒發才發
  python non_active_report.py --date 2026-12-17 --force   # 指定日期、不管有沒有發過、不等條件
  python non_active_report.py --dry-run        # 只印出訊息，不發、不記錄
  python non_active_report.py --date 2026-12-17 --web-only   # 只更新網頁（digests_nonactive.json），不發 Telegram
結束碼：計算或發送失敗 → 1（run_summary 會通知）；還沒到發送時機 → 0。
"""

import argparse
import hashlib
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
WEB_FILE = "digests_nonactive.json"      # 網頁「每日分析」分頁讀的檔（格式同 digests.json：{日期: 文字}）
REQUIRED_PARTS = {"closes", "twse_sum", "tpex_sum", "twse_stk", "tpex_stk"}
LATE_HOUR = 22
TOP = 8
STOP_LIST = 6           # 榜外的疑似停損最多點名幾檔
MIN_YI = 1.0
MISSING_KEEP = 5        # 網頁版缺主動 ETF 的日子最多追幾天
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


def trust_final(d):
    """投信是不是定版：institutional.py 看到上市、上櫃的個股投信都被官方盤後更新過。"""
    try:
        with open(os.path.join("institutional", f"{d}.json"), encoding="utf-8") as f:
            return {"twse", "tpex"} <= set(json.load(f).get("revised") or {})
    except Exception:
        return False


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


def save_web(date_iso, msg, path=WEB_FILE):
    """把這天的日報文字寫進網頁用的 digests_nonactive.json（與 Telegram 同內容，重跑以最新版覆蓋）。"""
    data = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    data[date_iso] = msg
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(data.items())), f, ensure_ascii=False, indent=0)
    os.replace(tmp, path)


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


def inst_sig(d):
    """這天三大法人個股資料的指紋；官方更正覆蓋存檔後會變。讀不到給空字串。"""
    try:
        with open(os.path.join("institutional", f"{d}.json"), encoding="utf-8") as f:
            rows = json.load(f)["stocks"]["rows"]
    except Exception:
        return ""
    return hashlib.md5(json.dumps(rows).encode()).hexdigest()[:12]


def publish_web(r, msg, st):
    """寫網頁版，並記下這份少了哪幾檔主動 ETF、用的是哪一版三大法人（之後有變就由 refresh_web 重算）。"""
    d = r["date"]
    save_web(d, msg)
    sigs = st.setdefault("sig", {})
    sigs[d] = inst_sig(d)
    st["sig"] = dict(sorted(sigs.items())[-MISSING_KEEP:])
    pending = st.setdefault("missing", {})
    if r.get("missing"):
        pending[d] = r["missing"]
    else:
        pending.pop(d, None)
    st["missing"] = dict(sorted(pending.items())[-MISSING_KEEP:])
    save_state(st)


def refresh_web(st):
    """之前寫的網頁版缺主動 ETF 而現在到了、或三大法人之後被官方更正，就重算覆蓋。不發 Telegram。"""
    missing, sigs = st.get("missing") or {}, st.get("sig") or {}
    for d in sorted(set(missing) | set(sigs)):
        arrived = []
        if d in missing:
            _, covered, _ = naf.active_deltas(d)
            arrived = sorted(set(missing[d]) & covered)
        revised = d in sigs and inst_sig(d) != sigs[d]
        if not (arrived or revised):
            continue
        r = naf.analyze(d, True, inkind())
        publish_web(r, build_message(r, other_waits(d), refreshed=True), st)
        why = [f"{len(arrived)} 檔主動 ETF 到了（{' '.join(arrived)}），還缺 {len(r['missing'])} 檔"] if arrived else []
        why += ["三大法人官方更正"] if revised else []
        print(f"[{d}] 網頁版補算：{'；'.join(why)}。")


def inkind():
    return tuple(x for x in naf.INKIND_DEFAULT.split(",") if x)


# --------------------------------------------------------------------------
# 訊息
# --------------------------------------------------------------------------
# 台股習慣：紅＝買超／上漲、綠＝賣超／下跌；同時寫「多／空」兩個字，不靠顏色也看得懂
BUY, SELL = "🟥多", "🟩空"
BAR_YI = 8.0            # 一格 █ ＝ 約 8 億（手機版一行放得下：最多 4 格）
BAR_MAX = 4
NEUTRAL_YI = 30.0       # 判斷性資金淨額在 ±30 億內視為中性


def _f(v):
    """帶正負號、一位小數；-0.0 顯示成 0.0。"""
    v = round(v, 1)
    return f"{v:+.1f}" if v else "0.0"


def _bar(v):
    return "█" * max(1, min(BAR_MAX, round(abs(v) / BAR_YI)))


def _src(by):
    """哪幾檔 ETF 貢獻：最大的那檔代號，其餘併成「等N檔」。"""
    if not by:
        return ""
    ks = sorted(by, key=lambda k: -abs(by[k]))
    return f"（{ks[0]}" + (f" 等{len(ks)}檔" if len(ks) > 1 else "") + "）"


def judged(x):
    """判斷性買賣＝主動 ETF（經理人選股）＋一般基金（殘留）＝投信 − 被動 ETF。被動 ETF 是指數換股／申購的機械式買賣，不代表多空。"""
    return x["trust"] - x["pas"]


def _official_line(x):
    """大字是「投信扣掉被動 ETF」。被動佔的份量大時把官方投信數字寫在旁邊，方向相反標⚠：
    被動 ETF 調倉期間官方可能是賣超、扣掉後卻是大買超，只看大字會以為和券商軟體對不上（2026-12-28 瑞昱）。"""
    pas, t = x["pas"], x["trust"]
    if abs(pas) < MIN_YI:
        return ""
    if round(t, 1) * judged(x) < 0:
        return f"\n　⚠官方投信是{'買' if t > 0 else '賣'}超 {_f(t)}（被動ETF {_f(pas)}已扣）"
    return f"\n　官方投信 {_f(t)}（被動ETF {_f(pas)}已扣）"


def _stock_line(x, stop=None):
    j = judged(x)
    chg = x["chg"]
    px = f"　{'▲' if chg > 0 else '▼' if chg < 0 else '－'}{abs(chg):.1f}%" if chg is not None else ""
    flag = ""
    if abs(x["act"]) >= 1 and abs(x["res"]) >= 1 and (x["act"] > 0) != (x["res"] > 0):
        flag = "　⚡分歧" + ("（主動買、基金賣）" if x["act"] > 0 else "（主動賣、基金買）")
    tail = f"\n　✂停損? 買均{stop[0]:,.0f}（套{-stop[1]:.0%}）" if stop else ""
    return (f"{BUY if j > 0 else SELL} {x['name']} {x['code']}　{_f(j)}億 {_bar(j)}\n"
            f"　主動{_f(x['act'])}　基金{_f(x['res'])}{px}{flag}{_official_line(x)}{tail}")


def _passive_line(x):
    return (f"⚪ {x['name']} {x['code']}　投信{_f(x['trust'])} ＝ 被動{_f(x['pas'])}{_src(x['pas_by'])}"
            f" ＋ 其餘{_f(judged(x))}")


def build_message(r, waits=None, refreshed=False):
    d = datetime.strptime(r["date"], "%Y-%m-%d")
    rows, tot = r["rows"], r["tot"]
    buys = sorted((x for x in rows if judged(x) >= MIN_YI), key=lambda x: -judged(x))
    sells = sorted((x for x in rows if judged(x) <= -MIN_YI), key=lambda x: judged(x))
    net = tot["act"] + tot["res"]
    verdict = "🟥偏多" if net >= NEUTRAL_YI else "🟩偏空" if net <= -NEUTRAL_YI else "⬜中性"
    up = sum(judged(x) for x in rows if judged(x) > 0)
    dn = sum(judged(x) for x in rows if judged(x) < 0)
    L = [f"📊 {d.month}/{d.day}（{WEEKDAY[d.weekday()]}）投信多空一覽（扣掉被動 ETF）",
         f"🧭 {verdict}：主動 ETF＋一般基金淨{'買' if net >= 0 else '賣'} {_f(net)} 億",
         f"　主動 ETF {_f(tot['act'])}｜一般基金 {_f(tot['res'])}"]
    late = [e for e in r.get("missing", []) if e not in r["stale"]]
    if late:
        L.append(f"　⚠ 海外／混合型主動 ETF {len(late)} 檔未公布，台股買賣暫算在一般基金（到齊後網頁版重算）")
    if refreshed:
        L.append("　ℹ 補算版：含發送後才公布的資料（晚到的主動 ETF／官方更正的投信數字），數字和當天 Telegram 不同")
    L += [
        f"　買進 {_f(up)}（{sum(1 for x in rows if judged(x) > 0)}檔）／賣出 {_f(dn)}（{sum(1 for x in rows if judged(x) < 0)}檔）",
        f"　被動 ETF {_f(tot['pas'])} 是指數換股／申購，不算多空",
        f"　投信現貨合計 {r['official']:+.1f} 億",
        "", f"🟥多＝淨買　🟩空＝淨賣　█≈{BAR_YI:g}億　基金＝一般基金等",
        "個股大字＝投信−被動 ETF，不是官方投信買賣超"]

    L += ["", f"📈 偏多 前{min(TOP, len(buys))}／共{len(buys)}檔（淨買 ≥ {MIN_YI:g} 億）"]
    L += [_stock_line(x) for x in buys[:TOP]] or ["（無）"]
    stops = r.get("stops") or {}
    hit = [x for x in sells if x["code"] in stops]
    L += ["", f"📉 偏空 前{min(TOP, len(sells))}／共{len(sells)}檔" + (f"｜✂疑似停損 {len(hit)} 檔" if hit else "")]
    L += [_stock_line(x, stops.get(x["code"])) for x in sells[:TOP]] or ["（無）"]
    rest = [x for x in sells[TOP:] if x["code"] in stops]
    if rest:
        more = f" 等{len(rest)}檔" if len(rest) > STOP_LIST else ""
        L.append("✂ 榜外疑似停損：" + "、".join(x["name"] for x in rest[:STOP_LIST]) + more)
    if hit:
        L.append(f"✂＝近{naf.SELL_SPAN}日賣≥{naf.SELL_DAYS}天、收盤比投信近{naf.COST_DAYS}日買超均價低{naf.STOP_DROP:.0%}以上（推估）")

    # 投信買賣很大、但其實是被動 ETF 換股／申購造成的：不要誤判成多空
    mech = sorted((x for x in rows if abs(x["pas"]) >= 5 and abs(x["pas"]) >= 0.5 * abs(x["trust"])),
                  key=lambda x: -abs(x["pas"]))[:6]
    if mech:
        L += ["", "⚪ 投信買賣很大，但主要是被動 ETF（不算多空）"]
        L += [_passive_line(x) for x in mech]

    # 被動 ETF 主要動作：依 ETF 彙總，列買賣最大的個股
    by_etf = {}
    for m in r["pas_moves"]:
        by_etf.setdefault(m["etf"], []).append(m)
    ranked = sorted(by_etf.items(), key=lambda kv: -sum(abs(m["amt"]) for m in kv[1]))
    ranked = [(e, ms) for e, ms in ranked if sum(abs(m["amt"]) for m in ms) >= MIN_YI]
    if ranked:
        L += ["", "🧩 被動 ETF 在做什麼"]
        try:
            import passive_rebalance as pr
            tags = pr.tags_for(r["date"])
        except Exception:
            tags = {}
        for etf, ms in ranked[:4]:
            tag = f"［{tags[etf]}］" if etf in tags else ""
            buy = [m for m in sorted(ms, key=lambda m: -m["amt"]) if m["sh"] > 0][:3]
            sell = [m for m in sorted(ms, key=lambda m: m["amt"]) if m["sh"] < 0][:3]
            L.append(f"⚪ {etf} {ms[0]['etf_name']}{tag}")
            if buy:
                L.append("　買 " + "、".join(f"{m['name']}{m['sh']:+,.0f}" for m in buy) + " 張")
            if sell:
                L.append("　賣 " + "、".join(f"{m['name']}{m['sh']:+,.0f}" for m in sell) + " 張")
    big = sorted((x for x in r["etf_rows"] if abs(x["trust"]) >= MIN_YI), key=lambda x: -abs(x["trust"]))[:3]
    if big:
        L += ["", "📦 投信直接買賣的 ETF：" + "、".join(f"{x['name']}{_f(x['trust'])}億" for x in big)]

    # 資料缺口與提醒
    warn = []
    skip = next((n for n in r["notes"] if n.startswith("略過")), None)
    if skip:
        warn.append("被動" + skip.replace("（存檔與來源都沒有）", ""))
    prop = [n.split("：")[0] for n in r["notes"] if "等比例變動" in n]
    if prop:
        warn.append("等比例變動（若為實物申購，基金買賣會被多扣）：" + " ".join(prop))
    warn += [n for n in r["notes"] if "抓取失敗" in n]
    if r["stale"]:
        warn.append("主動 ETF 未更新到當日：" + " ".join(r["stale"]))
    warn += waits or []
    if warn:
        L += [""] + [f"⚠ {w}" for w in warn]
    L += ["", f"淨額 ±{NEUTRAL_YI:g} 億內視為中性｜金額＝股數×收盤價估算，加總與官方差約 10 億"]
    return "\n".join(L)


# --------------------------------------------------------------------------
def send_today(args, st, now):
    d = args.date or ph.target_date(now).isoformat()
    if not args.force and not args.dry_run and d in st["sent"]:
        print(f"[{d}] 已發過（{st['sent'][d]}），略過。")
        return 0

    ok, why = institutional_ready(d)
    if not ok and not args.force:
        print(f"[{d}] 還沒到發送時機：{why}")
        return 0

    late = now.date() > date.fromisoformat(d) or now.hour >= LATE_HOUR
    waits = other_waits(d)
    if d == now.date().isoformat() and not trust_final(d):
        waits.insert(0, "投信還沒看到官方盤後更新（可能是初版）")
    if waits and not (late or args.force):
        print(f"[{d}] 還沒到發送時機：{'；'.join(waits)}")
        return 0
    if not os.path.exists(os.path.join("snapshots", f"{d}.json")):
        print(f"[{d}] 沒有主動 ETF 快照，無法計算。")
        return 1 if (late or args.force) else 0

    r = naf.analyze(d, True, inkind())
    msg = build_message(r, waits)
    if args.dry_run:
        print(msg)
        return 0
    publish_web(r, msg, st)                 # 網頁先寫：即使 Telegram 暫時失敗，網站也有這份
    if args.web_only:
        print(f"[{d}] 已寫入 {WEB_FILE}（{len(msg)} 字）。")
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


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--date", help="指定資料日 YYYY-MM-DD（預設：最近一個已收盤交易日）")
    ap.add_argument("--force", action="store_true", help="不管發過沒、條件齊不齊都發（要搭配 --date 或最新一天）")
    ap.add_argument("--dry-run", action="store_true", help="只印出訊息，不發送、不記錄")
    ap.add_argument("--web-only", action="store_true", help="只更新網頁用的 digests_nonactive.json，不發 Telegram、不記錄已發送")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    now = datetime.now(TPE)
    st = load_state()
    rc = 0
    if not args.date and not args.dry_run:      # 只有排程那種跑法才順手補算；失敗不擋今天的發送
        try:
            refresh_web(st)
        except Exception as e:
            print(f"網頁版補算失敗：{type(e).__name__}: {e}")
            rc = 1
    return send_today(args, st, now) or rc


if __name__ == "__main__":
    sys.exit(main())
