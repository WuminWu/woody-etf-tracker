# -*- coding: utf-8 -*-
"""
trust_flow.py — 某幾檔個股「一段期間」的投信買賣超拆解：主動 ETF／被動 ETF／殘留（≈ 一般共同基金）。

和另外兩支的分工：
  non_active_flow.py  某一天、全市場，找殘留大的個股
  holder_flow.py      個股的主動 ETF 持股逐日變化（skill etf-holder-flow）
  trust_flow.py       個股的投信全體拆解 ＋ 賣方成本與判讀（本檔）

用法：
    python trust_flow.py 2308                           # 近 30 天
    python trust_flow.py 2308 6531 --since 2m           # 多檔；d=天 w=週 m=月(30天)
    python trust_flow.py 2308 --since 12/1 --until 12/15
    python trust_flow.py 2308 --since 11/1 --no-daily   # 只看週小計與 ETF 明細

算法與限制：
  殘留 = 投信買賣超（institutional/）− 主動 ETF 淨異動（snapshots/）− 被動 ETF 淨異動（passive_snapshots/）
  * 只讀本機存檔，不連網。被動持股要前後兩個交易日都有存檔才比得出來；缺的日子在「被動」欄標 *，缺的量落在殘留。
  * 0050、0056、006208 整份清單等比例變動視為實物申購，不計入；但同一天比例明顯不同的個股（剔除、換股）仍計入
    （non_active_flow.py 是整檔 ETF 一起排除，這裡逐檔判斷）。
  * 成本是平均成本法＋當日收盤價估的；第一份快照就已持有的部位用當天收盤價代替（標 ~）。
  * 海外型（t1）主動 ETF 的持股日晚一天，持有台股時異動可能落在隔天。
  * 判讀欄的「停損?／換股?／贖回?」是啟發式規則（見 tags()），不是事實。
"""
import argparse
import glob
import os
import sys
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, ".claude", "skills", "etf-holder-flow", "scripts"))

from holder_flow import resolve_date                      # 日期參數寫法和 holder_flow 一致
from non_active_flow import INKIND_DEFAULT, jload, say
import passive_holdings as ph
import stock_splits as ss


def dated(folder):
    """[(YYYY-MM-DD, path)]，由舊到新。"""
    return sorted((os.path.basename(p)[:-5], p) for p in glob.glob(os.path.join(ROOT, folder, "20??-??-??.json")))


def zh(shares):
    """股 → 帶正負號的張。"""
    return f"{round(shares / 1000):+,}"


def load_inst(codes):
    """{代號: {日期: {name, close, foreign, trust, ...}}}"""
    out = {c: {} for c in codes}
    for d, p in dated("institutional"):
        st = jload(p)["stocks"]
        for r in st["rows"]:
            if r[0] in out:
                out[r[0]][d] = dict(zip(st["fields"], r))
    return {c: ss.adjust_rows(c, v) for c, v in out.items()}     # 分割前的股數、股價換算成分割後


# ---------------- 主動 ETF ----------------
def index_snaps(snaps):
    """snaps: [(日期, snapshot)] 由舊到新 → (rows {etf: [(日, 單位, 檔數, {代號: 持股列})]}, 出現過的代號 {etf: set})。
    一次要拆很多檔股票時（stock_pages.py）只需要整理一次。"""
    rows, seen = {}, {}
    for d, snap in snaps:
        for etf, v in snap.items():
            hs = v.get("holdings")
            if not hs:
                continue
            held = {}
            for x in hs:
                held.setdefault(x["code"], x)
            rows.setdefault(etf, []).append((d, v.get("meta", {}).get("totalShares"), len(hs), held))
            seen.setdefault(etf, set()).update(held)
    return rows, seen


