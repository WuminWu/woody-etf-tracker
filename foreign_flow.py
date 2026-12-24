# -*- coding: utf-8 -*-
"""
foreign_flow.py — 個股「外資賣壓」與股價下跌歸因：大盤、外資、投信、自營各占多少。

和 trust_flow.py 的分工：trust_flow 拆投信（主動／被動／殘留）；本檔看外資，
回答「這段下跌跟誰比較有關」。查個股賣壓時兩支都要跑。

用法：
    python foreign_flow.py 2308                      # 近 30 天
    python foreign_flow.py 2308 6223 --since 2m      # 多檔、上市櫃皆可
    python foreign_flow.py 2308 --since 12/1 --until 12/15

資料：
  * 三大法人買賣超、收盤價：institutional/（本機）
  * 指數、外資持股比率、借券賣出餘額、融資餘額：證交所／櫃買官方 API（連網，快取 price_cache/foreign/）
    官方回傳日期對不上就當沒資料（印 -），不拿別天頂替
限制：
  * 外資是很多家的合計，看不到成本與個別部位 → 不能直接說「外資停損」，只能看賣壓型態
  * β 用期間開始前最多 120 個交易日的日報酬估；「大盤可解釋」是粗估，沒拆產業
  * 同日相關不代表因果（法人也可能是看價格跌了才賣）
  * 判讀欄是啟發式規則（見 verdict()），不是事實
"""
import argparse
import json
import os
import sys
from datetime import date

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import stock_splits as ss
import trust_flow as tf
from institutional import _get_json, _int, _roc
from non_active_flow import jload, say

CACHE = os.path.join(ROOT, "price_cache", "foreign")
BETA_DAYS = 120
TWSE = "https://www.twse.com.tw/rwd/zh/"
TPEX = "https://www.tpex.org.tw/web/stock/"
MKT = ("上市", "上櫃")
INDEX = ("加權", "櫃買")
PARTIES = (("f", "外資"), ("t", "投信"), ("de", "自營"))


