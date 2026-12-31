# -*- coding: utf-8 -*-
"""
digest_view.py — 每日日報的內容（台股、海外兩份共用；發送與存檔在 daily_digest.py，週報仍用 daily_digest.render_digest）。

2026-12-31 改版。舊版同一檔股票最多出現 5 次、每檔只有金額和 ETF 代號，而且有幾個結論會誤導：
  * 「3 家以上一起加碼」把同一家投信的多檔 ETF 各算一家（第一金的 00408A、00994A 幾乎買同一批），買 1 張也算一家。
    近 60 天 301 次裡只有 212 次真的有 3 家投信、而且金額不是零星。現在算投信、零星買賣不算（material）。
  * 只檢查賣超是不是贖回，沒檢查買超是不是申購。00406A 12/31 申購 15.9 億、淨買 7.8 億，舊版寫「經理人整體加碼意願強」。
  * 台指期完全沒提：00406A 12/31 加 420 口約 33 億，比全部現股淨買超（17 億）還大。
  * 分歧用家數排，賣 2 張的排在 3.4 億對 2.5 億前面。現在用金額（對立的那一邊有多大）。

每檔股票只出現一次，後面接：各 ETF 買賣張數與占持股比例、估計損益、連續天數與近 5 日、占成交量、處置。
規則：
  * 損益用 cost_basis.json 的平均成本（和網站同一個數字）；賣光後那裡會刪紀錄，改用快照逐日推算。
    追蹤前就持有、成本不明的不寫。
  * 申購／贖回能解釋的金額是上限（redemption.py）。
  * 只讀本機檔案、不連網；讀不到的欄位就不寫。同樣的輸入一定產生同樣的文字（tests/test_digest_determinism.py）。
"""
import json
import os
from collections import defaultdict
from datetime import date, timedelta

import disposal
import etf_registry
import redemption
import stock_splits
import trust_flow as tf
import tw_prices
from etf_core import is_first_day, trade_amount
from market_utils import is_stock_code
from sectors import sector
from tw_calendar import next_trading_day, prev_trading_day

ROOT = os.path.dirname(os.path.abspath(__file__))

TOP = 6                 # 淨買超／淨賣超各列幾檔
MAX_ETFS = 3            # 一檔股票最多寫幾檔 ETF 的明細
HOUSES_MIN = 3          # 幾家投信同方向才算「一起」
MATERIAL_AMT = 5e7      # 買賣 5 千萬以上，或基金規模的 0.05% 以上，才算數
MATERIAL_PCT = 5e-4
SPLIT_MIN = 5e7         # 對作：買賣兩邊都要有這麼多
LIST_MIN = 1e7          # 其他新建倉／清倉的門檻
WINDOW = redemption.WINDOW
VOLUME_MIN = 0.05       # 占成交量 5% 以上才寫
MOVE_MIN = 0.20         # 占原持股 20% 以上才寫增減比例
PL_MIN = 0.05           # 損益不到 5% 不寫
FLOW_MIN, FLOW_MIN_PCT, FLOW_MIN_SMALL = 5e8, 0.02, 1e8      # 申贖 5 億以上，或 2% 以上且滿 1 億才點名
FUTURES_MIN = 1e8
PREMIUM_ALERT = 1.0     # 市價與淨值差幾 % 以上要提醒
EX_DAYS = 5             # 幾個交易日內除息要提醒


def yi(v):
    return f"{v / 1e8:.1f}億"


def syi(v):
    return f"{v / 1e8:+.1f}億"


def md(day):
    return f"{int(day[5:7])}/{int(day[8:10])}"


def _jload(name):
    try:
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def usable(h):
    return not h.get("isFutures") and is_stock_code(h.get("code", ""))


def material(amount, cap_yi):
    return abs(amount) >= MATERIAL_AMT or (bool(cap_yi) and abs(amount) >= cap_yi * 1e8 * MATERIAL_PCT)


# ---------------- 過去幾天的資料 ----------------
def load_snaps(before):
    return [(d, redemption.read_snapshot(d)) for d in redemption.snapshot_dates() if d < before]


