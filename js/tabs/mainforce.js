// js/tabs/mainforce.js — 主力買賣超占自由流通股本比（chip.json + screener.json 標籤）
import { bbDays, bbMatch, bbRows, instCell, instEsc, instNum, stockBtn } from '../core/fmt.js';
import { app } from '../core/state.js';
import { hasWatch, onWatchChange, syncDom } from '../core/watchlist.js';

const MF_TAGS = [['bb', '庫藏股'], ['etfUp', 'ETF加碼'], ['trUp', '投信買'], ['disp', '處置']];

let initialized = false;
let mfData = null, mfTags = {}, mfView = '1', pendingJump = null;

const mfTagMap = d => {
    const at = MF_TAGS.map(([id, label]) => [d.conds.findIndex(c => c.id === id), label]).filter(([i]) => i >= 0);
    return Object.fromEntries(bbRows(d).map(r => [r.code, at.filter(([i]) => r.q.charCodeAt(i) - 35 > 0).map(a => a[1])]));
};
const mfStock = (code, name) => `<td>${stockBtn(code, 'trust-code')}<span class="bb-name">${instEsc(name)}</span>${
    (mfTags[code] ?? []).map(t => `<span class="inst-tag">${t}</span>`).join('')}</td>`;
const mfPct = (v, digits = 2) => (v == null ? '—' : v.toFixed(digits) + '%');
const mfChg = (v, extra = '') => (v == null ? `<td class="align-right inst-zero ${extra}">—</td>`
    : instCell(v, v.toFixed(2) + '%', extra));
const mfTable = (label, head, body) => `<div class="table-container" role="region" aria-label="${label}" tabindex="0">
    <table class="inst-table bb-table"><thead><tr>${head.map(([t, cls = '']) => `<th scope="col" class="${cls}">${t}</th>`).join('')
    }</tr></thead><tbody>${body || `<tr><td colspan="${head.length}" class="inst-empty">沒有符合的股票</td></tr>`}</tbody></table></div>`;

const mfRankTable = (label, rows, multi, q, watchOnly) => mfTable(label,
    [['#'], ['股票'], ['占比', 'align-right'], ['買超(張)', 'align-right'], ['當日漲幅', 'align-right'],
     ...(multi ? [['買超天數', 'align-right'], ['最大單日', 'align-right inst-hide-sm']] : []),
     ['週轉率', 'align-right inst-hide-sm'], ['自由流通(張)', 'align-right inst-hide-sm']],
    rows.map((r, i) => [r, i + 1]).filter(([r]) => (!watchOnly || hasWatch(r.code)) && bbMatch(r, q)).map(([r, no]) => `<tr>
        <td class="inst-date">${no}</td>${mfStock(r.code, r.name)}
        <td class="align-right inst-strong">${mfPct(r.pct)}</td>
        <td class="align-right">${instNum(r.lots)}</td>
        ${mfChg(r.chg)}
        ${multi ? `<td class="align-right">${r.up}/${r.days}</td><td class="align-right inst-hide-sm" title="最大單日買超占期間淨買超的比例，越低表示買得越分散">${mfPct(r.max1, 0)}</td>` : ''}
        <td class="align-right inst-hide-sm">${mfPct(r.turn, 1)}</td>
        <td class="align-right inst-hide-sm">${instNum(r.float)}</td>
    </tr>`).join(''));

