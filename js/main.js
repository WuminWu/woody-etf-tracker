// js/main.js — 零建置 ES Modules 主入口：4 大分類導覽、動態 import() 延遲載入、跨專案 iframe 聯動與 hash 路由
import { loadHealth, loadRegistry } from './core/api.js';
import { createEmbeddedTab } from './core/embed.js';
import { app } from './core/state.js';
import { getWatchList, onWatchChange, toggleWatch } from './core/watchlist.js';
import { initHistoryModal } from './modals/history-modal.js';
import { initQuickModals } from './modals/quick-search.js';
import { initScaleModal } from './modals/scale-modal.js';
import { closeStock, initStockModal, openStock } from './modals/stock-modal.js';
import { initHoldings } from './tabs/holdings.js';

// 14 個分頁依心智模型歸納成 4 大分類群組（保留全部既有 #tab=xxx 網址 100% 相容）
const TAB_GROUPS = {
    etf:      { label: '主動 ETF',   tabs: ['holdings', 'cross', 'common', 'digest'] },
    research: { label: '選股與個股', tabs: ['screen', 'search'] },
    chips:    { label: '籌碼與法人', tabs: ['inst', 'trust', 'mainforce', 'chips'] },
    events:   { label: '事件與大盤', tabs: ['buyback', 'insider', 'bigholder', 'bias'] },
};

const groupOfTab = tab => Object.keys(TAB_GROUPS).find(g => TAB_GROUPS[g].tabs.includes(tab)) || 'etf';

