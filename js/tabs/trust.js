// js/tabs/trust.js — 投信持股比例排行與大盤回檔驗證（trust_holding.json）
import { instCls, instEsc, instNum, instSign, stockBtn, trustMd } from '../core/fmt.js';
import { hasWatch, onWatchChange, syncDom } from '../core/watchlist.js';

const TRUST_FILTERS = {
    all: () => true,
    active: r => r.nonPassive >= 8,
    selling: r => r.nonPassive >= 8 && r.chg20 < -1,
};

let initialized = false;
let trustData = null;
let trustSort = 'ratio', trustDir = -1;
let trustFilter = 'all', trustCap = 0, trustMkt = 'all', trustLimit = 50;

const trustSigned = (v, unit) => (v == null ? '<td class="align-right inst-zero">—</td>'
    : `<td class="align-right ${instCls(v)}">${instSign(v, v.toFixed(1))}${unit}</td>`);

const trustRenderRank = () => {
    if (!trustData) return;
    const q = document.getElementById('trust-search').value.trim().toLowerCase();
    const watchOnly = document.getElementById('trust-watch')?.checked || false;
    const rows = trustData.rows.filter(r => TRUST_FILTERS[trustFilter](r)
        && r.cap >= trustCap && (trustMkt === 'all' || r.mkt === Number(trustMkt))
        && (!watchOnly || hasWatch(r.code))
        && (!q || r.code.includes(q) || r.name.toLowerCase().includes(q)));
    rows.sort((a, b) => {
        const x = a[trustSort], y = b[trustSort];
        if (x == null || y == null) return (x == null) - (y == null);
        return (x - y) * trustDir || a.code.localeCompare(b.code);
    });
    const body = document.getElementById('trust-body');
    body.innerHTML = rows.slice(0, trustLimit).map((r, i) => {
        const code = stockBtn(r.code, 'trust-code');
        return `<tr>
            <td class="inst-rank inst-hide-sm">${i + 1}</td>
            <td>${code}${instEsc(r.name)}${r.mkt ? '<span class="inst-tag">櫃</span>' : ''}${r.warn ? '<span class="inst-tag" title="估計值低於 ETF 實際持股">⚠估值偏低</span>' : ''}</td>
            <td class="align-right inst-strong">${r.ratio.toFixed(1)}%</td>
            <td class="align-right ${r.nonPassive >= 8 ? 'trust-hot' : ''}">${r.nonPassive.toFixed(1)}%</td>
            <td class="align-right inst-hide-sm">${r.active.toFixed(1)}%</td>
            <td class="align-right inst-hide-sm">${r.passive.toFixed(1)}%</td>
            ${trustSigned(r.chg20, '')}
            <td class="align-right inst-hide-sm">${r.days == null ? '—' : r.days.toFixed(1)}</td>
            <td class="align-right inst-hide-sm">${instNum(r.cap)}</td>
            ${trustSigned(r.sincePeak, '%')}
        </tr>`;
    }).join('') || '<tr><td colspan="10" class="inst-empty">沒有符合條件的股票</td></tr>';
    document.getElementById('trust-badge').textContent = `符合 ${rows.length} 檔`;
    document.getElementById('trust-more').hidden = rows.length <= trustLimit;
    document.querySelectorAll('#trust-table th[data-sort]').forEach(th => {
        if (th.dataset.sort === trustSort) th.setAttribute('aria-sort', trustDir < 0 ? 'descending' : 'ascending');
        else th.removeAttribute('aria-sort');
    });
    syncDom();
};

