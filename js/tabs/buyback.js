// js/tabs/buyback.js — 庫藏股（buyback.json、buyback_history.json）
import {
    BB_PURPOSE, bbDays, bbLots, bbMatch, bbRows, instCell, instCls, instEsc, instNum, instSign, stockBtn, trustMd,
} from '../core/fmt.js';
import { app } from '../core/state.js';
import { hasWatch, onWatchChange, syncDom } from '../core/watchlist.js';

const BB_CONDS = [
    ['big', '預定佔股本 ≥1%', r => r.pctPlan >= 1],
    ['range', '現價在區間內', r => r.pos >= 0 && r.pos <= 1],
    ['keep', '過去執行率 ≥80%', r => r.histRate >= 80],
    ['etf', '主動 ETF 有持有', r => r.etfs > 0],
    ['etfUp', 'ETF 近 20 日加碼', r => r.etfNet > 0],
    ['trust', '投信近 20 日加碼', r => r.trustChg > 0],
    ['long', '還剩 14 天以上', r => r.left >= 14],
];

let initialized = false;
let bbData = null, bbHist = null, bbHistPromise = null, bbHistObserved = false, bbLimit = 30, bbHistLimit = 50;
let bbPurpose = 0, bbMkt = 'all', bbSort = 'cost', bbDir = -1;

const ensureBuybackHistory = () => {
    if (bbHist || !bbData) return Promise.resolve(bbHist);
    if (bbHistPromise) return bbHistPromise;
    const badge = document.getElementById('bb-hist-badge');
    if (badge) badge.textContent = '載入歷史紀錄中...';
    const json = r => (r.ok ? r.json() : Promise.reject(new Error(r.status)));
    bbHistPromise = fetch('buyback_history.json', { cache: 'no-cache' }).then(json).then(h => {
        bbHist = bbRows(h).reverse();
        const years = [...new Set(bbHist.map(r => r.board.slice(0, 4)))];
        const sel = document.getElementById('bb-hist-year');
        if (sel && sel.options.length <= 1) {
            sel.insertAdjacentHTML('beforeend', years.map(v => `<option>${v}</option>`).join(''));
        }
        bbRenderHist();
        return bbHist;
    }).catch(() => {
        bbHistPromise = null;
        if (badge) badge.textContent = '載入失敗';
        return null;
    });
    return bbHistPromise;
};

const bbRowEl = r => {
    const tr = document.createElement('tr');
    const posText = r.pos == null ? '' : r.pos > 1 ? '超出上限' : r.pos < 0 ? '低於下限' : '';
    const dot = r.pos == null ? '' : `<i style="left:${Math.min(Math.max(r.pos, 0), 1) * 100}%"></i>`;
    const tag = `<span class="inst-tag ${r.purpose === 3 ? 'bb-cancel' : ''}">${BB_PURPOSE[r.purpose] ?? '其他'}</span>`;
    tr.innerHTML = `
        <td>${stockBtn(r.code, 'trust-code')}<span class="bb-name">${instEsc(r.name)}</span>${r.mkt ? '<span class="inst-tag">櫃</span>' : ''}${tag}</td>
        <td class="align-right inst-strong">${r.pctPlan == null ? '—' : r.pctPlan.toFixed(2) + '%'}<small>${bbLots(r.shares)} 張</small></td>
        <td class="align-right inst-hide-sm">${r.cost == null ? '—' : r.cost.toFixed(1)}</td>
        <td class="align-right"><span class="bb-price">${r.close ?? '—'}${posText ? `<em>${posText}</em>` : ''}</span><span class="bb-range" aria-hidden="true">${dot}</span><small>${r.lo}～${r.hi}</small></td>
        ${r.since == null ? '<td class="align-right inst-zero">—</td>' : instCell(r.since, r.since.toFixed(1) + '%')}
        <td class="align-right">${r.left} 天<small>${r.wait > 0 ? `${trustMd(r.start)} 起` : `到 ${trustMd(r.end)}`}</small></td>
        <td class="align-right inst-hide-sm">${r.bought == null ? '<span class="inst-zero">未申報</span>'
            : `${r.bought.toFixed(0)}%<small>${trustMd(r.progress.date)} 申報</small>`}</td>
        <td class="align-right inst-hide-sm">${r.histRate == null ? '<span class="inst-zero">第一次</span>' : `${r.histRate}%<small>(${r.histN} 次)</small>`}</td>
        <td class="align-right inst-hide-sm">${r.etfs ? `<button type="button" class="trust-code" data-etf="${r.code}" title="看是哪幾檔主動 ETF 持有">${r.etfs} 檔</button>` : '<span class="inst-zero">—</span>'}${
            r.etfNet ? `<small class="${instCls(r.etfNet)}">${instSign(r.etfNet, instNum(r.etfNet))} 張</small>` : ''}</td>`;
    return tr;
};

