# -*- coding: utf-8 -*-
"""
passive_holdings.py — 每天把「規模 >= 500 億的被動式台股 ETF」的持股明細存成檔案，供日後逐日對照變化。

為什麼要存：被動 ETF 的投信官網只提供「最新一天」或「查得到單日」的持股，沒有「變化」。
要看 0050／0056／00940 這類 ETF 每天動了哪些個股，只能自己每天存一份，隔天起兩份相減。
（一般共同基金沒有每日持股，不在範圍；槓桿／反向／債券／國外成分股型沒有台股個股買賣，也不收。）

資料夾：passive_snapshots/YYYY-MM-DD.json（一天一份，所有 ETF 放一起；格式仿 snapshots/）
  {
    "date": "2026-12-17",
    "etfs": {
      "0050": {
        "name": "元大台灣50", "issuer": "yuanta",
        "units": 1234567000,          # 基金在外流通單位數（單位，不是張）
        "aum": 2334411000000,         # 基金淨資產（元），來源是投信自己公布的
        "nav": 58.62,
        "fetchedAt": "2026-12-17T21:02:11+08:00",
        "holdings": [{"code": "2330", "name": "台積電", "shares": 112920064, "weight": 59.14}, ...]
      }, ...
    }
  }
  只收股票列（代號 4~6 碼）；期貨、現金、附買回不收。「資料日」一律以來源檔內標示的日期為準。

來源（全部不需登入）：
  國泰   cwapi GetETFDetailStockList／GetETFAssets   （00878 00881 00922；要帶 alloc_sources.CATHAY_HDR）
  復華   fhtrust assetsExcel/ETF21/{yyyymmdd}        （00929）
  群益   CFWeb/api/etf/buyback（JSON）               （00919 00927；date 填「資料日的下一個交易日」）
  凱基   kgifund DownLoadRedemptionExcel（xlsx）     （009816；queryDate 填「資料日的下一個交易日」）
  中信   ctbcinvestments ETFHoldingWeight            （00891；StartDate 填資料日）
  大華銀 uobam WebSitePcfRequest                     （00918；pcfDate 填「資料日的下一個交易日」）
  富邦   websys.fsit.com.tw Assets.aspx              （006208 0052；只有最新一天）
  元大   yuantaetfs.com Nuxt SSR（Playwright）       （0050 0056 00713 00940；只有最新一天）
  只有最新一天的來源，補抓過去日期時會略過（來源日期 != 目標日就不存）。

用法：
  python passive_holdings.py                    # 抓最近一個已收盤交易日（排程每輪呼叫，已存的 ETF 不重抓）
  python passive_holdings.py --date 2026-12-17  # 指定資料日
  python passive_holdings.py --days 5           # 往前補最近 5 個交易日（只有最新一天的來源會略過）
  python passive_holdings.py --diff 0056        # 看 0056 最新一天相對前一份的持股變化
  python passive_holdings.py --diff 0056 --date 2026-12-17
  python passive_holdings.py --list             # 列出追蹤清單

新增追蹤的 ETF：在 PASSIVE 加一列（發行商與參數見各 fetch_*），規模檢查見 passive_aum_watch.py。
結束碼：有來源丟例外（版面改了、網路錯誤）或 22:00 後仍缺資料 → 1（run_summary 會發 Telegram）。
"""

import argparse
import html as _html
import io
import json
import logging
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

os.chdir(os.path.dirname(os.path.abspath(__file__)))

import tw_calendar

TPE = timezone(timedelta(hours=8))
OUT_DIR = "passive_snapshots"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
CLOSE_HOUR = 15          # 台灣時間 15:00 後才把「今天」當成目標資料日
LATE_HOUR = 22           # 22:00 後還缺資料就算異常（結束碼 1）
MIN_HOLDINGS = 5         # 少於這個數量視為解析失敗，不存

log = logging.getLogger("passive_holdings")


