// js/core/api.js — 統一 JSON 載入、TTL 記憶體快取、並發去重與 latest_bundle 聚合降級
const mem = new Map();       // url -> { at, promise }

export const fetchJson = (url, { ttlMs = 0, force = false } = {}) => {
    const hit = mem.get(url);
    if (!force && hit && (!ttlMs || Date.now() - hit.at < ttlMs)) return hit.promise;
    const promise = fetch(url, { cache: 'no-cache' })
        .then(r => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))));
    promise.catch(() => { if (mem.get(url)?.promise === promise) mem.delete(url); });
    mem.set(url, { at: Date.now(), promise });
    return promise;
};

export const loadRegistry = () => fetchJson('etfs.json').catch(() => []);

export const loadPerformance = () => fetchJson('performance.json', { ttlMs: 5 * 60 * 1000 }).catch(() => null);

export const loadHealth = () => fetchJson('health.json', { ttlMs: 3 * 60 * 1000 }).catch(() => null);

export const loadManifest = () => fetchJson('snapshots/manifest.json', { ttlMs: 5 * 60 * 1000 })
    .catch(() => ({ dates: [], etfs: {} }));

export const loadStockNames = () => fetchJson('stock/index.json', { ttlMs: 10 * 60 * 1000 }).catch(() => ({}));

export const stockPack = code => fetchJson(`stock/${code.slice(-2)}.json`, { ttlMs: 5 * 60 * 1000 });

let historyBundlePromise = null;
let splitActionsCache = {};
export const getSplitActions = () => splitActionsCache;
export const loadHistoryBundle = () => {
    if (historyBundlePromise) return historyBundlePromise;
    const splitsReady = fetch('stock_splits.json', { cache: 'no-cache' })
        .then(r => (r.ok ? r.json() : {}))
        .then(d => { splitActionsCache = d.actions || {}; })
        .catch(() => {});
    historyBundlePromise = fetch('history.json', { cache: 'no-cache' })
        .then(r => (r.ok ? r.json() : {}))
        .then(d => splitsReady.then(() => d))
        .catch(() => ({}));
    return historyBundlePromise;
};

// 全 ETF 最新持股聚合包（1 支請求取代 43 支 fetch；找不到時自動退回逐檔抓取）
// cross / search / common 三個分頁共用同一份 3 分鐘 TTL 快取
let bundleHit = null;
export const loadLatestBundle = (etfList, { force = false } = {}) => {
    if (!force && bundleHit && Date.now() - bundleHit.at < 3 * 60 * 1000) return bundleHit.promise;
    const promise = fetch('latest_bundle.json', { cache: 'no-cache' })
        .then(r => (r.ok ? r.json() : null))
        .then(bundle => {
            if (bundle && bundle.etfs && Object.keys(bundle.etfs).length) {
                return etfList
                    .map(etf => {
                        const block = bundle.etfs[etf.id];
                        return block ? { etf, holdings: block.holdings, meta: block.meta } : null;
                    })
                    .filter(Boolean);
            }
            return Promise.all(etfList.map(etf =>
                fetch(`data_${etf.id}.json`, { cache: 'no-cache' })
                    .then(r => (r.ok ? r.json() : null))
                    .then(data => (data ? { etf, holdings: data.holdings, meta: data.meta } : null))
                    .catch(() => null)
            )).then(list => list.filter(Boolean));
        })
        .catch(() => []);
    promise.catch(() => { bundleHit = null; });
    bundleHit = { at: Date.now(), promise };
    return promise;
};