const bbRender = () => {
    if (!bbData) return;
    const q = document.getElementById('bb-search').value.trim().toLowerCase();
    const watchOnly = document.getElementById('bb-watch')?.checked || false;
    const on = [...document.querySelectorAll('#bb-conds input:checked')].map(x => x.value);
    const base = bbData.list.filter(r => (!bbPurpose || r.purpose === bbPurpose)
        && (bbMkt === 'all' || r.mkt === Number(bbMkt)) && (!watchOnly || hasWatch(r.code)) && bbMatch(r, q));
    const pass = (r, ids) => BB_CONDS.every(([id, , f]) => !ids.includes(id) || f(r));
    const rows = base.filter(r => pass(r, on)).sort((a, b) => {
        const x = a[bbSort], y = b[bbSort];
        if (x == null || y == null) return (x == null) - (y == null) || a.code.localeCompare(b.code);
        return (x - y) * bbDir || a.code.localeCompare(b.code);
    });
    document.querySelectorAll('#bb-conds [data-cond]').forEach(s => {
        s.textContent = base.filter(r => pass(r, [...on, s.dataset.cond])).length;
    });
    const body = document.getElementById('bb-body');
    body.replaceChildren(...rows.slice(0, bbLimit).map(r => r.el));
    document.getElementById('bb-more').hidden = rows.length <= bbLimit;
    if (!rows.length) body.innerHTML = '<tr><td colspan="9" class="inst-empty">沒有符合條件的股票</td></tr>';
    document.getElementById('bb-badge').textContent = `${rows.length} / ${bbData.list.length} 案`;
    document.querySelectorAll('#bb-table th[data-sort]').forEach(th => {
        if (th.dataset.sort === bbSort) th.setAttribute('aria-sort', bbDir < 0 ? 'descending' : 'ascending');
        else th.removeAttribute('aria-sort');
    });
    syncDom();
};

const bbRenderHist = () => {
    if (!bbHist) return;
    const q = document.getElementById('bb-hist-search').value.trim().toLowerCase();
    const y = document.getElementById('bb-hist-year').value;
    const rows = bbHist.filter(r => (q || r.done || r.end < bbData.date) && (!y || r.board.startsWith(y)) && bbMatch(r, q));
    document.getElementById('bb-hist-badge').textContent = `${instNum(rows.length)} 案`;
    document.getElementById('bb-hist-body').innerHTML = rows.slice(0, bbHistLimit).map(r => {
        const rate = r.done ? r.bought / r.shares * 100 : null;
        const state = r.end >= bbData.date ? '執行中' : '未申報結果';
        return `<tr>
            <td class="inst-date">${r.board.replaceAll('-', '/')}</td>
            <td>${stockBtn(r.code, 'trust-code')}<span class="bb-name">${instEsc(r.name)}</span><span class="inst-tag ${r.purpose === 3 ? 'bb-cancel' : ''}">${BB_PURPOSE[r.purpose] ?? '其他'}</span></td>
            <td class="align-right inst-hide-sm">${bbLots(r.shares)}</td>
            ${r.done ? `<td class="align-right inst-hide-sm">${bbLots(r.bought)}</td>
            <td class="align-right ${rate >= 80 ? 'inst-strong' : rate < 50 ? 'inst-zero' : ''}">${rate.toFixed(0)}%</td>
            <td class="align-right">${r.avg ? r.avg.toLocaleString('zh-TW') : '—'}</td>`
            : `<td class="align-right inst-zero inst-hide-sm">—</td><td class="align-right inst-zero">${state}</td><td class="align-right inst-zero">—</td>`}
            <td class="align-right inst-hide-sm">${r.lo}～${r.hi}</td>
            <td class="align-right inst-hide-sm">${r.done ? (r.amount / 1e8).toFixed(2) : '—'}</td>
            <td class="align-right">${r.done && r.pctCap != null ? r.pctCap.toFixed(2) + '%' : '—'}</td>
        </tr>`;
    }).join('') || '<tr><td colspan="9" class="inst-empty">沒有符合的紀錄</td></tr>';
    document.getElementById('bb-hist-more').hidden = rows.length <= bbHistLimit;
    const done = rows.filter(r => r.done);
    const one = q && new Set(rows.map(r => r.code)).size === 1;
    document.getElementById('bb-hist-summary').textContent = !one ? '' :
        `${rows[0].code} ${rows[0].name}：${y ? `${y} 年` : '歷來'} ${rows.length} 案`
        + (done.length ? `，已結案 ${done.length} 案平均執行率 ${(done.reduce((s, r) => s + Math.min(r.bought / r.shares, 1), 0) / done.length * 100).toFixed(0)}%`
            + `，合計買回 ${(done.reduce((s, r) => s + r.amount, 0) / 1e8).toFixed(1)} 億元`
            + `（其中註銷案 ${done.filter(r => r.purpose === 3).length} 案）` : '');
};