def active_from_index(code, index, close):
    """回傳 (daily {日期: {etf: Δ股}}, state {etf: {trades: [(日, Δ, 價, 成本, 是否含推定成本)], meta: {日: (單位, 檔數, 股, 成本)}}})"""
    daily, state = {}, {}
    rows, seen = index
    for etf, snaps in rows.items():
        if code not in seen[etf]:                        # 從來沒買過的 ETF 沒有東西可算
            continue
        st = None
        for d, units, nhold, held in snaps:
            h = held.get(code)
            f = ss.factor(code, d)                       # close 已在 load_inst 換算過
            n = h["shares"] * f if h else 0
            px = close.get(d) or ((h or {}).get("price") or 0) / f
            if st is None:
                was = (h.get("prevShares") or 0) * f if h else 0
                st = state[etf] = dict(sh=was, cost=px if was else 0, seeded=bool(was), trades=[], meta={})
            delta = n - st["sh"]
            if delta and ss.is_dust(code, delta, n):          # 配股率四捨五入的零頭
                st["sh"], delta = n, 0
            if delta:
                if delta > 0:
                    st["cost"] = (st["cost"] * st["sh"] + px * delta) / n
                st["trades"].append((d, delta, px, st["cost"], st["seeded"]))
                daily.setdefault(d, {})[etf] = delta
                st["sh"] = n
                if not n:
                    st["cost"], st["seeded"] = 0, False
            st["meta"][d] = (units, nhold, n, st["cost"])
    return daily, state


def active_history(code, snaps, close):
    """單一股票版（命令列用）。"""
    return active_from_index(code, index_snaps(snaps), close)


def tags(s):
    """清倉／新建倉／加碼／減碼，加上賣方的啟發式判讀。"""
    out = []
    if s["start"] and not s["end"]:
        out.append("清倉")
    elif s["end"] and not s["start"]:
        out.append("新建倉")
    elif s["end"] != s["start"]:
        out.append("加碼" if s["end"] > s["start"] else "減碼")
    if s["window"]:
        _, _, u0, u1, n0, n1 = s["window"]
        pl = s["sell_px"] / s["sell_cost"] - 1 if s["sell_cost"] else 0
        if u0 and u1 and u1 / u0 - 1 <= -0.10:
            out.append("贖回?")
        if n0 - n1 >= 4:                                              # 持股檔數明顯變少 = 整批換股
            out.append("換股?")
        elif pl <= -0.15 and s["sold"] >= 0.5 * (s["start"] + s["bought"]):   # 虧 15% 以上又砍一半
            out.append("停損?")
    return out


def summarize(st, since, until):
    """單一 ETF 在 since~until 的彙總；期間內沒持有也沒交易回 None。"""
    days = sorted(d for d in st["meta"] if d <= until)
    if not days:
        return None
    rng = [t for t in st["trades"] if since <= t[0] <= until]
    before = [d for d in days if d < since]
    if before:
        start = st["meta"][before[-1]][2]
    else:
        start = st["meta"][days[0]][2] - sum(t[1] for t in rng if t[0] == days[0])
    end, cost = st["meta"][days[-1]][2], st["meta"][days[-1]][3]
    if not (start or end or rng):
        return None
    sells = [t for t in rng if t[1] < 0]
    buys = [t for t in rng if t[1] > 0]

    def avg(ts, i):
        q = sum(abs(t[1]) for t in ts)
        return sum(abs(t[1]) * t[i] for t in ts) / q if q else 0

    s = dict(start=start, end=end, cost=cost, sold=-sum(t[1] for t in sells), bought=sum(t[1] for t in buys),
             sell_px=avg(sells, 2), sell_cost=avg(sells, 3), buy_px=avg(buys, 2),
             seeded=any(t[4] for t in sells), held_seeded=st["seeded"], window=None)
    if sells:                                   # 賣出視窗：首賣前一份快照 → 最後一次賣出日
        pre = [d for d in days if d < sells[0][0]]
        d0, d1 = (pre[-1] if pre else days[0]), sells[-1][0]
        (u0, n0, *_), (u1, n1, *_) = st["meta"][d0], st["meta"][d1]
        s["window"] = (d0, d1, u0, u1, n0, n1)
    s["tags"] = tags(s)
    return s


