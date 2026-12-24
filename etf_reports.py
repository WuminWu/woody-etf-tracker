"""
etf_reports.py
--------------
網頁「每日分析」的「個別 ETF」日報／週報：每檔 ETF 一份，從 snapshots/ 即時重算，不另外抓資料。

輸出（進 git、網頁讀取）：
  etf_reports/index.json     {"updated", "etfs": {代號: {"name","group","daily","weekly","last"}}}
  etf_reports/{代號}.json    {"code","name","daily": {日期: 文字}, "weekly": {週最後快照日: 文字}}

  - daily：key＝快照日；加減碼直接用快照自帶的前日股數（與當天 Telegram 單檔通知同一份數字），
    出清的股票（快照裡已消失）靠上一份快照補回；上一份相隔超過 3 個交易日就不找出清。
  - weekly：key＝該 ISO 週最後一份快照的日期（與台股週報同一天）；比較基準＝上週各檔最後揭露日。
    只產生「已結束的週」（週最後交易日的快照已出來，或已進入下一週）。

內容比照 Telegram 單檔持股更新通知（etf_core 同一套金額、依比例/主動標示），多了前十大持股。
全部由 snapshots 決定、沒有時間戳，所以重跑結果一致；檔案內容沒變就不改寫，git 不會冒出多餘 diff。

用法：
  python etf_reports.py                 # 全部重算（約數秒），只改寫有變的檔
  python etf_reports.py --etf 00981A    # 只印這檔最新一天的日報與最新一週的週報（不寫檔）
  python etf_reports.py --dry-run       # 算完不寫檔，只報告會改幾個檔
"""

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from etf_core import (change_text, flow_baseline, fmt_money, format_flow_line,   # noqa: E402
                      is_first_day, sort_by_amount, trade_totals)
from market_utils import is_stock_code   # noqa: E402
import redemption   # noqa: E402  賣超有多少可能是贖回造成的
import stock_splits   # noqa: E402
import weekly_digest as wd   # noqa: E402  快照讀取／週切分／合成差異（與週報同一套）
from tw_calendar import is_trading_day   # noqa: E402

OUT_DIR = "etf_reports"
INDEX_FILE = os.path.join(OUT_DIR, "index.json")
CAP = 40            # 每個明細區塊最多列幾檔（其餘收合）
TOP_N = 10          # 前十大持股
WEEKDAY = "一二三四五六日"


def _md(ds):
    return ds[5:].replace("-", "/")


def _ymd_wd(ds):
    d = date.fromisoformat(ds)
    return f"{ds.replace('-', '/')}（{WEEKDAY[d.weekday()]}）"


def _signed_money(a):
    s = fmt_money(a)
    return s if s == "0" else f"{'+' if a > 0 else '-'}{s}"


def _section(lines, title, items, fmt):
    if not items:
        return
    lines.append("")
    lines.append(title)
    for h in items[:CAP]:
        lines.append(fmt(h))
    if len(items) > CAP:
        lines.append(f"  …及其他 {len(items) - CAP} 檔")


def _notable_sell(amount, mcap_yi):
    """單檔日報要不要判斷「贖回還是主動」：賣超 ≥1 億，或 ≥ 規模 1%（小型 ETF）。"""
    return amount > 0 and (amount >= 1e8 or (mcap_yi and amount >= mcap_yi * 1e6))


