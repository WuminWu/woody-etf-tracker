// js/tabs/common.js — 共同加碼/減碼與全 ETF 累計金額排行（改讀單一 latest_bundle.json）
import { loadLatestBundle, loadManifest } from '../core/api.js';
import { fmt, stockBtn } from '../core/fmt.js';
import { app } from '../core/state.js';
import { hasWatch, onWatchChange, syncDom } from '../core/watchlist.js';

let initialized = false;
let commonLoaded = false;
let commonCurrentDate = 'latest';
let lastCommonData = null;

const classifyAction = (curr, prev) => {
    prev = prev ?? 0;
    if (curr > prev) return 'add';
    if (curr < prev) return 'reduce';
    return null;
};

const isFirstDay = (holdings) => {
    const active = (holdings || []).filter(h => (h.shares || 0) > 0);
    return active.length > 0 && active.filter(h => !h.prevShares).length / active.length > 0.8;
};

const renderCommonRows = (rows, tbodyId, color) => {
    const body = document.getElementById(tbodyId);
    body.replaceChildren();
    if (rows.length === 0) {
        body.innerHTML = `<tr><td colspan="4" style="text-align:center;color:var(--text-secondary);padding:1.5rem;">今日無 2 檔以上 ETF 共同${tbodyId.includes('add') ? '加碼' : '減碼'}的標的</td></tr>`;
        return;
    }
    rows.forEach((row, index) => {
        const tr = document.createElement('tr');
        tr.classList.add('row-enter');
        tr.style.setProperty('--enter-delay', `${Math.min(0.05 + index * 0.015, 0.8)}s`);
        const tags = row.etfs.map(e => {
            const prev = e.yestWeight, curr = e.todayWeight;
            let weightHtml = '';
            if (curr != null) {
                if (prev == null || prev === 0) {
                    weightHtml = `<span class="etf-tag-weight" style="background:rgba(167,139,250,0.2);color:#a78bfa;">+${curr}%</span>`;
                } else if (prev === curr) {
                    weightHtml = `<span class="etf-tag-weight">${curr}%</span>`;
                } else {
                    const c = curr > prev ? '#ff4d4d' : '#4ade80';
                    weightHtml = `<span style="color:#9ca3af;font-size:0.78em;">${prev}%</span> <span style="color:${c};font-weight:700;">→</span> <span class="etf-tag-weight" style="color:${c};background:${curr > prev ? 'rgba(239,68,68,0.15)' : 'rgba(74,222,128,0.15)'};">${curr}%</span>`;
                }
            } else if (prev != null && prev > 0) {
                weightHtml = `<span style="color:#9ca3af;font-size:0.78em;">${prev}%</span> <span style="color:#f97316;font-weight:700;">→</span> <span class="etf-tag-weight" style="color:#f97316;background:rgba(249,115,22,0.15);">0%</span>`;
            }
            return `
            <span class="etf-tag">
                <span class="etf-tag-id">${e.etfId}</span>
                <span class="etf-tag-name">${e.etfName}</span>
                ${weightHtml}
            </span>`;
        }).join('');
        tr.innerHTML = `
            <td data-label="序號"><span style="display:inline-block;width:30px;height:30px;line-height:30px;text-align:center;border-radius:50%;background:#334155;color:#fff;font-weight:bold;">${index + 1}</span></td>
            <td data-label="股票"><div class="stock-id">${stockBtn(row.code)}</div><div class="stock-name">${row.name}</div></td>
            <td data-label="ETF 清單"><div class="etf-tags">${tags}</div></td>
            <td data-label="ETF 數" class="align-right"><span class="cross-count-badge" style="background:${color};color:#fff;">${row.etfs.length}</span></td>
        `;
        body.appendChild(tr);
    });
};

