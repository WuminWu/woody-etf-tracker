# -*- coding: utf-8 -*-
"""
etf_registry.py — 網站網址（全專案單一來源）。

背景（2026-10-14）：21 支爬蟲、日報、週報、看門狗的 Telegram 訊息結尾都寫死
https://wuminwu.github.io/woody-etf-tracker/ ，但 GitHub Pages 早已停用（回 404），
網站已搬到 Cloudflare Pages。網址改成只在這裡定義一次。
"""
from urllib.parse import urlencode

SITE_URL = "https://woody-etf-tracker.pages.dev/"


def site_link(etf=None, prefix="🔗 ", **params):
    """網站連結。帶 etf 或其他參數時加上 #etf=…&tab=…，網頁會直接打開該 ETF／分頁。

    site_link("00981A")                                   → 🔗 …/#etf=00981A
    site_link(tab="digest", dtype="tw_daily", ddate="2026-10-13", prefix="")
    """
    q = {"etf": etf} if etf else {}
    q.update({k: v for k, v in params.items() if v})
    return prefix + SITE_URL + ("#" + urlencode(q) if q else "")