def render(kind, etf, name, syn, d1, d0, tail=None, window=None):
    """kind: "daily" | "weekly"。syn＝{"holdings","meta"}（build_day_diff / weekly_digest.build_week_diff）。
    window＝redemption.recent() 的近幾日 (賣超, 買超, 淨贖回)，只有日報用。"""
    hs, m = syn["holdings"], syn["meta"]
    word = "日報" if kind == "daily" else "週報"
    ref = "前一日" if kind == "daily" else "上週"
    lines = [f"📊 {etf} {name}　{word}"]

    stock = [h for h in hs if is_stock_code(h["code"])]   # 期貨（TX）、現金不列進股票明細
    live = [h for h in stock if h["shares"] > 0]
    top = sorted(live, key=lambda h: -(h.get("todayWeight") or 0))[:TOP_N]

    if kind == "daily":
        lines.append(f"📅 資料日期：{_ymd_wd(d1)}" + (f"　比較基準：{_md(d0)}" if d0 else ""))
    else:
        lines.append(f"📅 本週：{_md(tail[0])}～{_md(d1)}　比較基準：上週最後揭露日 {_md(d0)}")
    mcap = m.get("totalMarketCap") or 0
    ts, pts = m.get("totalShares") or 0, m.get("prevTotalShares") or 0
    scale = f"💰 基金規模：{mcap:,.1f}億" if mcap else ""
    if ts and pts:
        chg = (ts - pts) / pts * 100
        if abs(chg) >= 0.05:
            scale += f"　⚙️ 受益單位{'申購' if chg > 0 else '贖回'} {abs(chg):.1f}%"
    if scale:
        lines.append(scale)

    def top_block():
        lines.append("")
        lines.append(f"🏆 前十大持股（占淨值，括號為較{ref}變化）：")
        for i, h in enumerate(top, 1):
            dw = (h.get("todayWeight") or 0) - (h.get("yestWeight") or 0)
            tag = "" if (d0 is None or abs(dw) < 0.005) else f"（{dw:+.2f}）"
            lines.append(f"  {i:>2}. {h['code']} {h['name']}　{h.get('todayWeight') or 0:.2f}%{tag}")

    # 首次揭露：整份持股都是「新增」，不能當買超
    if is_first_day(hs) or not any(h.get("prevShares") for h in hs):
        lines.append(f"📦 持股 {len(live)} 檔")
        lines.append(f"🆕 首次揭露持股，尚無{ref}可比；從下一期起才有加減碼。")
        top_block()
        return "\n".join(lines)

    m["flowBaseline"] = flow_baseline(hs)   # 基金有申購/贖回時，區分「依比例」與「⭐主動」
    added = [h for h in stock if h["prevShares"] == 0 and h["shares"] > 0]
    removed = [h for h in stock if h["shares"] == 0 and h["prevShares"] > 0]
    up = sort_by_amount([h for h in stock if h["shares"] > 0 and h["prevShares"] > 0 and h["diffShares"] > 0], m)
    down = sort_by_amount([h for h in stock if h["shares"] > 0 and h["diffShares"] < 0], m)

    lines.append(f"📦 持股 {len(live)} 檔　🔴 加碼 {len(up)}　🟢 減碼 {len(down)}　"
                 f"🟣 新增 {len(added)}　🟠 出清 {len(removed)}")
    buy, sell = trade_totals(hs, m)
    if buy or sell:
        net = buy + sell
        lines.append(f"💹 買超 {fmt_money(buy)}　賣超 {fmt_money(sell)}　淨 {_signed_money(net)}")
        if kind == "daily":
            if _notable_sell(-sell, mcap) and ts and pts:
                lines.append(redemption.etf_line(-sell, buy, redemption.redeem_amount(pts, ts, mcap), window))
            fl = format_flow_line({"holdings": hs, "meta": m})
            if fl:
                lines.append(fl)
    else:
        lines.append(f"💹 {'今日' if kind == 'daily' else '本週'}沒有持股異動")

    def fmt(k):
        return lambda h: f"  • {h['code']} {h['name']}　{change_text(h, m, k)}"

    lbl = "" if kind == "daily" else "本週"
    _section(lines, f"✨ {lbl}新增持股：", sort_by_amount(added, m), fmt("added"))
    _section(lines, f"🚫 {lbl}出清持股：", sort_by_amount(removed, m), fmt("removed"))
    _section(lines, "🔴 加碼明細：", up, fmt("up"))
    _section(lines, "🟢 減碼明細：", down, fmt("down"))
    top_block()
    return "\n".join(lines)


# ---------- 逐檔產生 ----------

_PX = {}


