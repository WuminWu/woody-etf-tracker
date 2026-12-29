# -*- coding: utf-8 -*-
"""
health.py — 全站與跨專案資料新鮮度總線 → health.json（同時供看門狗 check_data_freshness.py 呼叫）。

    python health.py            # 產生／更新 health.json（沒變不改寫）
    python health.py --check    # 印各分頁狀態；有過期項目回 1

涵蓋範圍：
  - 本站主動 ETF（台股 27 檔、海外 16 檔）、三大法人、投信持股、庫藏股、選股
  - 本機跨專案 ETL：大量持股申報（top10_shareholders）、主力買賣超占比（主力買賣超流通股占比）
  - 跨站 iframe 專案：大股東申報交易、大戶籌碼觀察表、乖離率紀錄（優先讀本機檔案，不連網）
"""
import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta

import buyback as bb
import etf_registry
import screener
from tw_calendar import is_trading_day, last_trading_day, prev_trading_day

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "health.json")
BIAS_STATUS = os.environ.get("BIAS_STATUS_JSON") or os.path.join(
    os.path.dirname(ROOT), "乖離率紀錄", "site", "status.json")


def _trading_days_behind(d_str, target):
    """d_str 比 target（date）落後幾個交易日；無法解析回 None。"""
    if not d_str:
        return None
    try:
        d = date.fromisoformat(str(d_str)[:10])
    except ValueError:
        return None
    if d >= target:
        return 0
    cur, n = d + timedelta(days=1), 0
    while cur <= target and n < 60:
        if is_trading_day(cur):
            n += 1
        cur += timedelta(days=1)
    return n


def _jload(rel_or_abs):
    path = rel_or_abs if os.path.isabs(rel_or_abs) else os.path.join(ROOT, rel_or_abs)
    return bb._jload(path)


def _read_data_js_meta(local_path, cache_name, keys):
    """快速抽取 data.js 前後欄位（避免沒必要解析整包 7MB JSON）；找不到本機改讀 screener 快取。"""
    if local_path and os.path.exists(local_path):
        try:
            with open(local_path, encoding="utf-8") as f:
                head = f.read(4096)
            for k in keys:
                m = re.search(rf'"{k}"\s*:\s*"(\d{{4}}[-/]\d{{2}}[-/]\d{{2}})', head)
                if m:
                    return m.group(1).replace("/", "-")
            # dates 陣列（如 chips data.js：["20260703", ..., "20261224"]）
            m = re.search(r'"dates"\s*:\s*\[([^\]]+)\]', head)
            if m:
                ds = re.findall(r'"(\d{8})"', m.group(1))
                if ds:
                    w = max(ds)
                    return f"{w[:4]}-{w[4:6]}-{w[6:]}"
            # 若欄位不在檔頭，退回全文解析
            with open(local_path, encoding="utf-8") as f:
                d = screener._parse_data_js(f.read())
            for k in keys:
                if d.get(k):
                    return str(d[k])[:10].replace("/", "-")
            if d.get("dates"):
                w = max(str(x) for x in d["dates"])
                return f"{w[:4]}-{w[4:6]}-{w[6:]}" if len(w) == 8 else w[:10]
        except (OSError, ValueError):
            pass
    cached = _jload(os.path.join(screener.CACHE, cache_name)) or {}
    for k in keys:
        if cached.get(k):
            return str(cached[k])[:10].replace("/", "-")
    if cached.get("dates"):
        w = max(str(x) for x in cached["dates"])
        return f"{w[:4]}-{w[4:6]}-{w[6:]}" if len(w) == 8 else w[:10]
    return None