# ---------------- 被動 ETF ----------------
def index_passive(files, prev, inkind):
    """files: {日期: passive_snapshots 內容}；prev: {日期: 前一交易日}。
    → [(日, etf, 今天持股, 前一日持股或 None, 視為實物申購的代號)]，股數已換算配股／分割。"""
    out = []
    for d in sorted(files):
        old_etfs = (files.get(prev.get(d)) or {}).get("etfs") or {}
        for etf, v in files[d]["etfs"].items():
            now = {h["code"]: h["shares"] * ss.factor(h["code"], d) for h in v["holdings"]}
            if etf not in old_etfs:
                out.append((d, etf, now, None, set()))
                continue
            was = {h["code"]: h["shares"] * ss.factor(h["code"], prev[d]) for h in old_etfs[etf]["holdings"]}
            u, u0 = ph.basket_units(v), ph.basket_units(old_etfs[etf])
            out.append((d, etf, now, was, ph.inkind_codes(now, was, u, u0) if etf in inkind else set()))
    return out


def passive_from_index(code, index):
    """回傳 (daily {日: {etf: Δ股}}, covered {日: 可比對的 etf}, holders {etf: 最新股數}, 被視為實物申購的 [(日, etf, Δ)])"""
    daily, covered, holders, skipped = {}, {}, {}, []
    for d, etf, now, was, inkind_set in index:
        holders[etf] = now.get(code, 0)
        if was is None:
            continue
        covered.setdefault(d, set()).add(etf)
        delta = now.get(code, 0) - was.get(code, 0)
        if not delta or ss.is_dust(code, delta, now.get(code, 0)):
            continue
        if code in inkind_set:
            skipped.append((d, etf, delta))
            continue
        daily.setdefault(d, {})[etf] = delta
    return daily, covered, holders, skipped


def passive_history(code, files, prev, inkind):
    """單一股票版（命令列用）。"""
    return passive_from_index(code, index_passive(files, prev, inkind))


def rebalance_doc():
    path = os.path.join(ROOT, "passive_rebalances.json")
    return jload(path) if os.path.exists(path) else {}


def rebalance_notes(code, since, doc=None):
    """passive_rebalances.json 裡提到這檔的官方公告與持股偵測。一次查很多檔時把 doc 傳進來，免得重讀。"""
    doc = rebalance_doc() if doc is None else doc
    floor = (date.fromisoformat(since) - timedelta(days=30)).isoformat()

    def has(lst):
        return any((x.get("code") if isinstance(x, dict) else x) == code for x in lst or [])

    out = []
    for r in doc.get("official", []):
        kind = "納入" if has(r.get("inclusions")) else "剔除" if has(r.get("exclusions")) else None
        if kind and r.get("published", "") >= floor:
            tr = r.get("transition") or []
            steps = "，分批 " + "、".join(str(x)[5:] for x in tr) if tr else ""
            out.append(f"公告 {r['published']} {'/'.join(r['etfs'])} {kind}（生效 {r.get('effective')}{steps}）")
    for r in doc.get("detected", []):
        kind = "新納入" if has(r.get("added")) else "出清" if has(r.get("removed")) else None
        if kind and r.get("date", "") >= since:
            out.append(f"持股偵測 {r['date']} {r['etf']} {kind}（{r.get('kind')}）")
    return out


# ---------------- 每日拆解 ----------------
def closes(rows):
    """{日: 收盤}。沒有成交的日子沿用前一天。"""
    out, last = {}, 0
    for d in sorted(rows):
        out[d] = last = float(rows[d]["close"] or 0) or last
    return out


# ---------------- 輸出 ----------------
def total_line(label, w):
    def s(k):
        return sum(x[k] for x in w)

    base = w[0]["c"] / (1 + w[0]["chg"] / 100)
    amt = sum(x["t"] * x["c"] for x in w) / 1e8
    star = "*" if any(x["miss"] for x in w) else ""
    return (f"{label} | {w[-1]['c']:g} | {(w[-1]['c'] / base - 1) * 100:+.1f}% | {zh(s('t'))} / {amt:+.1f}億 | "
            f"{zh(s('a'))} | {zh(s('p'))}{star} | {zh(s('r'))} | {zh(s('f'))}")


