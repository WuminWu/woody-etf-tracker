// js/modals/quick-search.js — 全域 Ctrl+K / '/' 快查個股與 ETF ＋ 本機 localStorage 自選股管理
import { loadStockNames } from '../core/api.js';
import { esc, lightDismissFallback } from '../core/fmt.js';
import { app } from '../core/state.js';
import { getWatchList, hasWatch, onWatchChange, setWatchList, syncDom, toggleWatch } from '../core/watchlist.js';

let initialized = false;
let qsModal, qsInput, qsList;
let watchModal, watchBody, watchInput;
let namesMap = {};
let activeIdx = 0;
let curItems = [];

const matchItems = (q) => {
    const t = q.trim().toLowerCase();
    const out = [];
    if (!t) {
        // 空白時先列自選股（最多 10 檔），再列前 6 檔主流 ETF
        for (const c of getWatchList().slice(0, 10)) {
            out.push({ kind: 'stock', code: c, name: namesMap[c] || '', badge: '★ 自選' });
        }
        for (const e of app.registry.slice(0, 6)) {
            out.push({ kind: 'etf', code: e.code, name: e.name, badge: 'ETF' });
        }
        return out;
    }
    // 1. 精準匹配 ETF 或股票代號
    for (const e of app.registry) {
        if (e.code.toLowerCase().includes(t) || e.name.toLowerCase().includes(t) || (e.fullName || '').toLowerCase().includes(t)) {
            out.push({ kind: 'etf', code: e.code, name: e.name, badge: 'ETF', exact: e.code.toLowerCase() === t });
        }
    }
    const entries = Object.entries(namesMap);
    const exact = [], prefix = [], partial = [];
    for (const [code, name] of entries) {
        const lc = code.toLowerCase(), ln = name.toLowerCase();
        if (lc === t || ln === t) exact.push({ kind: 'stock', code, name, badge: hasWatch(code) ? '★' : '個股' });
        else if (lc.startsWith(t) || ln.startsWith(t)) prefix.push({ kind: 'stock', code, name, badge: hasWatch(code) ? '★' : '個股' });
        else if (lc.includes(t) || ln.includes(t)) partial.push({ kind: 'stock', code, name, badge: hasWatch(code) ? '★' : '個股' });
    }
    return [...exact, ...out.filter(x => x.exact), ...prefix, ...out.filter(x => !x.exact), ...partial].slice(0, 20);
};

const renderQuickList = () => {
    curItems = matchItems(qsInput.value);
    activeIdx = Math.min(activeIdx, Math.max(0, curItems.length - 1));
    if (!curItems.length) {
        qsList.innerHTML = '<li class="qs-empty">查無符合的股票或 ETF</li>';
        return;
    }
    qsList.innerHTML = curItems.map((it, i) => `
        <li class="qs-item${i === activeIdx ? ' active' : ''}" data-idx="${i}">
            <button type="button" class="qs-btn" data-kind="${it.kind}" data-code="${esc(it.code)}">
                <span class="qs-code">${esc(it.code)}</span>
                <span class="qs-name">${esc(it.name)}</span>
                <span class="inst-tag">${esc(it.badge)}</span>
            </button>
        </li>`).join('');
};

const activateItem = (it) => {
    if (!it) return;
    qsModal.close();
    if (it.kind === 'etf') {
        app.selectEtf(it.code);
        app.selectTab('holdings');
    } else {
        app.openStock(it.code);
    }
};

export const openQuickSearch = () => {
    if (!initialized) initQuickModals();
    qsInput.value = '';
    activeIdx = 0;
    if (!qsModal.open) qsModal.showModal();
    qsInput.focus();
    loadStockNames().then(m => {
        namesMap = m || {};
        renderQuickList();
    });
    renderQuickList();
};

const renderWatchModal = () => {
    const list = getWatchList();
    if (!list.length) {
        watchBody.innerHTML = '<p class="inst-note">尚未加入任何自選股。你可以在下方貼上代號（例如 <code>2330 2383 6669</code>），或點任何個股頁標題旁的「☆ 自選」加入。自選清單只存在你的本機瀏覽器。</p>';
        return;
    }
    watchBody.innerHTML = `<div class="watch-chips">${list.map(c => `
        <span class="watch-chip">
            <button type="button" class="trust-code" data-open-watch="${c}">${c} ${esc(namesMap[c] || '')}</button>
            <button type="button" class="watch-del" data-del-watch="${c}" aria-label="移除 ${c}">×</button>
        </span>`).join('')}</div>`;
};

export const openWatchModal = () => {
    if (!initialized) initQuickModals();
    if (!watchModal.open) watchModal.showModal();
    loadStockNames().then(m => {
        namesMap = m || {};
        renderWatchModal();
    });
    renderWatchModal();
};

export function initQuickModals() {
    if (initialized) return;
    initialized = true;
    qsModal = document.getElementById('quick-search-modal');
    qsInput = document.getElementById('qs-input');
    qsList = document.getElementById('qs-list');
    watchModal = document.getElementById('watch-modal');
    watchBody = document.getElementById('watch-list-body');
    watchInput = document.getElementById('watch-add-input');

    lightDismissFallback(qsModal);
    lightDismissFallback(watchModal);
    syncDom();

    qsInput?.addEventListener('input', () => { activeIdx = 0; renderQuickList(); });
    qsInput?.addEventListener('keydown', e => {
        if (e.key === 'ArrowDown') { e.preventDefault(); activeIdx = Math.min(curItems.length - 1, activeIdx + 1); renderQuickList(); }
        else if (e.key === 'ArrowUp') { e.preventDefault(); activeIdx = Math.max(0, activeIdx - 1); renderQuickList(); }
        else if (e.key === 'Enter') { e.preventDefault(); activateItem(curItems[activeIdx]); }
    });
    qsList?.addEventListener('click', e => {
        const b = e.target.closest('.qs-btn');
        if (!b) return;
        activateItem({ kind: b.dataset.kind, code: b.dataset.code });
    });

    watchBody?.addEventListener('click', e => {
        const openBtn = e.target.closest('[data-open-watch]');
        if (openBtn) { watchModal.close(); app.openStock(openBtn.dataset.openWatch); return; }
        const delBtn = e.target.closest('[data-del-watch]');
        if (delBtn) { toggleWatch(delBtn.dataset.delWatch); renderWatchModal(); }
    });

    document.getElementById('watch-add-form')?.addEventListener('submit', e => {
        e.preventDefault();
        const codes = (watchInput.value.match(/\d{4}/g) || []);
        if (!codes.length) return;
        setWatchList([...getWatchList(), ...codes]);
        watchInput.value = '';
        renderWatchModal();
    });
    document.getElementById('watch-clear-btn')?.addEventListener('click', () => {
        setWatchList([]);
        renderWatchModal();
    });

    onWatchChange(() => {
        if (watchModal?.open) renderWatchModal();
    });

    // 全域快捷鍵：Ctrl+K / Cmd+K 或非輸入框按 '/' 開啟快查
    document.addEventListener('keydown', e => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
            e.preventDefault();
            openQuickSearch();
            return;
        }
        if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey) {
            const tag = document.activeElement?.tagName;
            if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || document.activeElement?.isContentEditable) return;
            e.preventDefault();
            openQuickSearch();
        }
    });

    document.getElementById('open-quick-search')?.addEventListener('click', openQuickSearch);
    document.getElementById('open-watch-modal')?.addEventListener('click', openWatchModal);

    app.openQuickSearch = openQuickSearch;
    app.openWatchModal = openWatchModal;
}
