// js/tabs/cross.js — ETF 持股交叉比對（改讀單一 latest_bundle.json，消滅 43 支 fetch 風暴）
import { loadLatestBundle } from '../core/api.js';
import { announceSort, stockBtn } from '../core/fmt.js';
import { app } from '../core/state.js';

let initialized = false;
let crossSortAsc = false;
let crossData = [];
let crossLoaded = false;

const renderCrossTable = (rows) => {
    const crossBody = document.getElementById('cross-body');
    const sorted = rows.toSorted((a, b) =>
        crossSortAsc ? a.etfs.length - b.etfs.length : b.etfs.length - a.etfs.length
    );
    crossBody.replaceChildren();
    sorted.forEach((row, index) => {
        const tr = document.createElement('tr');
        tr.classList.add('row-enter');
        tr.style.setProperty('--enter-delay', `${Math.min(0.05 + index * 0.015, 0.8)}s`);

        const sortedEtfs = row.etfs.toSorted((a, b) => b.weight - a.weight);
        const etfTags = sortedEtfs.map(e => `
            <span class="etf-tag">
                <span class="etf-tag-id">${e.etfId}</span>
                <span class="etf-tag-name">${e.etfName}</span>
                <span class="etf-tag-weight">${e.weight}%</span>
            </span>`).join('');

        const countBadge = row.etfs.length >= 2
            ? `<span class="cross-count-badge cross-count-multi">${row.etfs.length}</span>`
            : `<span class="cross-count-badge cross-count-single">${row.etfs.length}</span>`;

        tr.innerHTML = `
            <td data-label="序號"><span style="display:inline-block;width:30px;height:30px;line-height:30px;text-align:center;border-radius:50%;background:#334155;color:#fff;font-weight:bold;">${index + 1}</span></td>
            <td data-label="股票"><div class="stock-id">${stockBtn(row.code)}</div><div class="stock-name">${row.name}</div></td>
            <td data-label="持有 ETF 與比例"><div class="etf-tags">${etfTags}</div></td>
            <td data-label="持有 ETF 數" class="align-right">${countBadge}</td>
        `;
        crossBody.appendChild(tr);
    });
};

export function initCross() {
    if (initialized) return;
    initialized = true;
    const thCrossCount = document.getElementById('th-cross-etf-count');
    thCrossCount?.querySelector('button')?.addEventListener('click', () => {
        crossSortAsc = !crossSortAsc;
        thCrossCount.setAttribute('aria-sort', crossSortAsc ? 'ascending' : 'descending');
        renderCrossTable(crossData);
        announceSort(thCrossCount);
    });
    app.loadCrossData = loadCrossData;
}

export function loadCrossData(force = false) {
    initCross();
    if (crossLoaded && !force) return Promise.resolve();
    const crossBody = document.getElementById('cross-body');
    if (!crossLoaded) {
        crossBody.innerHTML = '<tr><td colspan="4" style="text-align:center;padding:2rem;">載入中，請稍候...</td></tr>';
    }
    return loadLatestBundle(app.etfList, { force: false }).then(valid => {
        app.globalStockMap.clear();
        valid.forEach(({ etf, holdings }) => {
            holdings.filter(h => h.shares > 0).forEach(h => {
                if (!app.globalStockMap.has(h.code)) {
                    app.globalStockMap.set(h.code, { code: h.code, name: h.name, etfs: [] });
                }
                app.globalStockMap.get(h.code).etfs.push({
                    etfId: etf.id,
                    etfName: etf.name,
                    weight: h.todayWeight,
                    yestWeight: h.yestWeight,
                });
            });
        });

        crossData = Array.from(app.globalStockMap.values())
            .filter(s => s.etfs.length >= 2)
            .sort((a, b) => b.etfs.length - a.etfs.length || b.etfs[0].weight - a.etfs[0].weight);

        const crossBadge = document.getElementById('cross-badge');
        if (crossBadge) crossBadge.textContent = `共 ${crossData.length} 檔重複持有`;

        const dates = valid.map(v => v.meta?.lastUpdate).filter(Boolean).sort();
        const elCrossUpdate = document.getElementById('cross-update-time');
        if (elCrossUpdate && dates.length) elCrossUpdate.textContent = `資料更新時間：${dates[dates.length - 1]}`;

        crossLoaded = true;
        renderCrossTable(crossData);
        if (app.activeTab === 'search') app.handleSearch();
    });
}
