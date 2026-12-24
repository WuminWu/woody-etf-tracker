"""
weekly_digest.py
----------------
每週持股變化週報：「本週最後交易日 vs 上週最後交易日」的持股比較，
格式與日報相同（重用 daily_digest.render_digest），台股/海外各發一份 Telegram。

發送時機（2026-09-27 改版）：
  - 「本週最後一個交易日」（通常是週五；週五休市就是週四）：日常 pipeline 末段執行，
    待當日 snapshot 產生且該組足量 ETF 入列後，報「本週」
  - 其他交易日：若最近一個已結束的週漏發（例如那天電腦沒開），補發那一週；已發過則跳過
  - 非交易日：pipeline 不執行（run_update.ps1 休市/週末守門）
  marker `last_weekly.txt`（JSON：{"tw": "2026-W28", ...}）防同週重發。
  改版原因：原本寫死「週五」。2026-09-25（五）中秋、09-28（一）教師節連休時，
  W39 的資料 9/24（四）晚上就齊了，週報卻要拖到 9/29（二）才補發。

資料來源：snapshots/{date}.json（每檔 ETF 取「該 ISO 週內自己最新的揭露日」，
天然處理海外 T+1 與颱風假）。共識升溫/退潮以「上週 vs 上上週」為基準。

用法：
  python weekly_digest.py                # 排程模式（依上述時機自行判斷）
  python weekly_digest.py --preview      # 產生本週報告並印出，不發送不寫 marker
  python weekly_digest.py --backfill     # 回填歷史每一週到 digests_weekly*.json（不發送）
  python weekly_digest.py --catchup      # 手動補發「最近一個已結束的週」（週末/休市日也可跑；
                                         #   已發過的部分依 marker 跳過，不會重複）
"""

import glob
import json
import os
import sys
import logging
from datetime import date, datetime, timedelta, timezone

from etf_core import sort_by_amount, change_text, flow_baseline   # 單一來源：金額排序與明細格式（與每日單檔通知共用）
from tw_calendar import is_trading_day, next_trading_day, last_trading_day
import redemption   # 近兩個月淨贖回排行
import stock_splits

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from daily_digest import (
    render_digest, send_telegram, save_digest,
    TW_ETFS, OVERSEAS_ETFS, GROUPS, site_link,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    handlers=[logging.StreamHandler(sys.stdout)])
log = logging.getLogger(__name__)

MARKER_FILE = "last_weekly.txt"

WEEKLY_GROUPS = {
    "tw": {
        "etfs": TW_ETFS,
        "title": "📊 {rng} 主動 ETF 經理人本週都在買什麼（台股週報）",
        "subhead": "（{u}/{t} 檔納入；比較基準：本週 vs 上週最後交易日）",
        "digests_file": "digests_weekly.json",
        "min_etfs": 10,
        "contributors_from": OVERSEAS_ETFS,   # 海外 ETF 的台股部位一併計入
        "redemption_rank": True,              # 贖回排行（含海外型）只附在台股週報，不重複發兩次
    },
    "overseas": {
        "etfs": OVERSEAS_ETFS,
        "title": "🌍 {rng} 主動 ETF 經理人本週都在買什麼（海外/混合週報）",
        "subhead": "（{u}/{t} 檔海外/混合 ETF；各檔取該週最新揭露日）",
        "digests_file": "digests_weekly_overseas.json",
        "min_etfs": 1,
        "contributors_from": [],
    },
}


# ---------- snapshot / 週 索引 ----------

def week_id(d):
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def load_snapshot_index():
    """回傳 {date_str: {etf: block}}（lazy：只記路徑，用到才讀）。"""
    return sorted(os.path.basename(f)[:10] for f in glob.glob("snapshots/????-??-??.json"))


_SNAP_CACHE = {}

def read_snap(date_str):
    if date_str not in _SNAP_CACHE:
        try:
            _SNAP_CACHE[date_str] = json.loads(
                open(f"snapshots/{date_str}.json", encoding="utf-8").read())
        except Exception:
            _SNAP_CACHE[date_str] = {}
    return _SNAP_CACHE[date_str]


def dates_by_week(all_dates):
    out = {}
    for ds in all_dates:
        out.setdefault(week_id(date.fromisoformat(ds)), []).append(ds)
    return out


def etf_latest_in(dates, etf):
    """該 ETF 在 dates（升冪）中最後一個有資料的日期。"""
    for ds in reversed(dates):
        if etf in read_snap(ds):
            return ds
    return None


