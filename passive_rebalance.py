# -*- coding: utf-8 -*-
"""
passive_rebalance.py — 記錄被動式 ETF 的「換股」：官方公告的日期與標的，以及我們自己從每日持股偵測到的實際調整。

被動 ETF 不會天天買賣，只有指數成分股「定期審核」生效時才換股（高股息類還有分批過渡）。
官網（投信）通常不公布換股名單，名單由「編製指數的公司」公告，所以這裡抓的是官方公告來源：

  A. 臺灣指數公司（TIP）「技術通知」PDF  — taiwanindex.com.tw ／ backend.taiwanindex.com.tw
       00919 精選高息、00927 半導體收益、00713 高息低波、00929 科技優息、00918 優選股利高填息30、
       009816 TOP50、00881 科技龍頭通訊、00940 價值高息
       內容：發布日、生效日（××日收盤後生效＝次一交易日起）、成分股納入／刪除、審核資料日
  B. 臺灣證交所×富時國際（FTSE）定期審核結果 — 由臺灣指數公司新聞稿公布（內文是文字）
       臺灣50指數（0050、006208）、臺灣高股息指數（0056，含 5 個交易日過渡期）、臺灣資訊科技指數（0052）
       內容還有候補名單
  C. 沒有官方來源可抓：00878、00922（MSCI 指數）、00891（指數方未查到）→ 只靠 D

  D. 偵測（passive_snapshots/ 每日持股相鄰兩天相比）：持股新增／消失＝「換股」；沒有進出但多數個股股數變動、
     且不是申購買回的等比例縮放＝「調倉」（權重調整或過渡期）。這是實際發生的日期與標的，也拿來和 A、B 對帳。

輸出 passive_rebalances.json：
  official  官方公告（每筆：公告日、生效日、納入、刪除、候補、對應 ETF、來源網址、偵測到的實際日期 seen）
  detected  實際偵測到的換股／調倉（日期、ETF、新增、消失、變動檔數、單位數變動、股數變動最大的幾檔）
  processed 已處理過的公告編號（增量更新用）

用法：
  python passive_rebalance.py                    # 抓新的官方公告 ＋ 偵測 ＋ 對帳（排程每輪呼叫；已處理的不重抓）
  python passive_rebalance.py --since 2026-01-01 # 首次／補歷史：抓這個日期之後的公告（預設近 14 天，首次無檔案則 2026-01-01）
  python passive_rebalance.py --list             # 列出近期與即將生效的換股（不連網）
  python passive_rebalance.py --list --etf 0056  # 只看某檔
  python passive_rebalance.py --no-notify        # 有新公告也不發 Telegram
結束碼：來源格式解析失敗 → 1（run_summary 會通知）；被官網限流（HTTP 429）→ 本輪停手、下一輪續抓，結束碼 0。
"""

import argparse
import html as _html
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

os.chdir(os.path.dirname(os.path.abspath(__file__)))

import passive_holdings as ph

TPE = timezone(timedelta(hours=8))
OUT = "passive_rebalances.json"
UA = ph.UA
TIP_BACKEND = "https://backend.taiwanindex.com.tw/api"
NOTICE_LIST = TIP_BACKEND + "/downloads/technical_notices?per_page=100&page={page}"
NOTICE_FILE = TIP_BACKEND + "/downloadFile/TechnicalNotices/{id}/tw"
NEWS_LIST = TIP_BACKEND + "/media_event/news?page={page}&per_page=50"
NEWS_URL = "https://taiwanindex.com.tw/news/{id}"
DEFAULT_LOOKBACK_DAYS = 14
FIRST_RUN_SINCE = "2026-01-01"
DL_GAP = 2.0                 # 下載 PDF 的間隔（秒）；官網連續下載會回 429
MAX_DETECT_DAYS = 400

