// js/core/fmt.js — 全站共用格式化、跳脫、排序輔助與投信買賣狀況共用 HTML 渲染
import { hasWatch } from './watchlist.js';

export const esc = (v) => String(v ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
export const instEsc = s => esc(s);
export const escHtml = s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

// 股票代號：台股普通股（4 碼）做成可以點的按鈕，開個股頁；ETF 與海外代號照原樣
export const stockBtn = (code, cls = 'stock-link') => /^\d{4}$/.test(code)
    ? `<button type="button" class="${cls}${hasWatch(code) ? ' is-watched' : ''}" data-stock="${code}" title="看個股頁">${code}</button>` : esc(code);

// 日報文字（已跳脫）裡的代號：「緯穎 6669（…」「• 2301 光寶科」；「3697 JP」是海外代號，不處理
export const linkStocks = html => html
    .replace(/(?<=[\p{L}*] )(\d{4})(?=[（）　、，：]|\s*$)/gmu, m => stockBtn(m))
    .replace(/(?<=^\s*[•・-] )(\d{4})(?= \p{L})(?! [A-Z]{2}(?:\s|$))/gmu, m => stockBtn(m));

// 依比例 vs ⭐主動（etf_core.flow_class 算好存在 holding.flowTag / meta.flowBaseline）
const FLOW_TAG_LABEL = { prop: '依比例', over: '⭐超比例', contra: '⭐逆勢', under: '少於比例' };
const FLOW_TAG_TIP = {
    prop: '跟著基金申購/贖回同步調整（被動）',
    over: '同方向但幅度明顯大於其他持股：經理人主動多買/多賣',
    contra: '與其他持股方向相反：經理人主動調整',
    under: '同方向但幅度小於其他持股：相對減碼/少加碼',
};
export function renderFlowTag(h) {
    const t = h && h.flowTag;
    if (!t || !FLOW_TAG_LABEL[t]) return '';
    const active = t === 'over' || t === 'contra';
    const style = active
        ? 'color:#facc15;border:1px solid #facc15;'
        : 'color:#9ca3af;border:1px solid #4b5563;';
    return `<div><span title="${FLOW_TAG_TIP[t]}" style="${style}display:inline-block;margin-top:2px;padding:0 6px;border-radius:8px;font-size:0.72em;font-weight:600;">${FLOW_TAG_LABEL[t]}</span></div>`;
}

export function renderScaleButtons(unitsHtml, capHtml) {
    const btn = (metric, icon, html) => `<button type="button" class="scale-open" data-metric="${metric}" title="點一下看近一年股價與基金規模走勢"><i class="fa-solid ${icon}" aria-hidden="true"></i> <span>${html}</span> <i class="fa-solid fa-chart-line scale-open-hint" aria-hidden="true"></i></button>`;
    return `${btn('units', 'fa-layer-group', `基金規模：${unitsHtml}`)} &nbsp;|&nbsp; ${btn('cap', 'fa-coins', `市值：${capHtml}`)}`;
}

export function renderFlowNote(meta, sharesDiff, sharesPrev) {
    const base = meta.flowBaseline;
    const flow = sharesPrev > 0 ? sharesDiff / sharesPrev * 100 : 0;
    if (base != null && Math.abs(base) >= 1) {
        return ` &nbsp;|&nbsp; <span style="color:#facc15;" title="原持股股數變動率中位數 ${base > 0 ? '+' : ''}${base}%：標「依比例」的是跟著資金進出，標 ⭐ 的才是經理人主動調整">🔀 持股普遍同步${base > 0 ? '加碼' : '減碼'} ${base > 0 ? '+' : ''}${base.toFixed(1)}%（看 ⭐ 才是主動）</span>`;
    }
    if (base != null && Math.abs(flow) >= 2) {
        return ` &nbsp;|&nbsp; <span style="color:#9ca3af;">🔀 持股大多未同步調整（${flow > 0 ? '新資金尚未投入股票' : '贖回款未以賣股支應'}），加減碼皆為主動</span>`;
    }
    return '';
}

export const formatNumber = (num, decimals = 0) =>
    Number(Math.abs(num)).toLocaleString('zh-TW', {
        minimumFractionDigits: decimals,
        maximumFractionDigits: decimals,
    });

export const fmt = n => Number(Math.abs(n)).toLocaleString('zh-TW');

export const renderDiff = (num, decimals = 0) => {
    const absStr = formatNumber(num, decimals);
    if (num > 0) return `<span style="color:#ff4d4d;font-weight:bold;">+${absStr}</span>`;
    if (num < 0) return `<span style="color:#4ade80;font-weight:bold;">-${absStr}</span>`;
    return `<span style="color:#6b7280;">0</span>`;
};

export const renderStatus = (holding) => {
    const prev = holding.prevShares ?? null;
    const curr = holding.shares;
    let label = '-', style = 'color:#6b7280;';
    if (prev === null || prev === undefined) { /* keep default */ }
    else if (prev === 0 && curr > 0)  { label = '新增'; style = 'color:#a78bfa;font-weight:bold;'; }
    else if (prev > 0 && curr === 0)  { label = '出清'; style = 'color:#f97316;font-weight:bold;'; }
    else if (curr > prev)             { label = '加碼'; style = 'color:#ff4d4d;font-weight:bold;'; }
    else if (curr < prev)             { label = '減碼'; style = 'color:#4ade80;font-weight:bold;'; }
    return `<span style="${style}">${label}</span>`;
};

export const instCls = v => v > 0 ? 'inst-pos' : v < 0 ? 'inst-neg' : 'inst-zero';
export const instSign = (v, s) => (v > 0 ? '+' : '') + s;
export const instYi = v => (v / 1e8).toLocaleString('zh-TW', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const instNum = v => Math.round(v).toLocaleString('zh-TW');
export const instCell = (v, text, extra = '') => `<td class="align-right ${instCls(v)} ${extra}">${instSign(v, text)}</td>`;
export const instAmt = v => {
    const a = Math.abs(v);
    const s = a >= 1e8 ? (a / 1e8).toFixed(2) + ' 億' : Math.round(a / 1e4).toLocaleString('zh-TW') + ' 萬';
    return (v < 0 ? '-' : v > 0 ? '+' : '') + s;
};

export const BB_PURPOSE = { 1: '給員工', 2: '股權轉換', 3: '註銷' };
export const bbDays = (a, b) => Math.round((Date.parse(b) - Date.parse(a)) / 864e5);
export const bbLots = v => instNum(v / 1000);
export const bbRows = d => d.rows.map(a => Object.fromEntries(d.cols.map((k, i) => [k, a[i]])));
export const bbMatch = (r, q) => !q || r.code.startsWith(q) || r.name.toLowerCase().includes(q);
export const trustMd = d => d.slice(5).replace('-', '/');

export const stSum = (a, n) => a.slice(-n).reduce((s, v) => s + (v || 0), 0);
export const stMd = d => d.slice(5).replace('-', '/');
export const stYmd = d => d.replaceAll('-', '/');
export const stLots = v => v == null ? '—' : instNum(v);
export const stSigned = v => v == null ? '—' : instSign(v, instNum(v));
export const scPct = v => v == null ? '—' : instSign(v, v.toFixed(1)) + '%';

export const dayMs = (d) => Date.parse(`${d}T00:00:00Z`);
export const SCALE_COLORS = { price: '#338ced', size: '#e76624' };

export const niceTicks = (lo, hi, count = 4) => {
    if (hi - lo < Math.abs(hi) * 0.002) { const pad = Math.abs(hi) * 0.01 || 1; lo -= pad; hi += pad; }
    const raw = (hi - lo) / count;
    const mag = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(v => v >= raw * 0.999);
    const ticks = [];
    for (let i = Math.floor(lo / step + 1e-9); i * step < hi + step * 0.999; i++) ticks.push(i * step);
    return { ticks, digits: Math.max(0, -Math.floor(Math.log10(step) + 1e-9) + (step / mag === 2.5 ? 1 : 0)) };
};

export const timeTicks = (t0, t1, width, shortDay) => {
    const out = [];
    const DAY = 864e5;
    if (t1 - t0 < 60 * DAY) {
        const step = Math.max(1, Math.ceil((t1 - t0) / DAY / Math.max(1, Math.floor(width / 48)))) * DAY;
        for (let t = t0; t <= t1; t += step) out.push([t, shortDay(new Date(t).toISOString())]);
        return out;
    }
    const d = new Date(t0);
    const months = [];
    for (let y = d.getUTCFullYear(), m = d.getUTCMonth() + 1; Date.UTC(y, m, 1) <= t1; m++) months.push(new Date(Date.UTC(y, m, 1)));
    const every = Math.ceil(months.length / Math.max(1, Math.floor(width / 46)));
    months.forEach((m, i) => {
        if (i % every === 0) out.push([+m, m.getUTCMonth() === 0 ? `${m.getUTCFullYear()}/1` : `${m.getUTCMonth() + 1}月`]);
    });
    return out;
};

// closedby="any"（點背景關閉）Safari 尚未支援：只在缺少時補上，並以游標座標判斷
export const lightDismissFallback = (dialog) => {
    if (!dialog || 'closedBy' in HTMLDialogElement.prototype) return;
    const outside = (e) => {
        const r = dialog.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    let pressedOutside = false;
    dialog.addEventListener('pointerdown', (e) => { pressedOutside = outside(e); });
    dialog.addEventListener('pointerup', (e) => { if (pressedOutside && outside(e)) dialog.close(); });
};

export const setAriaSort = (headers, active, dir) => {
    for (const th of headers) {
        if (th === active) th.setAttribute('aria-sort', dir === 1 ? 'descending' : 'ascending');
        else th.removeAttribute('aria-sort');
    }
};

export const announceSort = (th) => {
    const sortStatus = document.getElementById('sort-status');
    if (!sortStatus || !th) return;
    const dir = th.getAttribute('aria-sort') === 'ascending' ? '由小到大' : '由大到小';
    sortStatus.textContent = `已依「${th.textContent.trim()}」${dir}排序`;
};

// ── 投信目前持股與加減碼（股票搜尋分頁、個股頁共用）─────────────────
export const flSum = a => a.reduce((x, v) => x + (v || 0), 0);
export const flSigned = v => instSign(v, instNum(v));
export const flNum = v => `<td class="align-right ${instCls(v)}">${flSigned(v)}</td>`;

export const flSpark = (now, flows, tip = '') => {
    const hist = [now];
    for (let i = flows.length - 1; i > 0; i--) hist.unshift(hist[0] - flows[i]);
    const top = Math.max(...hist), bottom = Math.min(...hist), w = 90, h = 22;
    const range = Math.max(top - bottom, Math.abs(now) * .05, 1), mid = (top + bottom) / 2;
    const points = hist.map((v, i) => `${(i / (hist.length - 1) * (w - 2) + 1).toFixed(1)},${(h / 2 - (v - mid) / range * (h - 4)).toFixed(1)}`).join(' ');
    return `<svg class="fl-spark ${instCls(hist.at(-1) - hist[0])}" width="${w}" height="${h}"${tip ? ` aria-label="${tip}"` : ' aria-hidden="true"'}>${tip ? `<title>${tip}</title>` : ''}<polyline points="${points}"/></svg>`;
};

const FL_STATUS_MAP = {
    '1,1': '加碼中', '-1,-1': '減碼中', '1,-1': '轉為加碼', '-1,1': '轉為減碼',
    '0,1': '加碼後停手', '0,-1': '減碼後停手', '1,0': '開始加碼', '-1,0': '開始減碼', '0,0': '沒有明顯動作',
};

const flCalcStatus = (flows, cap) => {
    if (!flows.slice(-20).some(Boolean)) return ['沒有明顯動作', 0];
    const eps = Math.max(10, (cap || 0) * 0.0002);
    const s5 = flSum(flows.slice(-5)), s20 = flSum(flows.slice(-20));
    const side = v => (v > eps ? 1 : v < -eps ? -1 : 0);
    let streak = 0;
    for (let i = flows.length - 1; i >= 0; i--) {
        const v = flows[i];
        if (!v || (streak && (v > 0) !== (streak > 0))) break;
        streak += v > 0 ? 1 : -1;
    }
    return [FL_STATUS_MAP[`${side(s5)},${side(s20)}`], streak];
};

export const flStreak = (label, tone, streak) => {
    const n = Math.abs(streak), word = streak > 0 ? '買' : '賣';
    if (/停手|沒有/.test(label)) return `近 ${n} 天小${word}`;
    return tone === (streak > 0 ? 'inst-neg' : 'inst-pos') ? `但近 ${n} 天在${word}` : `連 ${n} 天${word}`;
};

export const flFundHtml = fund => {
    const month = m => `${m.slice(0, 4)}/${+m.slice(4)}`;
    const hist = fund.hist.slice(-12);
    const rows = hist.map(([m, lots, n], i) => `<tr><td>${month(m)}</td><td class="align-right">${instNum(lots)}</td>
        ${i ? flNum(lots - hist[i - 1][1]) : '<td class="align-right">—</td>'}<td class="align-right">${n}</td></tr>`).reverse();
    const cell = (v, none) => `<td class="align-right">${v == null ? `<span class="inst-zero">${none}</span>` : instNum(v)}</td>`;
    const moves = fund.moves.map(([name, before, now]) => `<tr><td class="fl-fund">${instEsc(name)}</td>${cell(before, '未進榜')}${cell(now, '掉出')}${flNum((now || 0) - (before || 0))}</tr>`);
    const head = cols => `<div class="table-container"><table class="inst-table"><thead><tr>${cols.map((h, i) => `<th scope="col"${i ? ' class="align-right"' : ''}>${h}</th>`).join('')}</tr></thead><tbody>`;
    const prev = hist.at(-2);
    return `<details class="flow-daily"><summary>一般基金每月變化：${hist.slice(-3).map(([m, lots]) => `${+m.slice(4)} 月 ${instNum(lots)}`).join(' → ')} 張</summary>
        <div class="st-grid">
            <section class="st-sec">${head(['月份', '前十大合計(張)', '增減', '基金數'])}${rows.join('')}</tbody></table></div></section>
            ${moves.length && prev ? `<section class="st-sec">${head([`${+fund.m.slice(4)} 月變動最多的基金`, `${+prev[0].slice(4)} 月`, `${+fund.m.slice(4)} 月`, '增減'])}${moves.join('')}</tbody></table></div></section>` : ''}
        </div>
        <p class="inst-note">只算基金「前十大持股」：掉出前十大不等於賣光（也可能只是跌價），實際持有會比表上多。每月第 10 個營業日左右更新。</p></details>`;
};

export const flStatusHtml = s => {
    const fl = s.fl;
    const zero = Array(40).fill(0);
    const t = (s.t || zero).slice(-40).map(v => v || 0);
    const f = (s.f || zero).slice(-40).map(v => v || 0);
    const dl = (s.d || zero).slice(-40).map(v => v || 0);
    const hasTrust = Boolean(fl?.st);
    const hasOther = f.some(Boolean) || dl.some(Boolean);
    if (!hasTrust && !hasOther) return '<p class="inst-note">沒有三大法人持股或買賣紀錄。</p>';

    const renderRow = ({ name, now, approx = '', x, label, streak, rowCls = '', sparkTip = '' }) => {
        const tone = /^(加碼中|轉為加碼|開始加碼)$/.test(label) ? 'inst-pos' : /^(減碼中|轉為減碼|開始減碼)$/.test(label) ? 'inst-neg' : '';
        return `<tr${rowCls ? ` class="${rowCls}"` : ''}><td>${name}</td>
            <td class="align-right">${now == null ? '—' : approx + instNum(now)}</td>
            ${flNum(x.at(-1) || 0)}${flNum(flSum(x.slice(-5)))}${flNum(flSum(x.slice(-20)))}
            <td class="align-right inst-hide-sm">${now == null && !sparkTip ? '' : flSpark(now ?? 0, x, sparkTip)}</td>
            <td class="align-right"><b class="${tone}">${label}</b>${Math.abs(streak) > 1 ? `<small>${flStreak(label, tone, streak)}</small>` : ''}</td></tr>`;
    };

    const rows = [];
    if (hasTrust) {
        const a = fl.a || zero, pa = fl.pa || zero;
        const flows = { a, p: pa, g: t.map((v, i) => v - a[i] - pa[i]), t };
        const [aNow, pNow, gNow] = fl.now;
        const held = { a: aNow, p: pNow, g: gNow, t: gNow == null ? null : aNow + pNow + gNow };
        for (const [key, name] of [['a', '主動 ETF'], ['p', '被動 ETF'], ['g', '一般基金'], ['t', '投信合計']]) {
            const [label, streak] = fl.st[key];
            rows.push(renderRow({
                name, now: held[key], approx: key === 'g' || key === 't' ? '<span class="fl-approx">約</span> ' : '',
                x: flows[key], label, streak, rowCls: key === 't' ? 'inst-total-row' : '',
            }));
        }
    }

    const cap = (s.sh || 0) / 1000;
    const all = t.map((v, i) => v + (f[i] || 0) + (dl[i] || 0));
    const instGroups = [
        ['外資', f, hasTrust ? 'fl-inst-sep' : ''],
        ['自營商', dl, ''],
        ['三大法人合計', all, 'inst-total-row'],
    ];
    for (const [name, x, rowCls] of instGroups) {
        const [label, streak] = flCalcStatus(x, cap);
        rows.push(renderRow({ name, now: null, x, label, streak, rowCls, sparkTip: '近 2 個月累積買賣超走勢' }));
    }

    const notes = [];
    if (hasTrust) {
        const fund = fl.fund, [byBroker, byFund] = fl.gx || [];
        const how = [byBroker == null ? '' : `券商的投信總持股扣掉 ETF（${instNum(byBroker)}）`,
            byFund == null ? '' : `公會月底前十大合計加上之後的買賣超（${instNum(byFund)}）`].filter(Boolean);
        notes.push(`一般基金沒有每日持股${how.length ? `，持有是推估值：${how.join('、')}${how.length > 1 ? '，取高的' : ''}，都偏低` : '，這檔兩種推估都算不出來，只看得到買賣超'}。`
            + (fund?.lots ? `公會 ${+fund.m.slice(4)} 月底有 ${fund.n} 檔基金把它列進前十大，合計 ${instNum(fund.lots)} 張，主要是 ${fund.top.map(([name, n]) => `${instEsc(name)} ${instNum(n)}`).join('、')}。` : '最新的公會月報沒有基金把它列進前十大。'));
    }
    notes.push('外資、自營商與三大法人合計無每日持股數，2 個月走勢為累積買賣超曲線。');
    const fund = fl?.fund;
    return `<div class="table-container"><table class="inst-table fl-now"><thead><tr><th scope="col">族群</th>${['持有', '今日', '5 日', '20 日', '2 個月走勢', '狀況']
        .map((h, i) => `<th scope="col" class="align-right${i === 4 ? ' inst-hide-sm' : ''}">${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>
        <p class="inst-note">${notes.join(' ')}</p>
        ${fund ? flFundHtml(fund) : ''}`;
};