# --------------------------------------------------------------------------
# 追蹤清單：代號 -> (名稱, 發行商, 參數)。規模 >= 500 億的被動式台股 ETF（2026-12-18 盤點）
# --------------------------------------------------------------------------
PASSIVE = {
    "0050":   ("元大台灣50", "yuanta", {}),
    "0056":   ("元大高股息", "yuanta", {}),
    "00713":  ("元大台灣高息低波", "yuanta", {}),
    "00940":  ("元大台灣價值高息", "yuanta", {}),
    "00878":  ("國泰永續高股息", "cathay", {"fund": "CN"}),
    "00881":  ("國泰台灣科技龍頭", "cathay", {"fund": "CR"}),
    "00922":  ("國泰台灣領袖50", "cathay", {"fund": "DO"}),
    "00929":  ("復華台灣科技優息", "fhtrust", {"fund": "ETF21"}),
    "00919":  ("群益台灣精選高息", "capital", {"fund": "195"}),
    "00927":  ("群益半導體收益", "capital", {"fund": "366"}),
    "006208": ("富邦台50", "fubon", {}),
    "0052":   ("富邦科技", "fubon", {}),
    "009816": ("凱基台灣TOP50", "kgi", {"fund": "J023"}),
    "00918":  ("大華優利高填息30", "uob", {"fund": "88329556"}),
    "00891":  ("中信關鍵半導體", "ctbc", {"fund": "E0017"}),
}


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def _int(s):
    """'1,234.00'／'NT$ 1,234'／'TWD 12' → int；空值回 None。"""
    s = re.sub(r"[^\d.\-]", "", str(s if s is not None else ""))
    if s in ("", "-", "."):
        return None
    return int(float(s))


def _float(s):
    s = re.sub(r"[^\d.\-]", "", str(s if s is not None else ""))
    return float(s) if s not in ("", "-", ".") else None


def _is_stock(code):
    return bool(re.fullmatch(r"\d{4,6}[A-Z]?", str(code).strip()))


def _http(url, headers=None, data=None, timeout=30, retries=2):
    """GET／POST，暫時性錯誤（逾時、5xx、斷線）重試；其餘錯誤直接丟。"""
    h = {"User-Agent": UA}
    h.update(headers or {})
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise
            last = e
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            last = e
        if i < retries:
            time.sleep(3 * (i + 1))
    raise last


def _json(url, headers=None, body=None, **kw):
    data = None
    h = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    return json.loads(_http(url, h, data, **kw))


def _holding(code, name, shares, weight):
    return {"code": str(code).strip(), "name": str(name).strip(),
            "shares": int(shares), "weight": round(float(weight), 4) if weight is not None else None}


def _result(data_date, holdings, units=None, aum=None, nav=None):
    return {"dataDate": data_date, "units": units, "aum": aum, "nav": nav, "holdings": holdings}


def _next(d):
    return tw_calendar.next_trading_day(d)


# --------------------------------------------------------------------------
# 各投信 fetcher：fetch_xxx(code, params, target:date) -> dict | None
#   None = 來源還沒有 target 這天的資料（正常，下一輪再試）；格式不對／網路錯誤 = 丟例外
# --------------------------------------------------------------------------
def fetch_cathay(code, p, target):
    from alloc_sources import CATHAY_HDR
    base = "https://cwapi.cathaysite.com.tw/api/ETF/"
    ymd = target.strftime("%Y/%m/%d")

    def g(path):
        q = urllib.parse.urlencode({"FundCode": p["fund"], "SearchDate": ymd})
        return _json(f"{base}{path}?{q}", CATHAY_HDR)

    r = g("GetETFDetailStockList")
    if r.get("returnCode") != "2000" or not r.get("result"):
        return None
    a = g("GetETFAssets").get("result") or {}
    if a.get("preDate") != ymd:          # 查無該日時 API 會回別天，必須核對
        return None
    hs = [_holding(it["stockCode"], it["stockName"], _int(it["volumn"]), _float(it.get("weights")))
          for it in r["result"] if _is_stock(it.get("stockCode") or "")]
    return _result(target.isoformat(), hs, _int(a.get("fundOutstandingShares")),
                   _int(a.get("fundNav")), _float(a.get("fundPerNav")))


def fetch_fhtrust(code, p, target):
    import pandas as pd
    url = f"https://www.fhtrust.com.tw/api/assetsExcel/{p['fund']}/{target.strftime('%Y%m%d')}"
    raw = _http(url)
    if raw[:2] != b"PK":
        return None
    df = pd.read_excel(io.BytesIO(raw), header=None, dtype=str)
    m = re.search(r"(\d{4})/(\d{2})/(\d{2})", str(df.iloc[2, 0]))
    if not m or f"{m.group(1)}-{m.group(2)}-{m.group(3)}" != target.isoformat():
        return None
    hs = []
    for _, r in df.iloc[11:].iterrows():
        c = str(r[0]).strip()
        if _is_stock(c) and str(r[2]) != "nan":
            hs.append(_holding(c, r[1], _int(r[2]), _float(r[4])))
    return _result(target.isoformat(), hs, _int(df.iloc[6, 0]), _int(df.iloc[4, 0]), _float(df.iloc[8, 0]))