# 臺灣指數公司技術通知：(中文指數名稱關鍵字, 英文標題關鍵字（只用來決定要不要下載）, 追蹤它的 ETF)
TIP_INDEXES = [
    ("特選臺灣上市上櫃精選高息指數", "Taiwan Select High Dividend Index", ["00919"]),
    ("特選臺灣上市上櫃半導體收益指數", "Semiconductor Dividend Yield", ["00927"]),
    ("特選高股息低波動股價指數", "High Dividend Minimum Variance", ["00713"]),
    ("特選臺灣上市上櫃科技優息指數", "Technology Dividend Highlight", ["00929"]),
    ("特選臺灣上市上櫃優選股利高填息30指數", "High Dividend Recovery 30", ["00918"]),
    ("特選臺灣TOP 50報酬指數", "Taiwan TOP 50 Total Return", ["009816"]),
    ("特選臺灣上市上櫃FactSet科技龍頭通訊指數", "Technology Leader & Communications", ["00881"]),
    ("特選臺灣價值高息指數", "Taiwan Value High Dividend", ["00940"]),
]
# 臺灣證交所×富時：新聞稿裡的指數名稱 → ETF
FTSE_INDEXES = {"臺灣50指數": ["0050", "006208"], "臺灣高股息指數": ["0056"], "臺灣資訊科技指數": ["0052"]}
NO_OFFICIAL_SOURCE = {"00878": "MSCI 指數（未接 MSCI 公告）", "00922": "MSCI 臺灣領袖50精選指數（未接 MSCI 公告）",
                      "00891": "指數編製方未查到"}


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
class RateLimited(Exception):
    pass


def _get(url, headers=None, timeout=30):
    h = {"User-Agent": UA, "Referer": "https://taiwanindex.com.tw/", "ti-language": "zh"}
    h.update(headers or {})
    last = None
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise RateLimited(url)
            if e.code < 500:
                raise
            last = e
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            last = e
        time.sleep(3 * (i + 1))
    raise last


def _iso(y, m, d):
    return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"


def _html_text(h):
    t = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</tr>|</td>|</h\d>", "\n", h or "")
    return _html.unescape(re.sub(r"<[^>]+>", "", t))


def load():
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            return json.load(f)
    return {"official": [], "detected": [], "processed": {"tip": [], "ftse": []}}


def _fingerprint(doc):
    return json.dumps({k: v for k, v in doc.items() if k != "updated"}, sort_keys=True, ensure_ascii=False)


def save(doc):
    doc["updated"] = datetime.now(TPE).isoformat(timespec="seconds")
    doc["official"].sort(key=lambda e: (e["published"], e["id"]), reverse=True)
    doc["detected"].sort(key=lambda e: (e["date"], e["etf"]), reverse=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)


# --------------------------------------------------------------------------
# A. 臺灣指數公司技術通知
# --------------------------------------------------------------------------
def parse_tip_notice(text):
    """中文技術通知 PDF 純文字 → dict。解析不出指數名稱回 None。"""
    flat = re.sub(r"\s+", "", text)      # 舊版通知日期、指數名稱裡有多餘空白（「2026年6月 2日」「高填息 30 指數」）
    m = re.search(r"「(.+?)」", flat)
    if not m:
        return None
    ev = {"index": m.group(1)}
    m = re.search(r"將自(\d{4})年(\d{1,2})月(\d{1,2})日\(星期.\)交易結束後生效", flat)
    ev["afterClose"] = _iso(*m.groups()) if m else None
    m = re.search(r"亦即自(\d{4})年(\d{1,2})月(\d{1,2})日", flat)
    ev["effective"] = _iso(*m.groups()) if m else None
    m = re.search(r"定審資料日[(（](\d{4})(\d{2})(\d{2})[)）]", flat)
    ev["refDate"] = _iso(*m.groups()) if m else None

    def block(header, stop):
        """PDF 把「2376 技嘉、2451 創見…」硬折行（連代號都會被折斷），所以先把區塊接成一整串再以「、」切開。"""
        buf, on = [], False
        for ln in text.split("\n"):
            ln = ln.strip()
            if re.match(header, ln):          # 要連「（檔數）」一起比：說明文字「成分股納入和刪除之變動…」也是「成分股納入」開頭
                on = True
                continue
            if on and (re.match(stop, ln) or re.match(r"^\*\s*註", ln) or ln.startswith("如欲取得")):
                break
            if on:
                buf.append(ln)
        out = []
        for tok in "".join(buf).split("、"):
            mm = re.match(r"^(\d{4,6}[A-Z]?)\s*(.+)$", tok.strip())
            if mm:
                out.append({"code": mm.group(1), "name": mm.group(2).strip()})
        return out

    m = re.search(r"設有\s*(\d+)\s*個交易日的指數調整過渡期", flat)
    ev["transitionDays"] = int(m.group(1)) if m else 0
    ev["inclusions"] = block(r"^成分股納入\s*[（(]\d+[)）]", r"^成分股刪除\s*[（(]")
    ev["exclusions"] = block(r"^成分股刪除\s*[（(]\d+[)）]", r"\Z\A")
    return ev