const bbRenderStudy = s => {
    document.getElementById('bb-study-card').hidden = !s;
    if (!s) return;
    const cell = c => (!c || c[0] == null ? '<td class="align-right inst-zero">—</td>'
        : `<td class="align-right ${Math.abs(c[1]) >= 3 ? instCls(c[0]) + ' inst-strong' : 'inst-zero'}" title="t 值 ${c[1]}">${instSign(c[0], c[0].toFixed(1))}%</td>`);
    const all = s.rows[0];
    document.getElementById('bb-study').innerHTML = `
        <p class="bb-lead">單獨當買進訊號<strong>沒有用</strong>：公告隔天平均比同類股票多漲 ${all[2][0].toFixed(1)}%，但公告多在收盤後，隔天收盤才買的話，之後 20 個交易日只多 ${all[4][0].toFixed(1)}%，不夠付來回約 0.6% 的交易成本。期滿後 5 天平均少 ${Math.abs(s.expiry[3][0]).toFixed(1)}%，持有中的可以留意期滿日。</p>
        <div class="table-container" role="region" aria-label="庫藏股選股檢驗" tabindex="0"><table class="inst-table bb-table">
            <thead>
                <tr><th rowspan="2" scope="col">條件</th><th rowspan="2" scope="col" class="align-right inst-hide-sm">案數</th><th rowspan="2" scope="col" class="align-right">公告隔日</th><th colspan="3" scope="colgroup" class="inst-group">隔日收盤買進後</th></tr>
                <tr><th scope="col" class="align-right">5 日</th><th scope="col" class="align-right">20 日</th><th scope="col" class="align-right">60 日</th></tr>
            </thead>
            <tbody>${[...s.rows, s.expiry].map(([name, n, ...c]) => `<tr><td class="bb-wrap">${instEsc(name)}</td><td class="align-right inst-hide-sm">${instNum(n)}</td>${c.map(cell).join('')}</tr>`).join('')}</tbody>
        </table></div>
        <p class="inst-note">${s.from.replace('-', '/')}～${s.to.replaceAll('-', '/')}，近 20 日平均成交值 1 千萬以上的股票。數字是贏過「同一天、前 60 日漲跌與成交值相近的股票」多少（未扣交易成本）；灰字＝統計上看不出差異。「買回期滿後」從期滿日收盤起算。已下市的公司查不到，結果會略偏樂觀。</p>`;
};

const bbReset = () => { bbLimit = 30; bbRender(); };
export const bbHistReset = () => {
    bbHistLimit = 50;
    if (!bbHist) { ensureBuybackHistory(); return; }
    bbRenderHist();
};

