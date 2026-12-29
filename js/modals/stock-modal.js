// js/modals/stock-modal.js — 全站個股頁（stock_pages.py 產生 stock/<代號末兩碼>.json）
import { stockPack } from '../core/api.js';
import {
    BB_PURPOSE, SCALE_COLORS, dayMs, flStatusHtml, instCls, instEsc, instNum, instSign,
    lightDismissFallback, niceTicks, scPct, stLots, stMd, stSigned, stSum, stYmd,
} from '../core/fmt.js';
import { app } from '../core/state.js';
import { hasWatch, toggleWatch } from '../core/watchlist.js';

let initialized = false;
let stockModal, stockChart, stockTop, stockSections;
let stCode = null, stData = null, stDays = 60;
const BH_WORD = { new: '初次申報', up: '增加', down: '減少', exit: '降到 5% 以下' };
const MF_TAG = { new: '新進榜', all: '全期間上榜', quiet: '吃貨多未漲' };

const renderStockTop = () => {
    const { s, date, conds } = stData;
    const cap = s.sh / 1000;
    const pct = v => v / cap * 100;
    const held = (s.etf || []).filter(e => e[1] > 0 || e[2] > 0);
    const e20 = stSum(s.e, 20), t20 = stSum(s.t, 20), f20 = stSum(s.f, 20);
    const w = (s.w || []).filter(Boolean), big = w.at(-1), bigChg = w.length > 4 ? big[0] - w.at(-5)[0] : null;
    const mf = s.mf || null;
    const mf20 = mf?.p ? mf.p[3] : null, mf5 = mf?.p ? mf.p[1] : null;
    const mfTagText = (mf?.t || []).map(k => MF_TAG[k]).filter(Boolean).join('・');
    const mfSub = mfTagText || (mf5 != null ? `5 日 ${scPct(mf5)}` : (mf?.r ? `上榜 ${Object.keys(mf.r).join('/')} 日` : ''));
    const active = (s.bb || []).filter(b => !b[7] && b[3] >= date);
    const since = new Date(dayMs(date) - 30 * 864e5).toISOString().slice(0, 10);
    const sales = (s.ins || []).filter(r => r[5] && r[0] >= since);
    const tile = (label, value, sub, cls = '') => `<div><dt>${label}</dt><dd>${value}</dd><small class="${cls}">${sub}</small></div>`;
    const last = s.p.findLastIndex(v => v != null), price = s.p[last], prev = s.p.slice(0, Math.max(last, 0)).findLast(v => v != null);
    const chg = price && prev ? (price / prev - 1) * 100 : null;
    const watched = hasWatch(stCode);
    document.getElementById('stock-title').innerHTML = `${stCode} ${instEsc(s.n)} <span class="inst-tag">${s.m ? '上櫃' : '上市'}</span>`
        + `<button type="button" class="watch-toggle${watched ? ' active' : ''}" data-watch-toggle="${stCode}" aria-pressed="${watched}" title="加入／移除本機自選股">${watched ? '★ 已自選' : '☆ 自選'}</button>`
        + (price ? ` <span class="st-price">${price.toLocaleString('zh-TW')} <b class="${instCls(chg)}">${chg == null ? '' : instSign(chg, chg.toFixed(2)) + '%'}</b></span>` : '');
    stockTop.innerHTML = `
        <h2 class="inst-h3">投信目前持股與加減碼（張）</h2>
        ${flStatusHtml(s)}
        <p class="st-conds"><button type="button" class="inst-tag" data-goflow="${stCode}">看期間明細與是哪些 ETF →</button></p>
        <dl class="sc-stats st-tiles">
            ${tile('主動 ETF 持有', `${held.length} 檔`, e20 ? `20 日 ${stSigned(e20)} 張` : '20 日沒有增減', instCls(e20))}
            ${tile('投信持股', s.tp == null ? '—' : `${s.tp.toFixed(1)}%`, `20 日 ${scPct(pct(t20))}`, instCls(t20))}
            ${tile('外資 20 日', scPct(pct(f20)), `${stSigned(f20)} 張`, instCls(f20))}
            ${tile('主力 20 日', mf20 == null ? '—' : `<span class="${instCls(mf20)}">${scPct(mf20)}</span>`, mfSub, mfTagText ? 'inst-pos' : (mf5 != null ? instCls(mf5) : ''))}
            ${tile('千張大戶', big ? `${big[0].toFixed(1)}%` : '—', bigChg == null ? '' : `4 週 ${instSign(bigChg, bigChg.toFixed(1))} 個百分點`, bigChg == null ? '' : instCls(bigChg))}
            ${tile('庫藏股', active.length ? '實施中' : s.bb ? `做過 ${s.bb.length} 次` : '沒做過', active.length ? `${BB_PURPOSE[active[0][1]] ?? '其他'}，到 ${stMd(active[0][3])}` : s.bb ? `最近 ${stYmd(s.bb[0][0])}` : '')}
            ${tile('大股東申報賣出', sales.length ? `${sales.length} 筆` : '沒有', '近 30 天')}
        </dl>
        ${s.mask == null ? '<p class="inst-note">近 20 日平均成交值不到 1 千萬元，不在選股表裡。</p>' : `
        <p class="st-conds"><span>符合的選股條件（預設門檻）</span>${conds.map(([id, label], i) => s.mask >> i & 1 ? `<button type="button" class="inst-tag" data-gocond="${id}" title="看還有哪些股票符合">${instEsc(label)}</button>` : '').join('') || '沒有'}</p>`}`;
};

