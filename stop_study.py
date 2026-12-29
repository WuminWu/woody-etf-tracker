# -*- coding: utf-8 -*-
"""
stop_study.py — 投信「停損週」之後還會再賣多少：trust_view.STOP_BUCKETS 的數字怎麼來的。

    python stop_study.py          # 手動跑，不在排程；改了停損週的定義或過幾個月想更新數字時用

事件定義只有一份（trust_view.stop_loss），同一檔事件之後 20 個交易日內不重複計。
量的是「之後 20 個交易日內投信累計淨賣的最大值 ÷（事件日投信持股 − 被動 ETF 持股）」。
只讀本機檔案：institutional/、price_cache/trust_hold/<掃描日>/（一年的投信估計持股）、passive_snapshots/。

限制：只有一年的資料、沒有做樣本外驗證；被動持股用最新一份代替歷史值。
"""
import glob
import json
import os
import statistics

import trust_flow as tf
import trust_view as tv
from non_active_flow import jload

ROOT = os.path.dirname(os.path.abspath(__file__))
HORIZON = 20


def events():
    """→ [(本週賣掉原持股 %, 之後最多再淨賣占剩餘非被動持股, 代號, 事件日, 市值億)]"""
    folder = sorted(glob.glob(os.path.join(ROOT, "price_cache", "trust_hold", "20*", "")))[-1]
    codes = [n[:-5] for n in os.listdir(folder) if len(n) == 9 and n[:4].isdigit()]
    inst = tf.load_inst(codes)
    latest = jload(tf.dated("passive_snapshots")[-1][1])["etfs"]
    passive = {}
    for v in latest.values():
        for h in v["holdings"]:
            passive[h["code"]] = passive.get(h["code"], 0) + h["shares"] / 1000
    rank = jload(os.path.join(ROOT, "trust_holding.json"))
    cap = {r[0]: r[rank["cols"].index("cap")] for r in rank["rows"]}
    out = []
    for code in codes:
        rows = inst.get(code) or {}
        data = jload(os.path.join(folder, code + ".json"))
        if len(rows) < 80 or not isinstance(data, list):
            continue
        hold = {r[0]: r[2] for r in data if len(r) > 2}
        days = sorted(rows)
        close = tf.closes(rows)
        trust, price = [rows[d]["trust"] / 1000 for d in days], [close[d] for d in days]
        next_ok = 0
        for i in range(40, len(days) - HORIZON):
            d = days[i]
            if i < next_ok or d not in hold:
                continue
            hit = tv.stop_loss(trust[:i + 1], price[:i + 1], hold[d], 0)
            left = hold[d] - passive.get(code, 0)
            if not hit or left <= 0:
                continue
            total, worst = 0, 0
            for n in trust[i + 1:i + 1 + HORIZON]:
                total += n
                worst = min(worst, total)
            out.append((hit["sold"], min(-worst / left, 1), code, d, cap.get(code, 0)))
            next_ok = i + HORIZON
    return out


def line(label, values):
    v = sorted(values)
    print(f"{label}：{len(v)} 次，中位 {statistics.median(v) * 100:.1f}%，P75 {v[int(len(v) * .75)] * 100:.1f}%" if v else f"{label}：沒有")


def main():
    ev = events()
    print(f"事件 {len(ev)} 次（{min(e[3] for e in ev)} ～ {max(e[3] for e in ev)}）")
    for lo, hi in ((0, 10), (10, 25), (25, 1e9)):
        line(f"本週賣掉原持股 {lo:g}～{hi:g}%", [e[1] for e in ev if lo <= e[0] < hi])
    for lo, hi in ((0, tv.BIG_CAP), (tv.BIG_CAP, 1e9)):
        line(f"  <10% 組、市值 {lo:g}～{hi:g} 億", [e[1] for e in ev if e[0] < 10 and lo <= e[4] < hi])


if __name__ == "__main__":
    main()