def _pdf_text(raw):
    import pdfplumber
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages)


def _transition_dates(effective, n):
    """生效日（含）起連續 n 個交易日；n<=1 或沒有生效日回空。"""
    if not effective or n <= 1:
        return []
    import tw_calendar
    d = date.fromisoformat(effective)
    out = [d.isoformat()]
    while len(out) < n:
        d = tw_calendar.next_trading_day(d)
        out.append(d.isoformat())
    return out


def collect_tip(doc, since, new_events, errors):
    done = set(doc["processed"]["tip"])
    cands = []
    page = 1
    while True:
        d = json.loads(_get(NOTICE_LIST.format(page=page), {"ti-language": "en"}))
        rows = d.get("data") or []
        for x in rows:
            if x["publish_date"].replace("/", "-") < since:
                continue
            if x.get("category") != "Review Only":
                continue
            nid = x["url"].rstrip("/").split("/")[-2]
            if nid in done:
                continue
            if any(en.lower() in x["title"].lower() for _, en, _ in TIP_INDEXES):
                cands.append((nid, x))
        if not rows or rows[-1]["publish_date"].replace("/", "-") < since or page >= (d.get("meta") or {}).get("last_page", 1):
            break
        page += 1
    for nid, x in sorted(cands, key=lambda c: c[0]):
        try:
            time.sleep(DL_GAP)
            ev = parse_tip_notice(_pdf_text(_get(NOTICE_FILE.format(id=nid))))
        except RateLimited:
            print(f"  TIP 官網限流（429），剩 {len([c for c in cands if c[0] > nid])} 份留到下一輪")
            return
        except Exception as e:
            errors.append(f"TIP 技術通知 {nid} 解析失敗：{type(e).__name__}: {e}")
            continue
        if not ev:
            errors.append(f"TIP 技術通知 {nid} 找不到指數名稱")
            continue
        etfs = next((e for zh, _, e in TIP_INDEXES if zh.replace(" ", "") in ev["index"]), None)
        done.add(nid)
        doc["processed"]["tip"].append(nid)
        if not etfs:        # 英文標題相近但不是我們追蹤的指數
            continue
        rec = {"id": f"tip-{nid}", "source": "臺灣指數公司技術通知", "published": x["publish_date"].replace("/", "-"),
               "index": ev["index"], "etfs": etfs, "afterClose": ev["afterClose"], "effective": ev["effective"],
               "refDate": ev["refDate"], "inclusions": ev["inclusions"], "exclusions": ev["exclusions"], "waitlist": [],
               "transition": _transition_dates(ev["effective"], ev["transitionDays"]), "url": NOTICE_FILE.format(id=nid),
               "seen": []}
        doc["official"].append(rec)
        new_events.append(rec)


# --------------------------------------------------------------------------
# B. 臺灣證交所×富時國際（臺灣指數公司新聞稿）
# --------------------------------------------------------------------------
def _items(seg):
    return [{"code": c, "name": n.strip(" 、，,。")} for n, c in re.findall(r"([^、，,]+?)\((\d{4,6}[A-Z]?)\)", seg)]


