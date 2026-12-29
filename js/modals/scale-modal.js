// js/modals/scale-modal.js — 近一年股價＋基金規模走勢（scale_history/<代號>.json）
import { SCALE_COLORS, dayMs, esc, lightDismissFallback, niceTicks, timeTicks } from '../core/fmt.js';
import { app } from '../core/state.js';

let initialized = false;
let scaleModal, scaleTitle, scaleChart, scaleNote, scaleTable;
const scaleState = { code: null, rows: [], months: 12, metric: 'units' };

const shortDay = (d) => `${d.slice(0, 4) === scaleState.rows.at(-1)?.[0].slice(0, 4) ? '' : `${d.slice(0, 4)}/`}${+d.slice(5, 7)}/${+d.slice(8, 10)}`;

const renderScaleChart = () => {
    const { code, rows: all, metric, months } = scaleState;
    const width = scaleChart.clientWidth;
    if (!all.length || !width) return;

    const from = new Date(dayMs(all.at(-1)[0]));
    from.setUTCMonth(from.getUTCMonth() - months);
    const rows = all.filter(r => dayMs(r[0]) >= +from);
    const inWan = metric === 'units' && Math.max(...rows.map(r => r[2] || 0)) >= 10000;
    const sizeOf = (r) => metric === 'cap' ? r[3] : inWan ? r[2] / 10000 : r[2];
    const sizeUnit = metric === 'cap' ? '億' : inWan ? '萬張' : '張';
    const num = (v, digits) => v.toLocaleString('zh-TW', { minimumFractionDigits: digits, maximumFractionDigits: digits });
    const sizeDigits = metric === 'units' && !inWan ? 0 : Math.max(...rows.map(r => sizeOf(r) || 0)) < 10 ? 2 : 1;

    const M = { left: 48, right: 12, top: 10, bottom: 22 };
    const H = width < 480 ? 150 : 190;
    const t0 = dayMs(rows[0][0]);
    const t1 = Math.max(dayMs(rows.at(-1)[0]), t0 + 864e5);
    const X = (d) => M.left + (dayMs(d) - t0) / (t1 - t0) * (width - M.left - M.right);
    const xTicks = timeTicks(t0, t1, width - M.left - M.right, shortDay);

    const panels = [
        { key: 'price', name: '股價', unit: '元', digits: 2, pts: rows.filter(r => r[1]).map(r => ({ d: r[0], v: r[1], est: false })) },
        { key: 'size', name: '基金規模', unit: sizeUnit, digits: sizeDigits, pts: rows.filter(r => r[2] && r[3]).map(r => ({ d: r[0], v: sizeOf(r), est: r[4] === 1 })) },
    ];

    const panelHtml = panels.map((p) => {
        const head = (stat) => `<div class="scale-head"><span class="scale-key" style="background:${SCALE_COLORS[p.key]}"></span><strong>${p.name}</strong><span class="scale-unit">（${p.unit}）</span>${stat}</div>`;
        if (!p.pts.length) return `<div class="scale-panel">${head('')}<p class="scale-empty">這段期間沒有資料</p></div>`;
        const vals = p.pts.map(q => q.v);
        const first = p.pts[0], last = p.pts.at(-1);
        const hi = p.pts[vals.indexOf(Math.max(...vals))], lo = p.pts[vals.indexOf(Math.min(...vals))];
        const { ticks, digits } = niceTicks(lo.v, hi.v, H < 170 ? 3 : 4);
        const yMin = ticks[0], yMax = ticks.at(-1);
        const Y = (v) => M.top + (yMax - v) / (yMax - yMin) * (H - M.top - M.bottom);
        p.y = Y;

        const pct = (last.v / first.v - 1) * 100;
        const pctCls = pct > 0 ? 'inst-pos' : pct < 0 ? 'inst-neg' : 'inst-zero';
        const stat = `<span class="scale-stat">${num(first.v, p.digits)} → <b>${num(last.v, p.digits)}</b> <b class="${pctCls}">${pct > 0 ? '+' : ''}${num(pct, 1)}%</b></span>`
            + `<span class="scale-range">高 ${num(hi.v, p.digits)}（${shortDay(hi.d)}）· 低 ${num(lo.v, p.digits)}（${shortDay(lo.d)}）</span>`;

        const seg = { solid: '', dash: '' };
        p.pts.forEach((q, i) => {
            if (!i) return;
            const prev = p.pts[i - 1];
            const kind = prev.est || q.est ? 'dash' : 'solid';
            const joined = i > 1 && (p.pts[i - 2].est || prev.est ? 'dash' : 'solid') === kind;
            seg[kind] += `${joined ? '' : `M${X(prev.d).toFixed(1)},${Y(prev.v).toFixed(1)}`}L${X(q.d).toFixed(1)},${Y(q.v).toFixed(1)}`;
        });
        const est = p.pts.filter(q => q.est);
        const roomy = est.length > 1 && (X(est.at(-1).d) - X(est[0].d)) / (est.length - 1) >= 10;
        const color = SCALE_COLORS[p.key];
        return `<div class="scale-panel">${head(stat)}<svg width="${width}" height="${H}" viewBox="0 0 ${width} ${H}" aria-hidden="true">
            ${ticks.map(v => `<line class="scale-grid" x1="${M.left}" x2="${width - M.right}" y1="${Y(v)}" y2="${Y(v)}"/><text class="scale-tick" x="${M.left - 8}" y="${Y(v) + 4}" text-anchor="end">${num(v, digits)}</text>`).join('')}
            ${xTicks.map(([t, label]) => { const x = M.left + (t - t0) / (t1 - t0) * (width - M.left - M.right); return `<text class="scale-tick" x="${Math.min(x, width - 16)}" y="${H - 5}" text-anchor="middle">${label}</text>`; }).join('')}
            <line class="scale-cross" y1="${M.top}" y2="${H - M.bottom}" visibility="hidden"/>
            <path class="scale-line scale-line-est" d="${seg.dash}" stroke="${color}"/>
            <path class="scale-line" d="${seg.solid}" stroke="${color}"/>
            ${roomy ? est.map(q => `<circle class="scale-est-dot" cx="${X(q.d).toFixed(1)}" cy="${Y(q.v).toFixed(1)}" r="3" stroke="${color}"/>`).join('') : ''}
            <circle class="scale-dot" cx="${X(last.d)}" cy="${Y(last.v)}" r="4" fill="${color}"/>
            <circle class="scale-dot scale-hover-dot" r="5" fill="${color}" visibility="hidden"/>
        </svg></div>`;
    }).join('');

    scaleChart.innerHTML = `${panelHtml}<div class="scale-tip" role="status" hidden></div>`;
    const etf = app.registry.find(e => e.code === code);
    scaleChart.setAttribute('aria-label', `${code} ${etf?.fullName || ''} 股價與基金規模走勢圖，按左右鍵逐日查看`);

    const tip = scaleChart.querySelector('.scale-tip');
    const svgs = [...scaleChart.querySelectorAll('svg')];
    const lastAt = (pts, d) => pts.findLast(q => q.d <= d);
    let cur = -1;
    const show = (i) => {
        cur = Math.max(0, Math.min(rows.length - 1, i));
        const r = rows[cur];
        const x = X(r[0]);
        panels.filter(p => p.y).forEach((p, k) => {
            const line = svgs[k].querySelector('.scale-cross');
            line.setAttribute('x1', x); line.setAttribute('x2', x); line.setAttribute('visibility', 'visible');
            const q = lastAt(p.pts, r[0]);
            const dot = svgs[k].querySelector('.scale-hover-dot');
            dot.setAttribute('visibility', q ? 'visible' : 'hidden');
            if (q) { dot.setAttribute('cx', X(q.d)); dot.setAttribute('cy', p.y(q.v)); }
        });
        const px = lastAt(panels[0].pts, r[0]);
        const prevPx = px && panels[0].pts[panels[0].pts.indexOf(px) - 1];
        const chg = px && prevPx ? (px.v / prevPx.v - 1) * 100 : null;
        const sz = rows.slice(0, cur + 1).findLast(q => q[2] && q[3]);
        const line = (color, value, label) => `<div class="scale-tip-row"><span class="scale-key" style="background:${color}"></span><b>${value}</b><span>${label}</span></div>`;
        tip.innerHTML = `<div class="scale-tip-date">${r[0]}（${'日一二三四五六'[new Date(dayMs(r[0])).getUTCDay()]}）</div>`
            + (px ? line(SCALE_COLORS.price, `${num(px.v, 2)} 元`, chg == null ? '' : `${chg > 0 ? '+' : ''}${num(chg, 2)}%`) : '')
            + (sz ? line(SCALE_COLORS.size, sz[2] >= 10000 ? `${num(sz[2] / 10000, 1)} 萬張` : `${num(sz[2], 0)} 張`, `${num(sz[3], 1)} 億`) : '')
            + (sz && (sz[4] === 1 || sz[0] !== r[0]) ? `<div class="scale-tip-note">規模為 ${shortDay(sz[0])} ${sz[4] === 1 ? '估計值' : '公布'}</div>` : '');
        tip.hidden = false;
        const w = tip.offsetWidth;
        tip.style.left = `${x + 12 + w > width ? Math.max(0, x - 12 - w) : x + 12}px`;
    };
    const hide = () => {
        cur = -1;
        tip.hidden = true;
        scaleChart.querySelectorAll('.scale-cross, .scale-hover-dot').forEach(el => el.setAttribute('visibility', 'hidden'));
    };
    const xs = rows.map(r => X(r[0]));
    const nearest = (e) => {
        const px = e.clientX - scaleChart.getBoundingClientRect().left;
        return xs.reduce((best, x, i) => Math.abs(x - px) < Math.abs(xs[best] - px) ? i : best, 0);
    };
    scaleChart.onpointermove = scaleChart.onpointerdown = (e) => show(nearest(e));
    scaleChart.onpointerleave = (e) => { if (e.pointerType === 'mouse') hide(); };
    scaleChart.onblur = hide;
    scaleChart.onkeydown = (e) => {
        const at = cur < 0 ? rows.length - 1 : cur;
        const to = { ArrowLeft: cur < 0 ? at : at - 1, ArrowRight: at + 1, Home: 0, End: rows.length - 1 }[e.key];
        if (to === undefined) return;
        e.preventDefault();
        show(to);
    };

    const hasEst = panels[1].pts.some(q => q.est);
    const firstDaily = rows.find(r => r[2] && r[4] === 0)?.[0];
    scaleNote.innerHTML = `股價為收盤價，未還原配息。基金規模${metric === 'cap' ? '（市值）＝單位數 × 淨值，會跟著股價漲跌' : '（張數）＝流通在外單位數，只反映申購／贖回，不受股價影響'}。`
        + (hasEst ? `<br><span class="scale-legend"><svg width="26" height="8" aria-hidden="true"><path class="scale-line scale-line-est" d="M1,4H25" stroke="${SCALE_COLORS.size}"/></svg></span>虛線為估計值：沒有投信每日數字的期間${firstDaily ? `（主要是 ${firstDaily} 以前）` : ''}改用集保每週單位數${metric === 'cap' ? ' × 收盤價' : ''}，和投信公布可能差 1% 左右，大量申購時更多。` : '');

    scaleTable.innerHTML = `<table class="history-table inst-table"><thead><tr><th>日期</th><th class="align-right">收盤價</th><th class="align-right">規模（張）</th><th class="align-right">市值（億）</th></tr></thead><tbody>${
        rows.toReversed().map(r => `<tr><td>${r[0]}</td><td class="align-right">${r[1] ? num(r[1], 2) : '—'}</td><td class="align-right">${r[2] ? num(r[2], 0) : '—'}</td><td class="align-right">${r[3] ? num(r[3], 1) + (r[4] === 1 ? '（估）' : '') : '—'}</td></tr>`).join('')
    }</tbody></table>`;
};