def report(code, rows, snaps, pfiles, prev, names, since, until, daily_table, inkind):
    sel_days = [d for d in rows if since <= d <= until]
    if not sel_days:
        say(f"\n===== {code}：institutional/ 在 {since}~{until} 沒有這檔的資料 =====")
        return
    days = sorted(rows)
    close = closes(rows)
    act, state = active_history(code, snaps, close)
    pas, covered, holders, skipped = passive_history(code, pfiles, prev, inkind)
    relevant = {e for e, sh in holders.items() if sh} | {e for v in pas.values() for e in v}

    recs, prevc = [], None
    for d in days:
        c = close[d]
        chg = (c / prevc - 1) * 100 if prevc else 0
        prevc = c
        if not since <= d <= until:
            continue
        t, a, p = rows[d]["trust"], sum(act.get(d, {}).values()), sum(pas.get(d, {}).values())
        recs.append(dict(d=d, c=c, chg=chg, t=t, a=a, p=p, r=t - a - p, f=rows[d]["foreign"],
                         miss=bool(relevant - covered.get(d, set()))))

    name = rows[sel_days[-1]]["name"]
    say(f"\n===== {code} {name}　{recs[0]['d']} ~ {recs[-1]['d']}（單位：張；金額＝股數×收盤價）=====")
    for note in ss.notes(code, rows, min(d for d, _ in snaps), until):
        say(note)

    head = "收盤 | 漲跌 | 投信 | 主動ETF | 被動ETF | 殘留 | 外資"
    say("\n## 週小計\n週 | " + head)
    weeks = {}
    for x in recs:
        weeks.setdefault(date.fromisoformat(x["d"]).isocalendar()[:2], []).append(x)
    for w in weeks.values():
        say(total_line(f"{w[0]['d'][5:]}~{w[-1]['d'][5:]}", w))
    say(total_line("合計", recs))

    if daily_table:
        say("\n## 每日\n日期 | " + head + " | 主動 ETF 最大異動")
        for x in recs:
            top = sorted(act.get(x["d"], {}).items(), key=lambda kv: -abs(kv[1]))[:3]
            say(f"{x['d'][5:]} | {x['c']:g} | {x['chg']:+.1f}% | {zh(x['t'])} | {zh(x['a'])} | "
                f"{zh(x['p'])}{'*' if x['miss'] else ''} | {zh(x['r'])} | {zh(x['f'])} | "
                + "、".join(f"{e} {zh(v)}" for e, v in top if round(v / 1000)))

    summ = {e: s for e, st in state.items() if (s := summarize(st, since, until))}
    moved = sorted((kv for kv in summ.items() if kv[1]["sold"] >= 500 or kv[1]["bought"] >= 500),
                   key=lambda kv: kv[1]["end"] - kv[1]["start"])
    say("\n## 主動 ETF 期間異動（淨賣在前）\nETF | 期初→期末 | 賣出 賣均價/估成本 | 買進 買均價 | 判讀")
    for e, s in moved:
        sell = "-"
        if s["sold"]:
            pl = s["sell_px"] / s["sell_cost"] - 1 if s["sell_cost"] else 0
            sell = (f"{round(s['sold'] / 1000):,} {s['sell_px']:.0f}/{s['sell_cost']:.0f}"
                    f"{'~' if s['seeded'] else ''}（{pl * 100:+.0f}%）")
        buy = f"{round(s['bought'] / 1000):,} {s['buy_px']:.0f}" if s["bought"] else "-"
        say(f"{e} {names.get(e, '')} | {round(s['start'] / 1000):,}→{round(s['end'] / 1000):,} | {sell} | {buy} | "
            f"{'、'.join(s['tags'])}")
    if not moved:
        say("（期間內沒有主動 ETF 交易）")

    hold = sorted(((e, s) for e, s in summ.items() if s["end"] >= 500), key=lambda kv: -kv[1]["end"])
    total = sum(s["end"] for _, s in hold)
    px = recs[-1]["c"]
    say(f"\n## 期末主動 ETF 持有：{len(hold)} 檔、{round(total / 1000):,} 張\nETF | 張 | 占比 | 估成本 | 帳面")
    for e, s in hold[:8]:
        say(f"{e} {names.get(e, '')} | {round(s['end'] / 1000):,} | {s['end'] / total * 100:.0f}% | "
            f"{s['cost']:.0f}{'~' if s['held_seeded'] else ''} | {(px / s['cost'] - 1) * 100 if s['cost'] else 0:+.0f}%")
    if hold[8:]:
        say(f"其餘 {len(hold) - 8} 檔 | {round(sum(s['end'] for _, s in hold[8:]) / 1000):,}")

    say("\n## 被動 ETF")
    top = sorted(((e, sh) for e, sh in holders.items() if sh >= 500), key=lambda kv: -kv[1])
    say("最新持有：" + ("、".join(f"{e} {round(sh / 1000):,}" for e, sh in top) + " 張" if top else "無（只含存檔的 15 檔）"))
    for n in rebalance_notes(code, since):
        say("  " + n)
    for d, e, x in skipped:
        if since <= d <= until:
            say(f"  {d} {e} {zh(x)} 張：整份清單等比例變動，視為實物申購、未計入")

    notes = []
    lack = sorted(set().union(*(relevant - covered.get(x["d"], set()) for x in recs))) if recs else []
    if lack:
        first = min((x["d"] for x in recs if not x["miss"]), default=None)
        who = "、".join(f"{e}（最新 {holders.get(e, 0) / 1000:,.0f} 張）" for e in lack)
        notes.append(f"* 缺前後日存檔：{who}，缺的量落在殘留" + (f"（{first} 起才有完整日子）" if first else ""))
    latest = max((d for d, _ in snaps), default=until)
    stale = sorted(e for e, s in summ.items() if s["end"] and max(state[e]["meta"]) < latest)
    if stale:
        notes.append(f"主動 ETF 沒更新到 {latest}：{', '.join(stale)}")
    for n in notes:
        say("\n" + n)