def parse_ftse_news(text):
    """新聞稿文字 → {生效日, 過渡期, 資料日, 指數名稱: {納入, 刪除, 候補}}。"""
    flat = re.sub(r"\s+", "", text)
    out = {"afterClose": None, "effective": None, "transition": [], "refDate": None, "indexes": {}}
    m = re.search(r"將自(\d{4})年(\d{1,2})月(\d{1,2})日（星期.）交易結束後生效", flat)
    out["afterClose"] = _iso(*m.groups()) if m else None
    m = re.search(r"亦即自(\d{4})年(\d{1,2})月(\d{1,2})日", flat)
    out["effective"] = _iso(*m.groups()) if m else None
    m = re.search(r"依據(\d{4})年(\d{1,2})月(\d{1,2})日資料", flat)
    out["refDate"] = _iso(*m.groups()) if m else None
    m = re.search(r"過渡期間生效日為(\d{4})年(\d{1,2})月(.+?)。", flat)
    if m:
        y, mo, rest = int(m.group(1)), int(m.group(2)), m.group(3)
        out["transition"] = [_iso(y, mo, int(x)) for x in re.findall(r"(\d{1,2})日", rest)]
    cur = None
    for ln in (l.strip() for l in text.split("\n")):
        # 版面有兩種：「臺灣50指數／成分股納入：…」與「一、臺灣50指數／(一)成分股納入：…」
        ln = re.sub(r"^[一二三四五六七八九十]+、", "", re.sub(r"^[(（][一二三四五六七八九十]+[)）]", "", ln)).strip()
        if not ln:
            continue
        if re.fullmatch(r"臺灣[^：:]{2,12}指數", ln):
            cur = ln
            out["indexes"].setdefault(cur, {"inclusions": [], "exclusions": [], "waitlist": []})
        elif cur and ln.startswith("成分股納入"):
            out["indexes"][cur]["inclusions"] = _items(ln.split("：", 1)[-1])
        elif cur and ln.startswith("成分股刪除"):
            out["indexes"][cur]["exclusions"] = _items(ln.split("：", 1)[-1])
        elif cur and ln.startswith("候補名單"):
            out["indexes"][cur]["waitlist"] = _items(ln.split("：", 1)[-1])
    return out


def collect_ftse(doc, since, new_events, errors):
    done = set(doc["processed"]["ftse"])
    page = 1
    while True:
        d = json.loads(_get(NEWS_LIST.format(page=page)))
        rows = d.get("data") or []
        for x in rows:
            pub = x["publish_time"][:10].replace("/", "-")
            if pub < since:
                continue
            nid = str(x["id"])
            if nid in done or "臺灣高股息指數" not in x["title"] or "審核結果" not in x["title"]:
                continue
            p = parse_ftse_news(_html_text(x["description"]))
            hit = [k for k in p["indexes"] if k in FTSE_INDEXES]
            if not hit or not p["effective"]:
                errors.append(f"富時審核新聞 {nid} 解析不出指數區塊或生效日（版面改了？）")
                continue
            done.add(nid)
            doc["processed"]["ftse"].append(nid)
            for k in hit:
                v = p["indexes"][k]
                rec = {"id": f"ftse-{nid}-{FTSE_INDEXES[k][0]}", "source": "臺灣證交所×富時國際（臺灣指數公司新聞稿）", "published": pub,
                       "index": k, "etfs": FTSE_INDEXES[k], "afterClose": p["afterClose"], "effective": p["effective"],
                       "refDate": p["refDate"], "inclusions": v["inclusions"], "exclusions": v["exclusions"],
                       "waitlist": v["waitlist"], "transition": p["transition"] if k == "臺灣高股息指數" else [],
                       "url": NEWS_URL.format(id=nid), "seen": []}
                doc["official"].append(rec)
                new_events.append(rec)
        if not rows or rows[-1]["publish_time"][:10].replace("/", "-") < since or page >= (d.get("meta") or {}).get("last_page", 1):
            break
        page += 1


# --------------------------------------------------------------------------
# D. 從每日持股偵測實際換股／調倉
# --------------------------------------------------------------------------
def detect_pair(etf, prev, cur):
    """prev／cur：passive_snapshots 裡該 ETF 的紀錄。回傳事件 dict 或 None。"""
    pa = {h["code"]: h for h in prev["holdings"]}
    pb = {h["code"]: h for h in cur["holdings"]}
    added = [pb[c] for c in pb if c not in pa]
    removed = [pa[c] for c in pa if c not in pb]
    changed = {c: pb[c]["shares"] - pa[c]["shares"] for c in pb if c in pa and pb[c]["shares"] != pa[c]["shares"]}
    u0, u1 = ph.basket_units(prev), ph.basket_units(cur)
    uchg = (u1 / u0 - 1) if u0 and u1 else 0.0
    # 扣掉申購買回造成的等比例縮放後，還有多少檔「真的」被調整
    real = [c for c in changed if abs(pb[c]["shares"] / pa[c]["shares"] - 1 - uchg) > 0.01]
    if added or removed:
        kind = "換股"
    elif len(real) >= max(5, 0.15 * len(pb)):
        kind = "調倉"
    else:
        return None
    top = sorted(((c, pb[c]["name"], d) for c, d in changed.items() if c in real), key=lambda t: -abs(t[2]))[:6]
    return {"etf": etf, "kind": kind, "unitsChg": round(uchg, 5), "holdings": len(pb), "changed": len(changed),
            "added": [{"code": h["code"], "name": h["name"], "shares": h["shares"]} for h in added],
            "removed": [{"code": h["code"], "name": h["name"], "shares": h["shares"]} for h in removed],
            "top": [{"code": c, "name": n, "delta": d} for c, n, d in top], "seen": []}