# ---------------- 抓取 ----------------
def cached(name, fetch, keep=True):
    """抓到才存；keep=False（還會變的資料）一律重抓。失敗回 None。"""
    path = os.path.join(CACHE, name + ".json")
    if keep and os.path.exists(path):
        return jload(path)
    try:
        data = fetch()
    except Exception as e:                                  # 單一來源掛掉不拖垮整份報告
        say(f"⚠ 抓取失敗 {name}：{e}")
        return None
    if data and keep:
        os.makedirs(CACHE, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
    return data or None


def parse_index(rows):
    """['115/12/23', …, 指數(第 5 欄), …] → {'2026-12-23': 指數}"""
    out = {}
    for r in rows or []:
        y, m, d = str(r[0]).strip().split("/")
        out[f"{int(y) + 1911}-{m}-{d}"] = float(str(r[4]).replace(",", ""))
    return out


def fetch_index(mkt, ym):
    """ym='2026-12'。回傳的日期不是這個月就丟掉。"""
    if mkt == 0:
        j = _get_json(f"{TWSE}afterTrading/FMTQIK?date={ym[:4]}{ym[5:]}01&response=json")
        rows = j.get("data") if j.get("stat") == "OK" else None
    else:
        j = _get_json(f"{TPEX}aftertrading/daily_trading_index/st41_result.php"
                      f"?l=zh-tw&d={int(ym[:4]) - 1911}/{ym[5:]}&o=json")
        rows = (j.get("tables") or [{}])[0].get("data")
    return {d: v for d, v in parse_index(rows).items() if d.startswith(ym)}


def load_index(mkt, days):
    out = {}
    this_month = date.today().isoformat()[:7]
    for ym in sorted({d[:7] for d in days}):
        out.update(cached(f"index{mkt}_{ym}", lambda: fetch_index(mkt, ym), keep=ym < this_month) or {})
    return out


def _table(j, d):
    """櫃買：回傳日期完全相符的第一張表的資料列。"""
    t = (j.get("tables") or [{}])[0]
    return t.get("data") if j.get("date") == f"{d:%Y%m%d}" and t.get("date") == _roc(d) else None


def _twse(j, d):
    return j.get("stat") == "OK" and j.get("date") == f"{d:%Y%m%d}"


def fetch_qfii(mkt, d):
    """{代號: [外資持股股數, 持股比率%]}"""
    if mkt == 0:
        j = _get_json(f"{TWSE}fund/MI_QFIIS?date={d:%Y%m%d}&selectType=ALLBUT0999&response=json")
        rows, ci = (j.get("data") if _twse(j, d) else None), 0
    else:
        rows, ci = _table(_get_json(f"{TPEX}3insti/qfii/qfii_result.php?l=zh-tw&d={_roc(d)}&o=json"), d), 1
    return {str(r[ci]).strip(): [_int(r[5]), float(str(r[7]).rstrip("%") or 0)] for r in rows or []}


def fetch_sbl(mkt, d):
    """{代號: 借券賣出餘額股數}"""
    if mkt == 0:
        j = _get_json(f"{TWSE}marginTrading/TWT93U?date={d:%Y%m%d}&response=json")
        rows = j.get("data") if _twse(j, d) else None
    else:
        rows = _table(_get_json(f"{TPEX}margin_trading/margin_sbl/margin_sbl_result.php?l=zh-tw&d={_roc(d)}&o=json"), d)
    return {str(r[0]).strip(): _int(r[12]) for r in rows or []}


def fetch_margin(mkt, d):
    """{代號: 融資餘額張數}"""
    if mkt == 0:
        j = _get_json(f"{TWSE}marginTrading/MI_MARGN?date={d:%Y%m%d}&selectType=STOCK&response=json")
        rows = next((t["data"] for t in j.get("tables") or [] if len(t.get("data") or []) > 100), None) if _twse(j, d) else None
    else:
        rows = _table(_get_json(f"{TPEX}margin_trading/margin_balance/margin_bal_result.php?l=zh-tw&d={_roc(d)}&o=json"), d)
    return {str(r[0]).strip(): _int(r[6]) for r in rows or []}


def holding_point(mkt, code, d):
    """某日的 (外資持股股數, 持股%, 借券賣出股數, 融資張數)；缺的給 None。"""
    day = date.fromisoformat(d)
    q = (cached(f"qfii{mkt}_{d}", lambda: fetch_qfii(mkt, day)) or {}).get(code)
    s = (cached(f"sbl{mkt}_{d}", lambda: fetch_sbl(mkt, day)) or {}).get(code)
    m = (cached(f"margin{mkt}_{d}", lambda: fetch_margin(mkt, day)) or {}).get(code)
    k = ss.factor(code, d)                                   # 分割前的股數換算成分割後
    h, ratio = q or (None, None)
    return h if h is None else h * k, ratio, s if s is None else s * k, m if m is None else m * k


# ---------------- 計算 ----------------
def records(rows, idx):
    """institutional 單一個股 {日: row} → 由舊到新的每日紀錄（張；ret／mret 是對前一筆的報酬）。"""
    out, prev = [], None
    for d in sorted(rows):
        r = rows[d]
        c = float(r["close"] or 0) or (prev["c"] if prev else 0)
        if not c:
            continue
        m = idx.get(d)
        x = dict(d=d, c=c, idx=m, f=r["foreign"] / 1000, t=r["trust"] / 1000, de=r["dealer"] / 1000,
                 ret=c / prev["c"] - 1 if prev else None,
                 mret=m / prev["idx"] - 1 if prev and m and prev["idx"] else None)
        out.append(x)
        prev = x
    return out


def beta(recs):
    """(β, 樣本數)。樣本 < 20 用 1.0。"""
    xy = [(x["mret"], x["ret"]) for x in recs if x["ret"] is not None and x["mret"] is not None]
    if len(xy) < 20:
        return 1.0, len(xy)
    mx, my = sum(a for a, _ in xy) / len(xy), sum(b for _, b in xy) / len(xy)
    var = sum((a - mx) ** 2 for a, _ in xy)
    return (sum((a - mx) * (b - my) for a, b in xy) / var if var else 1.0), len(xy)


def corr(a, b):
    if len(a) < 5:
        return None
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    den = (sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)) ** 0.5
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / den if den else None


def segment(recs, b):
    stock = market = expected = 1.0
    for x in recs:
        stock *= 1 + (x["ret"] or 0)
        market *= 1 + (x["mret"] or 0)
        expected *= 1 + b * (x["mret"] or 0)
    s = dict(stock=stock - 1, market=market - 1, expected=expected - 1)
    s["excess"] = s["stock"] - s["expected"]
    for k, _ in PARTIES:
        s[k] = sum(x[k] for x in recs)
    return s