def fetch_capital(code, p, target):
    d = _json("https://www.capitalfund.com.tw/CFWeb/api/etf/buyback",
              body={"fundId": p["fund"], "date": _next(target).isoformat()}).get("data") or {}
    pcf = d.get("pcf") or {}
    if pcf.get("date2") != target.isoformat():   # date2 = 資料日（date1 是清單生效日）
        return None
    hs = [_holding(s["stocNo"], s["stocName"], s["share"], s.get("weight"))
          for s in d.get("stocks") or [] if _is_stock(s.get("stocNo") or "")]
    return _result(target.isoformat(), hs, _int(pcf.get("totUnit")), _int(pcf.get("nav")), _float(pcf.get("pUnit")))


def fetch_kgi(code, p, target):
    import pandas as pd
    q = urllib.parse.quote(_next(target).strftime("%m/%d/%Y") + " 00:00:00")
    raw = _http(f"https://www.kgifund.com.tw/Fund/DownLoadRedemptionExcel?fundID={p['fund']}&queryDate={q}",
                {"Referer": "https://www.kgifund.com.tw/Fund/RedemptionList"})
    if raw[:2] != b"PK":
        return None
    summ = pd.read_excel(io.BytesIO(raw), sheet_name="申購買回清單公告", header=None)
    data_date = aum = units = nav = None
    for _, row in summ.iterrows():
        label = str(row.iloc[0]) if pd.notna(row.iloc[0]) else ""
        val = str(row.iloc[1]) if summ.shape[1] > 1 and pd.notna(row.iloc[1]) else ""
        if "每受益權單位淨資產價值" in label:
            m = re.search(r"\((\d{4})/(\d{1,2})/(\d{1,2})\)", label)
            if m:
                data_date = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
            nav = _float(val)
        elif "基金淨資產價值" in label:
            aum = _int(val)
        elif "已發行受益權單位總數" in label:
            units = _int(val)
    if data_date != target.isoformat():
        return None
    df = pd.read_excel(io.BytesIO(raw), sheet_name="股票", header=0, dtype=str)
    hs = []
    for _, row in df.iterrows():
        c = str(row.iloc[0]).strip() if pd.notna(row.iloc[0]) else ""
        if _is_stock(c):
            hs.append(_holding(c, row.iloc[1], _int(row.iloc[2]), _float(row.iloc[3])))
    return _result(data_date, hs, units, aum, nav)


def fetch_ctbc(code, p, target):
    base = "https://www.ctbcinvestments.com.tw/API"
    hdr = {"Referer": "https://www.ctbcinvestments.com/"}
    tk = _json(f"{base}/home/AuthToken?token=www.ctbcinvestments.com", hdr,
               body={"token": "www.ctbcinvestments.com"})["Data"]["token"]
    r = _json(f"{base}/etf/ETFHoldingWeight?token={urllib.parse.quote(tk, safe='')}", hdr,
              body={"token": tk, "FID": p["fund"], "StartDate": target.strftime("%Y/%m/%d")})
    if r.get("ResultCode") != 0:
        return None
    d = r["Data"]
    fa = (d.get("FundAssets") or [{}])[0]
    if str(fa.get("NAV_DT", ""))[:10] != target.isoformat():
        return None
    sec = next((x for x in d.get("FundAssetsDetail") or [] if x.get("Code") == "STOCK"), None)
    hs = [_holding(i["code_"], i["name_"], _int(i["qty_"]), _float(i.get("weights_")))
          for i in (sec or {}).get("Data", []) if _is_stock(i.get("code_") or "")]
    return _result(target.isoformat(), hs, _int(fa.get("基金在外流通單位數")), _int(fa.get("基金淨資產")),
                   _float(fa.get("基金每單位淨值")))