def detect_all(doc, limit=MAX_DETECT_DAYS):
    dates = ph.saved_dates()[-limit:]
    have = {(e["date"], e["etf"]) for e in doc["detected"]}
    checked = set(doc.setdefault("checked", []))
    new = []
    for i in range(1, len(dates)):
        d0, d1 = dates[i - 1], dates[i]
        if d1 in checked and d1 != dates[-1]:
            continue
        a, b = (ph.load_day(d0) or {}).get("etfs", {}), (ph.load_day(d1) or {}).get("etfs", {})
        for etf in b:
            if etf not in a or (d1, etf) in have:
                continue
            ev = detect_pair(etf, a[etf], b[etf])
            if ev:
                ev["date"] = d1
                ev["prevDate"] = d0
                doc["detected"].append(ev)
                new.append(ev)
        # 只有完整的一天才標記為已檢查（那天還缺的 ETF 之後補存檔時要能再檢查）
        if len(b) >= len(ph.PASSIVE) and len(a) >= len(ph.PASSIVE) and d1 not in checked:
            doc["checked"].append(d1)
    return new


def reconcile(doc):
    """官方公告 ↔ 偵測：公告生效日起 10 天內，同一檔 ETF 偵測到的新增／消失包含公告的納入／刪除 → 記在 seen。"""
    for o in doc["official"]:
        o["seen"] = []
    for d in doc["detected"]:
        d["official"] = None
        for o in doc["official"]:
            if d["etf"] not in o["etfs"] or not o["effective"]:
                continue
            e0 = date.fromisoformat(o["effective"])
            if not (e0 - timedelta(days=3) <= date.fromisoformat(d["date"]) <= e0 + timedelta(days=10)):
                continue
            inc = {x["code"] for x in o["inclusions"]}
            exc = {x["code"] for x in o["exclusions"]}
            got_in = {x["code"] for x in d["added"]} & inc
            got_out = {x["code"] for x in d["removed"]} & exc
            if got_in or got_out or (d["kind"] == "調倉" and (inc or exc)):
                d["official"] = o["id"]
                o["seen"].append({"date": d["date"], "etf": d["etf"], "added": sorted(got_in), "removed": sorted(got_out)})
                break


# --------------------------------------------------------------------------
# A2. 臺灣指數公司「指數定期審核日程表」：還沒公告換股名單前，先知道哪天審核、哪天生效
# --------------------------------------------------------------------------
def parse_schedule(text):
    """日程表 PDF → [(指數名稱, 公告日, 生效日(收盤後))]。"""
    out = []
    for ln in text.split("\n"):
        m = re.match(r"^(臺灣指數公司.+?指數)\s+(\d{4})/(\d{2})/(\d{2})\s+(\d{4})/(\d{2})/(\d{2})\s*$", ln.strip())
        if m:
            out.append((re.sub(r"\s+", "", m.group(1)), _iso(*m.group(2, 3, 4)), _iso(*m.group(5, 6, 7))))
    return out


def collect_schedule(doc, since, errors):
    done = set(doc["processed"].setdefault("schedule", []))
    d = json.loads(_get(NOTICE_LIST.format(page=1), {"ti-language": "en"}))
    cur = {(x["index"], x["announce"]): x for x in doc.setdefault("schedule", [])}
    for x in d.get("data") or []:
        if x.get("category") != "Index Review Schedule" or x["publish_date"].replace("/", "-") < since:
            continue
        nid = x["url"].rstrip("/").split("/")[-2]
        if nid in done:
            continue
        try:
            time.sleep(DL_GAP)
            rows = parse_schedule(_pdf_text(_get(NOTICE_FILE.format(id=nid))))
        except RateLimited:
            print("  TIP 官網限流（429），日程表留到下一輪")
            return
        except Exception as e:
            errors.append(f"TIP 審核日程表 {nid} 解析失敗：{type(e).__name__}: {e}")
            continue
        done.add(nid)
        doc["processed"]["schedule"].append(nid)
        for name, ann, eff in rows:
            etfs = next((e for zh, _, e in TIP_INDEXES if zh.replace(" ", "") in name), None)
            if etfs:
                cur[(name, ann)] = {"index": name, "etfs": etfs, "announce": ann, "effective": eff,
                                    "source": NOTICE_FILE.format(id=nid)}
    doc["schedule"] = sorted(cur.values(), key=lambda r: (r["announce"], r["index"]))