def verdict(s):
    """下跌段：大盤占比 ＋ 哪個法人在賣。最大賣方是第二大的兩倍以上才叫「主賣」。"""
    if s["stock"] >= 0:
        return "上漲／持平"
    share = max(s["expected"] / s["stock"], 0)
    market = "大盤為主" if share >= 0.7 else "個股弱勢為主" if share < 0.3 else "大盤＋個股各有份"
    sellers = sorted((s[k], name) for k, name in PARTIES if s[k] < 0)
    if not sellers:
        who = "三大法人都沒賣超"
    elif len(sellers) == 1 or sellers[0][0] <= 2 * sellers[1][0]:
        who = f"{sellers[0][1]}主賣"
    else:
        who = f"{sellers[0][1]}、{sellers[1][1]}同賣"
    if sum(s[k] for k, _ in PARTIES) >= 0 and sellers:
        who += "（但三大法人合計買超）"
    return f"{market}（β 後約占 {min(share, 1):.0%}）；{who}"


def market_compare(days, mkt, code, start, end):
    """期間外資買賣超金額：本股、整個市場、本股在同市場的賣超名次。days: [(日, institutional 內容)]"""
    amt, names, total = {}, {}, 0
    key = ("twse", "tpex")[mkt]
    for d, doc in days:
        if not start <= d <= end:
            continue
        st = doc["stocks"]
        i = {f: n for n, f in enumerate(st["fields"])}
        total += ((doc.get("summary") or {}).get(key) or {}).get("foreign", {}).get("net", 0)
        for r in st["rows"]:
            if r[i["mkt"]] == mkt and r[i["close"]]:
                amt[r[i["code"]]] = amt.get(r[i["code"]], 0) + r[i["foreign"]] * r[i["close"]]
                names[r[i["code"]]] = r[i["name"]]
    order = sorted(amt, key=amt.get)
    return dict(mine=amt.get(code, 0), total=total, rank=order.index(code) + 1 if code in order else None,
                n=len(order), top=[(c, names[c], amt[c]) for c in order[:5]])


# ---------------- 輸出 ----------------
def lots(v):
    return "-" if v is None else f"{v:,.0f}"


def pct(v):
    return f"{v * 100:+.1f}%"