def _close_map(ds):
    """該日所有 ETF 持股裡看得到的收盤價 {代號: 價}。出清的股票不在當日快照裡，
    build_week_diff 只能用前一期的價格估金額；改用同一天其他 ETF 持有時的收盤價，
    才不會把「景碩 12/18 跌 8% 才賣」算成前一天的價位。"""
    if ds not in _PX:
        px = {}
        for blk in wd.read_snap(ds).values():
            for h in blk.get("holdings", []):
                if (h.get("price") or 0) > 0:
                    px.setdefault(h["code"], h["price"])
        _PX[ds] = px
    return _PX[ds]


MAX_GAP = 3   # 前一份快照與這份之間漏了超過幾個交易日，就不拿來找「出清」（例：00404A 6/12 之後隔半年才又有資料）


def _trading_gap(d0, d1):
    """d0、d1 之間（不含兩端）有幾個交易日。"""
    a, b, n = date.fromisoformat(d0), date.fromisoformat(d1), 0
    a += timedelta(days=1)
    while a < b:
        n += is_trading_day(a)
        a += timedelta(days=1)
    return n


def build_day_diff(etf, d1, d0):
    """單日差異。持股的前日股數／金額直接用快照自帶欄位（與當天 Telegram 單檔通知同一份數字），
    出清的股票（快照裡已經不存在）靠上一份快照補回來。"""
    blk1 = wd.read_snap(d1).get(etf)
    if not blk1:
        return None
    blk0 = wd.read_snap(d0).get(etf) if d0 else None
    if blk0 and _trading_gap(d0, d1) > MAX_GAP:
        blk0 = None
    hs = [dict(h) for h in blk1.get("holdings", [])]
    if blk0:
        seen = {h["code"] for h in hs}
        px = _close_map(d1)
        for h0 in blk0.get("holdings", []):
            if h0["code"] in seen or (h0.get("shares") or 0) <= 0:
                continue
            price = px.get(h0["code"]) or (h0.get("price") or 0) / stock_splits.ratio(h0["code"], d0, d1)
            sold = stock_splits.rebase(h0["code"], h0["shares"], d0, d1)
            hs.append({"code": h0["code"], "name": h0.get("name", h0["code"]),
                       "shares": 0, "prevShares": sold, "price": price,
                       "todayWeight": 0, "yestWeight": h0.get("todayWeight", 0),
                       "diffShares": -sold, "diffAmount": round(-sold * price, 2)})
    m1, m0 = blk1.get("meta", {}), (blk0.get("meta", {}) if blk0 else {})
    meta = {"dataDate": d1, "totalMarketCap": m1.get("totalMarketCap", 0),
            "prevTotalMarketCap": m0.get("totalMarketCap", 0),
            "totalShares": m1.get("totalShares", 0), "prevTotalShares": m0.get("totalShares", 0)}
    return {"holdings": hs, "meta": meta}


def _reprice_removed(syn, d1):
    px = _close_map(d1)
    for h in syn["holdings"]:
        if h["shares"] == 0 and h["prevShares"] > 0 and px.get(h["code"]):
            h["price"] = px[h["code"]]
            h["diffAmount"] = round(h["diffShares"] * h["price"], 2)
    return syn


def daily_texts(etf, name, all_dates):
    """{快照日: 文字}。比較基準是該 ETF 上一個有快照的日期。"""
    out, prev = {}, None
    for ds in all_dates:
        if etf not in wd.read_snap(ds):
            continue
        syn = build_day_diff(etf, ds, prev)
        if syn:
            base = prev if prev and _trading_gap(prev, ds) <= MAX_GAP else None   # 隔太久不標比較基準日
            bought, sold = trade_totals(syn["holdings"], syn["meta"])
            sold = -sold
            window = None
            if _notable_sell(sold, syn["meta"]["totalMarketCap"]):
                window = redemption.recent(etf, ds, sold, bought, syn["meta"]["totalShares"],
                                           syn["meta"]["totalMarketCap"], all_dates, wd.read_snap)
            out[ds] = render("daily", etf, name, syn, ds, base, window=window)
        prev = ds
    return out


