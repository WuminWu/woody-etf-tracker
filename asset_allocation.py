# -*- coding: utf-8 -*-
"""
解析統一投信系 ezmoney xlsx 開頭的「資產配置彙總」。

三檔（00981A / 00403A / 00988A）版面一致，範例：
    淨資產           NTD 287,544,965,248
    流通在外單位數    9,801,709,000
    每單位淨值        NTD 29.34
    項目 | 金額 | 權重
    期貨(名目本金)   NTD 6,097,827,400   2.12%
    股票            NTD 278,815,009,000  96.96%
    項目 | 金額
    現金            NTD 7,047,956,124
    期貨保證金       NTD 1,729,697,138   （00988A 可能為 USD）
    附買回債券       NTD 3,266,182,664
    應收付證券款     NTD 4,786,505,994   （可為負）
    期貨(名目本金)                       （僅在有期貨時出現）
    期貨代號 | 期貨名稱 | 持股權重
    TX | 台指期貨(B) | 2.12%
    股票            ← 持股表開始

以「標籤」掃描（不寫死列號），對版面微調較有韌性。權重一律以「佔淨資產(NTD)」計算。
"""
import re
import pandas as pd


def _num(cell):
    """從 'NTD 7,047,956,124' / 'USD 1,001,263.41' / '-348,558,982' 取 (金額float, 幣別)。"""
    if cell is None:
        return None, "NTD"
    s = str(cell).strip()
    ccy = "NTD"
    m = re.match(r"(NTD|USD|TWD)\s*", s)
    if m:
        ccy = m.group(1)
        s = s[m.end():]
    s = s.replace(",", "").strip()
    try:
        return float(s), ccy
    except ValueError:
        return None, ccy


def _pct(cell):
    """從 '2.12%' 取 2.12；失敗回傳 None。"""
    if not cell:
        return None
    try:
        return float(str(cell).replace("%", "").strip())
    except ValueError:
        return None


def parse_asset_allocation(xlsx_path, sheet=0):
    """
    回傳資產配置 dict（供塞進 data_*.json 的 meta.assetAllocation）；解析失敗回傳 {}。
    欄位皆為「佔淨資產」百分比（2 位小數）＋部分原始金額（元）。
    """
    try:
        df = pd.read_excel(xlsx_path, sheet_name=sheet, header=None)
    except Exception:
        return {}

    net = stock = fut_notional = cash = fut_margin = repo = recv = None
    stock_w = fut_notional_w = None
    fut_margin_ccy = "NTD"
    futures = []
    in_fut_detail = False
    fut_cols = {}

    for i in range(min(30, len(df))):
        c0 = str(df.iloc[i, 0]).strip() if pd.notna(df.iloc[i, 0]) else ""
        c1 = df.iloc[i, 1] if df.shape[1] > 1 and pd.notna(df.iloc[i, 1]) else None
        c2 = str(df.iloc[i, 2]).strip() if df.shape[1] > 2 and pd.notna(df.iloc[i, 2]) else ""
        val, ccy = _num(c1)

        if c0 == "股票代號":            # 進入持股明細 → 彙總結束
            break

        if "淨資產" in c0 and val is not None:
            net = val
        elif c0 == "股票" and val is not None and stock is None:
            stock, stock_w = val, _pct(c2)
        elif "期貨" in c0 and "名目本金" in c0 and "保證金" not in c0 and val is not None:
            fut_notional, fut_notional_w = val, _pct(c2)
        elif c0 == "現金" and val is not None:
            cash = val
        elif "期貨保證金" in c0 and val is not None:
            fut_margin, fut_margin_ccy = val, ccy
        elif "附買回" in c0 and val is not None:
            repo = val
        elif "應收付" in c0 and val is not None:
            recv = val
        elif c0 == "期貨代號":          # 期貨明細表頭：期貨代號｜期貨名稱｜持股權重｜口數｜契約年月
            in_fut_detail = True
            # 依表頭名稱找欄位（不寫死欄號）；舊版面沒有口數欄就不給 contracts
            fut_cols = {str(df.iloc[i, j]).strip(): j for j in range(df.shape[1]) if pd.notna(df.iloc[i, j])}
        elif in_fut_detail:
            if c0 == "股票" or not c0:
                in_fut_detail = False
            elif c1 is not None:
                f = {"code": c0, "name": str(c1).strip(), "weight": _pct(c2)}
                jc, jm = fut_cols.get("口數"), fut_cols.get("契約年月")
                if jc is not None and pd.notna(df.iloc[i, jc]):
                    n, _ = _num(df.iloc[i, jc])
                    if n is not None:
                        f["contracts"] = int(n)
                if jm is not None and pd.notna(df.iloc[i, jm]):
                    f["month"] = str(df.iloc[i, jm]).strip()
                futures.append(f)

    if not net:
        return {}

    def pct(x):
        return round(x / net * 100, 2) if (x is not None and net) else None

    alloc = {
        "netAsset": int(net),
        "stockPct": stock_w if stock_w is not None else pct(stock),
        "cashPct": pct(cash),
        "cashAmount": int(cash) if cash is not None else None,
        "futuresNotionalPct": fut_notional_w if fut_notional_w is not None else pct(fut_notional),
        "repoBondPct": pct(repo),
        "netReceivablePct": pct(recv),
        # 期貨保證金：NTD 才換算佔比；USD 保留原值與幣別
        "futuresMarginPct": pct(fut_margin) if fut_margin_ccy == "NTD" else None,
        "futuresMargin": {"amount": int(fut_margin), "ccy": fut_margin_ccy} if fut_margin is not None else None,
        "futures": futures,          # [{code,name,weight,contracts(口),month(契約年月)}]，無期貨則為空陣列
        "hasFutures": bool(futures) or bool(fut_notional),
    }
    # 未列項目(推算)＝淨資產 − 五項加總。表上只列股票/現金/期貨保證金/附買回/應收付，
    # 大額申購日「尚未入帳的申購款」不在任何一項（例：00981A 2026-11-24 淨申購 15.8%，
    # 淨資產多 594 億但現金只多 8 億，差額 377 億＝13.3% 就落在這裡）；負值則多為應付買回款／費用。
    # 期貨保證金是 USD（00988A）時幣別不同無法相減 → 不算。
    if stock is not None and fut_margin_ccy == "NTD":
        listed = sum(x or 0 for x in (stock, cash, fut_margin, repo, recv))
        alloc["unlistedPct"] = round((net - listed) / net * 100, 2)
        alloc["unlistedAmount"] = int(net - listed)
    return alloc