# ---------- 合成週差異 ----------

def build_week_diff(etf, d1, d0):
    """以 snap[d1] vs snap[d0] 合成 render_digest 可吃的 {holdings, meta}。d0 可為 None（新 ETF）。"""
    blk1 = read_snap(d1).get(etf)
    if not blk1:
        return None
    blk0 = read_snap(d0).get(etf) if d0 else None
    map0 = {h["code"]: h for h in blk0.get("holdings", [])} if blk0 else {}

    holdings = []
    seen = set()
    for h1 in blk1.get("holdings", []):
        c = h1["code"]; seen.add(c)
        h0 = map0.get(c, {})
        prev = h0.get("shares", 0)
        if prev:
            prev = stock_splits.rebase(c, prev, d0, d1, h1.get("shares", 0))
        ds = h1.get("shares", 0) - prev
        price = h1.get("price", 0) or 0
        holdings.append({
            "code": c, "name": h1.get("name", c),
            "shares": h1.get("shares", 0), "prevShares": prev,
            "price": price,
            "todayWeight": h1.get("todayWeight", 0), "yestWeight": h0.get("todayWeight", 0),
            "diffShares": ds, "diffAmount": round(ds * price, 2),
        })
    for c, h0 in map0.items():          # 上週有、本週清單消失 = 已出清
        if c in seen or h0.get("shares", 0) <= 0:
            continue
        price = (h0.get("price", 0) or 0) / stock_splits.ratio(c, d0, d1)
        sold = stock_splits.rebase(c, h0["shares"], d0, d1)
        holdings.append({
            "code": c, "name": h0.get("name", c),
            "shares": 0, "prevShares": sold,
            "price": price, "todayWeight": 0, "yestWeight": h0.get("todayWeight", 0),
            "diffShares": -sold, "diffAmount": round(-sold * price, 2),
        })

    m1, m0 = blk1.get("meta", {}), (blk0.get("meta", {}) if blk0 else {})
    meta = {
        "dataDate": d1,
        "totalMarketCap": m1.get("totalMarketCap", 0),
        "prevTotalMarketCap": m0.get("totalMarketCap", 0),
        "totalShares": m1.get("totalShares", 0),
        "prevTotalShares": m0.get("totalShares", 0),
    }
    return {"holdings": holdings, "meta": meta}


def build_prev_week_snap(etfs, dates_prev, dates_prev2):
    """共識升溫/退潮基準：上週(vs 上上週)的各 ETF 週加碼 → 合成 snapshot 形狀。"""
    out = {}
    for etf, _n in etfs:
        d0 = etf_latest_in(dates_prev, etf)
        dm = etf_latest_in(dates_prev2, etf) if dates_prev2 else None
        if not d0:
            continue
        syn = build_week_diff(etf, d0, dm)
        if syn:
            out[etf] = {"holdings": syn["holdings"]}
    return out or None


def tw_only(syn):
    """海外 ETF 的合成資料只留台股部位（代號無市場後綴）。"""
    if not syn:
        return None
    hs = [h for h in syn["holdings"] if " " not in str(h["code"])]
    return {"holdings": hs, "meta": syn["meta"]} if hs else None


# ---------- 產生單一群組週報 ----------

def build_weekly(group, cur_dates, prev_dates, prev2_dates):
    g = WEEKLY_GROUPS[group]
    etf_data, updated = {}, []
    report_date = None
    for etf, _n in g["etfs"]:
        d1 = etf_latest_in(cur_dates, etf)
        if not d1:
            continue
        d0 = etf_latest_in(prev_dates, etf)
        syn = build_week_diff(etf, d1, d0)
        if not syn:
            continue
        etf_data[etf] = syn
        updated.append(etf)
        report_date = max(report_date or d1, d1)

    contributors = []
    for etf, _n in g["contributors_from"]:
        d1 = etf_latest_in(cur_dates, etf)
        if not d1:
            continue
        d0 = etf_latest_in(prev_dates, etf)
        syn = tw_only(build_week_diff(etf, d1, d0))
        if syn:
            etf_data[etf] = syn
            contributors.append(etf)

    if not updated:
        return None, None, 0

    prev_snap = build_prev_week_snap(g["etfs"], prev_dates, prev2_dates)
    rng = f"{cur_dates[0][5:].replace('-', '/')}~{report_date[5:].replace('-', '/')}"
    title = g["title"].format(rng=rng)
    msg, cnt = render_digest(report_date, etf_data, updated, prev_snap,
                             total_tracked=len(g["etfs"]),
                             title_tmpl=title, subhead_tmpl=g["subhead"],
                             contributors=contributors)
    if msg:
        msg = _weeklyize(msg)
        if g.get("redemption_rank"):
            rank = redemption.ranking(report_date, list(ALL_ETF_NAMES),
                                      load_snapshot_index(), read_snap)
            lines = redemption.ranking_lines(rank, ALL_ETF_NAMES)
            if lines:
                msg = msg.rstrip() + "\n\n" + "\n".join(lines)
    return report_date, msg, cnt