def main():
    ap = argparse.ArgumentParser(description="個股投信買賣超拆解：主動 ETF／被動 ETF／殘留")
    ap.add_argument("codes", nargs="+", help="股票代號，可多檔")
    ap.add_argument("--since", default="30d", help="30d/4w/2m 或 11/1 或 2026-11-01（預設 30d）")
    ap.add_argument("--until", help="結束日，省略＝最新")
    ap.add_argument("--no-daily", action="store_true", help="不印每日表")
    ap.add_argument("--inkind", default=INKIND_DEFAULT, help="視為可能實物申購的 ETF（逗號分隔，空字串＝都計入）")
    a = ap.parse_args()

    inst_files, snap_files = dated("institutional"), dated("snapshots")
    ref = min(inst_files[-1][0], snap_files[-1][0])      # 兩邊都有資料的最新日
    since = resolve_date(a.since, ref)
    until = resolve_date(a.until, ref) if a.until else ref
    inst = load_inst(a.codes)
    names = {e["code"]: e["name"] for e in jload(os.path.join(ROOT, "etfs.json"))}
    pfiles = {d: jload(p) for d, p in dated("passive_snapshots") if d <= until}
    tdays = [d for d, _ in inst_files]
    prev = dict(zip(tdays[1:], tdays))
    snaps = [(d, jload(p)) for d, p in snap_files if d <= until]
    for code in a.codes:
        report(code, inst[code], snaps, pfiles, prev, names, since, until, not a.no_daily,
               tuple(x for x in a.inkind.split(",") if x))


if __name__ == "__main__":
    main()