# 未列項目佔淨值 |x| 低於此值不顯示（平常日多在 ±0.5% 內：應付費用、四捨五入）
UNLISTED_SHOW_PCT = 1.0


def _xlsx_date(path, code):
    import os
    b = os.path.basename(path)
    pre = f"{code}_holdings_"
    return b[len(pre):-5] if (b.startswith(pre) and b.endswith(".xlsx")) else ""


def find_prev_alloc(holdings_dir, code, data_date):
    """找「data_date 之前」最近一個 xlsx，解析其資產配置。找不到回傳 {}。"""
    import glob
    import os
    dated = [(_xlsx_date(f, code), f)
             for f in glob.glob(os.path.join(holdings_dir, f"{code}_holdings_*.xlsx"))
             if "_temp" not in f]
    prev = sorted([(d, f) for d, f in dated if d and d < data_date])
    return parse_asset_allocation(prev[-1][1]) if prev else {}


def merge_futures(futures):
    """同一契約的不同月份合成一筆（口數、權重相加）；任何一筆缺口數或權重，合計就不給。順序照第一次出現。"""
    out = {}
    for f in futures or []:
        m = out.setdefault(f.get("code"), None)
        if m is None:
            out[f.get("code")] = dict(f)
            continue
        for k, kind in (("contracts", int), ("weight", (int, float))):
            ok = isinstance(m.get(k), kind) and isinstance(f.get(k), kind)
            m[k] = round(m[k] + f[k], 2) if ok else None
        m.pop("month", None)
    return list(out.values())