def quantity(code, shares):
    """台股寫張（不到 10 張留一位小數），海外寫股。"""
    if " " in code:
        return f"{shares:,.0f}股"
    lots = shares / 1000
    return f"{lots:,.0f}張" if lots >= 10 or lots == int(lots) else f"{lots:,.1f}張"


def past_flows(snaps, etf_data, etfs, days=WINDOW * 2):
    """{代號: [前 1 份、前 2 份…的淨買賣金額]}，每檔 ETF 各自往回數（海外晚一天揭露，用日期對齊會重複算到今天那份）。
    快照不列已經賣光的股票，要拿前一份比才看得到。"""
    out = defaultdict(lambda: [0.0] * days)
    for etf in etfs:
        own = (etf_data.get(etf, {}).get("meta") or {}).get("dataDate") or "9999"
        rows = [(d, s) for d, s in snaps if d < own and etf in s][-(days + 1):]
        for k, ((d0, s0), (d1, s1)) in enumerate(reversed(list(zip(rows, rows[1:])))):
            meta, now = s1[etf].get("meta") or {}, s1[etf].get("holdings") or []
            if is_first_day(now):
                continue
            for h in now:
                if h.get("diffShares") and usable(h):
                    out[h["code"]][k] += trade_amount(h, meta)
            held = {h["code"] for h in now}
            for h in s0[etf].get("holdings") or []:
                if h["code"] in held or not usable(h) or not (h.get("shares") or 0) > 0:
                    continue
                cap0 = (s0[etf].get("meta") or {}).get("totalMarketCap") or 0
                value = (h.get("todayWeight") or 0) / 100 * cap0 * 1e8      # 台幣；海外股的 price 是原幣
                if not value and " " not in h["code"]:
                    value = h["shares"] * (h.get("price") or 0)
                out[h["code"]][k] -= value
    return out


def streak(today, past):
    """今天的方向連續幾天（含今天）。"""
    n = 1
    for v in past:
        if v * today <= 0:
            break
        n += 1
    return n


class Costs:
    """賣方的估計成本：網站的 cost_basis.json；已經賣光（紀錄被刪）的用今天以前的快照推算（trust_flow 的平均成本法）。"""

    def __init__(self, snaps, report_date):
        self.day, self.snaps, self.index, self.memo = report_date, snaps, None, {}
        self.book = _jload("cost_basis.json")

    def pl(self, etf, code, price):
        """現價相對估計成本的損益（0.1＝賺 10%）；成本不明回 None。"""
        cost = ((self.book.get(etf) or {}).get(code) or {}).get("avgCost") or self._before(etf, code)
        return price / cost - 1 if cost and price else None

    def _before(self, etf, code):
        if " " in code:         # 海外股 2026-07 以前的快照存的是原幣股價，推出來會差幾十倍
            return None
        if self.index is None:
            self.index = tf.index_snaps(self.snaps)
        if code not in self.memo:
            self.memo[code] = tf.active_from_index(code, self.index, {})[1]
        st = self.memo[code].get(etf)
        return st["cost"] * stock_splits.factor(code, self.day) if st and st["cost"] and not st["seeded"] else None


# ---------------- 今天的資料 ----------------
class Stock:
    def __init__(self, code, name):
        self.code, self.name = code, name
        self.trades = []        # (etf, 金額, 持股列, 規模億)
        self.net = 0.0

    def side(self, sign):
        return sorted((t for t in self.trades if t[1] * sign > 0), key=lambda t: (-abs(t[1]), t[0]))

    def amount(self, sign):
        return sum(t[1] for t in self.side(sign))

    def houses(self, sign, house):
        return {house.get(t[0], t[0]) for t in self.side(sign) if material(t[1], t[3])}


def flow_of(meta):
    """今日淨申購金額（元，負＝贖回）；缺資料回 0。"""
    now, was = meta.get("totalShares") or 0, meta.get("prevTotalShares") or 0
    return (now - was) / now * (meta.get("totalMarketCap") or 0) * 1e8 if now and was else 0.0


