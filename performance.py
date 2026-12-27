# -*- coding: utf-8 -*-
"""
performance.py — 每檔 ETF 各期間的「含息報酬」→ performance.json（網頁首頁的績效排名、標頭的配息資訊）

為什麼：
  * 首頁排名原本混了三種算法：舊 ETF 用 Yahoo 還原股價（有算配息）、今年掛牌的用發行價（沒算配息）、
    沒填發行價的從掛牌日收盤算起。00400A 今年配了 0.66 元，排名卻只寫 +3.10%（2026-12-25 發現）。
  * 只有「今年以來」：每年 1 月大家從 0 重算，前一年的結果直接消失。

算法（全部用官方資料）
  報酬＝期末收盤 ÷ 期初收盤 × Π（除息前收盤 ÷ 除息參考價）− 1，也就是配息當天用參考價再投入。
  期初＝那一天（休市就往前找）的收盤；「今年以來」＝去年最後一個交易日。
  期間內才掛牌的：今年以來／全年從發行價算（etfs.json 的 ipo，網頁標 *），其他期間不列。
  大盤用「發行量加權股價報酬指數」（含息），才和 ETF 同一個基準。

來源
  收盤價  scale_history/（tw_prices 的證交所／櫃買官方收盤）
  除息    證交所 TWT49U、櫃買 exDailyQ（sync_corp_actions 也用這兩個）；預告：證交所 TWT48U、櫃買 openapi tpex_exright_prepost
  大盤    證交所 MFI94U，一個月一次請求，過去的月份快取在 price_cache/taiex_tr.json

performance.json
  asof     收盤價到哪一天
  periods  [{key, label, from, to}]（網頁的切換按鈕照這個順序）
  r        {代號: {key: 報酬%}}；沒有那個 key＝期初還沒掛牌
  bench    {key: 大盤報酬%}
  ipo      {年度 key: [代號]}：那年才掛牌、該欄從發行價算的（網頁標 *）
  div      {代號: [[除息日, 每單位配息, 除息前收盤, 參考價], …]}，2025-12-20 起
  aum      {代號: 規模（億）}，網頁的 ETF 下拉選單照這個排序
  next     {代號: [除息日, 每單位配息或 null（金額還沒公告）]}，官方已公告的
  guess    {代號: 除息日}，官方還沒公告、用上一次除息日＋配息頻率推估的（沒配過的看 etfs.json 的 months／day）
  gone     {代號: 名稱}：已從 etfs.json 拿掉（清算下市）、只剩歷年成績的
  cut      {年度 key: {代號: 日期}}：下市／停止交易，那一欄只算到這天
  liq      {年度 key: [代號]}：最後一筆價格用清算分配金額算的

performance_years.json（歷年成績存檔，只增不刪，不要手動清；加錯的代號才手動刪）
  {年: {代號: [報酬%, 算到哪天, 是否從發行價算, 名稱]}}，每次執行用當下算得出來的值更新。
  ETF 下市後直接從 etfs.json 拿掉即可，成績由這個檔補回 performance.json。

liquidations.json（手填）
  {代號: 清算時每單位實拿的金額}，分次分配的填合計。下市那年的最後一筆價格改用它（取代最後收盤價）。
  ETF 從 etfs.json 拿掉後才會套用；scale_history/<代號>.json 要留著（最後收盤價從那裡讀）。

用法：python performance.py（排程在 scale_history.py 之後跑）；python performance.py 00981A 印某檔
"""

import json
import os
import re
import sys
from datetime import date, timedelta

import ab
import etf_registry
import scale_history
import stock_splits
import tw_calendar
import tw_prices
from sync_corp_actions import roc_date

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "performance.json")
YEARS = os.path.join(ROOT, "performance_years.json")   # 歷年成績存檔：只增不刪，下市的 ETF 靠它留在排名上
LIQUID = os.path.join(ROOT, "liquidations.json")       # 手填：清算每單位實拿
TR_CACHE = os.path.join(ROOT, "price_cache", "taiex_tr.json")
DIV_FROM = date(2025, 12, 20)         # scale_history 最早的收盤價是 2025-12-23
LOOKBACK = 10                         # 每天回頭重抓幾天的除息（官方偶爾更正）
TWSE, TPEX = "https://www.twse.com.tw/rwd/zh/", "https://www.tpex.org.tw/www/zh-tw/bulletin/"
TPEX_NEXT = "https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost"
AB_ISIN = {"00404A": "TW00000404A5", "00423A": "TW00000423A5", "00425A": "TW00000425A0"}     # 聯博官網會先排好下次除息日
STEP = (("月", 1), ("季", 3), ("半年", 6), ("年", 12))


