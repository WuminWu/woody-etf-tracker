#!/usr/bin/env python3
"""個股被哪些主動式 ETF 持有／加減碼調查。

用法（在專案根目錄執行，或任何地方，路徑自動定位）：
  python holder_flow.py 6531                      # 預設：最近 30 天
  python holder_flow.py 6531 --since 7d           # 近 7 天（d=天 w=週 m=月(30天)）
  python holder_flow.py 6531 --since 2m           # 近 2 個月
  python holder_flow.py 6531 --since 11/1         # 指定日（MM/DD 或 YYYY-MM-DD）
  python holder_flow.py 6531 --since 11/1 --until 11/30   # 指定區間（結束日省略 = 到最新）
  python holder_flow.py 6531 --etf 00982A --history   # 該 ETF 過去「砍一半」後的下場

單位一律「張」(= 1000 股)。
日期以「最新快照日」為今天；--since 若落在非交易日，往後取第一個交易日。
基準 = 起始日之後該 ETF 第一份快照的 prevShares（等於前一交易日收盤持股）。
目前持股 = data_<ETF>.json（最新）；指定 --until 時改用該日快照。
"""
import argparse, collections, datetime, glob, json, os, re, sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), *['..'] * 4))
os.chdir(ROOT)
sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, ROOT)

from stock_splits import factor, is_dust         # 分割前的股數換算成分割後


def load_json(p):
    with open(p, encoding='utf-8') as f:
        return json.load(f)


def zhang(n):
    return int(round(n / 1000))


def latest_snapshot_date():
    return max(os.path.basename(p)[:-5] for p in glob.glob('snapshots/20*.json'))


def resolve_date(s, ref):
    """'30d' '4w' '2m' → ref 往前推；'11/1' '11-01' → 最近一個不晚於 ref 的該日；'2026-11-02' 原樣。"""
    ref_d = datetime.date.fromisoformat(ref)
    m = re.fullmatch(r'(\d+)([dwm])', s.strip().lower())
    if m:
        n, u = int(m.group(1)), m.group(2)
        return (ref_d - datetime.timedelta(days=n * {'d': 1, 'w': 7, 'm': 30}[u])).isoformat()
    m = re.fullmatch(r'(\d{1,2})[/-](\d{1,2})', s.strip())
    if m:
        d = datetime.date(ref_d.year, int(m.group(1)), int(m.group(2)))
        if d > ref_d:
            d = d.replace(year=d.year - 1)
        return d.isoformat()
    return datetime.date.fromisoformat(s.strip()).isoformat()


def load_snapshots(since, until=None):
    """回傳 [(date, {etf: {'meta':..., 'holdings':[...]}})]，只含 since~until。"""
    out = []
    for p in sorted(glob.glob('snapshots/20*.json')):
        d = os.path.basename(p)[:-5]
        if d >= since and (until is None or d <= until):
            out.append((d, load_json(p)))
    return out


def load_current():
    cur = {}
    for p in glob.glob('data_0*.json'):
        c = re.search(r'data_(\w+)\.json', p).group(1)
        cur[c] = load_json(p)
    return cur