def futures_moves(etf_data, codes):
    """[(etf, 期貨代號, 口數變化, 約當金額, 有沒有賣出買權)]，金額大的在前。每口多少錢由各檔的權重 ÷ 口數反推。"""
    out, unit = [], {}
    for etf in sorted(etf_data):
        a = (etf_data[etf]["meta"] or {}).get("assetAllocation") or {}
        for f in a.get("futures") or []:
            if f.get("contracts") and f.get("weight") and a.get("netAsset"):
                unit[f["code"]] = f["weight"] / 100 * a["netAsset"] / f["contracts"]
    for etf in codes:
        a = (etf_data[etf]["meta"] or {}).get("assetAllocation") or {}
        moved = (a.get("delta") or {}).get("futuresContracts") or {}
        short_call = any((o.get("contracts") or 0) < 0 for o in a.get("options") or [])
        for code, n in moved.items():
            value = n * unit.get(code, 0)
            if abs(value) >= FUTURES_MIN:
                out.append((etf, code, n, value, short_call))
    return sorted(out, key=lambda r: (-abs(r[3]), r[0]))


def day_return(etf, meta, day, div):
    """ETF 今天的含息漲跌 %；市價不是當天的回 None。"""
    if meta.get("priceDate") != day or not meta.get("prevPrice") or not meta.get("etfPrice"):
        return None
    paid = sum(r[1] or 0 for r in div.get(etf, []) if r[0] == day)
    return ((meta["etfPrice"] + paid) / meta["prevPrice"] - 1) * 100