document.addEventListener('DOMContentLoaded', async () => {
    app.registry = await loadRegistry();
    app.etfList = app.registry.map(e => ({ id: e.code, name: e.name }));

    // ── 網址 hash 路由 ─────────────────────────────────────────
    const parseRoute = () => Object.fromEntries(new URLSearchParams(location.hash.replace(/^#/, '')));
    app.parseRoute = parseRoute;
    let routeReady = false;

    const writeRoute = () => {
        if (!routeReady) return;
        const q = new URLSearchParams();
        const etfSelector = document.getElementById('etf-selector');
        if (app.activeTab !== 'holdings') q.set('tab', app.activeTab);
        if (app.activeTab === 'holdings' && etfSelector?.value) q.set('etf', etfSelector.value);
        if (app.activeTab === 'digest') {
            const dg = app.getDigestState();
            q.set('dtype', dg.type);
            if (dg.etf) q.set('detf', dg.etf);
            if (dg.date) q.set('ddate', dg.date);
        }
        if (app.activeTab === 'screen') {
            const tok = app.getScreenToken();
            if (tok) q.set('sc', tok);
        }
        const searchInput = document.getElementById('stock-search-input');
        if (app.activeTab === 'search' && searchInput?.value.trim()) q.set('q', searchInput.value.trim());
        if (app.stCode) q.set('stock', app.stCode);
        const h = q.toString().replaceAll('%2C', ',').replaceAll('%3A', ':');
        if (h !== location.hash.replace(/^#/, '')) {
            history.replaceState(null, '', h ? `#${h}` : location.pathname + location.search);
        }
    };
    app.writeRoute = writeRoute;

    // ── Modals 初始化 ──────────────────────────────────────────
    initHistoryModal();
    initScaleModal();
    initStockModal();
    initQuickModals();

    // ── 跨專案 iframe 分頁（統一工廠＋雙向 openStock/focusStock＋自選股同步）──
    const insiderTab = createEmbeddedTab({
        frameId: 'insider-frame', openId: 'insider-open', srcKey: 'insider',
        prodOrigin: 'https://tw-insider-transfer.pages.dev', localPort: 8765,
        allowScroll: true, onOpenStock: openStock,
        getWatchList, onToggleWatch: toggleWatch,
    });
    const chipsTab = createEmbeddedTab({
        frameId: 'chips-frame', openId: 'chips-open', srcKey: 'chips',
        prodOrigin: 'https://tw-big-holder-chips.pages.dev', localPort: 8766,
        onOpenStock: openStock,
        getWatchList, onToggleWatch: toggleWatch,
    });
    const biasTab = createEmbeddedTab({
        frameId: 'bias-frame', openId: 'bias-open', srcKey: 'bias',
        prodOrigin: 'https://market-bias-vix.pages.dev', localPort: 8780,
    });
    onWatchChange(() => {
        const codes = getWatchList();
        insiderTab.syncWatchlist(codes);
        chipsTab.syncWatchlist(codes);
    });

    // ── 動態載入各分頁模組（首頁僅載 holdings.js，其他分頁點到再 import）──
    const modCache = {};
    const loadMod = (name, importer) => (modCache[name] ??= importer());

    const TAB_CONFIG = {
        holdings:  { header: true,  ytd: true,  load: () => {} },
        cross:     { header: false, ytd: true,  load: () => loadMod('cross', () => import('./tabs/cross.js')).then(m => m.loadCrossData(true)) },
        search:    { header: false, ytd: true,  load: () => loadMod('search', () => import('./tabs/search.js')).then(m => m.loadSearch(true)) },
        screen:    { header: false, ytd: false, load: () => loadMod('screen', () => import('./tabs/screen.js')).then(m => m.loadScreen()) },
        common:    { header: false, ytd: true,  load: () => loadMod('common', () => import('./tabs/common.js')).then(m => m.loadCommonActions(true)) },
        digest:    { header: false, ytd: false, load: () => loadMod('digest', () => import('./tabs/digest.js')).then(m => m.loadDigests(true)) },
        inst:      { header: false, ytd: false, load: () => loadMod('inst', () => import('./tabs/inst.js')).then(m => m.loadInst(true)) },
        trust:     { header: false, ytd: false, load: () => loadMod('trust', () => import('./tabs/trust.js')).then(m => m.loadTrust()) },
        buyback:   { header: false, ytd: false, load: () => loadMod('buyback', () => import('./tabs/buyback.js')).then(m => m.loadBuyback()) },
        bigholder: { header: false, ytd: false, load: () => loadMod('bigholder', () => import('./tabs/bigholder.js')).then(m => m.loadBigholder()) },
        mainforce: { header: false, ytd: false, load: () => loadMod('mainforce', () => import('./tabs/mainforce.js')).then(m => m.loadMainforce()) },
        insider:   { header: false, ytd: false, load: () => insiderTab.load() },
        chips:     { header: false, ytd: false, load: () => chipsTab.load() },
        bias:      { header: false, ytd: false, load: () => biasTab.load() },
    };

    // ── 4 大分類群組 ＋ WAI-ARIA tabs ──────────────────────────
    const tabBtns = [...document.querySelectorAll('.tab-btn')];
    const groupBtns = [...document.querySelectorAll('.tab-group-btn')];
    const tabList = document.querySelector('.page-tabs');
    const appHeader = document.querySelector('.app-header');
    const ytdRankingBar = document.getElementById('ytd-ranking-bar');
    const nativeFocusgroup = Object.hasOwn(HTMLElement.prototype, 'focusGroup');

    let activeGroup = 'etf';
    let showAllTabs = false;
    const lastTabInGroup = { etf: 'holdings', research: 'screen', chips: 'inst', events: 'buyback' };

    const syncGroupView = () => {
        const allowed = showAllTabs ? null : new Set(TAB_GROUPS[activeGroup].tabs);
        for (const g of groupBtns) {
            const on = !showAllTabs && g.dataset.group === activeGroup;
            g.classList.toggle('active', on);
            g.setAttribute('aria-pressed', String(on));
        }
        const allBtn = document.getElementById('tab-group-all');
        if (allBtn) {
            allBtn.classList.toggle('active', showAllTabs);
            allBtn.setAttribute('aria-pressed', String(showAllTabs));
        }
        for (const b of tabBtns) {
            const visible = !allowed || allowed.has(b.dataset.tab);
            b.hidden = !visible;
            if (visible) b.removeAttribute('focusgroup');
            else b.setAttribute('focusgroup', 'none');
        }
    };

    const selectTab = (target) => {
        const btn = typeof target === 'string'
            ? tabBtns.find(b => b.dataset.tab === target)
            : target;
        if (!btn) return;
        const tabId = btn.dataset.tab;
        app.activeTab = tabId;
        activeGroup = groupOfTab(tabId);
        lastTabInGroup[activeGroup] = tabId;
        syncGroupView();

        for (const b of tabBtns) {
            const selected = b === btn;
            b.ariaSelected = String(selected);
            b.toggleAttribute('focusgroupstart', selected);
            if (!nativeFocusgroup) b.tabIndex = selected ? 0 : -1;
            const panel = document.getElementById('tab-' + b.dataset.tab);
            if (panel) panel.hidden = !selected;
        }
        const cfg = TAB_CONFIG[tabId];
        if (appHeader) appHeader.hidden = !cfg.header;
        if (ytdRankingBar) ytdRankingBar.hidden = !cfg.ytd;
        cfg.load();
        writeRoute();
        btn.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    };
    app.selectTab = selectTab;

    // 供跨模組跳轉（在尚未載入目標模組前先 load 再操作）
    app.applyScreenRoute = (sc) => loadMod('screen', () => import('./tabs/screen.js')).then(m => m.scApplyRoute(sc));
    app.jumpBuybackHist = (code) => loadMod('buyback', () => import('./tabs/buyback.js')).then(m => {
        m.initBuyback();
        app.jumpBuybackHist(code);
    });
    app.jumpSearchStock = (code, opts) => loadMod('search', () => import('./tabs/search.js')).then(m => {
        m.initSearch();
        app.jumpSearchStock(code, opts);
    });
    app.jumpMainforceStock = (code) => loadMod('mainforce', () => import('./tabs/mainforce.js')).then(m => {
        m.jumpMainforce(code);
    });
    app.jumpChipsStock = (code) => {
        selectTab('chips');
        chipsTab.focusStock(code);
    };
    app.jumpInsiderStock = (code) => {
        selectTab('insider');
        insiderTab.focusStock(code);
    };

    tabBtns.forEach(btn => btn.addEventListener('click', () => selectTab(btn)));
    groupBtns.forEach(g => g.addEventListener('click', () => {
        showAllTabs = false;
        activeGroup = g.dataset.group;
        selectTab(lastTabInGroup[activeGroup] || TAB_GROUPS[activeGroup].tabs[0]);
    }));
    document.getElementById('tab-group-all')?.addEventListener('click', () => {
        showAllTabs = !showAllTabs;
        syncGroupView();
    });

    if (!nativeFocusgroup) {
        tabBtns.forEach(b => { b.tabIndex = b.ariaSelected === 'true' ? 0 : -1; });
        tabList?.addEventListener('keydown', (e) => {
            const visible = tabBtns.filter(b => !b.hidden);
            const i = visible.indexOf(document.activeElement);
            if (i < 0) return;
            const n = visible.length;
            const next = { ArrowRight: (i + 1) % n, ArrowLeft: (i - 1 + n) % n, Home: 0, End: n - 1 }[e.key];
            if (next === undefined) return;
            e.preventDefault();
            visible[next].focus();
        });
    }

    // capture：全站股票代號按鈕點擊一律開個股頁（持股表整列也能點，點到代號不觸發整列）
    document.addEventListener('click', e => {
        const b = e.target.closest?.('[data-stock]');
        if (!b || !b.dataset.stock) return;
        e.stopPropagation();
        openStock(b.dataset.stock);
    }, true);

    // ── 首頁模組立即初始化 ──────────────────────────────────────
    syncGroupView();
    initHoldings();

    // ── 全站與跨專案新鮮度狀態點（health.json，約 1 KB）──────────
    loadHealth().then(h => {
        if (!h?.tabs) return;
        const staleGroups = new Set();
        for (const [tabId, info] of Object.entries(h.tabs)) {
            if (info.ok) continue;
            const btn = document.getElementById(`tabbtn-${tabId}`);
            if (btn) {
                btn.classList.add('is-stale');
                btn.title = `${info.label}資料落後（最新 ${info.date || '無資料'}：${info.note || '未更新'}）`;
            }
            staleGroups.add(groupOfTab(tabId));
        }
        staleGroups.forEach(g => {
            const gb = groupBtns.find(x => x.dataset.group === g);
            if (gb) {
                gb.classList.add('is-stale');
                gb.title = '此分類中有資料來源落後，點開查看';
            }
        });
    });

    // ── 套用網址 hash ──────────────────────────────────────────
    const applyRoute = async () => {
        const r = parseRoute();
        const etf = (r.etf || '').toUpperCase();
        const etfSelector = document.getElementById('etf-selector');
        if (app.registry.some(e => e.code === etf) && etfSelector && etfSelector.value !== etf) {
            app.selectEtf(etf);
        }
        if (r.tab === 'digest' || r.dtype) {
            const m = await loadMod('digest', () => import('./tabs/digest.js'));
            m.initDigest();
            app.applyDigestRoute(r);
        }
        if (r.tab === 'screen' && r.sc !== undefined) {
            const m = await loadMod('screen', () => import('./tabs/screen.js'));
            m.initScreen();
            m.scApplyRoute(r.sc);
        }
        if (r.tab === 'search' && r.q) {
            const m = await loadMod('search', () => import('./tabs/search.js'));
            m.initSearch();
            const searchInput = document.getElementById('stock-search-input');
            if (searchInput && r.q !== searchInput.value.trim()) {
                searchInput.value = r.q;
                m.handleSearch();
            }
        }
        const targetTab = r.tab || (etf ? 'holdings' : '');
        const btn = tabBtns.find(b => b.dataset.tab === targetTab);
        if (btn && (btn.dataset.tab !== app.activeTab || btn.dataset.tab === 'digest')) {
            selectTab(btn);
        }
        if (/^\d{4}$/.test(r.stock || '')) {
            if (r.stock !== app.stCode) openStock(r.stock);
        } else if (app.stCode) {
            closeStock();
        }
    };

    await applyRoute();
    routeReady = true;
    writeRoute();
    window.addEventListener('hashchange', applyRoute);
});