const renderAmountTable = (rows, bodyId, side) => {
    const body = document.getElementById(bodyId);
    if (!body) return;
    body.replaceChildren();
    if (rows.length === 0) {
        body.innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--text-secondary);padding:1.5rem;">今日無${side === 'add' ? '加碼' : '減碼'}金額資料</td></tr>`;
        return;
    }
    const fmtRound = n => fmt(Math.round(n));
    rows.forEach((r, index) => {
        const tr = document.createElement('tr');
        tr.classList.add('row-enter');
        tr.style.setProperty('--enter-delay', `${Math.min(0.05 + index * 0.012, 0.8)}s`);

        const isAdd = side === 'add';
        const amount = isAdd ? r.addAmount : r.reduceAmount;
        const shares = isAdd ? r.addShares : r.reduceShares;
        const etfs = isAdd ? r.addEtfs : r.reduceEtfs;
        const color = isAdd ? '#ff4d4d' : '#4ade80';
        const sign = isAdd ? '+' : '-';

        const rankStyles = [
            'background:linear-gradient(135deg,#f59e0b,#d97706);color:#fff;box-shadow:0 2px 8px rgba(245,158,11,0.5);',
            'background:linear-gradient(135deg,#94a3b8,#64748b);color:#fff;',
            'background:linear-gradient(135deg,#cd7c2f,#a16207);color:#fff;',
        ];
        const rankStyle = rankStyles[index] || 'background:#334155;color:#fff;';

        tr.innerHTML = `
            <td data-label="序號"><span style="display:inline-block;width:30px;height:30px;line-height:30px;text-align:center;border-radius:50%;font-weight:bold;${rankStyle}">${index + 1}</span></td>
            <td data-label="股票"><div class="stock-id">${stockBtn(r.code)}</div><div class="stock-name">${r.name}</div></td>
            <td data-label="${isAdd ? '加碼' : '減碼'}金額" class="align-right"><span style="color:${color};font-weight:700;">${sign}$${fmtRound(amount)}</span></td>
            <td data-label="${isAdd ? '加碼' : '減碼'}股數" class="align-right"><span style="color:${color};font-weight:600;">${sign}${fmtRound(shares)}</span></td>
            <td data-label="ETF 數" class="align-right">
                <span class="amount-etf-badge" style="display:inline-block;cursor:pointer;background:rgba(250,204,21,0.18);border:1px solid rgba(250,204,21,0.4);color:#facc15;width:2rem;height:2rem;line-height:1.9rem;text-align:center;border-radius:50%;font-weight:700;transition:transform 0.15s, background 0.15s;" title="點擊查看 ETF 清單">${etfs.length}</span>
            </td>
        `;
        tr.querySelector('.amount-etf-badge').addEventListener('click', e => {
            e.stopPropagation();
            app.openAmountEtfsModal({
                code: r.code, name: r.name,
                etfs,
                totalAmount: amount,
                totalShares: shares,
            });
        });
        body.appendChild(tr);
    });
};

const refreshCommonDatePicker = () => {
    const picker = document.getElementById('common-date-picker');
    if (!picker) return;
    loadManifest().then(m => {
        const dates = (m.dates || []).toSorted().reverse();
        const prev = picker.value;
        picker.innerHTML = '<option value="latest">最新</option>'
            + dates.map(d => `<option value="${d}">${d}</option>`).join('');
        if (prev && (prev === 'latest' || dates.includes(prev))) picker.value = prev;
    });
};

const renderCommonAll = () => {
    if (!lastCommonData) return;
    const watchOnly = document.getElementById('common-watch')?.checked || false;
    const keep = r => !watchOnly || hasWatch(r.code);
    const addRows = lastCommonData.addRows.filter(keep);
    const reduceRows = lastCommonData.reduceRows.filter(keep);
    const addAmountRows = lastCommonData.addAmountRows.filter(keep);
    const reduceAmountRows = lastCommonData.reduceAmountRows.filter(keep);
    renderCommonRows(addRows, 'common-add-body', 'linear-gradient(135deg,#ef4444,#b91c1c)');
    renderCommonRows(reduceRows, 'common-reduce-body', 'linear-gradient(135deg,#22c55e,#15803d)');
    renderAmountTable(addAmountRows, 'common-amount-add-body', 'add');
    renderAmountTable(reduceAmountRows, 'common-amount-reduce-body', 'reduce');
    const badge = document.getElementById('common-badge');
    if (badge) badge.textContent = `加碼 ${addRows.length} 檔 / 減碼 ${reduceRows.length} 檔`;
    syncDom();
};

