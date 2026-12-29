# -*- coding: utf-8 -*-
"""
institutional.py — 每日三大法人買賣超（現貨：總金額＋個股）、期貨留倉口數、大盤融資融券餘額。

輸出（皆進 git，網頁「三大法人買賣超」分頁讀取）：
  institutional/{YYYY-MM-DD}.json  單日完整資料
      summary   上市／上櫃 × 外資／投信／自營商／合計 的買進、賣出、買賣超金額（元）
      stocks    個股買賣超股數（上市＋上櫃），rows = [代號, 名稱, 市場(0上市/1上櫃), 收盤價, 外資, 投信, 自營商]
                個股「金額」官方不公布，前端以 股數 × 收盤價 估算
      futures   期交所各期貨契約 × 身份別：交易口數淨額、多/空方未平倉口數、未平倉淨額口數與契約金額（千元）
      margin    上市／上櫃 融資（張、金額千元）、融券（張）的 買進/賣出/現償/前日餘額/今日餘額
  institutional/index.json         每日摘要（趨勢表用），由所有單日檔重建、最新在前

來源（皆可指定日期）：
  上市總額  https://www.twse.com.tw/rwd/zh/fund/BFI82U?type=day&dayDate=YYYYMMDD&response=json
  上市個股  https://www.twse.com.tw/rwd/zh/fund/T86?date=YYYYMMDD&selectType=ALLBUT0999&response=json
  上櫃總額  https://www.tpex.org.tw/web/stock/3insti/3insti_summary/3itrdsum_result.php?l=zh-tw&t=D&p=1&d=ROC/MM/DD&o=json
  上櫃個股  https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php?l=zh-tw&se=EW&t=D&d=ROC/MM/DD&o=json
  上市信用  https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date=YYYYMMDD&selectType=MS&response=json
  上櫃信用  https://www.tpex.org.tw/web/stock/margin_trading/margin_balance/margin_bal_result.php?l=zh-tw&d=ROC/MM/DD&o=json
  期貨      https://www.taifex.com.tw/cht/3/futContractsDateDown?queryStartDate=YYYY/MM/DD&queryEndDate=YYYY/MM/DD&commodityId=
  收盤價    tw_prices.closes_for()（同一份快取，其他爬蟲也用）
★ 櫃買中心未公布時會「默默回前一個交易日」，一定要核對回傳日期。

各部分分開抓：還沒公布的部分（期交所約 15:00、證交所個股約 16:30、融資融券較晚）留給下一輪（run_update.ps1 每 30 分鐘）補，
預設檢查最近 5 個交易日，電腦沒開的日子會自動補上。

★ 傍晚的三大法人是「初版」，之後官方會補（幾乎都是投信，買進、賣出金額只增不減）。
推測原因：投信透過本國綜合交易帳戶下單，券商要到當天 18:00 才申報完分配，分配前認不出是投信。
所以當天 FETCH_HOUR（21:00）前整天都不抓（不建當天檔案，讀的人自然沿用前一天）。
抓到後仍要回頭核對：當天 LATE_HOUR 後一次、之後最近 RECHECK_DAYS 個交易日每天一次，有差就覆蓋。
個股投信在抓到後又被更新的話，時間記在當天檔案的 revised（代表那天抓的時間還不夠晚）。
上次核對時間記在 logs/institutional_checked.json（不進 git）。期貨、融資融券不重抓。

用法：
    python institutional.py                 # 最近 5 個交易日缺的補齊＋核對更正
    python institutional.py --date 2026-11-13   # 指定日期不受 FETCH_HOUR 限制
    python institutional.py --backfill 30   # 回補最近 30 個交易日
    python institutional.py --since 2026-12-01 --recheck   # 這段期間全部重新核對官方現值
"""
import argparse
import csv
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

import tw_calendar
import tw_prices

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(ROOT, "institutional")
SHARES_PATH = os.path.join(ROOT, "issued_shares.json")
MIN_SHARES_COUNT = 1500
PARTS = ("twse_sum", "tpex_sum", "twse_stk", "tpex_stk", "futures", "closes", "twse_margin", "tpex_margin")
PAUSE = 2.5          # 證交所連續請求太快會被擋，每次請求間隔
STATE = os.path.join(ROOT, "logs", "institutional_checked.json")   # {資料日: 上次抓／核對個股的時間}
RECHECK_DAYS = 3     # 官方更正只回頭追最近幾個交易日
FETCH_HOUR = 21      # 當天這個時間後才抓（傍晚的投信是初版；run_update.ps1 21:00 那輪）
LATE_HOUR = 22       # 當天這個時間後再核對一次（run_institutional.ps1 22:15 那輪）
MARKETS = ("twse", "tpex")   # 個股列的 mkt 欄 0／1
UA = {"User-Agent": "Mozilla/5.0"}

