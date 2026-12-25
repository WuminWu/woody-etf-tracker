# -*- coding: utf-8 -*-
"""
screener_alert.py — 你存的選股條件，每天有新股票符合就發 Telegram。

    python screener_alert.py --add "https://woody-etf-tracker.pages.dev/#tab=screen&sc=bb,etf:3"
    python screener_alert.py --add bb,etf:3 --name 庫藏股加ETF   # 直接寫也可以；冒號後面是門檻，不寫就用預設
    python screener_alert.py --list                             # 看存了哪些、各有幾檔
    python screener_alert.py --remove 1                         # 刪掉第 1 組
    python screener_alert.py --dry-run                          # 只印出今天會發什麼，不發也不記錄
    python screener_alert.py                                    # 排程用：每個交易日最多發一則，沒有新的就不發

在網頁「選股」分頁勾好條件，把網址貼給 --add 就行。

★ 條件清單存在 screener_watch.json，只留在本機（.gitignore 已排除）：repo 與網站都是公開的，不要提交它，
  也不要把裡面的條件寫進文件或 commit。換電腦時要自己複製過去，和 .env 一樣。

什麼算「新符合」：最近 5 次檢查都沒出現過。只和前一天比的話，股價在季線上下來回的股票會每隔幾天就通知一次。
剛存的那一刻已經符合的不通知，從下一個交易日開始。
由 run_institutional.ps1（22:15 起）在 screener.py 之後呼叫：那時當天資料才齊。發送失敗不記錄，下一輪再試。
"""
import argparse
import json
import os
import re
import sys
from urllib.parse import unquote

from dotenv import load_dotenv

import buyback as bb
import screener
from etf_registry import site_link
from notify import NO_TELEGRAM_ENV, safe_print, send_telegram

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))          # 排程的環境沒有 TELEGRAM_*，要自己讀
WATCH = os.path.join(ROOT, "screener_watch.json")
KEEP = 5            # 最近幾次檢查出現過就不算新的
SHOW = 20           # 一組最多列幾檔


# ── 條件清單（只在本機）──────────────────────────────────────
def load_watch():
    """檔案壞掉時直接報錯：當成空的繼續跑，下次 --add 會把原本的設定蓋掉。"""
    try:
        with open(WATCH, encoding="utf-8") as f:
            return json.load(f)["watches"]
    except FileNotFoundError:
        return []
    except (ValueError, KeyError) as e:
        raise RuntimeError(f"{os.path.basename(WATCH)} 讀不懂，請檢查內容（沒有改動它）：{e}") from e


def save_watch(watches):
    bb._write(WATCH, json.dumps({"watches": watches}, ensure_ascii=False, indent=1) + "\n")


def parse_conds(text):
    """選股頁網址或 bb,etf:3 → ['bb', 'etf:3']（照網頁順序，門檻一律寫出來，以後預設值改了也不受影響）。

    舊寫法用「.」分隔、沒有門檻（bb.etf3），照樣認得。
    """
    text = unquote(text)
    m = re.search(r"[#&?]sc=([^&\s]+)", text)
    if not m and "://" in text:
        raise RuntimeError("網址裡沒有條件，請先在選股頁勾選，再複製網址")
    text = m.group(1) if m else text
    parts = [p for p in re.split(r"[,\s]+" if re.search(r"[,:]", text) else r"[.\s]+", text) if p]
    known, out = {c.id: c for c in screener.CONDS}, {}
    for part in parts:
        cid, _, value = ("etf:3" if part == "etf3" else part).partition(":")
        c = known.get(cid)
        if not c:
            raise RuntimeError(f"沒有這個條件：{cid}。可用的：{' '.join(known)}")
        if value and not c.steps:
            raise RuntimeError(f"「{c.pre}」沒有門檻可以調")
        try:
            out[cid] = f"{cid}:{c.steps[screener.level(c, float(value) if value else None)]:g}" if c.steps else cid
        except ValueError:
            raise RuntimeError(f"「{c.pre}」沒有 {value} 這個門檻，可用的：{' '.join(f'{v:g}' for v in c.steps)}") from None
    if not out:
        raise RuntimeError("沒有寫條件")
    return [out[i] for i in known if i in out]


