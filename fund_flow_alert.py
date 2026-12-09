# -*- coding: utf-8 -*-
"""
fund_flow_alert.py
------------------
「折價過大／單日大量贖回」特別警示：另發一則 ⚠️ Telegram。

主動 ETF 的「死亡螺旋」要成立，得先有大量贖回（逼基金賣持股、壓低淨值），
或是市價長期大幅折價（代表套利機制失靈）。這兩個訊號平常看不到，這裡每天盯：

  📉 折價過大：折溢價 ≤ DISCOUNT_WARN（%）。已通知過的 ETF 折價再擴大 DISCOUNT_ESCALATE_PP 個百分點才再發。
  🏃 單日大量贖回：單日流通單位數減幅 ≥ OUTFLOW_PCT（%），且估算流出金額 ≥ OUTFLOW_MIN_YI（億）。
                  金額門檻排除規模很小的 ETF 因幾百張進出就跳 5%、10% 的雜訊。

資料來源：data_*.json 的 meta（premium、totalShares、prevTotalShares、nav、dataDate），
不需要 snapshots，排在 export_snapshots 之後、big_move_alert 前後都可以。

門檻依 2026 年全部主動 ETF 的歷史回放訂：單日 ≤ −3% 且 ≥ 3 億的贖回約 7 個月 18 次（平均每月 2~3 次）。

重複通知防護：共用 alert_state.json（key 以 FLOW| 開頭），發送失敗不寫 state，下一輪重試。

用法：
  python fund_flow_alert.py            # 排程用：偵測 + 發送 + 記錄
  python fund_flow_alert.py --dry-run  # 只印出，不發送、不寫 state
  python fund_flow_alert.py --seed     # 把目前事件標為已通知，不發送（首次上線用）
"""

import argparse
import json
import logging
import os
import sys
from datetime import datetime

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv(".env")

import etf_registry
from notify import send_telegram

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    handlers=[logging.StreamHandler(sys.stdout)])
log = logging.getLogger(__name__)

DISCOUNT_WARN = -2.0        # 折溢價 ≤ 這個值（%）算折價過大
DISCOUNT_ESCALATE_PP = 1.0  # 已通知後折價再擴大幾個百分點才再發
OUTFLOW_PCT = 3.0           # 單日流通單位數減幅 ≥ 幾 %
OUTFLOW_MIN_YI = 3.0        # 且估算流出金額 ≥ 幾億
SUPPRESS_DAYS = 7           # 折價警示幾天內不重發（未再擴大時）
STALE_DAYS = 4              # 資料日比最新資料日早超過幾天的 ETF 略過（爬蟲沒更新，別拿舊資料告警）
STATE_FILE = "alert_state.json"
PROVENANCE = "報告來源: 854-Woody (狼群專用未經同意請勿轉傳，若數據有誤請通知我)"


def _days_between(a, b):
    return (datetime.strptime(b, "%Y-%m-%d") - datetime.strptime(a, "%Y-%m-%d")).days


def load_metas():
    """→ [(code, name, meta)]，只含讀得到 data_{code}.json 的 ETF。"""
    out = []
    for e in etf_registry.etfs():
        try:
            with open(f"data_{e['code']}.json", encoding="utf-8") as f:
                meta = json.load(f).get("meta") or {}
        except Exception as ex:
            log.warning(f"讀取 data_{e['code']}.json 失敗：{ex}")
            continue
        out.append((e["code"], e.get("shortName") or e.get("name") or e["code"], meta))
    return out


def detect(metas):
    """回傳事件清單：
    {kind('discount'/'outflow'), etf, name, date, ...}
    discount：premium、price、nav；outflow：pct（負值）、d_units（張，負值）、flow_yi（億，負值）、mcap
    """
    dates = [m.get("dataDate") for _, _, m in metas if m.get("dataDate")]
    if not dates:
        return []
    ref = max(dates)
    events = []
    for code, name, m in metas:
        d = m.get("dataDate")
        if not d or _days_between(d, ref) > STALE_DAYS:
            continue

        prem = m.get("premium")
        if isinstance(prem, (int, float)) and prem <= DISCOUNT_WARN:
            events.append({"kind": "discount", "etf": code, "name": name, "date": d,
                           "premium": prem, "price": m.get("etfPrice"), "nav": m.get("nav"),
                           "mcap": m.get("totalMarketCap") or 0})

        ts, pt = m.get("totalShares") or 0, m.get("prevTotalShares") or 0
        if ts > 0 and pt > 0 and ts < pt:      # 剛上市／前一日沒資料（pt=0）不算
            nav = m.get("nav") or ((m.get("totalMarketCap") or 0) * 1e8 / (ts * 1000) or 0)
            pct = (ts / pt - 1) * 100
            flow = (ts - pt) * 1000 * nav / 1e8
            if -pct >= OUTFLOW_PCT and -flow >= OUTFLOW_MIN_YI:
                events.append({"kind": "outflow", "etf": code, "name": name, "date": d,
                               "pct": pct, "d_units": ts - pt, "flow_yi": flow,
                               "mcap": m.get("totalMarketCap") or 0})
    return sorted(events, key=lambda e: (e["kind"], e["premium"] if e["kind"] == "discount" else e["flow_yi"]))