# 期貨「大台約當」：小台 1/4 口、微台 1/20 口
TX_EQUIV = {"臺股期貨": 1.0, "小型臺指期貨": 0.25, "微型臺指期貨": 0.05}
PARTY_KEY = {"外資及陸資": "foreign", "投信": "trust", "自營商": "dealer"}


def say(msg):
    enc = sys.stdout.encoding or "utf-8"
    sys.stdout.buffer.write((msg + "\n").encode(enc, errors="replace"))
    sys.stdout.buffer.flush()


_last_req = [0.0]


def _get(url, tries=2):
    last = None
    for i in range(tries):
        wait = PAUSE - (time.time() - _last_req[0])
        if wait > 0:
            time.sleep(wait)
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=60) as r:
                _last_req[0] = time.time()
                return r.read()
        except Exception as e:
            _last_req[0] = time.time()
            last = e
            time.sleep(3 * (i + 1))
    raise last


def _get_json(url):
    return json.loads(_get(url))


def _int(s):
    try:
        return int(float(str(s).replace(",", "").strip()))
    except ValueError:
        return 0


def _roc(d):
    return f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"


# ── 上市／上櫃 總金額 ─────────────────────────────────────────
def _party_row(buy, sell, net):
    return {"buy": _int(buy), "sell": _int(sell), "net": _int(net)}