def load(path=OUT):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


# ---------------- 算法 ----------------
def growth(code, d0, d1, div):
    """d0 收盤買進、配息再投入，到 d1 收盤時一單位變成幾單位（日期 'YYYY-MM-DD'）。"""
    k = stock_splits.ratio(code, d0, d1)
    for d, _cash, prev, ref in div.get(code, ()):
        if d0 < d <= d1:
            k *= prev / ref
    return k


def year_end(year):
    """那一年最後一個交易日。"""
    return tw_calendar.prev_trading_day(date(year + 1, 1, 1)).isoformat()


def close_at(rows, day, span=10):
    """day 當天（沒有就往前最多 span 天）的收盤；沒有回 None。rows＝{日期: [收盤, …]}"""
    floor = (date.fromisoformat(day) - timedelta(days=span)).isoformat()
    have = [d for d in rows if floor <= d <= day and rows[d][0]]
    return rows[max(have)][0] if have else None


def year_start(code, year, rows):
    """(期初價, 期初日, 是不是發行價)：去年最後一個收盤；今年才掛牌＝發行價。都沒有回 (None, None, False)。"""
    ipo = (etf_registry.get(code) or {}).get("ipo")
    if ipo and ipo[0][:4] == str(year):
        return float(ipo[1]), ipo[0], True
    end = year_end(year - 1)
    price = close_at(rows, end, 0) or tw_prices.closes_for(end).get(code)
    return (price, end, False) if price else (None, None, False)


def year_base(code, last_day):
    """YTD 的期初價，已扣掉期間配息：YTD＝last ÷ year_base − 1。給 etf_core（單檔通知、網頁標頭）用；沒資料回 None。"""
    day = str(last_day)
    price, start, _ = year_start(code, int(day[:4]), scale_history.load_rows(code))
    return price / growth(code, start, day, load().get("div", {})) if price else None


def months_back(d, n):
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    last = (date(y + (m == 11), (m + 1) % 12 + 1, 1) - timedelta(days=1)).day
    return date(y, m + 1, min(d.day, last))


def periods(asof):
    """[(key, 按鈕文字, 期初日, 期末日)]，期初日是目標日，實際取它（含）以前最近的交易日。"""
    d, y = date.fromisoformat(asof), int(asof[:4])
    span = [("1w", "近 1 週", d - timedelta(days=7)), ("1m", "近 1 月", months_back(d, 1)),
            ("3m", "近 3 月", months_back(d, 3)), ("6m", "近 6 月", months_back(d, 6)),
            ("1y", "近 1 年", months_back(d, 12))]
    trade = lambda x: (x if tw_calendar.is_trading_day(x) else tw_calendar.prev_trading_day(x)).isoformat()      # noqa: E731
    out = [("ytd", "今年以來", year_end(y - 1), asof)] + [(k, t, trade(x), asof) for k, t, x in span]
    for year in range(y - 1, DIV_FROM.year, -1):        # 2026 起每個過完的年度都留著，新的在前
        out.append((f"y{year}", f"{year} 全年", year_end(year - 1), year_end(year)))
    return out


def returns(code, rows, div, spans):
    """({key: 報酬%}, 其中從發行價算的年度 key)"""
    out, from_ipo = {}, []
    for key, _label, start, end in spans:
        last, ipo = close_at(rows, end), False
        if key[0] == "y":                                           # ytd、y2026：期間內掛牌的從發行價算
            base, start, ipo = year_start(code, int(end[:4]), rows)
            if ipo and start > end:
                continue
        else:
            base = close_at(rows, start) if min(rows, default="9") <= start else None
        if base and last:
            out[key] = round((last * growth(code, start, end, div) / base - 1) * 100, 2)
            if ipo:
                from_ipo.append(key)
    return out, from_ipo


# ---------------- 官方資料 ----------------
def _num(s):
    m = re.search(r"\d[\d,]*\.?\d*", re.sub(r"<[^>]+>", "", str(s)))
    return float(m.group().replace(",", "")) if m else None