def fetch_uob(code, p, target):
    d = _json(f"https://www.uobam.com.tw/json/reply/WebSitePcfRequest?fundID={p['fund']}"
              f"&pcfDate={_next(target).strftime('%Y/%m/%d')}")
    m = re.search(r"(\d{10,})", str(d.get("datadate") or ""))
    if not m:
        return None
    data_date = datetime.fromtimestamp(int(m.group(1)) / 1000, tz=TPE).date().isoformat()
    if data_date != target.isoformat():
        return None
    hs = [_holding(s["code"], s["cName"], _int(s["qty"]), _float(s.get("weight")))
          for s in d.get("result") or [] if s.get("kind") == "stock" and _is_stock(s.get("code") or "")]
    return _result(data_date, hs, _int(d.get("totalIssues")), _int(d.get("totalAV")), _float(d.get("nav")))


def fetch_fubon(code, p, target):
    page = _http(f"https://websys.fsit.com.tw/FubonETF/Fund/Assets.aspx?stkId={code}").decode("utf-8", "replace")
    m = re.search(r"資料日期[：:]\s*(\d{4})/(\d{2})/(\d{2})", page)
    if not m or f"{m.group(1)}-{m.group(2)}-{m.group(3)}" != target.isoformat():
        return None            # 富邦只有最新一天；日期不符＝還沒更新或在補過去的日期

    def after(label):
        mm = re.search(re.escape(label) + r"[^<]*</[^>]+>\s*<[^>]+>\s*([\d,\.]+)", page)
        return mm.group(1) if mm else None

    tbl = page[page.find("股票代碼"):] if "股票代碼" in page else ""
    row = re.compile(r'<tr>\s*<td class="tac">(\w+)</td>\s*<td>([^<]+)</td>\s*<td class="tac">([\d,]+)</td>'
                     r'\s*<td class="tac">[\d,]+</td>\s*<td class="tac">([\d.]+)</td>')
    hs = [_holding(c, _html.unescape(n), _int(s), _float(w)) for c, n, s, w in row.findall(tbl) if _is_stock(c)]
    return _result(target.isoformat(), hs, _int(after("基金在外流通單位數")), _int(after("基金淨資產")),
                   _float(after("基金每單位淨值")))


def fetch_yuanta_batch(codes, target):
    """元大：官網是 Nuxt SSR，持股在 window.__NUXT__（StockWeights、PCF），只有最新一天。一個瀏覽器抓全部。
    回傳 {code: result|None|Exception}。"""
    from playwright.sync_api import sync_playwright
    out = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_context().new_page()
            for code in codes:
                try:
                    page.goto(f"https://www.yuantaetfs.com/product/detail/{code}/ratio",
                              wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_function(
                        "()=>window.__NUXT__&&JSON.stringify(window.__NUXT__).includes('StockWeights')", timeout=40000)
                    s = page.evaluate("()=>JSON.stringify(window.__NUXT__)")
                    i = s.index('"StockWeights":[') + len('"StockWeights":')
                    depth, j = 0, i
                    for k in range(i, len(s)):
                        if s[k] == "[":
                            depth += 1
                        elif s[k] == "]":
                            depth -= 1
                            if depth == 0:
                                j = k + 1
                                break
                    sw = json.loads(s[i:j])
                    pcf = re.search(r'"PCF":\{[^}]*?"trandate":"(\d{8})"[^}]*?"totalav":(\d+),"osunit":(\d+)(?:,"nav":([\d.]+))?', s)
                    if not pcf:
                        raise ValueError("找不到 PCF 區塊")
                    d = f"{pcf.group(1)[:4]}-{pcf.group(1)[4:6]}-{pcf.group(1)[6:]}"
                    if d != target.isoformat():
                        out[code] = None
                        continue
                    hs = [_holding(x["code"], x["name"], x["qty"], x.get("weights"))
                          for x in sw if _is_stock(x.get("code") or "") and x.get("qty")]
                    out[code] = _result(d, hs, int(pcf.group(3)), int(pcf.group(2)),
                                        float(pcf.group(4)) if pcf.group(4) else None)
                except Exception as e:      # 單檔失敗不影響其他檔
                    out[code] = e
        finally:
            browser.close()
    return out


FETCHERS = {"cathay": fetch_cathay, "fhtrust": fetch_fhtrust, "capital": fetch_capital, "kgi": fetch_kgi,
            "ctbc": fetch_ctbc, "uob": fetch_uob, "fubon": fetch_fubon}


# --------------------------------------------------------------------------
# 存檔
# --------------------------------------------------------------------------
def path_for(d):
    return os.path.join(OUT_DIR, f"{d}.json")


def load_day(d):
    p = path_for(d)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def save_day(d, doc):
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = path_for(d) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path_for(d))