# ---------- 單檔 ETF 週報（格式比照每日單檔通知）----------

ALL_ETF_NAMES = dict(TW_ETFS) | dict(OVERSEAS_ETFS)
SECTION_CAP = 15   # 每區塊最多列 N 檔，其餘收合（防超過 Telegram 4096 字上限）


def _section(lines, title, items, fmt):
    if not items:
        return
    lines.append(title)
    for h in items[:SECTION_CAP]:
        lines.append(fmt(h))
    if len(items) > SECTION_CAP:
        lines.append(f"  …及其他 {len(items) - SECTION_CAP} 檔")


def build_etf_weekly_block(etf, syn, d1, d0):
    """單檔 ETF 的週持股異動「區塊」（不含報告抬頭，供合併訊息使用）。

    本週無任何異動回傳 None。
    2026-09-16 改版前這裡產生的是「一檔一則 Telegram」，週五連同個股通知、日報、
    彙總週報一次會送出約 30 則，踩到 Telegram 洪水保護、也把聊天室洗版。
    現在同組別的各檔合併成一則（過長由 notify._split_message 自動分段）。
    """
    hs = syn["holdings"]
    added     = [h for h in hs if h["prevShares"] == 0 and h["shares"] > 0]
    removed   = [h for h in hs if h["shares"] == 0 and h["prevShares"] > 0]
    m = syn["meta"]
    m["flowBaseline"] = flow_baseline(hs)   # 週內「依比例 vs ⭐主動」標示（etf_core）
    # 張數會被股價誤導（低價股張數大但金額小），明細一律依異動金額絕對值由大到小排序
    increased = sort_by_amount([h for h in hs if h["shares"] > 0 and h["diffShares"] > 0 and h["prevShares"] > 0], m)
    decreased = sort_by_amount([h for h in hs if h["shares"] > 0 and h["diffShares"] < 0], m)
    if not (added or removed or increased or decreased):
        return None

    name = ALL_ETF_NAMES.get(etf, "")
    mcap = m.get("totalMarketCap") or 0
    lines = [
        f"📊 {etf} {name}　（{d1[5:].replace('-', '/')} vs {d0[5:].replace('-', '/')}）"
        + (f"　規模 {mcap:,.1f}億" if mcap else ""),
        f"📦 持股 {len([h for h in hs if h['shares'] > 0])} 檔　"
        f"🔴 加碼 {len(increased)}　🟢 減碼 {len(decreased)}　"
        f"🟣 新增 {len(added)}　🟠 出清 {len(removed)}",
    ]
    ts, pts = m.get("totalShares", 0), m.get("prevTotalShares", 0)
    if ts and pts:
        chg = (ts - pts) / pts * 100
        if abs(chg) >= 1:
            lines.append(f"⚙️ 基金規模：{'申購' if chg > 0 else '贖回'}約 {abs(chg):.0f}%（持股增減部分為被動）")

    def _line(kind):
        return lambda h: f"  • {h['code']} {h['name']}　{change_text(h, m, kind)}"

    _section(lines, "✨ 本週新增持股：", sort_by_amount(added, m), _line("added"))
    _section(lines, "🚫 本週出清持股：", sort_by_amount(removed, m), _line("removed"))
    _section(lines, "🔴 加碼明細：", increased, _line("up"))
    _section(lines, "🟢 減碼明細：", decreased, _line("down"))
    return "\n".join(lines)


PER_ETF_GROUPS = {
    "tw":       {"etfs": TW_ETFS,       "label": "台股"},
    "overseas": {"etfs": OVERSEAS_ETFS, "label": "海外/混合"},
}
_SEP = "\n" + "─" * 22 + "\n"


