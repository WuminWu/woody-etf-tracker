# -*- coding: utf-8 -*-
"""
t0_common.py — 「官網收盤後當天就揭露持股（持股日＝今天）」的爬蟲共用 main()。

00419A 施羅德、00401A 摩根、00408A/00994A 第一金、00410A 永豐 都是這個模式：
官網只給「最新一天」，而且日期欄位可靠，所以規則一致：

  0. 預期持股日的檔已存在      → 直接結束，不連來源（2026-12-15：避免存好之後來源晚上掛掉還發「尚未更新」假警報）
  1. 抓不到持股               → 發「⏳ 尚未更新」，下一輪再試
  2. 官網資料日期 ≠ 今天      → 發「⏳ 尚未更新（官網仍為 X）」，**不拿今天頂替**
     例外（補存晚公布的資料）：官網日期早於預期、但比已存的最新一份還新 → 照官網日期存下來
     （例：聯博 00404A 常拖過最後一輪 21:00 才公布，隔天 18:00 官網仍是前一天，以前那天就整天漏掉）
  3. 該日持股檔已存在          → 結束（冪等）
  4. 存持股 → 與前一份比較 → data json → 試算表 → Telegram

各爬蟲只需提供 fetch()，回傳 (holdings, aum_ntd, units, data_date)：
  holdings   [{code, name, shares, weight}]，code 為純數字／英數代號（不帶 .TW）
  aum_ntd    基金淨資產（元）；來源沒給或日期對不上就給 0（build_data_json 會沿用前一日）
  units      已發行單位數（股，不是張）
  data_date  官網持股日 YYYY-MM-DD；失敗給 ""

--save-only：新基金上線用。只存今天的持股檔、印出 onboard_etf.py 該帶的參數，
不寫試算表、不發 Telegram（見交接文件「新增 ETF 步驟」）。
"""

import glob
import json
import os
import re
import sys
from collections import Counter

from alloc_sources import get_alloc
from etf_core import (
    build_data_json, holdings_exist_for, load_prev_holdings, notification_text,
    prev_trading_day, save_holdings, today_tw,
)
from notify import send_telegram, send_update_notification
from sheets_helper import append_holdings_to_sheets


def known_names(exclude_code=None):
    """代號 → 慣用中文簡稱，取自其他 ETF 已有的 data_*.json（多數決）。

    摩根官網給的是公司全名（台灣積體電路製造、聯發科技），其他投信是簡稱（台積電、聯發科）；
    網頁的跨檔比較／搜尋顯示名稱，統一用簡稱才不會同一檔股票長得不一樣。查不到的維持來源名稱。
    """
    names = {}
    for path in glob.glob("data_00*A.json"):
        if exclude_code and os.path.basename(path) == f"data_{exclude_code}.json":
            continue
        try:
            with open(path, encoding="utf-8") as f:
                for h in json.load(f).get("holdings", []):
                    names.setdefault(str(h.get("code")), Counter())[h.get("name", "")] += 1
        except Exception:
            continue
    return {c: cnt.most_common(1)[0][0] for c, cnt in names.items() if cnt and cnt.most_common(1)[0][0]}


def latest_saved_date(cfg):
    """已存持股檔裡最新的日期（YYYY-MM-DD）；沒有就回 ""。"""
    pattern = os.path.join(cfg.holdings_dir, f"{cfg.code}_holdings_*.json")
    dates = [m.group(1) for f in glob.glob(pattern)
             if (m := re.search(r"_holdings_(\d{4}-\d{2}-\d{2})\.json$", f))]
    return max(dates, default="")


def run_main(cfg, fetch, log, t1=False):
    """cfg＝FundConfig；fetch＝() -> (holdings, aum_ntd, units, data_date)。

    t1＝True：海外成分股的 ETF（持股日＝前一個交易日，網頁標「海外ETF晚1日」，etfs.json 的 t1 也要設 true），
    預期持股日是前一個交易日而不是今天；其餘規則相同。
    """
    today = today_tw()
    run_str = (prev_trading_day(today) if t1 else today).strftime("%Y-%m-%d")
    label = f"{cfg.code} {cfg.name}"
    save_only = "--save-only" in sys.argv
    log.info(f"=== {cfg.code} Check & Update started（預期持股日 {run_str}）===")

    if not save_only and holdings_exist_for(cfg, run_str):
        log.info(f"Holdings for {run_str} already exist. Nothing to do（未連線來源）.")
        return

    holdings, aum_ntd, units, data_date = fetch()
    if not holdings:
        log.error("No holdings fetched. Will retry next run.")
        if not save_only:
            send_telegram(f"⏳ {label} 持股尚未更新\n📅 {run_str}\n🔄 將於 30 分鐘後再次檢查...")
        return

    # 資料日期驗證：官網日期須等於預期持股日（T0＝今天、T+1＝前一交易日）；save-only（上線用）允許以官網最新一天為基準日
    if data_date != run_str and not save_only:
        last = latest_saved_date(cfg)
        if data_date and data_date < run_str and (not last or data_date > last):
            # 不是拿別天頂替：資料就是官網標的那一天，只是公布得晚、前一晚沒抓到
            log.info(f"官網資料日期 {data_date} 早於預期 {run_str}，但尚未存過（最新一份 {last}）→ 補存這一天")
        else:
            log.info(f"官網資料日期 {data_date!r} != 預期 {run_str}，尚未更新。")
            send_telegram(f"⏳ {label} 持股尚未更新（官網仍為 {data_date}）\n🔄 將於 30 分鐘後再次檢查...")
            return

    if holdings_exist_for(cfg, data_date):
        log.info(f"Holdings for {data_date} already exist. Nothing to do.")
        return

    save_holdings(cfg, data_date, holdings)
    if save_only:
        print(f"python onboard_etf.py {cfg.code} {data_date} --aum {aum_ntd} --units {units}")
        return

    prev_holdings = load_prev_holdings(cfg, data_date)
    # alloc_raw：來源要登入／換 token 才拿得到的（中信），由爬蟲把已抓到的原始資料放在 cfg 上，不再抓一次
    alloc = get_alloc(cfg.code, data_date, raw=getattr(cfg, "alloc_raw", None), holdings=holdings)
    wrapper = build_data_json(cfg, holdings, prev_holdings, data_date,
                              aum_ntd=aum_ntd, units=units, asset_alloc=alloc)
    append_holdings_to_sheets(cfg.code, wrapper["meta"]["dataDate"], wrapper["holdings"], meta=wrapper["meta"])
    send_update_notification(cfg.code, notification_text(cfg, wrapper),
                             wrapper["meta"].get("totalMarketCap", 0))
    log.info("=== Done! ===")