def fetch_div(start, end, codes):
    """{代號: {除息日: [配息, 除息前收盤, 參考價]}}；任一邊抓不到就丟例外（少一邊會讓報酬少算配息）。"""
    out = {}

    def add(day, code, prev, ref, cash):
        if code.strip() in codes and _num(prev) and _num(ref):
            out.setdefault(code.strip(), {})[roc_date(day)] = [_num(cash), _num(prev), _num(ref)]

    j = tw_prices._get_json(f"{TWSE}exRight/TWT49U?startDate={start:%Y%m%d}&endDate={end:%Y%m%d}&response=json")
    if j.get("stat") != "OK" and "沒有符合" not in str(j.get("stat")):
        raise RuntimeError(f"TWT49U stat={j.get('stat')}")
    for r in j.get("data") or []:
        add(r[0], r[1], r[3], r[4], r[5])
    t = tw_prices._get_json(f"{TPEX}exDailyQ?startDate={start:%Y/%m/%d}&endDate={end:%Y/%m/%d}&response=json")["tables"][0]
    f = [x.strip() for x in t["fields"]]
    at = [f.index(x) for x in ("除權息日期", "代號", "除權息前收盤價", "除權息參考價", "權值+息值")]
    for r in t.get("data") or []:
        add(*(r[i] for i in at))
    return out


def fetch_next(today, codes):
    """{代號: [除息日, 配息或 None]}：已公告、還沒到的除息日（每檔取最近一次）。"""
    out = {}
    j = tw_prices._get_json(f"{TWSE}exRight/TWT48U?response=json")
    rows = [(r[0], r[1], r[7]) for r in j.get("data") or []]
    rows += [(r["ExRrightsExDividendDate"], r["SecuritiesCompanyCode"], r["CashDividend"])      # 欄名官方就這樣拼
             for r in tw_prices._get_json(TPEX_NEXT)]
    for day, code, cash in rows:
        day, code = roc_date(day), code.strip()
        if code in codes and day > today and day < out.get(code, ["9"])[0]:
            out[code] = [day, _num(cash) or None]
    for code in sorted(set(AB_ISIN) & set(codes) - set(out)):     # 排序：不然 json 裡的順序每次亂跳
        try:
            day = str(ab._get_json(ab.BASE.format(isin=AB_ISIN[code]) + "/distributions").get("nextDistributionDate") or "")[:10]
            if day > today:
                out[code] = [day, None]
        except Exception as e:                      # 只是預告，抓不到就用推估的
            print(f"{code} 聯博配息日抓取失敗：{type(e).__name__}: {e}")
    return out


def guess_next(dist, paid, today):
    """推估下次除息日；推不出來回 None。paid＝除息紀錄（由舊到新），today＝'YYYY-MM-DD'。"""
    step = next((n for k, n in STEP if dist["freq"].startswith(k)), 0)
    if paid and step:
        last = date.fromisoformat(paid[-1][0])
        days = (months_back(last, -step * k) for k in range(1, 40))
    else:
        y = int(today[:4])
        days = (months_back(date(y, m, 1), -12 * k).replace(day=min(dist["day"], 28)) for k in (0, 1) for m in dist["months"])
    d = next((d for d in days if d.isoformat() > today), None)
    return d and (d if tw_calendar.is_trading_day(d) else tw_calendar.next_trading_day(d)).isoformat()


def index_levels(days):
    """{日期: 報酬指數}，涵蓋 days 各自的月份。過去的月份抓過就不再抓；抓不到的月份略過。"""
    try:
        with open(TR_CACHE, encoding="utf-8") as f:
            have = json.load(f)
    except (FileNotFoundError, ValueError):
        have = {}
    newest = max(days)
    for ym in sorted({d[:7] for d in days}):
        month = {d for d in have if d[:7] == ym}
        need = {d for d in days if d[:7] == ym}
        if need <= month or (ym < newest[:7] and max(month, default="") >= max(need)):
            continue                                        # 只抓到半個月的快取要補齊，否則年底那天永遠缺
        try:
            j = tw_prices._get_json(f"{TWSE}TAIEX/MFI94U?date={ym.replace('-', '')}01&response=json")
            have.update({roc_date(d): _num(v) for d, v in j.get("data") or []})
        except Exception as e:
            print(f"報酬指數 {ym} 抓取失敗：{type(e).__name__}: {e}")
    os.makedirs(os.path.dirname(TR_CACHE), exist_ok=True)
    with open(TR_CACHE, "w", encoding="utf-8") as f:
        json.dump(have, f)
    return have