def build_group_per_etf_msg(group, cur_dates, prev_dates, today=None, week_end=False, exclude=()):
    """把同組別各檔 ETF 的週異動合併成一則訊息。

    回傳 (text, included, skipped)：
      included 本次納入的 ETF 代號（不論有無異動，之後不再重複考慮）
      skipped  week_end（今天是本週最後交易日）時，今天尚未更新、要等後續輪次補送的代號
    全部都無異動時 text 為 None。exclude 內的 ETF 略過（前幾輪已送過）。
    """
    g = PER_ETF_GROUPS[group]
    blocks, included, skipped = [], [], []
    for etf, _n in g["etfs"]:
        if etf in exclude:
            continue
        d1 = etf_latest_in(cur_dates, etf)
        if not d1:
            continue
        if week_end and today is not None and d1 != today.isoformat():
            skipped.append(etf)          # 本週最後交易日，但這檔今天尚未更新
            continue
        d0 = etf_latest_in(prev_dates, etf)
        included.append(etf)
        if not d0:
            continue                     # 新納入、無上週基準
        syn = build_week_diff(etf, d1, d0)
        if not syn:
            continue
        block = build_etf_weekly_block(etf, syn, d1, d0)
        if block:
            blocks.append((syn["meta"].get("totalMarketCap") or 0, etf, block))
    if not blocks:
        return None, included, skipped

    # 依本週最後揭露日的基金規模（億）由大到小；同規模以代號排序，確保每次輸出一致
    blocks.sort(key=lambda x: (-x[0], x[1]))

    rng = f"{cur_dates[0][5:].replace('-', '/')}~{cur_dates[-1][5:].replace('-', '/')}"
    head = [
        "報告來源: 854-Woody (狼群專用未經同意請勿轉傳，若數據有誤請通知我)",
        "",
        f"📆 各檔 ETF 本週持股變化（{g['label']}）　{rng}"
        + ("　※補送（前一輪尚未更新的部分）" if exclude else ""),
        "🗓 比較基準：本週 vs 上週各檔最後揭露日",
        f"📈 本則含 {len(blocks)} 檔有異動（依 ETF 規模由大到小）",
    ]
    if skipped:
        head.append(f"⏳ 尚未更新，待後續輪次補送：{'、'.join(skipped)}")
    return "\n".join(head) + _SEP + _SEP.join(b for _, _, b in blocks), included, skipped


def _legacy_done(marker, group, cur_week):
    """相容 2026-09-16 合併前的舊 marker。

    舊格式是 per_etf = {ETF: 已發送的ISO週}（逐檔一則）；新格式是
    per_etf_{group} = {week, done, sent, total}。若不處理，換新程式後第一次遇到
    「上週已用舊格式發過」的那一週，會因為找不到新鍵而把整組週報再發一次。
    """
    legacy = marker.get("per_etf") or {}
    codes = {e for e, _ in PER_ETF_GROUPS[group]["etfs"]}
    return [e for e, w in legacy.items() if w == cur_week and e in codes]


