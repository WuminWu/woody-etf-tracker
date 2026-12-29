// js/modals/history-modal.js — 加減碼紀錄 / 變動 ETF 清單 / 無資料提示（共用 #history-modal）
import { getSplitActions, loadHistoryBundle } from '../core/api.js';
import { fmt, lightDismissFallback } from '../core/fmt.js';
import { app } from '../core/state.js';

let initialized = false;
let modalDialog, modalTitle, modalBody;

export function initHistoryModal() {
    if (initialized) return;
    initialized = true;
    modalDialog = document.getElementById('history-modal');
    modalTitle = document.getElementById('history-modal-title');
    modalBody = document.getElementById('history-modal-body');
    lightDismissFallback(modalDialog);
    app.openModal = openModal;
    app.openHistoryModal = openHistoryModal;
    app.openAmountEtfsModal = openAmountEtfsModal;
}

export const openModal = () => {
    if (!initialized) initHistoryModal();
    if (modalDialog && !modalDialog.open) modalDialog.showModal();
};

export const showNoDataModal = (etfId, date) => {
    if (!initialized) initHistoryModal();
    modalTitle.innerHTML = `<i class="fa-solid fa-circle-exclamation" style="color:#f59e0b;"></i> 該日期無持股資料`;
    modalBody.innerHTML = `
        <div style="text-align:center;padding:2rem 1rem;color:var(--text-secondary);">
            <i class="fa-solid fa-calendar-xmark" style="font-size:2.5rem;opacity:0.4;display:block;margin-bottom:0.75rem;"></i>
            <p style="font-size:1rem;color:var(--text-primary);margin-bottom:0.5rem;">${etfId} 於 ${date} 沒有持股資料</p>
            <p style="font-size:0.82rem;opacity:0.7;">該 ETF 可能尚未發行、或為週末/假日。<br>請改選其他日期。</p>
        </div>`;
    openModal();
};

export const openHistoryModal = (code, name, shares) => {
    if (!initialized) initHistoryModal();
    const etfId = app.currentEtfId;
    modalTitle.innerHTML = `<i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i> ${code} ${name} <span style="color:var(--text-secondary);font-size:0.82em;font-weight:400;margin-left:0.4em;">@ ${etfId}</span>`;
    modalBody.innerHTML = '<p style="color:var(--text-secondary);text-align:center;padding:1rem;"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> 載入中...</p>';
    openModal();

    loadHistoryBundle().then(data => {
        const records = data?.[etfId]?.[code] || [];
        if (!records.length) {
            modalBody.innerHTML = `
                <div style="text-align:center;padding:2rem 1rem;color:var(--text-secondary);">
                    <i class="fa-solid fa-circle-info" style="font-size:2rem;opacity:0.4;display:block;margin-bottom:0.75rem;"></i>
                    近期無加減碼紀錄
                    <p style="font-size:0.78rem;margin-top:0.5rem;opacity:0.6;">（${etfId} 對 ${code} ${name} 尚未出現股數變動）</p>
                </div>`;
            return;
        }

        const rowsHtml = records.map(([date, ds, da]) => {
            const dsColor = ds > 0 ? '#ff4d4d' : '#4ade80';
            const dsSign = ds > 0 ? '+' : '-';
            const daColor = da > 0 ? '#ff4d4d' : '#4ade80';
            const daSign = da > 0 ? '+' : '-';
            const amtStr = da !== 0
                ? `<span style="color:${daColor};font-weight:600;">${daSign}$${fmt(Math.round(da))}</span>`
                : `<span style="color:#6b7280;">—</span>`;
            return `
                <tr>
                    <td>${date}</td>
                    <td class="align-right"><span style="color:${dsColor};font-weight:700;">${dsSign}${fmt(ds)}</span></td>
                    <td class="align-right">${amtStr}</td>
                </tr>`;
        }).join('');

        const actions = getSplitActions()[code] || [];
        const toNow = d => actions.reduce((f, [day, k]) => d < day ? f * k : f, 1);
        const applied = actions.filter(([day]) => records.some(r => r[0] < day));
        const totalShares = Math.round(records.reduce((s, r) => s + r[1] * toNow(r[0]), 0));
        const totalAmount = records.reduce((s, r) => s + r[2], 0);
        const totalSharesColor = totalShares >= 0 ? '#ff4d4d' : '#4ade80';
        const totalSharesSign = totalShares >= 0 ? '+' : '-';
        const totalAmtColor = totalAmount >= 0 ? '#ff4d4d' : '#4ade80';
        const totalAmtSign = totalAmount >= 0 ? '+' : '-';

        let startShares = Math.round(shares - totalShares);
        if (applied.length && Math.abs(startShares) < 10) startShares = 0;
        const holdingHtml = startShares >= 0 ? `
                <span style="flex-basis:100%;color:var(--text-secondary);">持股 <strong style="color:var(--text-primary);">${fmt(startShares)}</strong> 股（${records[records.length - 1][0]} 之前）→ 目前 <strong style="color:var(--text-primary);">${fmt(shares)}</strong> 股</span>` : '';

        modalBody.innerHTML = `
            <div style="display:flex;flex-wrap:wrap;gap:0.4rem 1rem;justify-content:space-between;align-items:center;margin-bottom:0.75rem;padding:0.75rem 1rem;background:rgba(255,255,255,0.03);border-radius:0.5rem;font-size:0.85rem;">
                <span style="color:var(--text-secondary);">共 <strong style="color:var(--text-primary);">${records.length}</strong> 筆變動</span>
                <span>淨加減 <span style="color:${totalSharesColor};font-weight:700;">${totalSharesSign}${fmt(totalShares)}</span> 股　/　<span style="color:${totalAmtColor};font-weight:700;">${totalAmtSign}$${fmt(Math.round(Math.abs(totalAmount)))}</span></span>${holdingHtml}
            </div>
            <table class="history-table">
                <thead>
                    <tr>
                        <th>日期</th>
                        <th class="align-right">加減碼股數</th>
                        <th class="align-right">加減碼金額</th>
                    </tr>
                </thead>
                <tbody>${rowsHtml}</tbody>
            </table>${applied.length ? `
            <p style="font-size:0.75rem;color:var(--text-secondary);margin-top:0.6rem;">※ ${applied.map(([day, k]) => `${day} 股數×${+k.toFixed(4)}（配股／分割／減資）`).join('、')}：淨加減股數已換算成之後的基準，各列是當時實際股數。</p>` : ''}`;
    });
};