class View:
    """把一份日報需要的東西算好；render() 只負責寫成文字。"""

    def __init__(self, day, etf_data, updated, contributors=(), etfs=(), tw=True):
        self.day, self.tw, self.data = day, tw, etf_data
        self.first_day = [c for c in updated if is_first_day(etf_data[c]["holdings"])]
        self.main = [c for c in updated if c not in self.first_day]
        self.extra = [c for c in contributors if c in etf_data and not is_first_day(etf_data[c]["holdings"])]
        self.house = etf_registry.houses()
        self.names = {}         # 同一檔股票各投信寫法不同：台股用證交所簡稱，海外取最短的寫法
        for h in sorted((h for e in etf_data.values() for h in e["holdings"]), key=lambda h: (len(h["name"]), h["name"])):
            self.names.setdefault(h["code"], h["name"])
        self.names.update(_jload("stock/index.json"))
        self.stocks, self.gross = {}, {}
        for etf in self.main + self.extra:
            meta = etf_data[etf]["meta"]
            buy = sell = 0.0
            for h in etf_data[etf]["holdings"]:
                if not h.get("diffShares") or not usable(h):
                    continue
                a, code = trade_amount(h, meta), h["code"]
                s = self.stocks.setdefault(code, Stock(code, self.names[code]))
                s.trades.append((etf, a, h, meta.get("totalMarketCap") or 0))
                s.net += a
                buy, sell = buy + max(a, 0), sell + max(-a, 0)
            self.gross[etf] = buy, sell
        self.buy = sum(b for b, _ in self.gross.values())
        self.sell = sum(s for _, s in self.gross.values())
        self.net = self.buy - self.sell

        # 申購／贖回最多能解釋多少（海外 ETF 的台股部位不算：拿整檔基金的申贖去比會失真）
        self.flows = {c: flow_of(etf_data[c]["meta"]) for c in self.main}
        self.by_inflow = sum(max(0.0, min(f, self.gross[c][0] - self.gross[c][1])) for c, f in self.flows.items())
        self.by_redeem = sum(redemption.explained(self.gross[c][1], self.gross[c][0], max(-f, 0.0))
                             for c, f in self.flows.items())

        snaps = load_snaps(day)
        self.past = past_flows(snaps, etf_data, etf_registry.codes() if tw else list(etfs))
        if tw:      # 海外 ETF 只算它的台股部位
            self.past = {c: p for c, p in self.past.items() if " " not in c}
        self.costs = Costs(snaps, day)
        self.holders = self._holders(etf_data)
        prev = prev_trading_day(date.fromisoformat(day)).isoformat()
        self.volume = tw_prices.volumes_for(day, fetch=False) if tw else {}
        self.prev_close = _jload(f"price_cache/{prev}.json") if tw else {}
        rows = disposal.load() if tw else []
        self.disposal = disposal.ending(day, rows["rows"] if isinstance(rows, dict) else rows)
        self.perf = _jload("performance.json")
        levels = _jload("price_cache/taiex_tr.json") if tw else {}
        self.market = (levels[day] / levels[prev] - 1) * 100 if levels.get(day) and levels.get(prev) else None

    @staticmethod
    def _holders(etf_data):
        """{代號: 目前持有的主動 ETF}。全部追蹤的都算，不只這一組。"""
        out = defaultdict(set)
        for etf in etf_registry.codes():
            doc = etf_data.get(etf) or _jload(f"data_{etf}.json")
            for h in doc.get("holdings") or []:
                if (h.get("shares") or 0) > 0 and (h.get("todayWeight") or 0) > 0:      # 權重 0.00% 是賣剩的零頭
                    out[h["code"]].add(etf)
        return out

    def change(self, s):
        """個股今天的漲跌 %；除權息日、查不到前一天收盤回 None。"""
        h = s.trades[0][2]
        if self.volume.get(s.code, [0, False])[1]:
            return None
        was = self.prev_close.get(s.code) or next((t[2]["prevPrice"] for t in s.trades if t[2].get("prevPrice")), None)
        if was and self.tw:
            was /= stock_splits.ratio(s.code, prev_trading_day(date.fromisoformat(self.day)).isoformat(), self.day)
        return (h["price"] / was - 1) * 100 if was and h.get("price") else None

    # ---- 文字零件 ----
    def trade_text(self, t):
        etf, amount, h, cap = t
        now, was, diff = h.get("shares") or 0, h.get("prevShares") or 0, h["diffShares"]
        size, notes = quantity(h["code"], abs(diff)), []
        if diff > 0:
            text = f"{etf} +{size}" if was else f"{etf} 新建倉 {size}"
            if was and diff / was >= MOVE_MIN:
                notes.append(f"持股多 {diff / was:.0%}")
            elif not was and cap and amount / cap / 1e6 >= 0.05:
                notes.append(f"占基金 {amount / cap / 1e6:.1f}%")
        else:
            text = f"{etf} -{size}" if now else f"{etf} 清倉 {size}"
            if now and was and -diff / was >= MOVE_MIN:
                notes.append(f"砍掉 {-diff / was:.0%}")
            pl = self.costs.pl(etf, h["code"], h.get("price"))
            if pl is not None and abs(pl) >= PL_MIN:
                notes.append(f"估{'賺' if pl > 0 else '虧'} {abs(pl):.0%}")
        return text + (f"（{'，'.join(notes)}）" if notes else "")

    def tags(self, s):
        """連續天數、近 5 日、占成交量、只有誰持有、處置。"""
        out, past = [], self.past.get(s.code) or [0.0] * WINDOW
        n, before = streak(s.net, past), sum(past[:WINDOW - 1])
        word, five = ("買", "賣")[s.net < 0], f"近 {WINDOW} 日 {syi(s.net + before)}"
        if n >= 2:
            out.append(f"連 {n}{'+' if n > len(past) else ''} 日{word}，{five}")
        elif before * s.net < 0 and abs(before) >= MATERIAL_AMT:
            out.append(f"前 {WINDOW - 1} 日{'賣' if s.net > 0 else '買'} {yi(abs(before))}，今天轉{word}")
        elif abs(before) >= MATERIAL_AMT:
            out.append(five)
        traded = self.volume.get(s.code, [0])[0]
        shares = sum(abs(t[2]["diffShares"]) for t in s.side(1 if s.net > 0 else -1))
        if traded and shares / traded >= VOLUME_MIN:
            out.append(f"占成交量 {shares / traded:.0%}")
        held = self.holders.get(s.code, set())
        if len(held) == 1 and any(not t[2].get("prevShares") for t in s.trades):
            out.append("主動 ETF 只有它持有")
        elif not held:
            out.append("賣完已沒有主動 ETF 持有")
        if s.code in self.disposal:
            out.append(f"處置到 {md(self.disposal[s.code])}")
        return out

    def stock_lines(self, i, s):
        pct = self.change(s)
        head = f"{i}. {s.name} {s.code}　{syi(s.net)}"
        if pct is not None:
            limit = "漲停" if pct >= 9.7 else "跌停" if pct <= -9.7 else ""
            head += f"（股價 {pct:+.1f}%{' ' + limit if self.tw and limit else ''}）"
        sign = 1 if s.net > 0 else -1
        ordered = s.side(sign) + s.side(-sign)
        shown = [t for k, t in enumerate(ordered) if k < MAX_ETFS]
        big_other = next((t for t in s.side(-sign) if material(t[1], t[3])), None)
        if big_other and big_other not in shown:        # 反方向的大單一定要看得到
            shown[-1] = big_other
        rest = len(ordered) - len(shown)
        body = "、".join(self.trade_text(t) for t in shown) + (f"、另 {rest} 檔" if rest else "")
        return [head, "　" + "｜".join([body] + self.tags(s))]