def attach_delta(alloc, prev_alloc):
    """在 alloc 內加入 'delta'（今日 − 前一日，百分點 pp）；就地修改並回傳 alloc。"""
    if not alloc or not prev_alloc:
        return alloc
    d = {}
    for k in ("stockPct", "cashPct", "futuresNotionalPct",
              "repoBondPct", "netReceivablePct", "futuresMarginPct", "unlistedPct"):
        a, b = alloc.get(k), prev_alloc.get(k)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            d[k] = round(a - b, 2)
    # 口數與權重都用「同一契約各月份合計」比：轉倉那幾天同時有兩個月份，逐筆比會把轉倉當成加減碼
    # （00406A 2026-12-16 實際 5,800 → 5,050 口，曾記成 +4,220）
    now, was = ({f["code"]: f for f in merge_futures(x.get("futures")) if f.get("code")} for x in (alloc, prev_alloc))
    fd, cd = {}, {}
    for code in [*now, *(c for c in was if c not in now and "futures" in alloc)]:      # 後半：全部平倉的
        f = now.get(code) or {"weight": 0, "contracts": 0}
        p = was.get(code) or {}
        if isinstance(f.get("weight"), (int, float)) and isinstance(p.get("weight"), (int, float)):
            fd[code] = round(f["weight"] - p["weight"], 2)
        # 口數變化（口）：前一日沒有這檔期貨視為 0 口；前一日舊版面沒有口數欄則不算
        if isinstance(f.get("contracts"), int):
            if not p:
                cd[code] = f["contracts"]
            elif isinstance(p.get("contracts"), int):
                cd[code] = f["contracts"] - p["contracts"]
    if fd:
        d["futures"] = fd
    if cd:
        d["futuresContracts"] = cd
    if d:
        alloc["delta"] = d
    s = _settled_inflow(alloc, prev_alloc)
    if s:
        alloc["settledInflow"] = s
    return alloc


# 前一日未列項目佔淨值至少這麼多，才判斷「申購款隔日入帳」
SETTLE_MIN_PCT = 2.0


def _settled_inflow(alloc, prev_alloc):
    """大額申購隔天：前一日「未列項目」（尚未入帳的申購款）大幅縮小、現金同時大增 → 申購款已入帳。

    例：00981A 11/24 未列項目 13.30%（377.5億）→ 11/25 −0.51%，同日現金 95.2 → 456.3億（+361.1億）。
    只有 ezmoney（統一投信系）有 unlistedAmount / cashAmount；其他來源回傳 None。
    回傳 {cashIncrease, unlistedDecrease（元）, prevUnlistedPct, unlistedPct}。
    """
    pu, cu = prev_alloc.get("unlistedPct"), alloc.get("unlistedPct")
    pa, ca = prev_alloc.get("unlistedAmount"), alloc.get("unlistedAmount")
    pc, cc = prev_alloc.get("cashAmount"), alloc.get("cashAmount")
    if not all(isinstance(x, (int, float)) for x in (pu, cu, pa, ca, pc, cc)):
        return None
    drop, cash_up = pa - ca, cc - pc
    # 未列項目至少消掉一半、現金增加至少是消掉金額的一半，才算「轉入現金」
    if pu < SETTLE_MIN_PCT or drop < pa * 0.5 or cash_up < drop * 0.5:
        return None
    return {"cashIncrease": int(cash_up), "unlistedDecrease": int(drop),
            "prevUnlistedPct": pu, "unlistedPct": cu}


def format_settled_line(alloc):
    """申購款隔日入帳的說明列；沒有則回傳 ""。"""
    s = (alloc or {}).get("settledInflow")
    if not s:
        return ""
    return (f"💰 現金增加 {s['cashIncrease'] / 1e8:,.1f}億主要是前一日的申購款入帳"
            f"（未列項目 {s['prevUnlistedPct']}% → {s['unlistedPct']}%，"
            f"減少 {s['unlistedDecrease'] / 1e8:,.1f}億），不是經理人主動拉高現金")


def _fmt_pp(delta):
    """百分點變化 → '（↑0.31）'；|Δ|<0.01 視為持平回傳空字串。"""
    if delta is None or abs(delta) < 0.01:
        return ""
    return f"（{'↑' if delta > 0 else '↓'}{abs(delta):.2f}）"


def _fmt_contracts(f, delta):
    """期貨口數 → '867 口（↑120 口）・'；沒有口數回傳空字串，持平不加括號。"""
    n = f.get("contracts")
    if not isinstance(n, int):
        return ""
    s = f"{n:,} 口"
    if delta:
        s += f"（{'↑' if delta > 0 else '↓'}{abs(delta):,} 口）"
    return s + "・"


def _fmt_zhang(n):
    """張數 → '7.0萬張' / '500張'（取絕對值格式化，符號另外處理）。"""
    n = abs(n)
    return f"{n / 10000:.1f}萬張" if n >= 10000 else f"{int(round(n)):,}張"