const syncScaleControls = () => {
    scaleModal.querySelectorAll('.inst-seg button').forEach((b) => {
        const on = b.dataset.metric ? b.dataset.metric === scaleState.metric : +b.dataset.months === scaleState.months;
        b.classList.toggle('active', on);
        b.setAttribute('aria-pressed', on);
    });
};

export function initScaleModal() {
    if (initialized) return;
    initialized = true;
    scaleModal = document.getElementById('scale-modal');
    scaleTitle = document.getElementById('scale-modal-title');
    scaleChart = document.getElementById('scale-chart');
    scaleNote = document.getElementById('scale-note');
    scaleTable = document.getElementById('scale-table');
    lightDismissFallback(scaleModal);

    scaleModal.addEventListener('click', (e) => {
        const b = e.target.closest('.inst-seg button');
        if (!b) return;
        if (b.dataset.metric) scaleState.metric = b.dataset.metric;
        else scaleState.months = +b.dataset.months;
        syncScaleControls();
        renderScaleChart();
    });

    let scaleWidth = 0;
    new ResizeObserver(() => {
        if (scaleChart.clientWidth === scaleWidth) return;
        scaleWidth = scaleChart.clientWidth;
        renderScaleChart();
    }).observe(scaleChart);

    app.openScaleModal = openScaleModal;
}

export const openScaleModal = (code, metric) => {
    if (!initialized) initScaleModal();
    const etf = app.registry.find(e => e.code === code);
    Object.assign(scaleState, { code, rows: [], months: 12, metric });
    scaleTitle.innerHTML = `<i class="fa-solid fa-chart-line" aria-hidden="true"></i> ${esc(code)} ${esc(etf?.fullName)} 走勢`;
    scaleChart.innerHTML = '<p class="scale-empty"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> 載入中...</p>';
    scaleNote.textContent = '';
    scaleTable.innerHTML = '';
    syncScaleControls();
    if (!scaleModal.open) scaleModal.showModal();
    fetch(`scale_history/${code}.json`, { cache: 'no-cache' })
        .then(r => r.ok ? r.json() : null)
        .catch(() => null)
        .then((data) => {
            if (scaleState.code !== code) return;
            scaleState.rows = data?.rows || [];
            if (scaleState.rows.length) renderScaleChart();
            else scaleChart.innerHTML = '<p class="scale-empty">這檔 ETF 還沒有歷史走勢資料</p>';
        });
};