def pick(token):
    """'etf:3' → (第幾個條件, 第幾級門檻)；清單裡可能是舊寫法，先正規化。"""
    cid, _, value = parse_conds(token)[0].partition(":")
    i = next(i for i, c in enumerate(screener.CONDS) if c.id == cid)
    return i, screener.level(screener.CONDS[i], float(value) if value else None)


def label(token):
    i, j = pick(token)
    return screener.text(screener.CONDS[i], j)


# ── 比對 ────────────────────────────────────────────────────
class Today:
    def __init__(self, data):
        if data.get("ver") != screener.VER:
            raise RuntimeError("screener.json 是舊版條件算的，請先跑 python screener.py")
        self.date, self.conds, self.live = data["date"], data["conds"], data.get("live")
        self.rows = [dict(zip(data["cols"], r)) for r in data["rows"]]
        self.q = [screener.decode(r["q"]) for r in self.rows]

    def match(self, conds):
        sel = [pick(t) for t in conds]
        return [r for r, q in zip(self.rows, self.q) if all(screener.passes(screener.CONDS[i], q[i], j) for i, j in sel)]

    def missing(self, conds):
        """今天沒有資料的條件：連最鬆的門檻都整個市場沒有一檔符合，是來源沒抓到，不是真的都不符合。"""
        out = []
        for t in conds:
            i, _ = pick(t)
            c = screener.CONDS[i]
            loosest = 0 if c.dir == "ge" else len(c.steps) - 1
            if not any(screener.passes(c, q[i], loosest) for q in self.q):
                out.append(t)
        return out


def is_new(watch, code):
    runs = watch["runs"]
    return not runs or watch["seen"].get(code, "") < runs[0]


def remember(watch, day, codes):
    """記下這次檢查。seen 只留還在 KEEP 次以內的，檔案不會越長越大。"""
    watch["runs"] = (watch["runs"] + [day])[-KEEP:]
    seen = {**watch["seen"], **{c: day for c in codes}}
    watch["seen"] = {c: d for c, d in sorted(seen.items()) if d >= watch["runs"][0]}


def title(watch):
    return watch.get("name") or "＋".join(label(t) for t in watch["conds"])


def longtest(conds, live=None):
    """和網頁「長期驗證過的組合」完全相同的條件 → 用那邊的成績；不是就回傳 ""。

    週樣本一律算抱 20 日，和處置股「抱到最後一天」的用法不同，拿來附在通知裡會誤導。
    """
    d = bb._jload("screener_longtest.json") or {"sets": []}
    s = next((s for s in d["sets"] if parse_conds(s["sc"]) == conds), None)
    if not s:
        return ""
    unit = "每次" if s["per"] == "trade" else "每年"
    gain = "／".join(f"{p['ex']:+.1f}" for p in s["periods"])
    span = "／".join(x.split()[0] for x in d["labels"])
    now = ((live or {}).get(s["id"]) or {}).get("text")                # 上線後的成績，每天自動累計（screener_live.py）
    return f"長期驗證：{s['how']}，{unit}平均比全部股票 {gain}%（{span}，已扣成本）\n⚠️ {s['brief']}" + (f"\n{now}" if now else "")


def record(today, conds):
    """這組條件過去的成績。"""
    conds = parse_conds(",".join(conds))
    if known := longtest(conds, today.live):
        return known
    h = bb._jload("screener_history.json")
    if not h or h["ver"] != screener.VER:
        return ""
    sel = [pick(t) for t in conds]
    first = max(screener.first_day(today.conds[i], j) or "9999" for i, j in sel)
    k, _, _, ex, _, t, *_ = screener.score(h["rows"], sel, first)
    if k < 12 or t is None:
        return "過去成績：樣本太少，看不出好壞"
    return f"過去 {k} 週抱 20 日：平均比全部股票 {ex:+.1f}%" + ("，看不出差異" if abs(t) < 2 else f"（t 值 {t:.1f}）")


def stock_line(r):
    s = [f"• {r['code']} {r['name']} {r['close']:g}"]
    if r["ret20"] is not None:
        s.append(f"20 日 {r['ret20']:+.1f}%")
    if r["etfs"]:
        s.append(f"主動 ETF {r['etfs']} 檔")
    if r["trustPct"]:
        s.append(f"投信 {r['trustPct']:.1f}%")
    if r["bb"]:
        s.append(f"庫藏股到 {r['bb'][1][5:].replace('-', '/')}")
    if r.get("disp"):
        s.append(f"處置到 {r['disp'][5:].replace('-', '/')}")
    return "｜".join(s)