const mfDigest = (q, watchOnly) => {
    const g = mfData.digest;
    const section = (title, html) => `<h3 class="mf-title">${title}</h3>${html}`;
    const fresh = g.new.map(a => Object.fromEntries(mfData.cols.map((k, i) => [k, a[i]])));
    const all = mfTable('各期間都上榜',
        [['股票'], ...g.allPeriods.map(n => [`${n} 日`, 'align-right']), ['當日漲幅', 'align-right']],
        g.all.filter(r => (!watchOnly || hasWatch(r.code)) && bbMatch(r, q)).map(r => `<tr>${mfStock(r.code, r.name)}
            ${r.pct.map(v => `<td class="align-right">${mfPct(v, 1)}</td>`).join('')}${mfChg(r.chg)}</tr>`).join(''));
    const quiet = g.quiet === null ? '<p class="inst-note">缺股價資料，這一天無法判斷。</p>' : mfTable('吃貨多但股價沒漲',
        [['股票'], [`${g.quietDays} 日占比`, 'align-right'], [`${g.quietDays} 日股價`, 'align-right'], ['買超天數', 'align-right']],
        g.quiet.filter(r => (!watchOnly || hasWatch(r.code)) && bbMatch(r, q)).map(r => `<tr>${mfStock(r.code, r.name)}
            <td class="align-right inst-strong">${mfPct(r.pct)}</td>${mfChg(r.rise)}
            <td class="align-right">${r.up}/${r.days}</td></tr>`).join(''));
    return section(`新進 ${g.newDays} 日榜（前 ${g.newLookback} 個交易日的每一份榜單都沒有它）`,
            mfRankTable('新進榜', fresh, g.newDays > 1, q, watchOnly))
        + section(`${g.allPeriods.join('／')} 日榜全上`, all)
        + section(`${g.quietDays} 日榜中，${g.quietDays} 日股價漲不到 ${g.quietMaxPct}%`, quiet);
};

const mfSetView = (v) => {
    mfView = v;
    document.querySelectorAll('#mf-seg button').forEach(x => x.classList.toggle('active', x.dataset.v === v));
};

const mfRender = () => {
    if (!mfData) return;
    const q = document.getElementById('mf-search').value.trim().toLowerCase();
    const watchOnly = document.getElementById('mf-watch')?.checked || false;
    const box = document.getElementById('mf-content');
    const badge = document.getElementById('mf-badge');
    if (mfView === 'digest') {
        box.innerHTML = mfDigest(q, watchOnly);
        badge.textContent = mfData.date;
        syncDom();
        return;
    }
    const v = mfData.rank[mfView];
    const rows = v.rows.map(a => Object.fromEntries(mfData.cols.map((k, i) => [k, a[i]])));
    box.innerHTML = mfRankTable(`${mfView} 日排名`, rows, v.days > 1, q, watchOnly);
    badge.textContent = v.days > 1 ? `${v.since.slice(5).replace('-', '/')}～${mfData.date.slice(5).replace('-', '/')}` : mfData.date;
    syncDom();
};

const applyJump = (code) => {
    const search = document.getElementById('mf-search');
    if (search) search.value = code;
    const watch = document.getElementById('mf-watch');
    if (watch) watch.checked = false;
    // 若該股出現在某個期間榜單中，自動切到第一個上榜期間（由長到短 20→10→5→3→1）
    if (mfData?.rank) {
        const ci = mfData.cols.indexOf('code');
        const hit = ['20', '10', '5', '3', '1'].find(p => (mfData.rank[p]?.rows || []).some(r => String(r[ci]) === code));
        if (hit) mfSetView(hit);
    }
    mfRender();
};

export function jumpMainforce(code) {
    initMainforce();
    app.selectTab('mainforce');
    if (mfData) applyJump(code);
    else pendingJump = code;
}

export function initMainforce() {
    if (initialized) return;
    initialized = true;
    document.getElementById('mf-seg')?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        mfSetView(b.dataset.v);
        mfRender();
    });
    document.getElementById('mf-search')?.addEventListener('input', mfRender);
    document.getElementById('mf-watch')?.addEventListener('change', mfRender);
    onWatchChange(() => { if (mfData) mfRender(); });
}

export function loadMainforce() {
    initMainforce();
    const json = r => (r.ok ? r.json() : Promise.reject(new Error(r.status)));
    Promise.all([
        fetch('chip.json', { cache: 'no-cache' }).then(json),
        fetch('screener.json', { cache: 'no-cache' }).then(json).then(mfTagMap).catch(() => ({})),
    ]).then(([d, tags]) => {
        mfData = d;
        mfTags = tags;
        const age = bbDays(d.date, new Date().toISOString().slice(0, 10));
        document.getElementById('mf-update-time').textContent =
            `資料日期 ${d.date}` + (age > 4 ? `　⚠ 已 ${age} 天沒有更新` : '');
        if (pendingJump) {
            const c = pendingJump;
            pendingJump = null;
            applyJump(c);
        } else {
            mfRender();
        }
    }).catch(() => {
        document.getElementById('mf-badge').textContent = '無資料';
        document.getElementById('mf-update-time').textContent = '載入失敗，請稍後再試。';
    });
}
