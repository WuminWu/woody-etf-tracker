# -*- coding: utf-8 -*-
"""
fsitc.py — 第一金投信 ETF（00994A 台股趨勢優選、00408A 台股趨勢優股息）的抓取／解析，兩檔共用。

官網 https://www.fsitc.com.tw/FundDetail.aspx?ID={基金編號} 是 ASP.NET，頁面載入後前端用 jQuery 打
WebAPI.aspx 的 PageMethod（POST JSON，回 {"d": "<JSON 字串>"}），純 HTTP 就能呼叫，不需 Playwright：

  POST https://www.fsitc.com.tw/WebAPI.aspx/Get_hd        {"pStrFundID": "182", "pStrDate": ""}
  POST https://www.fsitc.com.tw/WebAPI.aspx/Get_BuySellA  同上

  - pStrDate 給空字串＝最新一天（官網預設行為）
  - Get_hd → d 是 JSON 陣列，每列帶 sdate（持股日 YYYY-MM-DD）與 group：
        group "1"＝股票   A 代號 / B 名稱 / C 權重% / D 股數（含千分位）
        group "4"＝現金   group "5"＝資產配置比重（股票／其他+負債）
        group "2"/"3"/"6"/"7"＝期貨／債券／指數比較（這兩檔沒有）
  - Get_BuySellA → 申購買回清單彙總（sdate 是**下一個營業日**，不是持股日），列為 {A: label, B: 值}：
        「基金淨資產價值(元)」「已發行受益權單位總數-台幣交易」
        「YYYY-MM-DD 每基數實際申購總價金(元)」← 這個日期＝規模所屬的持股日，用來核對
    規模日期對不上持股日就不用（給 0，build_data_json 沿用前一日）
  - 基金編號（FundDetail.aspx?ID=）：00994A＝182、00408A＝183
"""

import json
import logging
import re
import time
import urllib.request

log = logging.getLogger(__name__)

BASE = "https://www.fsitc.com.tw/WebAPI.aspx/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def _post(method, fund_id):
    body = json.dumps({"pStrFundID": str(fund_id), "pStrDate": ""}).encode()
    req = urllib.request.Request(BASE + method, data=body, headers={
        "Content-Type": "application/json; charset=utf-8", "User-Agent": UA,
        "Referer": f"https://www.fsitc.com.tw/FundDetail.aspx?ID={fund_id}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(json.loads(r.read())["d"])


def _num(s):
    m = re.search(r"-?[\d,]+(?:\.\d+)?", str(s or ""))
    return float(m.group(0).replace(",", "")) if m else 0.0


def parse(hd_rows, pcf_rows):
    """回傳 (holdings, aum_ntd, units, data_date 'YYYY-MM-DD')；沒有股票持股或日期不明 → 空持股。"""
    stock_rows = [r for r in hd_rows if str(r.get("group")) == "1"]
    dates = {str(r.get("sdate", "")).strip() for r in stock_rows}
    if len(dates) != 1 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", next(iter(dates))):
        return [], 0, 0, ""
    data_date = dates.pop()

    holdings = []
    for r in stock_rows:
        code = str(r.get("A", "")).strip()
        if not re.fullmatch(r"\d{4,6}[A-Z]?", code):
            continue
        shares = int(_num(r.get("D")))
        if shares <= 0:
            continue
        holdings.append({"code": code, "name": str(r.get("B", "")).strip(),
                         "shares": shares, "weight": _num(r.get("C"))})

    aum_ntd, units = 0, 0
    dated = any(data_date in str(r.get("A", "")) for r in pcf_rows)   # 「2026-12-09 每基數…」核對規模日期
    if dated:
        for r in pcf_rows:
            label = str(r.get("A", ""))
            if label.startswith("基金淨資產價值"):
                aum_ntd = int(_num(r.get("B")))
            elif label.startswith("已發行受益權單位總數"):
                units = int(_num(r.get("B")))
    else:
        log.warning(f"申購買回清單裡找不到持股日 {data_date}，規模先給 0")
    return holdings, aum_ntd, units, data_date


def fetch(fund_id):
    """回傳 (holdings, aum_ntd, units, data_date)；網路／格式失敗 → (None, 0, 0, "")。"""
    last = None
    for wait in (0, 5, 15):
        time.sleep(wait)
        try:
            hd = _post("Get_hd", fund_id)
            pcf = _post("Get_BuySellA", fund_id)
            out = parse(hd, pcf)
            log.info(f"Got {len(out[0])} stocks, date={out[3]}, AUM {out[1]:,} ({out[1] / 1e8:.2f}億), Units {out[2]:,}")
            return out
        except Exception as e:
            last = e
            log.warning(f"Fetch attempt failed: {e}")
    log.error(f"Fetch failed: {last}")
    return None, 0, 0, ""