def format_scale_line(meta):
    """基金規模（在外流通張數）與較前一日的淨申購/淨贖回；回傳 list[str]。"""
    ts = meta.get("totalShares")
    pts = meta.get("prevTotalShares")
    if not ts:
        return []
    line = f"📈 基金規模：{_fmt_zhang(ts)}"
    if pts and pts > 0:
        diff = ts - pts
        pct = diff / pts * 100
        if abs(diff) < 500:                       # <0.5 張以下視為持平
            line += "（較前一日持平）"
        else:
            word = "淨申購" if diff > 0 else "淨贖回"
            arrow = "↑" if diff > 0 else "↓"
            line += f"（較前一日{word} {_fmt_zhang(diff)}，{arrow}{abs(pct):.1f}%）"
    mc = meta.get("totalMarketCap")
    pmc = meta.get("prevTotalMarketCap")
    if mc:
        seg = f"　💵 市值 {mc:,.1f}億"
        if pmc and pmc > 0 and abs(mc - pmc) >= 0.01:
            md = mc - pmc
            seg += f"（{'↑' if md > 0 else '↓'}{abs(md):.1f}億）"
        line += seg
    return [line]


def format_alloc_lines(alloc):
    """把資產配置 dict 轉成 Telegram 通知用的文字列（list[str]）；含與前一日的 pp 變化。無資料回傳 []。"""
    if not alloc or alloc.get("stockPct") is None:
        return []
    delta = alloc.get("delta") or {}
    # 來源沒給現金（安聯、凱基）時 cashPct 是 100 − 其他項目 推算出來的，標示清楚
    cash_label = "現金及其他(推算)" if alloc.get("cashEstimated") else "現金"
    parts = []
    for label, key in (("股票", "stockPct"), (cash_label, "cashPct"),
                       ("附買回", "repoBondPct"), ("期貨保證金", "futuresMarginPct"),
                       ("應收付", "netReceivablePct")):
        v = alloc.get(key)
        # 負值也要顯示：應付買回款、未交割買進（復華的負現金）都是真實部位
        if v is not None and abs(v) > 0.005:
            parts.append(f"{label} {v}%{_fmt_pp(delta.get(key))}")
    # ezmoney（統一投信系）每次都給；其他來源差 3 個百分點以上才有（alloc_sources.get_alloc）
    un = alloc.get("unlistedPct")
    if isinstance(un, (int, float)) and abs(un) >= UNLISTED_SHOW_PCT:
        parts.append(f"未列項目(推算) {un}%{_fmt_pp(delta.get('unlistedPct'))}")
    lines = []
    if parts:
        lines.append("🧩 資產配置（括號為較前一日 pp 變化）：" + "｜".join(parts))
    sl = format_settled_line(alloc)
    if sl:
        lines.append(sl)
    futs = merge_futures(alloc.get("futures"))
    fdelta = delta.get("futures") or {}
    cdelta = delta.get("futuresContracts") or {}
    if futs:
        fl = "、".join(f"{f.get('code', '')} {f.get('name', '')} {_fmt_contracts(f, cdelta.get(f.get('code')))}"
                       f"{f.get('weight')}%{_fmt_pp(fdelta.get(f.get('code')))}" for f in futs)
        lines.append(f"⚡ 期貨曝險：{fl}（名目本金，{_futures_direction(futs)}）")
    elif alloc.get("futuresNotionalPct"):
        lines.append(f"⚡ 期貨曝險 {alloc['futuresNotionalPct']}%{_fmt_pp(delta.get('futuresNotionalPct'))}（名目本金）")
    opts = alloc.get("options") or []
    if opts:
        top = sorted(opts, key=lambda o: -abs(o.get("weight") or 0))[:3]
        ol = "、".join(f"{o.get('code', '')} {o.get('name', '')} {_fmt_contracts(o, None)}{o.get('weight')}%".strip() for o in top)
        if len(opts) > len(top):
            ol += f"…等 {len(opts)} 種"
        lines.append(f"🎯 選擇權：{ol}（合計 {alloc.get('optionsPct')}%，口數負值＝賣出）")
    return lines


# 台指期系列（含小台、微台）；其他期貨（海外指數等）不寫「台股」
_TW_INDEX_FUTURES = ("TX", "MTX", "TMF", "MXF", "TXF")


def _futures_direction(futs):
    """依口數／權重正負判斷多空；全部是台指期才加「台股」。"""
    signs = {(-1 if ((f.get("contracts") or 0) < 0 or (f.get("weight") or 0) < 0) else 1) for f in futs}
    side = "做多" if signs == {1} else ("做空" if signs == {-1} else "多空並存")
    tw = all(str(f.get("code", "")).upper().startswith(_TW_INDEX_FUTURES) for f in futs)
    return side + ("台股" if tw else "")


if __name__ == "__main__":
    import sys, json
    print(json.dumps(parse_asset_allocation(sys.argv[1]), ensure_ascii=False, indent=2))