# ---------------- 主流程 ----------------
def sync_div(doc, today, codes):
    """把官方除息併進 doc["div"]。清單有新的 ETF 就從頭抓（它以前的配息都還沒有）。"""
    old = doc.get("div") or {}
    fresh = any(c not in old for c in codes)
    start = DIV_FROM if fresh else today - timedelta(days=LOOKBACK)
    found = fetch_div(start, today, set(codes))
    doc["div"] = {}
    for c in codes:
        have = {d: v for d, *v in old.get(c, [])}
        have.update(found.get(c, {}))
        doc["div"][c] = [[d, *have[d]] for d in sorted(have)]


def refresh_div(today):
    """爬蟲開跑前先補今天的除息（sync_corp_actions 每天呼叫一次）：除息日當天的 YTD 才不會少算那一次配息。"""
    doc = load()
    if doc.get("r"):
        sync_div(doc, today, etf_registry.codes())
        write(dump(doc))


def write(body, path=None):
    """內容沒變就不改寫，回傳有沒有變。"""
    path = path or OUT
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == body:
                return False
    except FileNotFoundError:
        pass
    with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    os.replace(path + ".tmp", path)
    return True


# ---------------- 歷年成績存檔 ----------------
def load_years():
    """{年: {代號: [報酬%, 算到哪天, 是否從發行價算, 名稱]}}。
    只有「沒有檔案」回空的；壞掉就讓它丟例外：寧可這次不更新，也不要用空的蓋掉歷史。"""
    try:
        with open(YEARS, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def liquidated():
    """liquidations.json 裡可以用的：{代號: (最後收盤那天, 清算分配 ÷ 那天收盤價)}。
    手填檔，填錯只略過那一檔並印出原因，不拖垮整支。"""
    try:
        with open(LIQUID, encoding="utf-8") as f:
            paid = json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError as e:
        print(f"liquidations.json 格式錯誤，清算金額先不算：{e}")
        return {}
    out = {}
    for code, amount in paid.items():
        rows = scale_history.load_rows(code)
        last = max((d for d in rows if rows[d][0]), default="")
        if etf_registry.get(code):
            why = "還在 etfs.json"
        elif not last:
            why = "scale_history/ 沒有它的收盤價"
        elif not isinstance(amount, (int, float)) or not 0.5 < amount / rows[last][0] < 2:
            why = f"要填每單位金額（數字），最後收盤價是 {rows[last][0]}"
        else:
            out[code] = (last, amount / rows[last][0])
            continue
        print(f"清算金額 {code}: {amount!r} 沒有算進去：{why}")
    return out


def keep_years(saved, out, rows, final=None):
    """算得出來的年度成績記進 saved；算不出來的（下市停止交易、已從 etfs.json 拿掉）從 saved 補回 out。
    final＝liquidated()：下市那年改用清算分配金額。只改 out、不回寫 saved，重跑不會重複乘。
    out 多三個欄位：gone＝{代號: 名稱}（清單裡已經沒有的）、cut＝{key: {代號: 只算到哪天}}、liq＝{key: [代號]}。"""
    out["gone"], out["cut"], out["liq"] = {}, {}, {}
    for p in out["periods"]:
        key, end = p["key"], p["to"]
        if key[0] != "y":
            continue
        slot = saved.setdefault(end[:4], {})
        for code, r in out["r"].items():
            if key in r:
                through = max(d for d in rows[code] if d <= end and rows[code][d][0])
                name = (etf_registry.get(code) or {}).get("name", code)
                slot[code] = [r[key], through, int(code in out["ipo"].get(key, [])), name]
        for code, (ret, through, from_ipo, name) in slot.items():
            if key in out["r"].get(code, {}):
                continue
            last, k = (final or {}).get(code, (None, 1))
            if through == last:                             # 只有最後收盤落在這一年的那欄要換
                ret = round(((1 + ret / 100) * k - 1) * 100, 2)
                out["liq"].setdefault(key, []).append(code)
            out["r"].setdefault(code, {})[key] = ret
            if from_ipo:
                out["ipo"].setdefault(key, []).append(code)
            if through < end:
                out["cut"].setdefault(key, {})[code] = through
            if not etf_registry.get(code):
                out["gone"][code] = name


def dump_years(saved):
    line = lambda o: json.dumps(o, ensure_ascii=False)              # noqa: E731
    return "{" + ",\n".join(
        f'"{y}": {{\n' + ",\n".join(f'  "{c}": {line(v)}' for c, v in sorted(saved[y].items())) + "\n}"
        for y in sorted(saved)) + "}\n"


def build(doc, rows, levels):
    """rows＝{代號: scale_history 的列}；levels＝報酬指數。回傳要寫進檔案的內容。"""
    last = [max((d for d in r if r[d][0]), default="") for r in rows.values()]
    asof = max(set(last), key=lambda d: (last.count(d), d))         # 多數 ETF 都有收盤價的那天
    spans, r, ipo = periods(asof), {}, {}
    for code in rows:
        r[code], keys = returns(code, rows[code], doc["div"], spans)
        for key in keys:
            ipo.setdefault(key, []).append(code)
    tr = {d: [v] for d, v in levels.items()}
    ends = {k: (close_at(tr, s), close_at(tr, e, 0)) for k, _t, s, e in spans}
    bench = {k: round((b / a - 1) * 100, 2) for k, (a, b) in ends.items() if a and b}
    aum = {}
    for code in rows:
        try:
            with open(os.path.join(ROOT, f"data_{code}.json"), encoding="utf-8") as f:
                aum[code] = json.load(f)["meta"].get("totalMarketCap") or 0
        except (FileNotFoundError, ValueError):
            pass
    return {"asof": asof, "periods": [dict(zip(("key", "label", "from", "to"), s)) for s in spans],
            "bench": bench, "ipo": ipo, "aum": aum, "r": r, "next": doc.get("next") or {},
            "guess": doc.get("guess") or {}, "div": doc["div"]}


def dump(out):
    """一檔一行，git diff 才小。"""
    line = lambda o: json.dumps(o, ensure_ascii=False)              # noqa: E731
    keys = ("asof", "periods", "bench", "ipo", "gone", "cut", "liq", "aum", "next", "guess")
    parts = [f'"{k}": {line(out[k])}' for k in keys if k in out]
    for k in ("r", "div"):
        parts.append(f'"{k}": {{\n' + ",\n".join(f'  "{c}": {line(v)}' for c, v in out[k].items()) + "\n}")
    return "{" + ",\n".join(parts) + "}\n"


def main(argv):
    codes, today, doc, rc = etf_registry.codes(), date.today(), load(), 0
    try:
        sync_div(doc, today, codes)
    except Exception as e:
        print(f"除息資料抓取失敗，沿用上次的：{type(e).__name__}: {e}")
        rc = 1
        if not doc.get("div"):
            return rc
    try:
        doc["next"] = fetch_next(today.isoformat(), set(codes))
    except Exception as e:
        print(f"除息預告抓取失敗，沿用上次的：{type(e).__name__}: {e}")
        doc["next"] = {c: v for c, v in (doc.get("next") or {}).items() if v[0] > today.isoformat()}
    guess = {e["code"]: guess_next(e["dist"], doc["div"].get(e["code"]), today.isoformat())
             for e in etf_registry.load() if e["code"] not in doc["next"]}
    doc["guess"] = {c: d for c, d in guess.items() if d}
    rows = {c: scale_history.load_rows(c) for c in codes}
    rows = {c: r for c, r in rows.items() if r}
    probe = build(doc, rows, {})
    out = build(doc, rows, index_levels({p[k] for p in probe["periods"] for k in ("from", "to")}))
    saved = load_years()
    keep_years(saved, out, rows, liquidated())
    write(dump_years(saved), YEARS)
    same = not write(dump(out))
    best = sorted(((v["ytd"], c) for c, v in out["r"].items() if "ytd" in v), reverse=True)[:3]
    print(f"績效：{out['asof']}，{len(out['r'])} 檔{'（無變動）' if same else ''}；今年以來前三 "
          + "、".join(f"{c} {v:+.2f}%" for v, c in best) + f"；大盤含息 {out['bench'].get('ytd')}%")
    for c in argv:
        print(c, out["r"].get(c), "配息", out["div"].get(c), "下次", out["next"].get(c))
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