def run_per_etf(cur_dates, prev_dates, marker, cur_week, today, week_end):
    """各組別各發一則合併後的單檔週報（過長自動分段）。

    marker[f"per_etf_{group}"] = {"week": ISO週, "sent": 已送出的段數, "total": 總段數}
    分段層級續傳：某一段送失敗時，下一輪只補送沒送成功的段，不會重覆前面的段。
    （合併前是逐檔 marker，本來就有續傳能力，改成合併後要保留同等可靠度。）
    """
    from notify import _split_message
    for group in PER_ETF_GROUPS:
        key = f"per_etf_{group}"
        st = marker.get(key) or {}
        if st.get("week") != cur_week:           # 換週，狀態重來
            st = {"week": cur_week, "done": _legacy_done(marker, group, cur_week),
                  "sent": 0, "total": 0}
        done = list(st.get("done", []))

        msg, included, skipped = build_group_per_etf_msg(
            group, cur_dates, prev_dates, today, week_end, exclude=set(done))
        if msg is None:
            if included:                          # 這批都沒異動，記下來不再考慮
                st["done"] = done + included
                st["sent"], st["total"] = 0, 0
                marker[key] = st
                save_marker(marker)
                log.info(f"[per-etf {group}] 本批 {len(included)} 檔無持股異動，不發送。")
            elif skipped:
                log.info(f"[per-etf {group}] 尚有 {len(skipped)} 檔當日未更新，等下一輪。")
            continue

        # 預留分段標籤「（i/n）」的長度：若切到剛好 3,900 字再加標籤，send_telegram 會把它
        # 再切一次，多出只有一行的碎片（2026-09-27 W39 補發時實際發生，10 則裡有 2 則是單行碎片）
        parts = _split_message(msg, limit=3900 - 20)
        total = len(parts)
        # 只有「同一批訊息」才能續傳；段數對不上就整則重送，避免接到錯的位置
        start = st["sent"] if (st.get("total") == total and st.get("sent", 0) < total) else 0
        ok_upto = start
        for i in range(start, total):
            body = parts[i] if total == 1 else f"（{i+1}/{total}）\n{parts[i]}"
            if not send_telegram(body):
                log.warning(f"[per-etf {group}] 第 {i+1}/{total} 段發送失敗，下輪自該段續送。")
                st["sent"], st["total"] = ok_upto, total
                marker[key] = st
                save_marker(marker)
                break
            ok_upto = i + 1
            st["sent"], st["total"] = ok_upto, total
            marker[key] = st
            save_marker(marker)
        if ok_upto >= total:
            # 整則送完才把這批記入 done，並清掉分段狀態讓下一批（補送）從頭開始
            st["done"] = done + included
            st["sent"], st["total"] = 0, 0
            marker[key] = st
            save_marker(marker)
            log.info(f"[per-etf {group}] 已發送 {total} 則，涵蓋 {len(included)} 檔"
                     + (f"；另 {len(skipped)} 檔當日未更新，待後續輪次補送。" if skipped else "。"))


# 把日報措辭轉為週報語意（render_digest 為日報用語，此處統一轉換）
_WORD_MAP = [
    ("今日總結", "本週總結"),
    ("今天淨買超最多", "本週淨買超最多"),
    ("今天淨賣超最多", "本週淨賣超最多"),
    ("今日觀察", "本週觀察"),
    ("佔今日買超", "佔本週買超"),
    ("今日全部買超金額", "本週全部買超金額"),
    ("前一日多家共識買", "上週多家共識買"),
    ("今日無人續加碼", "本週無人續加碼"),
    ("今日無人續買", "本週無人續買"),
    ("與前一交易日比較", "與上週比較"),
]


def _weeklyize(msg):
    for a, b in _WORD_MAP:
        msg = msg.replace(a, b)
    return msg


# ---------- marker ----------

def load_marker():
    if os.path.exists(MARKER_FILE):
        try:
            return json.loads(open(MARKER_FILE, encoding="utf-8").read())
        except Exception:
            pass
    return {}


def save_marker(m):
    with open(MARKER_FILE, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False)


# ---------- 模式 ----------

def _week_buckets(ref_day):
    all_dates = load_snapshot_index()
    buckets = dates_by_week(all_dates)
    cur = week_id(ref_day)
    weeks = sorted(buckets.keys())
    def prev_of(w, n=1):
        i = weeks.index(w) if w in weeks else None
        if i is None or i - n < 0:
            return []
        return buckets[weeks[i - n]]
    cur_dates = [d for d in buckets.get(cur, []) if d <= ref_day.isoformat()]
    return cur, cur_dates, prev_of(cur, 1), prev_of(cur, 2)


def is_week_last_trading_day(d):
    """d 是交易日，且下一個交易日已落在下一個 ISO 週 → d 是本週最後一個交易日。
    通常是週五；週五休市時是週四（例：W39 最後交易日是 2026-09-24，因 9/25 中秋）。"""
    return is_trading_day(d) and week_id(next_trading_day(d)) != week_id(d)


def target_week(today):
    """決定這次要報哪一週，回傳 (ref_day, week_end)。

    week_end=True ：今天就是本週最後一個交易日 → 報本週；需今日 snapshot 已就緒，
                    單檔週報只納入今天已更新的 ETF（其餘由後續輪次補送）。
    week_end=False：報「最近一個已結束的週」，僅在該週漏發時補發（marker 已發則跳過）。
    """
    if is_week_last_trading_day(today):
        return today, True
    ltd = last_trading_day(today)             # 今天是交易日時就是今天
    if ltd < today and is_week_last_trading_day(ltd):
        return ltd, False                      # 週末／休市日：剛結束的那一週
    return ltd - timedelta(days=ltd.weekday() + 1), False   # 上週日 → 上一週