export function initBuyback() {
    if (initialized) return;
    initialized = true;
    document.getElementById('bb-conds')?.insertAdjacentHTML('beforeend', BB_CONDS.map(([id, label]) =>
        `<label class="inst-check"><input type="checkbox" value="${id}"> ${label} <span class="bb-count" data-cond="${id}"></span></label>`).join(''));
    const bbSeg = (id, set) => document.getElementById(id)?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        b.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
        set(b.dataset.v);
        bbReset();
    });
    bbSeg('bb-purpose-seg', v => { bbPurpose = Number(v); });
    bbSeg('bb-mkt-seg', v => { bbMkt = v; });
    document.getElementById('bb-search')?.addEventListener('input', bbReset);
    document.getElementById('bb-watch')?.addEventListener('change', bbReset);
    document.getElementById('bb-conds')?.addEventListener('change', bbReset);
    onWatchChange(() => { if (bbData) bbRender(); });
    document.getElementById('bb-more')?.addEventListener('click', () => { bbLimit += 100; bbRender(); });
    document.querySelector('#bb-table thead')?.addEventListener('click', e => {
        const th = e.target.closest('th[data-sort]');
        if (!th) return;
        const key = th.dataset.sort;
        if (key === bbSort) bbDir = -bbDir;
        else { bbSort = key; bbDir = (key === 'left' || key === 'pos') ? 1 : -1; }
        bbRender();
    });
    document.getElementById('bb-hist-search')?.addEventListener('focus', () => ensureBuybackHistory());
    document.getElementById('bb-hist-search')?.addEventListener('input', bbHistReset);
    document.getElementById('bb-hist-year')?.addEventListener('focus', () => ensureBuybackHistory());
    document.getElementById('bb-hist-year')?.addEventListener('change', bbHistReset);
    document.getElementById('bb-hist-more')?.addEventListener('click', () => { bbHistLimit += 100; bbRenderHist(); });
    document.getElementById('bb-body')?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (b?.dataset.etf) app.jumpSearchStock(b.dataset.etf);
    });
    app.jumpBuybackHist = (code) => {
        document.getElementById('bb-hist-search').value = code;
        document.getElementById('bb-hist-year').value = '';
        app.selectTab('buyback');
        if (bbData) ensureBuybackHistory().then(bbHistReset);
        document.getElementById('bb-history-card').scrollIntoView({ block: 'start' });
    };
}

const observeBuybackHistory = () => {
    if (bbHistObserved || bbHist) return;
    const histCard = document.getElementById('bb-history-card');
    if (!histCard || !('IntersectionObserver' in window)) return;
    bbHistObserved = true;
    const io = new IntersectionObserver((entries) => {
        if (entries.some(e => e.isIntersecting) && bbData) {
            ensureBuybackHistory();
            io.disconnect();
        }
    }, { rootMargin: '120px' });
    io.observe(histCard);
};

export function loadBuyback() {
    initBuyback();
    const json = r => (r.ok ? r.json() : Promise.reject(new Error(r.status)));
    fetch('buyback.json', { cache: 'no-cache' }).then(json).then(d => {
        const list = bbRows(d).map(r => {
            r.pos = r.close == null || r.hi <= r.lo ? null : (r.close - r.lo) / (r.hi - r.lo);
            r.left = bbDays(d.date, r.end);
            r.wait = bbDays(d.date, r.start);
            r.bought = r.progress ? r.progress.bought / r.shares * 100 : null;
            r.el = bbRowEl(r);
            return r;
        });
        bbData = { ...d, list };
        const age = bbDays(d.date, new Date().toISOString().slice(0, 10));
        document.getElementById('bb-update-time').textContent =
            `${d.date} 查詢公開資訊觀測站，股價 ${d.priceDate}` + (age > 5 ? `　⚠ 已 ${age} 天沒有更新` : '');
        bbRender();
        bbRenderStudy(d.study);
        // 若由外部跳轉搜尋歷史或捲動到歷史區，才按需載入 678 KB buyback_history.json
        if (document.getElementById('bb-hist-search')?.value.trim()) ensureBuybackHistory();
        else observeBuybackHistory();
    }).catch(() => {
        document.getElementById('bb-badge').textContent = '無資料';
        document.getElementById('bb-update-time').textContent = '載入失敗，請稍後再試。';
    });
}
