// js/core/watchlist.js — 純前端 localStorage 自選股（完全留在本機瀏覽器，不進公開 repo）
const KEY = 'etf_tracker_watchlist_v1';
const listeners = new Set();

const load = () => {
    try {
        const raw = JSON.parse(localStorage.getItem(KEY) || '[]');
        return new Set(Array.isArray(raw) ? raw.filter(c => /^\d{4}$/.test(c)) : []);
    } catch {
        return new Set();
    }
};

const watchSet = load();

const persist = () => {
    try { localStorage.setItem(KEY, JSON.stringify([...watchSet])); } catch {}
    syncDom();
    listeners.forEach(fn => { try { fn(watchSet); } catch {} });
};

export const hasWatch = code => watchSet.has(String(code || ''));
export const getWatchList = () => [...watchSet].sort();
export const watchCount = () => watchSet.size;

export const toggleWatch = code => {
    const c = String(code || '').trim();
    if (!/^\d{4}$/.test(c)) return false;
    const on = !watchSet.has(c);
    if (on) watchSet.add(c); else watchSet.delete(c);
    persist();
    return on;
};

export const setWatchList = codes => {
    watchSet.clear();
    for (const c of codes) {
        const s = String(c || '').trim();
        if (/^\d{4}$/.test(s)) watchSet.add(s);
    }
    persist();
};

export const onWatchChange = fn => {
    listeners.add(fn);
    return () => listeners.delete(fn);
};

// 同步頁面上已渲染的股票按鈕星號與頂部自選計數
export const syncDom = () => {
    const badge = document.getElementById('watch-count');
    if (badge) badge.textContent = watchSet.size ? `(${watchSet.size})` : '';
    document.querySelectorAll('button[data-stock]').forEach(btn => {
        btn.classList.toggle('is-watched', watchSet.has(btn.dataset.stock));
    });
};