def run_scheduled(today=None, catchup=False):
    if today is None:
        today = datetime.now(timezone(timedelta(hours=8))).date()
    if not catchup and not is_trading_day(today):
        log.info(f"{today} 非交易日，週報不執行（手動補發請用 --catchup）。")
        return
    ref_day, week_end = target_week(today)
    need_today_snapshot = week_end

    cur, cur_dates, prev_dates, prev2_dates = _week_buckets(ref_day)
    if not cur_dates or not prev_dates:
        log.info(f"目標週 {cur} 或前一週無 snapshot，週報跳過。")
        return
    if need_today_snapshot and cur_dates[-1] != today.isoformat():
        log.info("今天是本週最後交易日，但今日 snapshot 尚未產生，待下一輪。")
        return
    log.info(f"週報目標：{cur}（{cur_dates[0]} ~ {cur_dates[-1]}），"
             f"{'本週收尾' if week_end else '補發已結束的週（已發過則跳過）'}")

    marker = load_marker()
    for group, g in WEEKLY_GROUPS.items():
        if marker.get(group) == cur:
            log.info(f"[{group}] 本週（{cur}）週報已發送，跳過。")
            continue
        report_date, msg, cnt = build_weekly(group, cur_dates, prev_dates, prev2_dates)
        if not msg or cnt < g["min_etfs"]:
            log.info(f"[{group}] 資料不足（{cnt} 檔 < {g['min_etfs']}），跳過。")
            continue
        save_digest(report_date, msg, path=g["digests_file"])
        link = site_link(tab="digest", dtype=("tw_weekly" if group == "tw" else "ov_weekly"),
                         ddate=report_date, prefix="")
        if send_telegram(msg + "\n\n" + link):
            marker[group] = cur
            save_marker(marker)
            log.info(f"[{group}] 週報已發送（{cur}，{cnt} 檔）。")
        else:
            log.warning(f"[{group}] 週報發送失敗，marker 未寫（下輪重試）。")

    # 單檔 ETF 週報（每檔一則；台股組彙總報告達門檻後才開始發，避免資料未齊）
    if marker.get("tw") == cur:
        run_per_etf(cur_dates, prev_dates, marker, cur, today, week_end)


def run_preview():
    today = datetime.now(timezone(timedelta(hours=8))).date()
    cur, cur_dates, prev_dates, prev2_dates = _week_buckets(today)
    for group in WEEKLY_GROUPS:
        report_date, msg, cnt = build_weekly(group, cur_dates, prev_dates, prev2_dates)
        out = f"_weekly_{group}.txt"
        open(out, "w", encoding="utf-8").write(msg or "(無資料)")
        log.info(f"[{group}] preview → {out}（{cnt} 檔，報告日 {report_date}）")
    # 合併後的單檔週報（每組一則，過長才分段）
    from notify import _split_message
    for group in PER_ETF_GROUPS:
        msg, included, skipped = build_group_per_etf_msg(group, cur_dates, prev_dates)
        out = f"_weekly_per_etf_{group}.txt"
        open(out, "w", encoding="utf-8").write(msg or "(本週無異動)")
        n = len(_split_message(msg)) if msg else 0
        log.info(f"[per-etf {group}] preview → {out}（涵蓋 {len(included)} 檔，"
                 f"{len(msg) if msg else 0} 字，實際會送 {n} 則）")


def run_backfill():
    all_dates = load_snapshot_index()
    buckets = dates_by_week(all_dates)
    weeks = sorted(buckets.keys())
    for i, w in enumerate(weeks):
        if i == 0:
            continue   # 第一週無上週基準
        cur_dates = buckets[w]
        prev_dates = buckets[weeks[i - 1]]
        prev2_dates = buckets[weeks[i - 2]] if i >= 2 else []
        for group, g in WEEKLY_GROUPS.items():
            report_date, msg, cnt = build_weekly(group, cur_dates, prev_dates, prev2_dates)
            if msg and cnt >= 1:
                save_digest(report_date, msg, path=g["digests_file"])
        print(f"{w}: 回填完成（{cur_dates[0]} ~ {cur_dates[-1]}）")


if __name__ == "__main__":
    if "--backfill" in sys.argv:
        run_backfill()
    elif "--preview" in sys.argv:
        run_preview()
    elif "--catchup" in sys.argv:
        run_scheduled(catchup=True)
    else:
        run_scheduled()