def _key(e):
    return f"FLOW|{e['etf']}|{e['kind']}"


def filter_new(events, state):
    """回傳 [(event, escalated)]。
    折價：SUPPRESS_DAYS 內不重發，除非比上次通知再擴大 DISCOUNT_ESCALATE_PP。
    贖回：每個資料日各發一次（同一天不重發）。"""
    out = []
    for e in events:
        prev = state.get(_key(e))
        if e["kind"] == "outflow":
            if prev and prev["date"] >= e["date"]:
                continue
            out.append((e, False))
            continue
        if prev and _days_between(prev["date"], e["date"]) <= SUPPRESS_DAYS:
            if e["premium"] <= prev["v"] - DISCOUNT_ESCALATE_PP:
                out.append((e, True))
            continue
        out.append((e, False))
    return out


def _md(date_str):
    m, d = date_str[5:].split("-")
    return f"{int(m)}/{int(d)}"


def _line(e, escalated=False, ref=None):
    when = f"[{_md(e['date'])}] " if e["date"] != ref else ""
    if e["kind"] == "discount":
        tag = "（折價擴大）" if escalated else ""
        px = f"，股價 {e['price']:.2f} / 淨值 {e['nav']:.2f}" if e.get("price") and e.get("nav") else ""
        return f"📉 {when}{e['etf']} {e['name']}{tag}：折價 {e['premium']:.2f}%{px}"
    return (f"🏃 {when}{e['etf']} {e['name']}：單位數 {e['pct']:+.1f}%"
            f"（{e['d_units'] / 10000:+.1f} 萬張，約 {e['flow_yi']:+.1f} 億；規模 {e['mcap']:.0f} 億）")


def render(new):
    if not new:
        return None
    ref = max(e["date"] for e, _ in new)
    disc = [_line(e, esc, ref) for e, esc in new if e["kind"] == "discount"]
    outf = [_line(e, esc, ref) for e, esc in new if e["kind"] == "outflow"]
    lines = [PROVENANCE, "", f"⚠️ {_md(ref)} 主動 ETF 折價／贖回警示", ""]
    if disc:
        lines += [f"折價過大（折溢價 ≤ {DISCOUNT_WARN:g}%，代表套利機制可能失靈）", *disc, ""]
    if outf:
        lines += [f"單日大量贖回（單位數 ≤ −{OUTFLOW_PCT:g}% 且流出 ≥ {OUTFLOW_MIN_YI:g} 億）", *outf, ""]
    lines.append(etf_registry.site_link(prefix="🔗 "))
    return "\n".join(lines)


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.warning(f"讀取 {STATE_FILE} 失敗（{e}），視為空")
        return {}


def mark_sent(state, new):
    for e, _ in new:
        state[_key(e)] = {"date": e["date"], "v": round(e["premium"], 2)} if e["kind"] == "discount" \
            else {"date": e["date"]}


def save_state(state):
    # 與 big_move_alert 共用：big_move_alert.save_state 會清掉 30 天前的 key，這裡不動別人的 key
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, STATE_FILE)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只印出，不發送、不寫 state")
    ap.add_argument("--seed", action="store_true", help="把目前事件標為已通知，不發送")
    args = ap.parse_args()

    metas = load_metas()
    events = detect(metas)
    state = load_state()
    new = filter_new(events, state)
    log.info(f"偵測到 {len(events)} 筆折價／贖回事件，其中 {len(new)} 筆未通知")
    message = render(new)
    if not message:
        return
    if args.dry_run:
        print(message)
        return
    if args.seed:
        mark_sent(state, new)
        save_state(state)
        log.info(f"已將 {len(new)} 筆事件標為已通知（未發送）")
        return
    if send_telegram(message):
        mark_sent(state, new)
        save_state(state)
        log.info(f"已發送 {len(new)} 筆折價／贖回警示")
    else:
        log.warning("發送失敗，state 未更新（下一輪重試）")


if __name__ == "__main__":
    main()