# ---------------- 區塊 ----------------
def _dividend(amount, meta):
    if not amount:
        return "金額未公布"
    price = meta.get("etfPrice")
    return f"{amount:g} 元" + (f"，約 {amount / price:.1%}" if price else "")


def key_points(v):
    """最上面的「先看這幾點」。"""
    out = []
    if v.buy or v.sell:
        out.append(f"- 買 {yi(v.buy)}、賣 {yi(v.sell)}，淨 {syi(v.net)}。")
        active = v.net - v.by_inflow + v.by_redeem
        tilt = active / (v.buy + v.sell)
        word = "多空相當" if abs(tilt) < 0.1 else ("小幅" if abs(tilt) < 0.3 else "明顯") + ("偏多" if tilt > 0 else "偏空")
        if v.by_inflow + v.by_redeem < 0.03 * (v.buy + v.sell):
            out.append(f"- 申購贖回幾乎沒有影響，幾乎都是經理人主動調整，{word}。")
        else:
            out.append(f"- 申購最多解釋 {yi(v.by_inflow)}買超、贖回最多解釋 {yi(v.by_redeem)}賣超；"
                       f"扣掉後經理人主動淨 {syi(active)}，{word}。")
        etf, (b, s) = max(v.gross.items(), key=lambda r: (sum(r[1]), r[0]))
        if len(v.gross) > 1 and b + s >= 0.4 * (v.buy + v.sell):
            out.append(f"- {etf} 一檔就占今天買賣金額的 {(b + s) / (v.buy + v.sell):.0%}"
                       f"（淨 {syi(b - s)}）；其他 ETF 合計淨 {syi(v.net - b + s)}。")
    moves = futures_moves(v.data, v.main)[:3]
    if moves:
        text = "、".join(f"{etf} {'加' if n > 0 else '減'} {abs(n):,} 口{'' if code == 'TX' else ' ' + code}（約 {syi(value)}）"
                        for etf, code, n, value, _ in moves)
        hedged = "、".join(sorted({m[0] for m in moves if m[4]}))
        out.append(f"- {'台指期' if all(m[1] == 'TX' for m in moves) else '期貨'}（不在買賣超裡）：{text}。"
                   + (f"{hedged} 同時有賣買權，期貨常跟著避險調整，別直接當成看多看空。" if hedged else ""))

    flows = []
    for etf, f in sorted(v.flows.items(), key=lambda r: (-abs(r[1]), r[0])):
        meta = v.data[etf]["meta"]
        pct = (meta["totalShares"] / meta["prevTotalShares"] - 1) if f else 0
        if abs(f) >= FLOW_MIN or (abs(pct) >= FLOW_MIN_PCT and abs(f) >= FLOW_MIN_SMALL):
            flows.append(f"{etf} {'申購' if f > 0 else '贖回'} {yi(abs(f))}（{pct:+.1%}）")
    if flows:
        out.append(f"- 申贖較大：{'、'.join(flows[:4])}。")

    if v.market is not None:
        rets = {c: r for c in v.main if (r := day_return(c, v.data[c]["meta"], v.day, v.perf.get("div") or {})) is not None}
        if len(rets) >= 5:
            best, worst = max(rets, key=lambda c: (rets[c], c)), min(rets, key=lambda c: (rets[c], c))
            win = sum(r > v.market for r in rets.values())
            out.append(f"- 大盤 {v.market:+.1f}%（含息）；{len(rets)} 檔中 {win} 檔贏大盤，"
                       f"最好 {best} {rets[best]:+.1f}%、最差 {worst} {rets[worst]:+.1f}%。")

    prem = sorted(((c, p) for c in v.main if (p := v.data[c]["meta"].get("premium")) is not None and abs(p) >= PREMIUM_ALERT),
                  key=lambda r: (-abs(r[1]), r[0]))
    if prem:
        out.append(f"- 市價偏離淨值 {PREMIUM_ALERT:.0f}% 以上："
                   + "、".join(f"{c} {'溢價' if p > 0 else '折價'} {abs(p):.1f}%" for c, p in prem[:5])
                   + (f"，另 {len(prem) - 5} 檔" if len(prem) > 5 else "") + "。")

    last = date.fromisoformat(v.day)
    for _ in range(EX_DAYS):
        last = next_trading_day(last)
    ex = sorted((d, c, amt) for c, (d, amt) in (v.perf.get("next") or {}).items()
                if c in v.data and c not in v.extra and v.day < d <= last.isoformat())
    if ex:
        out.append("- 快除息：" + "、".join(f"{c} {md(d)}（{_dividend(amt, v.data[c]['meta'])}）" for d, c, amt in ex) + "。")
    return out