const trustRenderStudy = () => {
    const verdict = ([b, t]) => (Math.abs(t) < 2 ? '看不出差異'
        : `<strong class="${b < 0 ? 'inst-neg' : 'inst-pos'}">${b < 0 ? '多' : '少'}跌 ${Math.abs(b).toFixed(1)}%</strong>`);
    const med = x => (x ? `<td class="align-right ${instCls(x[2])}">${instSign(x[2], x[2].toFixed(1))}%</td>`
        : '<td class="align-right inst-zero">—</td>');
    document.getElementById('trust-study').innerHTML = [...trustData.study].reverse().map(ep => {
        const total = new Map(ep.total.map(x => [x[0], x]));
        const active = new Map(ep.active.map(x => [x[0], x]));
        const body = ['≥15%', '10~15%', '5~10%', '2~5%', '<2%'].map(label => {
            const a = total.get(label), b = active.get(label);
            return `<tr><td>${label}</td>
                <td class="align-right">${a ? a[1] : 0}</td>${med(a)}
                <td class="align-right">${b ? b[1] : 0}</td>${med(b)}
                <td class="align-right">${b ? b[4].toFixed(2) : '—'}</td></tr>`;
        }).join('');
        return `<h3 class="inst-h3">${trustMd(ep.peak)} → ${trustMd(ep.trough)}　大盤 <span class="inst-neg">${ep.mdd}%</span></h3>
            <div class="table-container"><table class="inst-table">
                <thead>
                    <tr><th rowspan="2">起點比例</th><th colspan="2" class="inst-group">投信全部</th><th colspan="3" class="inst-group">非被動</th></tr>
                    <tr><th class="align-right">檔數</th><th class="align-right">跌幅</th><th class="align-right">檔數</th><th class="align-right">跌幅</th><th class="align-right">beta</th></tr>
                </thead>
                <tbody>${body}</tbody>
            </table></div>
            <p class="inst-note">扣掉 beta、前 60 日漲幅、市值的影響後，投信比例每多 10 個百分點：非被動部位${verdict(ep.coef.active)}；大型被動部位${verdict(ep.coef.passive)}。</p>`;
    }).join('') || '<p class="inst-note">近一年沒有超過 10% 的大盤回檔。</p>';
};

export function initTrust() {
    if (initialized) return;
    initialized = true;
    const trustSeg = (id, set) => {
        const seg = document.getElementById(id);
        seg?.addEventListener('click', e => {
            const b = e.target.closest('button');
            if (!b) return;
            seg.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
            set(b.dataset.v);
            trustLimit = 50;
            trustRenderRank();
        });
    };
    trustSeg('trust-filter-seg', v => { trustFilter = v; });
    trustSeg('trust-cap-seg', v => { trustCap = Number(v); });
    trustSeg('trust-mkt-seg', v => { trustMkt = v; });
    document.getElementById('trust-search')?.addEventListener('input', () => { trustLimit = 50; trustRenderRank(); });
    document.getElementById('trust-watch')?.addEventListener('change', () => { trustLimit = 50; trustRenderRank(); });
    onWatchChange(() => { if (trustData) trustRenderRank(); });
    document.getElementById('trust-more')?.addEventListener('click', () => { trustLimit += 100; trustRenderRank(); });
    document.querySelector('#trust-table thead')?.addEventListener('click', e => {
        const th = e.target.closest('th[data-sort]');
        if (!th) return;
        const key = th.dataset.sort;
        if (key === trustSort) trustDir = -trustDir;
        else { trustSort = key; trustDir = (key === 'chg20' || key === 'sincePeak') ? 1 : -1; }
        trustRenderRank();
    });
}

export function loadTrust() {
    initTrust();
    fetch('trust_holding.json', { cache: 'no-cache' })
        .then(r => (r.ok ? r.json() : Promise.reject(new Error(r.status))))
        .then(d => {
            trustData = { ...d, rows: d.rows.map(a => Object.fromEntries(d.cols.map((k, i) => [k, a[i]]))) };
            const scanAge = Math.round((Date.parse(d.date) - Date.parse(d.scanDate)) / 864e5);
            document.getElementById('trust-update-time').textContent =
                `資料日期 ${d.date}（每日依投信買賣超累加，全市場校正 ${d.scanDate}）`
                + (scanAge > 14 ? `　⚠ 已 ${scanAge} 天沒有成功校正，數字可能失準` : '');
            document.getElementById('trust-peak-label').textContent = trustMd(d.peakDate);
            trustRenderRank();
            trustRenderStudy();
        })
        .catch(() => {
            document.getElementById('trust-badge').textContent = '無資料';
            document.getElementById('trust-update-time').textContent = '載入失敗，請稍後再試。';
        });
}