export const openAmountEtfsModal = (row) => {
    if (!initialized) initHistoryModal();
    modalTitle.innerHTML = `<i class="fa-solid fa-coins" style="color:#facc15;"></i> ${row.code} ${row.name} <span style="color:var(--text-secondary);font-size:0.82em;font-weight:400;margin-left:0.4em;">變動 ETF 清單</span>`;
    const sorted = row.etfs.toSorted((a, b) => b.diffAmount - a.diffAmount);
    const totalAmtColor = row.totalAmount >= 0 ? '#ff4d4d' : '#4ade80';
    const totalAmtSign = row.totalAmount >= 0 ? '+' : '-';
    const totalShColor = row.totalShares >= 0 ? '#ff4d4d' : '#4ade80';
    const totalShSign = row.totalShares >= 0 ? '+' : '-';

    const rowsHtml = sorted.map(e => {
        const amtColor = e.diffAmount > 0 ? '#ff4d4d' : (e.diffAmount < 0 ? '#4ade80' : '#6b7280');
        const amtSign = e.diffAmount > 0 ? '+' : (e.diffAmount < 0 ? '-' : '');
        const shColor = e.diffShares > 0 ? '#ff4d4d' : (e.diffShares < 0 ? '#4ade80' : '#6b7280');
        const shSign = e.diffShares > 0 ? '+' : (e.diffShares < 0 ? '-' : '');
        return `
            <tr>
                <td><div style="color:#60a5fa;font-weight:700;">${e.etfId}</div><div style="color:var(--text-secondary);font-size:0.82em;">${e.etfName}</div></td>
                <td class="align-right"><span style="color:${shColor};font-weight:700;">${shSign}${fmt(e.diffShares)}</span></td>
                <td class="align-right"><span style="color:${amtColor};font-weight:700;">${amtSign}$${fmt(Math.round(Math.abs(e.diffAmount)))}</span></td>
            </tr>`;
    }).join('');

    modalBody.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.75rem;padding:0.75rem 1rem;background:rgba(255,255,255,0.03);border-radius:0.5rem;font-size:0.85rem;">
            <span style="color:var(--text-secondary);">共 <strong style="color:var(--text-primary);">${row.etfs.length}</strong> 檔 ETF 變動</span>
            <span>累計 <span style="color:${totalShColor};font-weight:700;">${totalShSign}${fmt(row.totalShares)}</span> 股　/　<span style="color:${totalAmtColor};font-weight:700;">${totalAmtSign}$${fmt(Math.round(Math.abs(row.totalAmount)))}</span></span>
        </div>
        <table class="history-table">
            <thead>
                <tr>
                    <th>ETF</th>
                    <th class="align-right">加減碼股數</th>
                    <th class="align-right">加減碼金額</th>
                </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
        </table>`;
    openModal();
};