def third_friday(y, m):
    d = date(y, m, 1)
    d += timedelta(days=(4 - d.weekday()) % 7 + 14)
    return d


def ftse_estimates(today):
    """臺灣證交所×富時：每年 3、6、9、12 月第 3 個星期五收盤後生效（規則推算，非官方公告）。回傳下一次。"""
    import tw_calendar
    for y in (today.year, today.year + 1):
        for m in (3, 6, 9, 12):
            f = third_friday(y, m)
            if f > today:
                return f.isoformat(), tw_calendar.next_trading_day(f).isoformat()
    return None


# --------------------------------------------------------------------------
# 輸出
# --------------------------------------------------------------------------
def _fmt_items(items, limit=12):
    s = "、".join(f"{x['name']}{x['code']}" for x in items[:limit])
    return s + (f"…共{len(items)}檔" if len(items) > limit else "") if items else "無"


def etf_name(c):
    return ph.PASSIVE.get(c, (c,))[0]


def describe_official(o):
    eff = f"{o['effective']} 起生效" if o["effective"] else "生效日不明"
    ac = f"（{o['afterClose']} 收盤後）" if o["afterClose"] else ""
    L = [f"{' '.join(o['etfs'])} {', '.join(etf_name(c) for c in o['etfs'])}｜{o['index']}",
         f"  公告 {o['published']}｜{eff}{ac}" + (f"｜過渡期 {' '.join(x[5:] for x in o['transition'])}" if o["transition"] else ""),
         f"  納入：{_fmt_items(o['inclusions'])}", f"  刪除：{_fmt_items(o['exclusions'])}"]
    if o["waitlist"]:
        L.append(f"  候補：{_fmt_items(o['waitlist'])}")
    if o["seen"]:
        L.append("  已在持股看到：" + "；".join(f"{s['date']} {s['etf']}" + (f" 新增{'/'.join(s['added'])}" if s["added"] else "")
                                         + (f" 消失{'/'.join(s['removed'])}" if s["removed"] else "") for s in o["seen"]))
    return "\n".join(L)


def list_report(doc, etf=None, days=45):
    today = datetime.now(TPE).date()
    cut = (today - timedelta(days=days)).isoformat()
    off = [o for o in doc["official"] if (not etf or etf in o["etfs"]) and (o["effective"] or o["published"]) >= cut
           and (o["inclusions"] or o["exclusions"])]
    print(f"# 被動 ETF 換股紀錄（近 {days} 天；官方公告 {len(off)} 筆；更新 {doc.get('updated', '-')}）")
    up = [o for o in off if (o["effective"] or "") >= today.isoformat()]
    if up:
        print("\n## 即將生效")
        for o in sorted(up, key=lambda o: o["effective"]):
            print(describe_official(o))
    past = [o for o in off if o not in up]
    if past:
        print("\n## 已生效的官方公告")
        for o in past:
            print(describe_official(o))
    det = [d for d in doc["detected"] if (not etf or d["etf"] == etf) and d["date"] >= cut]
    print(f"\n## 從每日持股偵測到的實際調整（{len(det)} 筆）")
    for d in det:
        tag = f"｜對應公告 {d['official']}" if d.get("official") else "｜無對應公告"
        print(f"{d['date']} {d['etf']} {etf_name(d['etf'])} [{d['kind']}] 變動{d['changed']}/{d['holdings']}檔 單位{d['unitsChg']:+.2%}{tag}")
        if d["added"] or d["removed"]:
            print(f"    新增：{_fmt_items(d['added'])}｜消失：{_fmt_items(d['removed'])}")
        elif d["top"]:
            print("    股數變動最大：" + "、".join(f"{t['name']}{t['delta'] / 1000:+,.0f}張" for t in d["top"][:5]))
    sched = [r for r in doc.get("schedule", []) if r["effective"] >= today.isoformat() and (not etf or etf in r["etfs"])]
    if sched or not etf or etf in ("0050", "006208", "0056", "0052"):
        print("\n## 之後的審核日程")
        for r in sched:
            print(f"{' '.join(r['etfs'])} {', '.join(etf_name(c) for c in r['etfs'])}｜公告 {r['announce']}｜{r['effective']} 起生效｜{r['index']}")
        est = ftse_estimates(today)
        if est and (not etf or etf in ("0050", "006208", "0056", "0052")):
            print(f"0050 006208 0056 0052｜臺灣證交所×富時：下次定期審核（規則推算，非官方公告）第 3 個星期五 {est[0]} 收盤後生效（{est[1]} 起）；"
                  f"結果約提前兩週公告")
    nos = [c for c in ph.PASSIVE if c in NO_OFFICIAL_SOURCE and (not etf or etf == c)]
    if nos:
        print("\n（沒有官方公告來源，只靠持股偵測：" + "；".join(f"{c} {NO_OFFICIAL_SOURCE[c]}" for c in nos) + "）")