def together(v, sign, shown):
    """≥3 家投信同方向：[(股票, 幾家, 這一邊的合計金額)]。"""
    rows = [(s, len(s.houses(sign, v.house)), s.amount(sign)) for s in v.stocks.values()]
    rows = sorted((r for r in rows if r[1] >= HOUSES_MIN), key=lambda r: (-r[1], -abs(r[2]), r[0].code))
    out = []
    for s, n, amount in rows:
        who = "明細見上" if s.code in shown else "、".join(t[0] for t in s.side(sign) if material(t[1], t[3]))
        flip = f"，但整體淨{'賣' if sign > 0 else '買'} {yi(abs(s.net))}" if s.net * sign < 0 else ""
        out.append(f"- {s.name} {s.code}　{n} 家{'買' if sign > 0 else '賣'} {yi(abs(amount))}{flip}（{who}）")
    return out


def render(v, title, subhead, provenance):
    lines = [provenance, "", title, subhead]
    if v.first_day:
        lines.append(f"（{'、'.join(v.first_day)} 為首日資料，不列入統計）")

    def block(head, body):
        if body:
            lines.extend(["", head, *body])

    points = key_points(v)
    block("📌 先看這幾點", points)

    ranked = sorted(v.stocks.values(), key=lambda s: (-s.net, s.code))
    buys = [s for s in ranked if s.net > 0][:TOP]
    sells = [s for s in reversed(ranked) if s.net < 0][:TOP]
    shown = {s.code for s in buys + sells}
    block("💰 淨買超最多", [x for i, s in enumerate(buys, 1) for x in v.stock_lines(i, s)])
    block("🔻 淨賣超最多", [x for i, s in enumerate(sells, 1) for x in v.stock_lines(i, s)])

    up, down = together(v, 1, shown), together(v, -1, shown)
    rule = f"{HOUSES_MIN} 家以上投信一起"
    block(f"🤝 {rule}買（同投信只算一家，零星買賣不算）", up)
    block(f"⚠️ {rule}賣", down)
    if not down and v.stocks:
        lines.extend([""] * (not up) + [f"沒有股票被 {rule}賣。"])

    split = sorted((s for s in v.stocks.values() if s.code not in shown and min(s.amount(1), -s.amount(-1)) >= SPLIT_MIN),
                   key=lambda s: (-min(s.amount(1), -s.amount(-1)), s.code))[:3]

    def who(s, sign, word):
        return "、".join(f"{t[0]} {word} {yi(abs(t[1]))}" for t in s.side(sign)[:2] if abs(t[1]) >= LIST_MIN)

    block("⚔️ 經理人對作", [f"- {s.name} {s.code}　{who(s, 1, '買')} ↔ {who(s, -1, '賣')}" for s in split])

    big_sellers = []
    for etf in v.main:
        meta, (b, s) = v.data[etf]["meta"], v.gross[etf]
        if s >= redemption.DIGEST_MIN_SELL and meta.get("totalShares") and meta.get("prevTotalShares"):
            window = redemption.recent(etf, meta["dataDate"], s, b, meta["totalShares"], meta.get("totalMarketCap") or 0)
            share = redemption.share(*(window or (s, b, max(-v.flows[etf], 0.0))))
            if share >= redemption.PARTLY:
                big_sellers.append((-s, f"- {etf} 今天賣 {yi(s)}，{f'近 {WINDOW} 日' if window else '今天的'}賣超最多 {share:.0%} 是贖回造成"
                                        f"→ {redemption.verdict(share)}"))
    block("🔎 大賣但可能是被贖回逼的", [t for _, t in sorted(big_sellers)])

    opened, closed = [], []
    for s in v.stocks.values():
        if s.code in shown:
            continue
        for t in s.trades:
            if abs(t[1]) < LIST_MIN:
                continue
            if t[1] > 0 and not t[2].get("prevShares"):
                opened.append((-t[1], s.code, f"{s.name} {s.code}（{t[0]} {yi(t[1])}）"))
            elif t[1] < 0 and not t[2].get("shares"):
                closed.append((t[1], s.code, f"{s.name} {s.code}（{t[0]} {yi(-t[1])}）"))
    extra = [f"{label}{'、'.join(r[2] for r in sorted(rows)[:TOP])}" for label, rows in (("🆕 其他新建倉：", opened), ("🗑️ 其他清倉：", closed)) if rows]
    if extra:
        lines.extend(["", *extra])

    five = {c: sum(p[:WINDOW - 1]) for c, p in v.past.items()}
    for s in v.stocks.values():
        five[s.code] = five.get(s.code, 0.0) + s.net
    label = lambda c: f"{v.names.get(c, '')} {c}".strip()
    order = sorted(five, key=lambda c: (-five[c], c))
    body = [f"{word}：" + "、".join(f"{label(c)}（{syi(five[c])}）" for c in codes)
            for word, codes in (("買最多", [c for c in order[:3] if five[c] > MATERIAL_AMT]),
                                ("賣最多", [c for c in order[::-1][:3] if five[c] < -MATERIAL_AMT])) if codes]
    block(f"📆 近 {WINDOW} 日累計", body)

    if v.tw:
        net = defaultdict(float)
        for s in v.stocks.values():
            net[sector(s.code)] += s.net
        other = net.pop("其他", 0.0)
        flows = sorted(net.items(), key=lambda r: (-r[1], r[0]))
        body = [f"{word}：" + "、".join(f"{k} {syi(x)}" for k, x in rows)
                for word, rows in (("流入", [r for r in flows if r[1] >= LIST_MIN][:4]),
                                   ("流出", [r for r in flows[::-1] if r[1] <= -LIST_MIN][:4])) if rows]
        if abs(other) >= MATERIAL_AMT:
            body.append(f"未分類 {syi(other)}")
        block("🏭 產業淨額", body)
    return "\n".join(lines) + "\n"