def _week_complete(cur_dates, today):
    last = date.fromisoformat(cur_dates[-1])
    return wd.week_id(last) != wd.week_id(today) or wd.is_week_last_trading_day(last)


def weekly_texts(etf, name, buckets, today):
    """{該週最後快照日: 文字}。只含已結束的週，且該 ETF 本週與上週都要有資料。"""
    out = {}
    weeks = sorted(buckets)
    for i, w in enumerate(weeks):
        if i == 0:
            continue                      # 第一週沒有上週基準
        cur, prev = buckets[w], buckets[weeks[i - 1]]
        if not _week_complete(cur, today):
            continue
        d1, d0 = wd.etf_latest_in(cur, etf), wd.etf_latest_in(prev, etf)
        if not d1 or not d0:
            continue
        syn = wd.build_week_diff(etf, d1, d0)
        if syn:
            _reprice_removed(syn, d1)
            out[cur[-1]] = render("weekly", etf, name, syn, d1, d0, tail=cur)
    return out


def load_registry():
    with open("etfs.json", encoding="utf-8") as f:
        return json.load(f)


def build_all(today=None, only=None):
    today = today or datetime.now(timezone(timedelta(hours=8))).date()
    all_dates = wd.load_snapshot_index()
    buckets = wd.dates_by_week(all_dates)
    reports = {}
    for e in load_registry():
        code = e["code"]
        if only and code != only:
            continue
        name = e.get("shortName") or e.get("name") or code
        d = daily_texts(code, name, all_dates)
        if not d:
            continue
        reports[code] = {"code": code, "name": name, "group": e.get("group", "tw"),
                         "daily": d, "weekly": weekly_texts(code, name, buckets, today)}
    return reports


def _dump(obj):
    # indent=1：每個日期一行，之後每天只會多幾行，git diff 才小
    return json.dumps(obj, ensure_ascii=False, indent=1) + "\n"


def _write_if_changed(path, text):
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return True


def write_all(reports):
    """寫 etf_reports/{代號}.json 與 index.json，只改寫有變的檔；回傳改寫了幾個。"""
    changed = 0
    idx = {}
    for code, r in sorted(reports.items()):
        changed += _write_if_changed(os.path.join(OUT_DIR, f"{code}.json"), _dump(r))
        idx[code] = {"name": r["name"], "group": r["group"], "daily": len(r["daily"]),
                     "weekly": len(r["weekly"]), "last": max(r["daily"])}
    # index 不放時間戳：內容沒變就不改檔（last 會隨每天新資料變動）
    changed += _write_if_changed(INDEX_FILE, _dump({"etfs": idx}))
    # 已不在註冊表的舊檔（ETF 下架）清掉，避免網頁選單留著死連結
    for fn in os.listdir(OUT_DIR) if os.path.isdir(OUT_DIR) else []:
        if fn.endswith(".json") and fn != "index.json" and fn[:-5] not in reports:
            os.remove(os.path.join(OUT_DIR, fn))
            changed += 1
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--etf", help="只印這檔最新的日報與週報，不寫檔")
    ap.add_argument("--dry-run", action="store_true", help="不寫檔")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    reports = build_all(only=args.etf.upper() if args.etf else None)
    if args.etf:
        r = reports.get(args.etf.upper())
        if not r:
            print("找不到這檔 ETF 的快照")
            return 1
        print(r["daily"][max(r["daily"])])
        if r["weekly"]:
            print("\n" + "=" * 40 + "\n")
            print(r["weekly"][max(r["weekly"])])
        return 0

    n_daily = sum(len(r["daily"]) for r in reports.values())
    n_weekly = sum(len(r["weekly"]) for r in reports.values())
    if args.dry_run:
        print(f"{len(reports)} 檔 ETF、日報 {n_daily} 份、週報 {n_weekly} 份（dry-run，未寫檔）")
        return 0
    changed = write_all(reports)
    print(f"{len(reports)} 檔 ETF、日報 {n_daily} 份、週報 {n_weekly} 份；改寫 {changed} 個檔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