def fetch_twse_sum(d):
    j = _get_json(f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?type=day&dayDate={d:%Y%m%d}&response=json")
    if j.get("stat") != "OK" or j.get("date") != f"{d:%Y%m%d}" or not j.get("data"):
        return None
    rows = {r[0].strip(): r for r in j["data"]}

    def pick(name):
        r = rows.get(name)
        return _party_row(*r[1:4]) if r else {"buy": 0, "sell": 0, "net": 0}

    self_, hedge = pick("自營商(自行買賣)"), pick("自營商(避險)")
    out = {
        "foreign": pick("外資及陸資(不含外資自營商)"),
        "trust": pick("投信"),
        "dealer": {k: self_[k] + hedge[k] for k in ("buy", "sell", "net")},
        "dealer_self": self_,
        "dealer_hedge": hedge,
        "foreign_dealer": pick("外資自營商"),
        "total": pick("合計"),
    }
    return out


def fetch_tpex_sum(d):
    j = _get_json("https://www.tpex.org.tw/web/stock/3insti/3insti_summary/3itrdsum_result.php"
                  f"?l=zh-tw&t=D&p=1&d={_roc(d)}&o=json")
    t = (j.get("tables") or [{}])[0]
    if t.get("date") != _roc(d) or not t.get("data"):
        return None
    rows = {r[0].replace("　", "").strip(): r for r in t["data"]}

    def pick(name):
        r = rows.get(name)
        return _party_row(*r[1:4]) if r else {"buy": 0, "sell": 0, "net": 0}

    return {
        "foreign": pick("外資及陸資(不含自營商)"),
        "trust": pick("投信"),
        "dealer": pick("自營商合計"),
        "dealer_self": pick("自營商(自行買賣)"),
        "dealer_hedge": pick("自營商(避險)"),
        "foreign_dealer": pick("外資自營商"),
        "total": pick("三大法人合計*"),
    }


# ── 個股（股數）─────────────────────────────────────────────
def fetch_twse_stk(d):
    j = _get_json(f"https://www.twse.com.tw/rwd/zh/fund/T86?date={d:%Y%m%d}&selectType=ALLBUT0999&response=json")
    if j.get("stat") != "OK" or j.get("date") != f"{d:%Y%m%d}" or not j.get("data"):
        return None
    f = j["fields"]
    ci, ni = f.index("證券代號"), f.index("證券名稱")
    fi = f.index("外陸資買賣超股數(不含外資自營商)")
    ti = f.index("投信買賣超股數")
    di = f.index("自營商買賣超股數")
    return [[r[ci].strip(), r[ni].strip(), 0, _int(r[fi]), _int(r[ti]), _int(r[di])] for r in j["data"]]


def fetch_tpex_stk(d):
    j = _get_json("https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php"
                  f"?l=zh-tw&se=EW&t=D&d={_roc(d)}&o=json")
    t = (j.get("tables") or [{}])[0]
    if j.get("date") != f"{d:%Y%m%d}" or t.get("date") != _roc(d) or not t.get("data"):
        return None
    # 欄位：代號,名稱, 外資(不含外資自營商)買/賣/超[2-4], 外資自營商[5-7], 外資合計[8-10],
    #       投信[11-13], 自營商自行買賣[14-16], 自營商避險[17-19], 自營商合計[20-22], 三大法人合計[23]
    if len(t.get("fields") or []) < 24:
        raise ValueError(f"櫃買個股欄位數異常：{t.get('fields')}")
    return [[r[0].strip(), r[1].strip(), 1, _int(r[4]), _int(r[13]), _int(r[22])] for r in t["data"]]


# ── 期貨 ──────────────────────────────────────────────────
def fetch_futures(d):
    ds = urllib.parse.quote(f"{d:%Y/%m/%d}")
    raw = _get("https://www.taifex.com.tw/cht/3/futContractsDateDown"
               f"?queryStartDate={ds}&queryEndDate={ds}&commodityId=")
    text = raw.decode("big5", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or "日期" not in rows[0][0]:
        return None   # 查無資料時回 HTML 錯誤頁
    out = []
    for r in rows[1:]:
        if len(r) < 15 or r[0].strip() != f"{d:%Y/%m/%d}":
            continue
        party = PARTY_KEY.get(r[2].strip())
        if not party:
            continue
        out.append({
            "name": r[1].strip(), "party": party,
            "trade_net": _int(r[7]), "trade_net_amt": _int(r[8]),
            "oi_long": _int(r[9]), "oi_short": _int(r[11]),
            "oi_net": _int(r[13]), "oi_net_amt": _int(r[14]),
        })
    return out or None


# ── 融資融券（大盤）─────────────────────────────────────────
def _mg(buy, sell, repay, prev, bal):
    return {"buy": _int(buy), "sell": _int(sell), "repay": _int(repay), "prev": _int(prev), "bal": _int(bal)}


def fetch_twse_margin(d):
    j = _get_json(f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={d:%Y%m%d}&selectType=MS&response=json")
    if j.get("stat") != "OK" or j.get("date") != f"{d:%Y%m%d}":
        return None
    for t in j.get("tables") or []:
        rows = {r[0].strip(): r for r in t.get("data") or []}
        if "融資(交易單位)" in rows and "融資金額(仟元)" in rows:
            # 融券列：買進＝融券回補、賣出＝融券賣出
            return {"margin_lots": _mg(*rows["融資(交易單位)"][1:6]),
                    "short_lots": _mg(*rows["融券(交易單位)"][1:6]),
                    "margin_amt": _mg(*rows["融資金額(仟元)"][1:6])}
    return None


def fetch_tpex_margin(d):
    j = _get_json("https://www.tpex.org.tw/web/stock/margin_trading/margin_balance/margin_bal_result.php"
                  f"?l=zh-tw&d={_roc(d)}&o=json")
    t = (j.get("tables") or [{}])[0]
    if j.get("date") != f"{d:%Y%m%d}" or t.get("date") != _roc(d) or not t.get("summary"):
        return None
    rows = {str(r[1]).strip(): r for r in t["summary"]}
    lots, amt = rows.get("合計(張)"), rows.get("融資金(仟元)")
    if not lots or not amt:
        return None
    # 欄位：前資餘額[2],資買[3],資賣[4],現償[5],資餘額[6] … 前券餘額[10],券賣[11],券買[12],券償[13],券餘額[14]
    return {"margin_lots": _mg(lots[3], lots[4], lots[5], lots[2], lots[6]),
            "short_lots": _mg(lots[12], lots[11], lots[13], lots[10], lots[14]),
            "margin_amt": _mg(amt[3], amt[4], amt[5], amt[2], amt[6])}


# ── 組裝 ──────────────────────────────────────────────────
def _path(d):
    return os.path.join(OUT_DIR, f"{d:%Y-%m-%d}.json")


def load_day(d):
    p = _path(d)
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return None


def build_rows(raw_rows, closes):
    """上市＋上櫃原始列 [代號, 名稱, 市場, 外資, 投信, 自營商] ＋收盤價 → stocks.rows。"""
    rows = []
    for code, name, mkt, f_, t_, d_ in raw_rows:
        if f_ == 0 and t_ == 0 and d_ == 0:
            continue
        c = closes.get(code)
        if not c:
            continue   # 無收盤價（當日無成交等），無法估金額
        rows.append([code, name, mkt, c, f_, t_, d_])
    return rows


def _write_day(d, day):
    os.makedirs(OUT_DIR, exist_ok=True)
    day["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    with open(_path(d), "w", encoding="utf-8") as f:
        json.dump(day, f, ensure_ascii=False, separators=(",", ":"))


# ── 官方盤後更正 ────────────────────────────────────────────
def load_checked():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def mark_checked(ds, now=None):
    st = load_checked()
    st[ds] = f"{now or datetime.now():%Y-%m-%d %H:%M}"
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(st.items())[-30:]), f, indent=1)


def recheck_due(ds, last, now):
    """ds 這天該不該再跟官方核對：過去的日子每天一次；當天要等 LATE_HOUR 之後。last＝上次時間（沒有給空字串）。"""
    today = f"{now:%Y-%m-%d}"
    if ds < today:
        return last < today
    return now.hour >= LATE_HOUR and last < f"{ds} {LATE_HOUR:02d}:00"


def apply_revision(day, fetched, closes):
    """用官方現值覆蓋 day 的總額與個股；回傳改了什麼（沒差 → []）。個股列數少掉一截視為官方檔不完整，丟例外。"""
    changed = []
    for part, label in (("twse_sum", "上市總額"), ("tpex_sum", "上櫃總額")):
        mkt = part.split("_")[0]
        if day["summary"].get(mkt) != fetched[part]:
            day["summary"][mkt] = fetched[part]
            changed.append(label)
    old = {r[0]: r for r in day["stocks"]["rows"]}
    rows = build_rows(fetched["twse_stk"] + fetched["tpex_stk"],
                      {**closes, **{c: r[3] for c, r in old.items()}})   # 收盤價沿用原本的
    if len(rows) < len(old) * 0.95:
        raise ValueError(f"官方個股只有 {len(rows)} 檔（原 {len(old)}），不覆蓋")
    new = {r[0]: r for r in rows}
    n = sum(1 for c in old.keys() | new.keys() if old.get(c) != new.get(c))
    if n:
        day["stocks"]["rows"] = rows
        changed.append(f"個股 {n} 檔")
    return changed


def recheck_day(d):
    """重抓 d 的總額與個股核對。回傳改了什麼（list）；抓不到回 None（保留原值，下一輪再試）。"""
    ds = f"{d:%Y-%m-%d}"
    day = load_day(d)
    if not day or "closes" not in (day.get("parts") or []):
        return None
    fetched = {}
    try:
        for part, fn in (("twse_sum", fetch_twse_sum), ("tpex_sum", fetch_tpex_sum),
                         ("twse_stk", fetch_twse_stk), ("tpex_stk", fetch_tpex_stk)):
            v = fn(d)
            if v is None:
                say(f"  {ds} 核對：{part} 官方查無，保留原值")
                return None
            fetched[part] = v
        before = {r[0]: r[5] for r in day["stocks"]["rows"]}
        changed = apply_revision(day, fetched, tw_prices.closes_for(ds))
    except Exception as e:
        say(f"  {ds} 核對失敗：{e}")
        return None
    if changed:
        seen = f"{datetime.now():%Y-%m-%d %H:%M}"
        for r in day["stocks"]["rows"]:
            if before.get(r[0], 0) != r[5]:      # 投信欄變了：記下這個市場第一次看到官方更新的時間
                day.setdefault("revised", {}).setdefault(MARKETS[r[2]], seen)
        _write_day(d, day)
    mark_checked(ds)
    return changed


def update_day(d):
    """抓 d 這天缺的部分；回傳 (是否有新資料, 是否齊全)。"""
    ds = f"{d:%Y-%m-%d}"
    raw_path = os.path.join(OUT_DIR, "_raw", f"{ds}.json")   # 個股原始股數暫存（等收盤價齊全再合併）
    day = load_day(d) or {"date": ds, "summary": {}, "stocks": None, "futures": None, "parts": []}
    have = set(day.get("parts") or [])
    if have.issuperset(PARTS):
        return False, True

    raw = {}
    if os.path.exists(raw_path):
        try:
            raw = json.load(open(raw_path, encoding="utf-8"))
        except Exception:
            raw = {}

    changed = False
    jobs = [
        ("twse_sum", lambda: fetch_twse_sum(d)),
        ("tpex_sum", lambda: fetch_tpex_sum(d)),
        ("twse_stk", lambda: fetch_twse_stk(d)),
        ("tpex_stk", lambda: fetch_tpex_stk(d)),
        ("futures", lambda: fetch_futures(d)),
        ("twse_margin", lambda: fetch_twse_margin(d)),
        ("tpex_margin", lambda: fetch_tpex_margin(d)),
    ]
    for part, fn in jobs:
        if part in have or (part in ("twse_stk", "tpex_stk") and part in raw):
            continue
        try:
            v = fn()
        except Exception as e:
            say(f"  {ds} {part} 抓取失敗：{e}")
            v = None
        if v is None:
            say(f"  {ds} {part} 尚未公布")
            continue
        changed = True
        if part == "twse_sum":
            day["summary"]["twse"] = v
        elif part == "tpex_sum":
            day["summary"]["tpex"] = v
        elif part == "futures":
            day["futures"] = v
        elif part in ("twse_margin", "tpex_margin"):
            day.setdefault("margin", {})[part.split("_")[0]] = v
        else:
            raw[part] = v
        if part not in ("twse_stk", "tpex_stk"):
            have.add(part)

    # 個股：上市、上櫃都到齊且收盤價齊全才合併寫入
    if "twse_stk" in raw and "tpex_stk" in raw and "closes" not in have:
        closes = tw_prices.closes_for(ds)
        complete = os.path.exists(os.path.join(tw_prices.CACHE_DIR, f"{ds}.json"))
        if complete:
            day["stocks"] = {"fields": ["code", "name", "mkt", "close", "foreign", "trust", "dealer"],
                             "rows": build_rows(raw["twse_stk"] + raw["tpex_stk"], closes)}
            have.update(("twse_stk", "tpex_stk", "closes"))
            changed = True
            mark_checked(ds)
        else:
            say(f"  {ds} 收盤價尚未齊全，個股金額下一輪再算")

    if not changed:
        return False, have.issuperset(PARTS)

    day["parts"] = sorted(have)
    _write_day(d, day)
    done = have.issuperset(PARTS)
    if done:
        if os.path.exists(raw_path):
            os.remove(raw_path)
    elif raw:
        os.makedirs(os.path.dirname(raw_path), exist_ok=True)
        with open(raw_path, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, separators=(",", ":"))
    return True, done


def _fut_summary(futures):
    """每身份別：臺股期貨淨留倉、小台、微台、大台約當、全部期貨淨留倉契約金額（千元）。"""
    out = {}
    for p in PARTY_KEY.values():
        rows = [r for r in futures or [] if r["party"] == p]
        by = {r["name"]: r for r in rows}
        out[p] = {
            "tx": by.get("臺股期貨", {}).get("oi_net", 0),
            "mtx": by.get("小型臺指期貨", {}).get("oi_net", 0),
            "tmf": by.get("微型臺指期貨", {}).get("oi_net", 0),
            "tx_equiv": round(sum(by.get(n, {}).get("oi_net", 0) * w for n, w in TX_EQUIV.items()), 2),
            "all_amt": sum(r["oi_net_amt"] for r in rows),
        }
    return out


def _margin_summary(m):
    """上市＋上櫃合計：融資餘額（千元）、融資張數、融券張數，各含前日餘額；兩邊都到才算。"""
    if not m or "twse" not in m or "tpex" not in m:
        return None
    out = {}
    for k in ("margin_amt", "margin_lots", "short_lots"):
        out[k] = {f: m["twse"][k][f] + m["tpex"][k][f] for f in ("bal", "prev")}
    return out


def rebuild_index():
    if not os.path.isdir(OUT_DIR):
        return 0
    items = []
    for fn in sorted(os.listdir(OUT_DIR), reverse=True):
        if len(fn) != 15 or not fn.endswith(".json") or fn == "index.json":
            continue
        try:
            day = json.load(open(os.path.join(OUT_DIR, fn), encoding="utf-8"))
        except Exception:
            continue
        s = day.get("summary") or {}
        spot = {}
        for p in ("foreign", "trust", "dealer", "total"):
            spot[p] = sum((s.get(m) or {}).get(p, {}).get("net", 0) for m in ("twse", "tpex"))
        items.append({
            "date": day["date"],
            "complete": set(day.get("parts") or []).issuperset(PARTS),
            "spot": spot if s else None,
            "futures": _fut_summary(day["futures"]) if day.get("futures") else None,
            "margin": _margin_summary(day.get("margin")),
        })
    with open(os.path.join(OUT_DIR, "index.json"), "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, separators=(",", ":"))
    return len(items)


# ── 已發行普通股數（外本比／投本比用）────────────────────────
def fetch_issued_shares():
    """上市＋上櫃 4 碼普通股的已發行普通股數（證交所／櫃買 OpenAPI）。"""
    sources = (
        ("https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
         "公司代號", "已發行普通股數或TDR原股發行股數"),
        ("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
         "SecuritiesCompanyCode", "IssueShares"),
    )
    out = {}
    for url, kc, ks in sources:
        data = _get_json(url)
        for r in data or []:
            code = str(r.get(kc, "")).strip()
            shares = _int(r.get(ks, 0))
            if re.fullmatch(r"\d{4}", code) and shares > 0:
                out[code] = shares
    return out


def update_issued_shares(force=False, today=None):
    """每日更新一次 issued_shares.json（全市場普通股發行股數）；筆數異常時保留舊檔。"""
    ds = today or f"{date.today():%Y-%m-%d}"
    if not force and os.path.exists(SHARES_PATH):
        try:
            cur = json.load(open(SHARES_PATH, encoding="utf-8"))
            if cur.get("updated", "") >= ds and len(cur.get("shares") or {}) >= MIN_SHARES_COUNT:
                return False
        except Exception:
            pass
    try:
        shares = fetch_issued_shares()
    except Exception as e:
        say(f"issued_shares.json 抓取失敗（保留舊檔）：{e}")
        return False
    if len(shares) < MIN_SHARES_COUNT:
        say(f"issued_shares.json 筆數異常（僅 {len(shares)} 檔），保留舊檔")
        return False
    tmp = SHARES_PATH + ".tmp"
    payload = {"updated": ds, "shares": dict(sorted(shares.items()))}
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, SHARES_PATH)
    say(f"issued_shares.json 已更新：{len(shares)} 檔（{ds}）")
    return True


def recent_trading_days(n, now=None):
    now = now or datetime.now()
    d = now.date()
    if now.hour < FETCH_HOUR:
        d -= timedelta(days=1)     # 這個時間前今天的數字還沒定版，不抓
    days = []
    while len(days) < n:
        if tw_calendar.is_trading_day(d):
            days.append(d)
        d -= timedelta(days=1)
    return days


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="只處理這一天 YYYY-MM-DD")
    ap.add_argument("--backfill", type=int, default=5, help="檢查最近 N 個交易日（預設 5）")
    ap.add_argument("--since", help="回補從這天（YYYY-MM-DD）到最近一個交易日的所有交易日")
    ap.add_argument("--pause", type=float, default=PAUSE, help=f"每次請求間隔秒數（預設 {PAUSE}）")
    ap.add_argument("--recheck", action="store_true", help="選到的日子全部重新核對官方現值（不管上次何時核對）")
    a = ap.parse_args()
    globals()["PAUSE"] = a.pause

    if a.date:
        days = [datetime.strptime(a.date, "%Y-%m-%d").date()]
    elif a.since:
        start = datetime.strptime(a.since, "%Y-%m-%d").date()
        days = [d for d in recent_trading_days((date.today() - start).days + 1) if d >= start]
    else:
        days = recent_trading_days(a.backfill)
    pending = []
    for i, d in enumerate(sorted(days), 1):
        changed, done = update_day(d)
        state = "齊全" if done else "未齊全"
        if changed:
            say(f"{d} 已更新（{state}）[{i}/{len(days)}]")
        if not done:
            pending.append(str(d))
        if changed and i % 10 == 0:
            rebuild_index()     # 長時間回補時，網頁可先看到已完成的部分

    now, checked = datetime.now(), load_checked()
    if a.recheck:
        targets = sorted(days)
    elif a.date or a.since:
        targets = []
    else:
        targets = [d for d in sorted(recent_trading_days(RECHECK_DAYS))
                   if recheck_due(f"{d:%Y-%m-%d}", checked.get(f"{d:%Y-%m-%d}", ""), now)]
    for d in targets:
        fixed = recheck_day(d)
        if fixed:
            say(f"{d} 官方已更正，覆蓋：{'、'.join(fixed)}")

    n = rebuild_index()
    say(f"index.json：{n} 天" + (f"；未齊全：{', '.join(pending)}" if pending else ""))
    update_issued_shares()
    return 0


if __name__ == "__main__":
    sys.exit(main())