const renderStockChart = () => {
    const width = stockChart.clientWidth;
    if (!stData || !width) return;
    const { s, days: allDays, weeks } = stData;
    const from = Math.max(0, allDays.length - stDays), days = allDays.slice(from), n = days.length;
    const cut = a => a.slice(from);
    const M = { left: 46, right: 10 }, step = (width - M.left - M.right) / n;
    const X = i => M.left + (i + .5) * step;
    const price = cut(s.p), series = { e: cut(s.e), t: cut(s.t), f: cut(s.f), d: cut(s.d) };
    const chips = (s.w || []).map((w, i) => w && { i: days.findLastIndex(d => d <= weeks[i]), v: w[0], d: weeks[i] }).filter(w => w && w.i >= 0);
    const short = v => Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(Math.abs(v) >= 100000 ? 0 : 1)}萬` : instNum(v);
    const head = (name, unit, stat) => `<div class="scale-head"><strong>${name}</strong><span class="scale-unit">（${unit}）</span><span class="scale-stat">${stat}</span></div>`;
    const svg = (h, body) => `<svg width="${width}" height="${h}" viewBox="0 0 ${width} ${h}" aria-hidden="true">${body}<line class="scale-cross" y1="0" y2="${h}" visibility="hidden"/></svg>`;
    const grid = (y, label) => `<line class="scale-grid" x1="${M.left}" x2="${width - M.right}" y1="${y}" y2="${y}"/><text class="scale-tick" x="${M.left - 6}" y="${y + 4}" text-anchor="end">${label}</text>`;
    const line = (pts, Y, h) => {
        const { ticks, digits } = niceTicks(Math.min(...pts.map(p => p.v)), Math.max(...pts.map(p => p.v)), h > 100 ? 4 : 2);
        const lo = ticks[0], hi = ticks.at(-1), y = v => 8 + (hi - v) / (hi - lo) * (h - 16);
        return { y, grid: ticks.map(v => grid(y(v), v.toLocaleString('zh-TW', { minimumFractionDigits: digits, maximumFractionDigits: digits }))).join('') };
    };
    const path = (pts, y) => pts.map((p, k) => `${k ? 'L' : 'M'}${X(p.i).toFixed(1)},${y(p.v).toFixed(1)}`).join('');
    const parts = [];

    const pp = price.map((v, i) => ({ i, v })).filter(p => p.v != null);
    if (pp.length) {
        const H = width < 480 ? 150 : 180, { y, grid: g } = line(pp, null, H);
        const spans = (s.bb || []).map((b, k, all) => [b[2], k && all[k - 1][2] <= b[3] ? days[days.findIndex(d => d >= all[k - 1][2]) - 1] || '' : b[3]])
            .filter(([a, z]) => z >= days[0] && a <= days.at(-1)).map(([start, end]) => {
            const a = Math.max(0, days.findIndex(d => d >= start)), z = days.findLastIndex(d => d <= end);
            return z < a ? '' : `<rect class="st-bb" x="${X(a) - step / 2}" y="0" width="${(z - a + 1) * step}" height="${H}"/>`;
        }).join('');
        const chg = (pp.at(-1).v / pp[0].v - 1) * 100;
        parts.push(head('股價', '元', `${pp[0].v.toLocaleString('zh-TW')} → <b>${pp.at(-1).v.toLocaleString('zh-TW')}</b> <b class="${instCls(chg)}">${instSign(chg, chg.toFixed(1))}%</b>${spans ? ' <span class="st-key-bb">庫藏股買回期間</span>' : ''}`)
            + svg(H, `${spans}${g}<path class="scale-line" d="${path(pp, y)}" stroke="${SCALE_COLORS.price}"/><circle class="scale-dot" cx="${X(pp.at(-1).i)}" cy="${y(pp.at(-1).v)}" r="4" fill="${SCALE_COLORS.price}"/>`));
    }
    for (const [key, name] of [['e', '主動 ETF 增減'], ['t', '投信買賣超'], ['f', '外資買賣超']]) {
        const a = series[key], up = Math.max(0, ...a), down = Math.min(0, ...a), total = stSum(a, n), H = 74;
        if (!up && !down) { parts.push(head(name, '張', '這段期間沒有')); continue; }
        const y = v => 6 + (up - v) / (up - down) * (H - 12), bw = Math.max(1, Math.min(step - 1, 14));
        const bars = a.map((v, i) => v ? `<rect class="${v > 0 ? 'st-up' : 'st-down'}" x="${(X(i) - bw / 2).toFixed(1)}" width="${bw.toFixed(1)}" y="${Math.min(y(v), y(0)).toFixed(1)}" height="${Math.max(1, Math.abs(y(v) - y(0))).toFixed(1)}"/>` : '').join('');
        const marks = [up, down].filter(v => v && Math.abs(y(v) - y(0)) >= 14).map(v => grid(y(v), short(v))).join('');
        parts.push(head(name, '張', `合計 <b class="${instCls(total)}">${stSigned(total)}</b>`) + svg(H, `${marks}${grid(y(0), '0')}${bars}`));
    }
    if (chips.length > 1) {
        const H = 84, { y, grid: g } = line(chips, null, H), c = chips.at(-1).v - chips[0].v;
        parts.push(head('千張大戶持股', '%，每週', `${chips[0].v.toFixed(1)} → <b>${chips.at(-1).v.toFixed(1)}</b> <b class="${instCls(c)}">${instSign(c, c.toFixed(1))}</b>`)
            + svg(H, `${g}<path class="scale-line" d="${path(chips, y)}" stroke="${SCALE_COLORS.size}"/>${chips.map(p => `<circle cx="${X(p.i).toFixed(1)}" cy="${y(p.v).toFixed(1)}" r="2.5" fill="${SCALE_COLORS.size}"/>`).join('')}`));
    }
    const months = days.map((d, i) => [d, i]).filter(([d, i]) => i && d.slice(5, 7) !== days[i - 1].slice(5, 7));
    const axis = `<svg width="${width}" height="16" aria-hidden="true">${months.map(([d, i]) => `<text class="scale-tick" x="${X(i)}" y="12" text-anchor="middle">${+d.slice(5, 7) === 1 ? `${d.slice(0, 4)}/1` : `${+d.slice(5, 7)}月`}</text>`).join('')}</svg>`;
    stockChart.innerHTML = parts.map(p => `<div class="scale-panel">${p}</div>`).join('') + axis + '<div class="scale-tip" role="status" hidden></div>';
    stockChart.setAttribute('aria-label', `${stCode} ${s.n} 股價、主動 ETF、投信、外資與大戶走勢，按左右鍵逐日查看`);

    const tip = stockChart.querySelector('.scale-tip'), crosses = [...stockChart.querySelectorAll('.scale-cross')];
    let cur = -1;
    const show = i => {
        cur = Math.max(0, Math.min(n - 1, i));
        crosses.forEach(l => { l.setAttribute('x1', X(cur)); l.setAttribute('x2', X(cur)); l.setAttribute('visibility', 'visible'); });
        const prev = price.slice(0, cur).findLast(v => v != null), chg = price[cur] && prev ? (price[cur] / prev - 1) * 100 : null;
        const row = (label, v, cls = instCls(v)) => `<div class="st-tip-row"><span>${label}</span><b class="${cls}">${v}</b></div>`;
        const num = (label, v) => row(label, v == null ? '—' : `${stSigned(v)} 張`, v == null ? '' : instCls(v));
        const w = chips.findLast(c => c.i <= cur);
        tip.innerHTML = `<div class="scale-tip-date">${stYmd(days[cur])}（${'日一二三四五六'[new Date(dayMs(days[cur])).getUTCDay()]}）</div>`
            + row('股價', price[cur] == null ? '沒有成交' : `${price[cur].toLocaleString('zh-TW')}${chg == null ? '' : ` ${instSign(chg, chg.toFixed(1))}%`}`, chg == null ? '' : instCls(chg))
            + num('主動 ETF', series.e[cur]) + num('投信', series.t[cur]) + num('外資', series.f[cur]) + num('自營商', series.d[cur])
            + (w ? row(`千張大戶 ${stMd(w.d)}`, `${w.v.toFixed(1)}%`, '') : '');
        tip.hidden = false;
        const tw = tip.offsetWidth, x = X(cur);
        tip.style.left = `${x + 12 + tw > width ? Math.max(0, x - 12 - tw) : x + 12}px`;
    };
    const hide = () => { cur = -1; tip.hidden = true; crosses.forEach(l => l.setAttribute('visibility', 'hidden')); };
    stockChart.onpointermove = stockChart.onpointerdown = e => show(Math.floor((e.clientX - stockChart.getBoundingClientRect().left - M.left) / step));
    stockChart.onpointerleave = e => { if (e.pointerType === 'mouse') hide(); };
    stockChart.onblur = hide;
    stockChart.onkeydown = e => {
        const at = cur < 0 ? n - 1 : cur;
        const to = { ArrowLeft: cur < 0 ? at : at - 1, ArrowRight: at + 1, Home: 0, End: n - 1 }[e.key];
        if (to === undefined) return;
        e.preventDefault();
        show(to);
    };
};

const renderStockSections = () => {
    const { s, date, weeks, chipDate } = stData;
    const last = s.p.findLast(v => v != null);
    const sec = (title, body, wide = '', action = '') => `<section class="st-sec ${wide}"><div class="st-sec-head"><h2 class="inst-h3">${title}</h2>${action}</div>${body}</section>`;
    const jumpBtn = (attr, text) => `<button type="button" class="inst-tag st-jump-btn" ${attr}="${stCode}">${text}</button>`;
    const table = (heads, rows, more = 0) => `<div class="table-container"><table class="inst-table bb-table"><thead><tr>${heads.map((h, i) => `<th scope="col" ${i ? 'class="align-right"' : ''}>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>${more > 0 ? `<button type="button" class="inst-more" data-more>再看 ${more} 筆</button>` : ''}`;
    const fold = (rows, n) => rows.map((r, i) => i < n ? r : r.replace('<tr', '<tr hidden'));
    const td = (v, cls = '') => `<td class="align-right ${cls}">${v}</td>`;
    const num = v => td(stSigned(v), instCls(v));
    const none = t => `<p class="inst-note">${t}</p>`;

    const flow = [['外資', s.f], ['投信', s.t], ['　其中主動 ETF', s.e], ['自營商', s.d]]
        .map(([k, a]) => `<tr><td>${k}</td>${[5, 20, 60].map(n => num(stSum(a, n))).join('')}</tr>`);
    const etf = (s.etf || []).map(([c, lots, w, chg, cost]) => {
        const e = app.registry.find(x => x.code === c), gain = cost && last && lots ? (last / cost - 1) * 100 : null;
        return `<tr><td><button type="button" class="trust-code" data-goetf="${c}" title="看這檔 ETF 的持股">${c}</button><span class="bb-name">${instEsc(e?.shortName || e?.name || '')}</span></td>
            ${td(lots ? stLots(lots) : '<span class="inst-zero">已賣光</span>')}${td(lots ? `${w.toFixed(2)}%` : '—')}${num(chg)}
            <td class="align-right">${cost ? `${cost.toLocaleString('zh-TW')}${gain == null ? '' : `<small class="${instCls(gain)}">${instSign(gain, gain.toFixed(1))}%</small>`}` : '—'}</td></tr>`;
    });
    const mf = s.mf || null;
    let mfBody = none('沒有主力進出分點資料。');
    if (mf) {
        const tags = (mf.t || []).map(k => `<span class="inst-tag">${MF_TAG[k] || k}</span>`).join('');
        const ranks = mf.r || {};
        const mfRows = [];
        if (mf.p) {
            const pDefs = [['1', '1 日', mf.p[0], null], ['5', '5 日', mf.p[1], mf.l?.[0]], ['10', '10 日', mf.p[2], null], ['20', '20 日', mf.p[3], mf.l?.[1]]];
            for (const [pk, label, pv, lv] of pDefs) {
                const rk = ranks[pk] ? `#${ranks[pk]}` : '—';
                mfRows.push(`<tr><td>${label}</td>${td(pv == null ? '—' : scPct(pv), pv == null ? 'inst-zero' : instCls(pv))}${td(lv == null ? '—' : stSigned(lv), lv == null ? 'inst-zero' : instCls(lv))}${td(rk, ranks[pk] ? 'inst-strong' : 'inst-zero')}</tr>`);
            }
        } else if (mf.br) {
            for (const pk of ['1', '3', '5', '10', '20']) {
                if (!mf.br[pk]) continue;
                const [pv, lv] = mf.br[pk];
                mfRows.push(`<tr><td>${pk} 日</td>${td(scPct(pv), instCls(pv))}${td(stSigned(lv), instCls(lv))}${td(ranks[pk] ? `#${ranks[pk]}` : '—', 'inst-strong')}</tr>`);
            }
        }
        const meta = [
            mf.u && mf.u[1] ? `20 日買超 ${mf.u[0]}/${mf.u[1]} 天` : '',
            mf.fl ? `自由流通 ${instNum(mf.fl)} 張` : '',
            chipDate ? `截至 ${stYmd(chipDate)}` : '',
        ].filter(Boolean).join('・');
        mfBody = (tags ? `<p class="st-conds">${tags}</p>` : '')
            + (mfRows.length ? table(['期間', '吃貨占比', '淨買賣超(張)', '榜單名次'], mfRows) : '')
            + (meta ? none(meta + '（前 15 大買超減前 15 大賣超 ÷ 自由流通股本；負數為淨賣壓）') : '');
    }
    const chips = (s.w || []).map((w, i) => w && [weeks[i], ...w]).filter(Boolean).reverse()
        .map(([d, a, b, n]) => `<tr><td>${stYmd(d)}</td>${td(`${a.toFixed(2)}%`)}${td(`${b.toFixed(2)}%`)}${td(instNum(n))}</tr>`);
    const done = (s.bb || []).filter(b => b[7]);
    const bb = (s.bb || []).map(([board, why, , end, lots, lo, hi, ok, got, avg, cap]) => `<tr>
        <td>${stYmd(board)}<small>${BB_PURPOSE[why] ?? '其他'}　${lo}～${hi} 元</small></td>${td(stLots(lots))}
        ${ok ? td(`${(got / lots * 100).toFixed(0)}%`, got / lots >= .8 ? 'inst-strong' : '') + td(avg ? avg.toLocaleString('zh-TW') : '—') + td(cap == null ? '—' : `${cap.toFixed(2)}%`)
            : `<td class="align-right" colspan="3">${end >= date ? `執行中，到 ${stMd(end)}${s.prog ? `<small>${stMd(s.prog[0])} 申報已買 ${stLots(s.prog[1])} 張</small>` : ''}` : '沒有申報結果'}</td>`}</tr>`);
    const ins = (s.ins || []).map(([d, who, name, how, lots, sale]) => `<tr><td>${stYmd(d)}<small>${instEsc(who)}　${instEsc(name)}</small></td><td class="align-right ${sale ? 'inst-neg' : ''}">${instEsc(how)}</td>${td(stLots(lots))}</tr>`);
    const bh = (s.bh || []).map(([d, kind, p, prev, lots, who]) => `<tr><td>${stYmd(d)}<small>${instEsc(who)}</small></td>${td(BH_WORD[kind] ?? '其他')}<td class="align-right">${p == null ? '—' : `${p.toFixed(2)}%`}${prev == null ? '' : `<small>前次 ${prev.toFixed(2)}%</small>`}</td>${td(stLots(lots))}</tr>`);

    stockSections.innerHTML = `<div class="st-grid">
        ${sec('主動 ETF', etf.length ? table(['ETF', '持有(張)', '權重', '近 20 日(張)', '估計成本'], fold(etf, 8), etf.length - 8) : none('沒有主動 ETF 持有。'))}
        ${sec('法人買賣超合計（張）', table(['', '5 日', '20 日', '60 日'], flow) + none('投信買賣超包含主動 ETF、共同基金與被動 ETF。'))}
        ${sec('主力買賣超（占自由流通股本）', mfBody, '', jumpBtn('data-gomf', '在主力買賣超分頁查看 →'))}
        ${sec('大戶（集保每週）', chips.length ? table(['週', '千張以上', '400 張以上', '股東人數'], fold(chips, 5), chips.length - 5) : none('沒有集保資料。'), '', jumpBtn('data-gochips', '看 26 週大戶明細 →'))}
        ${sec('庫藏股', bb.length ? (done.length ? none(`已結案 ${done.length} 次，平均執行率 ${(done.reduce((a, b) => a + Math.min(b[8] / b[4], 1), 0) / done.length * 100).toFixed(0)}%。`) : '') + table(['決議日', '預定(張)', '執行率', '均價', '佔股本'], fold(bb, 5), bb.length - 5) : none('2000 年以來沒有買過庫藏股。'))}
        ${sec('大股東、董監申報轉讓', ins.length ? table(['申報日', '方式', '張'], fold(ins, 5), ins.length - 5) : none('近幾個月沒有申報。'), '', jumpBtn('data-goinsider', '在申報分頁查這檔 →'))}
        ${sec('大量持股申報（5% 以上）', bh.length ? table(['公告日', '類別', '持股', '張'], fold(bh, 5), bh.length - 5) : none('2024 年 5 月以來沒有申報。'))}
    </div>
    <p class="inst-note">資料日期 ${stYmd(date)}。股價是官方收盤價，換算過分割與配股，沒有還原現金股利。主動 ETF 的估計成本用平均成本法推算，開始追蹤以前就持有的算不出來，顯示 —。投信持股比例是券商估計值。申報類最多列最近 12 筆。</p>`;
};

export const openStock = code => {
    if (!initialized) initStockModal();
    stCode = code;
    app.stCode = code;
    stData = null;
    document.getElementById('stock-title').textContent = code;
    stockTop.innerHTML = '<p class="scale-empty"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> 載入中...</p>';
    stockChart.innerHTML = stockSections.innerHTML = '';
    document.getElementById('stock-range').hidden = true;
    if (!stockModal.open) stockModal.showModal();
    document.getElementById('stock-body').scrollTop = 0;
    app.writeRoute();
    stockPack(code).then(d => {
        if (stCode !== code) return;
        const s = d.stocks[code];
        if (!s) { stockTop.innerHTML = `<p class="scale-empty">沒有 ${code} 的資料，這裡只收上市櫃普通股。</p>`; return; }
        stData = { s, date: d.date, days: d.days, weeks: d.weeks, conds: d.conds, chipDate: d.chipDate };
        document.getElementById('stock-range').hidden = false;
        renderStockTop();
        renderStockChart();
        renderStockSections();
    }).catch(() => { if (stCode === code) stockTop.innerHTML = '<p class="scale-empty">載入失敗，請稍後再試。</p>'; });
};

export const closeStock = () => {
    if (stockModal?.open) stockModal.close();
};

export function initStockModal() {
    if (initialized) return;
    initialized = true;
    stockModal = document.getElementById('stock-modal');
    stockChart = document.getElementById('stock-chart');
    stockTop = document.getElementById('stock-top');
    stockSections = document.getElementById('stock-sections');
    lightDismissFallback(stockModal);

    stockModal.addEventListener('close', () => {
        if (stockModal.open) return;
        stCode = stData = null;
        app.stCode = null;
        app.writeRoute();
    });

    stockModal.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        if (b.dataset.watchToggle) {
            const on = toggleWatch(b.dataset.watchToggle);
            b.classList.toggle('active', on);
            b.setAttribute('aria-pressed', String(on));
            b.textContent = on ? '★ 已自選' : '☆ 自選';
        } else if (b.dataset.n) {
            stDays = Number(b.dataset.n);
            b.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
            renderStockChart();
        } else if ('more' in b.dataset) {
            b.parentElement.querySelectorAll('tr[hidden]').forEach(r => { r.hidden = false; });
            b.remove();
        } else if (b.dataset.goetf) {
            stockModal.close();
            app.selectEtf(b.dataset.goetf);
            app.selectTab('holdings');
        } else if (b.dataset.gocond) {
            stockModal.close();
            app.selectTab('screen');
            app.applyScreenRoute(b.dataset.gocond);
        } else if (b.dataset.goflow) {
            stockModal.close();
            app.jumpSearchStock(b.dataset.goflow, { scrollFlow: true });
        } else if (b.dataset.gomf) {
            stockModal.close();
            app.jumpMainforceStock?.(b.dataset.gomf);
        } else if (b.dataset.gochips) {
            stockModal.close();
            app.jumpChipsStock?.(b.dataset.gochips);
        } else if (b.dataset.goinsider) {
            stockModal.close();
            app.jumpInsiderStock?.(b.dataset.goinsider);
        }
    });

    let stockWidth = 0;
    new ResizeObserver(() => {
        if (stockChart.clientWidth === stockWidth) return;
        stockWidth = stockChart.clientWidth;
        renderStockChart();
    }).observe(stockChart);

    app.openStock = openStock;
}