def saved_dates():
    if not os.path.isdir(OUT_DIR):
        return []
    return sorted(f[:-5] for f in os.listdir(OUT_DIR) if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json", f))


def validate(code, res):
    hs = res["holdings"]
    if len(hs) < MIN_HOLDINGS:
        raise ValueError(f"{code} 只解析到 {len(hs)} 檔持股，版面可能改了")
    if len({h["code"] for h in hs}) != len(hs):
        raise ValueError(f"{code} 持股代號重複")


def target_date(now=None):
    """已收盤、資料應該出來的最近一個交易日：交易日 15:00 後＝今天，否則＝上一個交易日。"""
    now = now or datetime.now(TPE)
    today = now.date()
    if tw_calendar.is_trading_day(today):
        return today if now.hour >= CLOSE_HOUR else tw_calendar.prev_trading_day(today)
    return tw_calendar.last_trading_day(today)


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def collect(target, only=None):
    """抓 target 這天還沒存的 ETF；回傳 (新增清單, 還沒更新清單, 錯誤清單)。"""
    doc = load_day(target.isoformat()) or {"date": target.isoformat(), "etfs": {}}
    todo = [c for c in PASSIVE if c not in doc["etfs"] and (not only or c in only)]
    added, pending, errors = [], [], []
    if not todo:
        return added, pending, errors

    results = {}
    yuanta = [c for c in todo if PASSIVE[c][1] == "yuanta"]
    for c in todo:
        name, issuer, params = PASSIVE[c]
        if issuer == "yuanta":
            continue
        try:
            results[c] = FETCHERS[issuer](c, params, target)
        except Exception as e:
            results[c] = e
    if yuanta:
        try:
            results.update(fetch_yuanta_batch(yuanta, target))
        except Exception as e:
            results.update({c: e for c in yuanta})

    now = datetime.now(TPE).isoformat(timespec="seconds")
    for c in todo:
        name, issuer, _ = PASSIVE[c]
        res = results.get(c)
        # 凱基等投信在清單還沒公布時回 404：等同「尚未更新」；真的壞掉（網址改了）會在 22:00 後被「仍缺資料」抓到
        if res is None or (isinstance(res, urllib.error.HTTPError) and res.code == 404):
            pending.append(c)
            continue
        try:
            if isinstance(res, Exception):
                raise res
            validate(c, res)
        except Exception as e:
            errors.append((c, f"{type(e).__name__}: {e}"))
            continue
        doc["etfs"][c] = {"name": name, "issuer": issuer, "units": res["units"], "aum": res["aum"],
                          "nav": res["nav"], "fetchedAt": now, "holdings": res["holdings"]}
        added.append(c)
    if added:
        save_day(target.isoformat(), doc)
    return added, pending, errors


def run(args):
    if args.date:
        end = date.fromisoformat(args.date)
    else:
        end = target_date()
    days = [end]
    while len(days) < args.days:
        days.append(tw_calendar.prev_trading_day(days[-1]))
    only = set(args.only) if args.only else None
    bad = False
    for d in reversed(days):
        added, pending, errors = collect(d, only)
        have = len((load_day(d.isoformat()) or {}).get("etfs", {}))
        print(f"[{d}] 已存 {have}/{len(PASSIVE)} 檔；本輪新增 {len(added)}"
              + (f"：{' '.join(added)}" if added else ""))
        if pending:
            print(f"    來源尚無此日資料：{' '.join(pending)}")
        for c, msg in errors:
            print(f"    !! {c} {PASSIVE[c][0]} 失敗：{msg}")
            log.error("%s %s", c, msg)
        if errors:
            bad = True
        late = (not args.date) and d == end and datetime.now(TPE).hour >= LATE_HOUR \
            and datetime.now(TPE).date() == d
        if pending and late and len(days) == 1:
            print(f"    !! {LATE_HOUR}:00 後仍缺 {len(pending)} 檔")
            bad = True
    return 1 if bad else 0


# --------------------------------------------------------------------------
# 比對：--diff
# --------------------------------------------------------------------------
def looks_proportional(now, was, units_now, units_was):
    """持股變動是否「整份清單等比例放大／縮小」（比例與基金單位數變動一致）。
    這是申購／買回造成的清單縮放：實物申購時股票沒有經過市場，不會出現在投信買賣超；
    現金申購時 ETF 會照比例在市場買進，才會出現在投信買賣超 —— 光看持股分辨不出是哪一種。
    now／was：{代號: 股數}。"""
    if not units_now or not units_was or units_now == units_was:
        return False
    uchg = units_now / units_was - 1
    changed = [c for c in set(now) | set(was) if now.get(c, 0) != was.get(c, 0)]
    ratios = [now[c] / was[c] - 1 for c in changed if now.get(c) and was.get(c)]
    if len(ratios) < 5 or len(changed) < 0.8 * len(now):
        return False
    return statistics.median(abs(r - uchg) for r in ratios) < 0.003


def inkind_codes(now, was, units_now, units_was):
    """整份清單等比例變動時，回傳「自己的變動比例也和單位數一致」的代號（視為實物申購／買回）。
    同一天被剔除、納入或另外加減碼的比例對不上，不在集合內 → 仍算市場買賣。清單不成比例就回傳空集合。"""
    if not looks_proportional(now, was, units_now, units_was):
        return set()
    uchg = units_now / units_was - 1
    return {c for c in set(now) & set(was) if was[c] and now[c] != was[c] and abs(now[c] / was[c] - 1 - uchg) < 0.003}


def diff_report(code, d=None):
    dates = saved_dates()
    if d:
        dates = [x for x in dates if x <= d]
    dates = [x for x in dates if code in (load_day(x) or {}).get("etfs", {})]
    if len(dates) < 2:
        print(f"{code} 只有 {len(dates)} 天資料，無法比對（至少要兩天）。")
        return 1
    d1, d0 = dates[-1], dates[-2]
    a, b = load_day(d0)["etfs"][code], load_day(d1)["etfs"][code]
    pa = {h["code"]: h for h in a["holdings"]}
    pb = {h["code"]: h for h in b["holdings"]}
    u0, u1 = a.get("units"), b.get("units")
    uchg = (u1 / u0 - 1) if u0 and u1 else None
    print(f"# {code} {b['name']}  {d0} → {d1}")
    if uchg is not None:
        print(f"基金單位 {u0:,} → {u1:,}（{uchg:+.3%}）")
    rows = []
    for c in set(pa) | set(pb):
        s0, s1 = pa.get(c, {}).get("shares", 0), pb.get(c, {}).get("shares", 0)
        if s0 != s1:
            rows.append((c, (pb.get(c) or pa.get(c))["name"], s0, s1))
    unchanged = len([c for c in pa if c in pb and pa[c]["shares"] == pb[c]["shares"]])
    print(f"持股 {len(pa)} → {len(pb)} 檔；股數有變 {len(rows)} 檔、沒變 {unchanged} 檔")
    if looks_proportional({c: h["shares"] for c, h in pa.items()}, {c: h["shares"] for c, h in pb.items()}, u0, u1):
        print(f"⚠ 多數持股變動比例與單位數變動（{uchg:+.3%}）幾乎一致 → 疑似申購／買回的實物交付，不是經理人買賣")
    rows.sort(key=lambda r: -abs(r[3] - r[2]))
    print(f"{'代號':<7}{'名稱':<10}{'前':>14}{'後':>14}{'增減(張)':>11}{'%':>9}")
    for c, n, s0, s1 in rows[:30]:
        pct = f"{(s1 / s0 - 1):+.2%}" if s0 else "新增"
        print(f"{c:<7}{n:<10}{s0:>14,}{s1:>14,}{(s1 - s0) / 1000:>+11,.0f}{pct:>9}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--date", help="資料日 YYYY-MM-DD（預設：最近一個已收盤交易日）")
    ap.add_argument("--days", type=int, default=1, help="往前補幾個交易日（含 --date 那天）")
    ap.add_argument("--only", nargs="+", help="只抓這幾檔")
    ap.add_argument("--diff", metavar="ETF", help="看某檔最新一天相對前一份的持股變化")
    ap.add_argument("--list", action="store_true", help="列出追蹤清單")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    if args.list:
        for c, (n, i, p) in PASSIVE.items():
            print(f"{c:<8}{n:<14}{i:<8}{p}")
        return 0
    if args.diff:
        return diff_report(args.diff, args.date)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