def report(code, rows, days, since, until):
    sel = [d for d in rows if since <= d <= until]
    if not sel:
        say(f"\n===== {code}：institutional/ 在 {since}~{until} 沒有這檔的資料 =====")
        return
    name, mkt = rows[max(sel)]["name"], rows[max(sel)]["mkt"]
    hist = sorted(d for d in rows if d <= until)
    first = min(sel)
    hist = hist[max(hist.index(first) - BETA_DAYS - 1, 0):]
    idx = load_index(mkt, hist)
    recs = records({d: rows[d] for d in hist}, idx)
    cur = [x for x in recs if x["d"] >= since]
    before = [x for x in recs if x["d"] < since]
    b, n = beta(before[-BETA_DAYS:])

    say(f"\n===== {code} {name}（{MKT[mkt]}）　{cur[0]['d']} ~ {cur[-1]['d']}（單位：張）=====")
    for note in ss.notes(code, {d: rows[d] for d in hist}, hist[0], until):
        say(note)
    miss = [x["d"] for x in cur if x["mret"] is None and x["ret"] is not None]
    if miss:
        say(f"⚠ 缺指數：{', '.join(miss)}（這些日子大盤報酬當 0）")

    s = segment(cur, b)
    say("\n## 歸因（推測）")
    say(f"股價 {pct(s['stock'])}｜{INDEX[mkt]}指數 {pct(s['market'])}｜β={b:.2f}（期間前 {n} 日）"
        f"→ β×大盤 {pct(s['expected'])}，個股超額 {s['excess'] * 100:+.1f}pp")
    say(f"判讀：{verdict(s)}")

    both = [x for x in cur if x["ret"] is not None and x["mret"] is not None]
    ex = [x["ret"] - b * x["mret"] for x in both]
    cs = [(label, corr(ex, [x[k] for x in both])) for k, label in PARTIES]
    say("同日相關（超額報酬 vs 買賣超張）：" + "　".join(f"{label} {'-' if c is None else f'{c:+.2f}'}" for label, c in cs)
        + f"（n={len(both)}）")

    say("\n日子 | 天數 | 外資（賣超天） | 投信（賣超天） | 自營（賣超天）")
    for label, cond in (("下跌日", lambda r: r < 0), ("急跌日 ≤-4%", lambda r: r <= -0.04), ("上漲日", lambda r: r > 0)):
        g = [x for x in cur if x["ret"] is not None and cond(x["ret"])]
        say(f"{label} | {len(g)} | " + " | ".join(f"{sum(x[k] for x in g):+,.0f}（{sum(x[k] < 0 for x in g)}）" for k, _ in PARTIES))

    months = {}
    for x in cur:
        months.setdefault(x["d"][:7], []).append(x)
    if len(months) > 1:
        say("\n## 分月（主賣方會換手，別只看合計）\n月 | 股價 | 指數 | 超額 | 外資 | 投信 | 自營 | 判讀")
        for m, g in months.items():
            t = segment(g, b)
            say(f"{m} | {pct(t['stock'])} | {pct(t['market'])} | {t['excess'] * 100:+.1f}pp | "
                f"{t['f']:+,.0f} | {t['t']:+,.0f} | {t['de']:+,.0f} | {verdict(t)}")

    weeks = {}
    for x in cur:
        weeks.setdefault(date.fromisoformat(x["d"]).isocalendar()[:2], []).append(x)
    base = before[-1] if before else cur[0]
    pts = {x["d"]: holding_point(mkt, code, x["d"]) for x in [base] + [w[-1] for w in weeks.values()]}

    say("\n## 週（持股／餘額是週末日收盤後的數字）")
    say("週末日 | 收盤 | 週漲跌 | 指數 | 外資 | 投信 | 自營 | 外資持股% | 借券賣出張 | 融資張")

    def row(x, chg, mchg, flows):
        _, ratio, sbl, mg = pts[x["d"]]
        say(f"{x['d'][5:]} | {x['c']:g} | {chg} | {mchg} | {flows} | {'-' if ratio is None else f'{ratio:.2f}'} | "
            f"{lots(None if sbl is None else sbl / 1000)} | {lots(mg)}")

    row(base, "（基準）", "", "- | - | -")
    for w in weeks.values():
        t = segment(w, b)
        row(w[-1], pct(t["stock"]), pct(t["market"]), " | ".join(f"{t[k]:+,.0f}" for k, _ in PARTIES))

    (h0, r0, s0, m0), (h1, r1, s1, m1) = pts[base["d"]], pts[cur[-1]["d"]]
    say("\n## 籌碼移動")
    if h0 is not None and h1 is not None:
        say(f"外資持股 {h0 / 1000:,.0f}（{r0:.2f}%）→ {h1 / 1000:,.0f}（{r1:.2f}%），{(h1 - h0) / 1000:+,.0f} 張；"
            f"同期三大法人表外資合計 {s['f']:+,.0f} 張")
    if s0 is not None and s1 is not None:
        say(f"借券賣出餘額 {s0 / 1000:,.0f} → {s1 / 1000:,.0f}（{(s1 - s0) / 1000:+,.0f}）")
    if m0 is not None and m1 is not None:
        say(f"融資餘額 {m0:,} → {m1:,}（{m1 - m0:+,}，{(m1 / m0 - 1) * 100 if m0 else 0:+.0f}%）")

    c = market_compare(days, mkt, code, cur[0]["d"], cur[-1]["d"])
    say("\n## 全市場比較（外資買賣超金額＝股數×當日收盤）")
    share = c["mine"] / c["total"] if c["total"] else 0
    rank = f"賣超金額第 {c['rank']}／{c['n']} 名" if c["mine"] < 0 else "期間是淨買超"
    say(f"{code} {c['mine'] / 1e8:+,.0f} 億｜{MKT[mkt]}外資合計 {c['total'] / 1e8:+,.0f} 億"
        + (f"（本股占 {share:.1%}）" if c["mine"] < 0 and c["total"] < 0 else "") + f"｜{rank}")
    say("賣超前五：" + "、".join(f"{k} {nm} {v / 1e8:,.0f}億" for k, nm, v in c["top"]))


def main():
    ap = argparse.ArgumentParser(description="個股外資賣壓與股價下跌歸因")
    ap.add_argument("codes", nargs="+", help="股票代號，可多檔")
    ap.add_argument("--since", default="30d", help="30d/4w/2m 或 11/1 或 2026-11-01（預設 30d）")
    ap.add_argument("--until", help="結束日，省略＝最新")
    a = ap.parse_args()

    files = tf.dated("institutional")
    ref = files[-1][0]
    since = tf.resolve_date(a.since, ref)
    until = tf.resolve_date(a.until, ref) if a.until else ref
    inst = tf.load_inst(a.codes)
    days = [(d, jload(p)) for d, p in files if since <= d <= until]
    for code in a.codes:
        report(code, inst[code], days, since, until)


if __name__ == "__main__":
    main()