def section(watch, today, rows, new):
    lines = [f"【{title(watch)}】新符合 {len(new)} 檔（共 {len(rows)} 檔）"]
    lines += [stock_line(r) for r in new[:SHOW]]
    if len(new) > SHOW:
        lines.append(f"…另有 {len(new) - SHOW} 檔，請看網頁")
    rec = record(today, watch["conds"])
    return "\n".join(lines + ([rec] if rec else []) + [site_link(tab="screen", sc=",".join(parse_conds(",".join(watch["conds"])))).replace("%2C", ",").replace("%3A", ":")])


def check(watches, today):
    """→ (訊息或 None, 記下這次檢查的函式)。這裡不改 watches，發送成功才呼叫第二個。"""
    parts, done = [], []
    for w in watches:
        if w["runs"] and w["runs"][-1] >= today.date:
            continue                                                 # 這天檢查過了
        gone = today.missing(w["conds"])
        if gone:
            safe_print(f"  「{title(w)}」今天不比對：{'、'.join(label(t) for t in gone)} 沒有資料")
            continue
        rows = sorted(today.match(w["conds"]), key=lambda r: -(r["value"] or 0))
        new = [r for r in rows if is_new(w, r["code"])]
        if new:
            parts.append(section(w, today, rows, new))
        done.append((w, [r["code"] for r in rows], len(new)))

    def commit():
        for w, codes, _ in done:
            remember(w, today.date, codes)

    msg = "\n\n".join([f"🔎 選股通知 {today.date}（篩選結果，不是買賣建議）"] + parts) if parts else None
    return msg, commit, len(done)


# ── 指令 ────────────────────────────────────────────────────
def main(argv=None):
    ap = argparse.ArgumentParser(description="選股條件每日通知")
    ap.add_argument("--add", metavar="網址或條件", help="存一組條件")
    ap.add_argument("--name", help="搭配 --add：自訂名稱")
    ap.add_argument("--list", action="store_true", help="列出存了哪些")
    ap.add_argument("--remove", type=int, metavar="N", help="刪掉第 N 組")
    ap.add_argument("--dry-run", action="store_true", help="只印出，不發也不記錄")
    a = ap.parse_args(argv)
    try:
        watches = load_watch()
        data = bb._jload(screener.OUT)
        if not data:
            raise RuntimeError("沒有 screener.json，請先跑 python screener.py")
        today = Today(data)
        if a.add:
            conds = parse_conds(a.add)
            if any(parse_conds(",".join(w["conds"])) == conds for w in watches):
                raise RuntimeError("這組條件已經存過了")
            w = {"name": a.name or "", "conds": conds, "runs": [], "seen": {}}
            rows = today.match(conds)
            remember(w, today.date, [r["code"] for r in rows])
            save_watch(watches + [w])
            safe_print(f"已存：{title(w)}。目前 {len(rows)} 檔符合（不通知），下一個交易日起有新的才發 Telegram")
        elif a.remove is not None:
            if not 1 <= a.remove <= len(watches):
                raise RuntimeError(f"沒有第 {a.remove} 組，目前共 {len(watches)} 組")
            w = watches.pop(a.remove - 1)
            save_watch(watches)
            safe_print(f"已刪除：{title(w)}")
        elif a.list:
            for i, w in enumerate(watches, 1):
                safe_print(f"{i}. {title(w)}　{','.join(w['conds'])}　目前 {len(today.match(w['conds']))} 檔，上次檢查 {w['runs'][-1]}")
            if not watches:
                safe_print("還沒有存任何條件")
        elif watches:
            return send(watches, today, a.dry_run or bool(os.environ.get(NO_TELEGRAM_ENV)))
        else:
            safe_print("選股通知：沒有設定條件，略過")
    except RuntimeError as e:
        safe_print(f"選股通知：{e}")
        return 1
    return 0


def send(watches, today, dry):
    msg, commit, n = check(watches, today)
    if dry:
        safe_print(msg or f"{today.date} 沒有新符合的（試跑，不記錄）")
        return 0
    if msg and not send_telegram(msg):
        safe_print("選股通知發送失敗，下一輪再試")
        return 1
    commit()
    if n:
        save_watch(watches)
    safe_print(f"選股通知：{today.date} 檢查 {n} 組，{'已發送' if msg else '沒有新符合的' if n else '今天檢查過了或沒有資料'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