export function initCommon() {
    if (initialized) return;
    initialized = true;
    const picker = document.getElementById('common-date-picker');
    picker?.addEventListener('change', e => {
        commonCurrentDate = e.target.value;
        loadCommonActions(true);
    });
    document.getElementById('common-watch')?.addEventListener('change', renderCommonAll);
    onWatchChange(renderCommonAll);
    refreshCommonDatePicker();
}

export function loadCommonActions(force = false) {
    initCommon();
    if (commonLoaded && !force) return;
    if (!commonLoaded) {
        document.getElementById('common-add-body').innerHTML =
            '<tr><td colspan="4" style="text-align:center;padding:2rem;">載入中...</td></tr>';
        document.getElementById('common-reduce-body').innerHTML =
            '<tr><td colspan="4" style="text-align:center;padding:2rem;">載入中...</td></tr>';
    }

    const fetchPromise = commonCurrentDate === 'latest'
        ? loadLatestBundle(app.etfList, { force: false })
        : fetch(`snapshots/${commonCurrentDate}.json`)
            .then(r => (r.ok ? r.json() : null))
            .then(snap => {
                if (!snap) return [];
                return app.etfList.map(etf => {
                    const block = snap[etf.id];
                    return block ? { etf, holdings: block.holdings, meta: block.meta } : null;
                });
            })
            .catch(() => []);

    Promise.resolve(fetchPromise).then(results => {
        const valid = results.filter(r => r && !isFirstDay(r.holdings));
        const addMap = new Map();
        const reduceMap = new Map();
        const amountMap = new Map();

        valid.forEach(({ etf, holdings }) => {
            holdings.forEach(h => {
                const action = classifyAction(h.shares, h.prevShares);
                if (!action) return;
                const target = action === 'add' ? addMap : reduceMap;
                if (!target.has(h.code)) target.set(h.code, { code: h.code, name: h.name, etfs: [] });
                target.get(h.code).etfs.push({
                    etfId: etf.id, etfName: etf.name,
                    yestWeight: h.yestWeight, todayWeight: h.todayWeight,
                });
                if (!amountMap.has(h.code)) {
                    amountMap.set(h.code, {
                        code: h.code, name: h.name,
                        addAmount: 0, addShares: 0, addEtfs: [],
                        reduceAmount: 0, reduceShares: 0, reduceEtfs: [],
                    });
                }
                const m = amountMap.get(h.code);
                const da = h.diffAmount || 0, ds = h.diffShares || 0;
                const entry = { etfId: etf.id, etfName: etf.name, diffShares: ds, diffAmount: da };
                if (action === 'add') { m.addAmount += da; m.addShares += ds; m.addEtfs.push(entry); }
                else { m.reduceAmount += da; m.reduceShares += ds; m.reduceEtfs.push(entry); }
            });
        });

        const addRows = Array.from(addMap.values())
            .filter(s => s.etfs.length >= 2)
            .sort((a, b) => b.etfs.length - a.etfs.length || a.code.localeCompare(b.code));
        const reduceRows = Array.from(reduceMap.values())
            .filter(s => s.etfs.length >= 2)
            .sort((a, b) => b.etfs.length - a.etfs.length || a.code.localeCompare(b.code));
        const addAmountRows = Array.from(amountMap.values())
            .filter(r => r.addAmount > 0).sort((a, b) => b.addAmount - a.addAmount);
        const reduceAmountRows = Array.from(amountMap.values())
            .filter(r => r.reduceAmount < 0).sort((a, b) => a.reduceAmount - b.reduceAmount);
        lastCommonData = { addRows, reduceRows, addAmountRows, reduceAmountRows };
        renderCommonAll();
        const elUpd = document.getElementById('common-update-time');
        if (elUpd) {
            if (commonCurrentDate === 'latest') {
                const dates = valid.map(v => v.meta && v.meta.lastUpdate).filter(Boolean).sort();
                elUpd.textContent = dates.length ? `資料更新時間：${dates[dates.length - 1]}` : '';
            } else {
                elUpd.innerHTML = `<span style="font-weight:600;color:var(--text-primary);">資料日期：${commonCurrentDate}</span>　<span style="color:#f59e0b;font-size:0.82em;">（歷史快照）</span>`;
            }
        }
        commonLoaded = true;
    });
}