def collect(now=None):
    """回傳全站健康度字典（不寫檔）。"""
    now = now or datetime.now()
    today = now.date()
    ltd = last_trading_day(today)
    prev_td = prev_trading_day(ltd)
    is_today_td = (ltd == today)
    hour_min = now.hour * 100 + now.minute

    # 1. 主動 ETF
    tw_etfs = etf_registry.etfs("tw")
    ov_etfs = etf_registry.etfs("overseas")
    tw_expect_date = ltd if (not is_today_td or hour_min >= 1930) else prev_td
    tw_expect = tw_expect_date.isoformat()
    ov_expect = prev_trading_day(tw_expect_date).isoformat()
    tw_dates = [(_jload(f"data_{e['code']}.json") or {}).get("meta", {}).get("dataDate") for e in tw_etfs]
    ov_dates = [(_jload(f"data_{e['code']}.json") or {}).get("meta", {}).get("dataDate") for e in ov_etfs]
    tw_ok = sum(bool(d and d >= tw_expect) for d in tw_dates)
    ov_ok = sum(bool(d and d >= ov_expect) for d in ov_dates)
    etf_max = max((d for d in tw_dates + ov_dates if d), default=None)

    def _entry(label, d_str, max_lag, *, source=None, cal_days=False):
        if not d_str:
            return {"ok": False, "date": None, "label": label, "note": "無資料",
                    **({"source": source} if source else {})}
        if cal_days:
            try:
                age = (today - date.fromisoformat(d_str[:10])).days
            except ValueError:
                age = 999
            ok = age <= max_lag
            note = "" if ok else f"已 {age} 天未更新"
        else:
            lag = _trading_days_behind(d_str, ltd)
            ok = lag is not None and lag <= max_lag
            note = "" if ok else f"落後 {lag} 個交易日"
        out = {"ok": ok, "date": d_str, "label": label}
        if source:
            out["source"] = source
        if note:
            out["note"] = note
        return out

    # 各資料依公布時間給合理寬容（晚間定版前允許差 1 個交易日，避免盤後剛結束就誤報紅燈）
    after_2130 = (not is_today_td) or hour_min >= 2130
    after_2230 = (not is_today_td) or hour_min >= 2230

    inst_idx = _jload(os.path.join("institutional", "index.json")) or []
    if isinstance(inst_idx, list):
        inst_days = [r.get("date") for r in inst_idx if isinstance(r, dict) and r.get("date")]
    else:
        inst_days = [r[0] for r in (inst_idx.get("days") or []) if r]
    inst_date = max(inst_days) if inst_days else None

    trust_date = (_jload("trust_holding.json") or {}).get("date")
    buyback_date = (_jload("buyback.json") or {}).get("date")
    screener_date = (_jload("screener.json") or {}).get("date")
    bigholder_date = (_jload("bigholder.json") or {}).get("date")
    chip_date = (_jload("chip.json") or {}).get("date")

    insider_date = _read_data_js_meta(screener.INSIDER_LOCAL, "insider.json", ("generated", "asof", "updated"))
    chips_date = _read_data_js_meta(screener.CHIPS_LOCAL, "chips.json", ())
    bias_raw = _jload(BIAS_STATUS) or {}
    bias_date = (bias_raw.get("twvix") or {}).get("date") or bias_raw.get("date")

    tabs = {
        "holdings": {
            "ok": tw_ok == len(tw_etfs) and ov_ok == len(ov_etfs),
            "date": etf_max,
            "label": "主動 ETF",
            "detail": f"台股 {tw_ok}/{len(tw_etfs)}、海外 {ov_ok}/{len(ov_etfs)}",
            **({} if (tw_ok == len(tw_etfs) and ov_ok == len(ov_etfs))
               else {"note": f"台股 {len(tw_etfs) - tw_ok} 檔／海外 {len(ov_etfs) - ov_ok} 檔落後"}),
        },
        "inst": _entry("三大法人", inst_date, 0 if after_2130 else 1),
        "trust": _entry("投信持股", trust_date, 0 if after_2230 else 1),
        "buyback": _entry("庫藏股", buyback_date, 1),
        "screen": _entry("選股", screener_date, 0 if after_2230 else 1),
        "bigholder": _entry("大量持股申報", bigholder_date, 3, source="top10_shareholders"),
        "mainforce": _entry("主力買賣超占比", chip_date, 1 if after_2130 else 2, source="主力買賣超流通股占比"),
        "insider": _entry("大股東申報交易", insider_date, 3, source="大股東申報交易"),
        "chips": _entry("大戶籌碼觀察表", chips_date, 10, source="400張以上大戶籌碼觀察表", cal_days=True),
        "bias": _entry("乖離率與恐慌指數", bias_date, 2, source="乖離率紀錄"),
    }

    stale = [k for k, v in tabs.items() if not v["ok"]]
    return {
        "checkedAt": now.strftime("%Y-%m-%d %H:%M"),
        "ltd": ltd.isoformat(),
        "staleCount": len(stale),
        "tabs": tabs,
    }


def stale_non_etf_lines(now=None):
    """給 check_data_freshness.py 用的跨專案／其他分頁過期清單（不含主動 ETF，避免重複）。"""
    data = collect(now=now)
    lines = []
    for key, info in data["tabs"].items():
        if key == "holdings" or info["ok"]:
            continue
        src = f"（{info['source']}）" if info.get("source") else ""
        lines.append(f"  • {info['label']}{src}：目前 {info['date'] or '無資料'}（{info.get('note') or '過期'}）")
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description="全站與跨專案資料新鮮度檢查")
    ap.add_argument("--check", action="store_true", help="只檢查不寫檔，有過期回 1")
    a = ap.parse_args(argv)
    data = collect()
    if not a.check:
        # checkedAt 每次都變：只在實質狀態（ltd / staleCount / tabs）變動時才改寫，避免每次排程空 commit
        old = _jload(OUT) or {}
        same = (old.get("ltd") == data["ltd"] and old.get("staleCount") == data["staleCount"]
                and old.get("tabs") == data["tabs"])
        if not same:
            bb._write(OUT, json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    stale = [(k, v) for k, v in data["tabs"].items() if not v["ok"]]
    if not stale:
        print(f"健康度檢查：全部 {len(data['tabs'])} 項正常（基準交易日 {data['ltd']}）")
        return 0
    print(f"健康度檢查：{len(stale)}/{len(data['tabs'])} 項落後（基準 {data['ltd']}）：")
    for k, v in stale:
        print(f"  - {v['label']}（{k}）：{v.get('date') or '無資料'} {v.get('note', '')}")
    return 1 if a.check else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