def investigate(code, since, snaps, cur, names, context, until=None):
    # series[etf][date] = (prev, shares, weight, price)
    series = collections.defaultdict(dict)
    last = {}
    stock_name = None
    prev_d = None
    for d, snap in snaps:
        f, pf = factor(code, d), factor(code, prev_d or d)
        prev_d = d
        for etf, v in snap.items():
            hit = [h for h in v['holdings'] if h['code'] == code]
            if hit:
                h = hit[0]
                stock_name = h['name']
                was, now = h['prevShares'] * pf, h['shares'] * f
                if is_dust(code, now - was, now):
                    was = now
                series[etf][d] = (was, now, h['todayWeight'], h['price'])
                last[etf] = h['shares'] * f
            elif last.get(etf, 0) > 0:          # 上次有、這次沒有 = 清倉
                series[etf][d] = (last[etf], 0, 0, None)
                last[etf] = 0
    # data_*.json 才是最新；快照缺最新一天時用它補現況
    data_dates = {}
    for etf, dd in cur.items():
        data_dates[etf] = dd['meta'].get('dataDate')
        hit = [h for h in dd['holdings'] if h['code'] == code]
        if hit and etf not in series and until is None:
            stock_name = stock_name or hit[0]['name']
            series[etf] = {}
    newest = max(data_dates.values()) if data_dates and until is None else None

    first_day = snaps[0][0] if snaps else since
    last_day = snaps[-1][0] if snaps else since
    print(f'\n===== {code} {stock_name or ""} （{first_day} ~ {last_day}，基準=前一交易日收盤，單位：張）=====')
    rows, agg = [], collections.defaultdict(int)
    t0 = t1 = 0
    for etf, sr in series.items():
        ds = sorted(sr)
        base = sr[ds[0]][0] if ds else None
        if until is None:                        # 區間到最新 → 用 data_*.json
            now_hit = [h for h in cur.get(etf, {}).get('holdings', []) if h['code'] == code]
            now = now_hit[0]['shares'] if now_hit else 0
            wt = now_hit[0]['todayWeight'] if now_hit else 0
        else:                                    # 指定結束日 → 區間最後一筆快照
            now = last.get(etf, 0)
            wt = sr[ds[-1]][2] if ds else 0
        if base is None:                         # 整段期間沒變動
            base = now
        peak = max([base] + [v[1] for v in sr.values()])
        events = [(d, zhang(v[1] - v[0])) for d, v in sorted(sr.items()) if v[1] != v[0]]
        for d, ch in events:
            agg[d] += ch
        t0 += base; t1 += now
        stale = until is None and data_dates.get(etf) != newest
        rows.append((now - base, etf, base, now, peak, wt, events, stale, data_dates.get(etf)))
    rows.sort()  # 淨賣最多排最前
    for chg, etf, base, now, peak, wt, events, stale, dd in rows:
        tag = ' ⚠資料只到 ' + str(dd) if stale else ''
        status = '清倉' if now == 0 and base > 0 else ('新建倉' if base == 0 and now > 0 else '')
        print(f'{etf} {names.get(etf, "")}: 期初={zhang(base)} → 期末={zhang(now)} '
              f'(Δ{zhang(chg):+d}) 高點={zhang(peak)} 權重={wt}% {status}{tag}')
        if events:
            print('    ', ' '.join(f'{d[5:]}:{ch:+d}' for d, ch in events))
        sells = [d for d, ch in events if ch < 0]
        # 零股級微減四捨五入成 0 張時 sells 是空的，要跳過
        if context and chg < 0 and sells:        # 區分「贖回」vs「經理人主動賣」
            ctx = [(d, s[etf]['meta']['totalShares'], len(s[etf]['holdings']))
                   for d, s in snaps if etf in s and s[etf]['meta'].get('totalShares')]
            # 只比「賣出視窗」：首次賣出的前一筆快照 → 最後一次賣出當天
            i0 = max(0, next(i for i, x in enumerate(ctx) if x[0] >= sells[0]) - 1)
            i1 = max(i for i, x in enumerate(ctx) if x[0] <= sells[-1])
            (d0, u0, n0), (d1, u1, n1) = ctx[i0], ctx[i1]
            print(f'     賣出視窗 {d0[5:]}→{d1[5:]} 基金單位 {u0:,}→{u1:,} ({(u1/u0-1)*100:+.1f}%)'
                  f'，持股檔數 {n0}→{n1}')
    print(f'合計：{zhang(t0)} → {zhang(t1)} （{zhang(t1 - t0):+d}，{(t1 / t0 - 1) * 100 if t0 else 0:+.0f}%）')
    print('每日 ETF 淨買賣：', ' '.join(f'{d[5:]}:{v:+d}' for d, v in sorted(agg.items())))


def history(etf, snaps, cur, names, window=8, ahead=10):
    """該 ETF 過去『從近 window 筆高點砍到剩一半以下』的個股，10 筆後剩多少。"""
    ts = collections.defaultdict(list)
    for d, snap in snaps:
        if etf not in snap:
            continue
        m = {h['code']: h for h in snap[etf]['holdings']}
        for c, h in m.items():
            ts[c].append((d, h['shares'] * factor(c, d), h['name']))
        for c in ts:
            if c not in m and ts[c][-1][1] > 0:
                ts[c].append((d, 0, ts[c][0][2]))
    eps = []
    for c, l in ts.items():
        sh = [x[1] for x in l]
        for i in range(window, len(sh)):
            mx = max(sh[i - window:i + 1])
            if mx and 0 < sh[i] <= mx / 2 < sh[i - 1] * 1:      # 這一天剛跌破一半
                end = sh[min(i + ahead, len(sh) - 1)]
                eps.append((l[i][0], c, l[i][2], zhang(mx), zhang(sh[i]), zhang(end), i + ahead >= len(sh)))
    print(f'\n===== {etf} {names.get(etf, "")}：剛砍破一半的個股，之後 {ahead} 筆的下場 =====')
    zero = 0
    for e in sorted(eps):
        zero += e[5] == 0
        print(f'{e[0]} {e[1]} {e[2]}: 高點{e[3]} → 破半時{e[4]} → {ahead}筆後{e[5]}'
              f'{"  (清倉)" if e[5] == 0 else ""}{"  (觀察期未滿)" if e[6] else ""}')
    if eps:
        print(f'共 {len(eps)} 次，後來清倉 {zero} 次（{zero / len(eps) * 100:.0f}%）。'
              '注意：同一天十幾檔一起破半 = 整批換股，不是單檔停損，要分開看。')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('codes', nargs='+')
    ap.add_argument('--since', default='30d', help='30d/4w/2m 或 11/1 或 2026-11-01')
    ap.add_argument('--until', default=None, help='結束日，省略=最新')
    ap.add_argument('--no-context', action='store_true')
    ap.add_argument('--etf', help='搭配 --history')
    ap.add_argument('--history', action='store_true')
    a = ap.parse_args()
    names = {e['code']: e['name'] for e in load_json('etfs.json')}
    ref = latest_snapshot_date()
    since = resolve_date(a.since, ref)
    until = resolve_date(a.until, ref) if a.until else None
    snaps = load_snapshots(since if not a.history else '2026-01-01', until if not a.history else None)
    cur = load_current()
    if a.history:
        history(a.etf or a.codes[0], snaps, cur, names)
    else:
        for c in a.codes:
            investigate(c, since, snaps, cur, names, not a.no_context, until)