def tags_for(date_iso):
    """{ETF: 「換股｜12/16公告」}：這一天有偵測到換股／調倉的被動 ETF，附上對應的官方公告日。給每日 Telegram 報告用。"""
    if not os.path.exists(OUT):
        return {}
    doc = load()
    pub = {o["id"]: o["published"] for o in doc["official"]}
    out = {}
    for d in doc["detected"]:
        if d["date"] == date_iso:
            p = pub.get(d.get("official"))
            out[d["etf"]] = d["kind"] + (f"｜{p[5:].replace('-', '/')}公告" if p else "｜無對應公告")
    return out


def notify_new(new_events):
    """新公告（近 3 天內發布、且有納入／刪除）發一則 Telegram。"""
    today = datetime.now(TPE).date()
    fresh = [o for o in new_events if (o["inclusions"] or o["exclusions"])
             and date.fromisoformat(o["published"]) >= today - timedelta(days=3)]
    if not fresh:
        return
    from dotenv import load_dotenv
    load_dotenv(".env")
    from notify import send_telegram
    L = ["📅 被動 ETF 換股公告"]
    for o in fresh:
        L += ["", describe_official(o).replace("  ", "")]
    send_telegram("\n".join(L))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--since", help="抓這個日期（YYYY-MM-DD）之後的官方公告")
    ap.add_argument("--list", action="store_true", help="列出近期與即將生效的換股（不連網）")
    ap.add_argument("--etf", help="只看某檔 ETF（搭配 --list）")
    ap.add_argument("--days", type=int, default=45, help="--list 往回看幾天，預設 45")
    ap.add_argument("--no-notify", action="store_true")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    doc = load()
    if args.list:
        reconcile(doc)
        list_report(doc, args.etf, args.days)
        return 0

    since = args.since or ((datetime.now(TPE).date() - timedelta(days=DEFAULT_LOOKBACK_DAYS)).isoformat()
                           if doc["official"] else FIRST_RUN_SINCE)
    new_events, errors = [], []
    for name, fn in (("TIP 技術通知", collect_tip), ("富時審核新聞", collect_ftse),
                     ("TIP 審核日程表", lambda d_, s_, n_, e_: collect_schedule(d_, s_, e_))):
        try:
            fn(doc, since, new_events, errors)
        except RateLimited:
            print(f"{name}：官網限流（429），本輪略過")
        except Exception as e:
            errors.append(f"{name} 失敗：{type(e).__name__}: {e}")
    before = _fingerprint(doc)
    det = detect_all(doc)
    reconcile(doc)
    if _fingerprint(doc) != before or new_events or not os.path.exists(OUT):
        save(doc)               # 沒有任何變化就不寫檔，避免排程每 30 分鐘都產生只差時間戳的 commit
    print(f"新官方公告 {len(new_events)} 筆（自 {since}）；新偵測到換股／調倉 {len(det)} 筆；官方共 {len(doc['official'])}、偵測共 {len(doc['detected'])}")
    for o in new_events:
        print(describe_official(o))
    for d in det:
        print(f"  偵測 {d['date']} {d['etf']} [{d['kind']}] 新增{_fmt_items(d['added'], 4)} 消失{_fmt_items(d['removed'], 4)}")
    for e in errors:
        print("!!", e)
    if new_events and not args.no_notify:
        try:
            notify_new(new_events)
        except Exception as e:
            print("!! Telegram 通知失敗：", e)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
