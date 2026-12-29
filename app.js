// 依比例 vs ⭐主動（etf_core.flow_class 算好存在 holding.flowTag / meta.flowBaseline）
const FLOW_TAG_LABEL = { prop: '依比例', over: '⭐超比例', contra: '⭐逆勢', under: '少於比例' };
const FLOW_TAG_TIP = {
    prop: '跟著基金申購/贖回同步調整（被動）',
    over: '同方向但幅度明顯大於其他持股：經理人主動多買/多賣',
    contra: '與其他持股方向相反：經理人主動調整',
    under: '同方向但幅度小於其他持股：相對減碼/少加碼',
};
function renderFlowTag(h) {
    const t = h && h.flowTag;
    if (!t || !FLOW_TAG_LABEL[t]) return '';
    const active = t === 'over' || t === 'contra';
    const style = active
        ? 'color:#facc15;border:1px solid #facc15;'
        : 'color:#9ca3af;border:1px solid #4b5563;';
    return `<div><span title="${FLOW_TAG_TIP[t]}" style="${style}display:inline-block;margin-top:2px;padding:0 6px;border-radius:8px;font-size:0.72em;font-weight:600;">${FLOW_TAG_LABEL[t]}</span></div>`;
}
// 規模列的「基金規模」「市值」：點了開近一年走勢圖（openScaleModal）
function renderScaleButtons(unitsHtml, capHtml) {
    const btn = (metric, icon, html) => `<button type="button" class="scale-open" data-metric="${metric}" title="點一下看近一年股價與基金規模走勢"><i class="fa-solid ${icon}" aria-hidden="true"></i> <span>${html}</span> <i class="fa-solid fa-chart-line scale-open-hint" aria-hidden="true"></i></button>`;
    return `${btn('units', 'fa-layer-group', `基金規模：${unitsHtml}`)} &nbsp;|&nbsp; ${btn('cap', 'fa-coins', `市值：${capHtml}`)}`;
}

function renderFlowNote(meta, sharesDiff, sharesPrev) {
    const base = meta.flowBaseline;
    const flow = sharesPrev > 0 ? sharesDiff / sharesPrev * 100 : 0;
    if (base != null && Math.abs(base) >= 1) {
        return ` &nbsp;|&nbsp; <span style="color:#facc15;" title="原持股股數變動率中位數 ${base > 0 ? '+' : ''}${base}%：標「依比例」的是跟著資金進出，標 ⭐ 的才是經理人主動調整">🔀 持股普遍同步${base > 0 ? '加碼' : '減碼'} ${base > 0 ? '+' : ''}${base.toFixed(1)}%（看 ⭐ 才是主動）</span>`;
    }
    if (base != null && Math.abs(flow) >= 2) {
        return ` &nbsp;|&nbsp; <span style="color:#9ca3af;">🔀 持股大多未同步調整（${flow > 0 ? '新資金尚未投入股票' : '贖回款未以賣股支應'}），加減碼皆為主動</span>`;
    }
    return '';
}

// app.js

// 插入 innerHTML 的外部字串（經理人名稱、提示文字等）一律跳脫
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));

// 股票代號：台股普通股（4 碼）做成可以點的按鈕，開個股頁；ETF 與海外代號照原樣
const stockBtn = (code, cls = 'stock-link') => /^\d{4}$/.test(code)
    ? `<button type="button" class="${cls}" data-stock="${code}" title="看個股頁">${code}</button>` : esc(code);
// 日報文字（已跳脫）裡的代號：「緯穎 6669（…」「• 2301 光寶科」；「3697 JP」是海外代號，不處理
const linkStocks = html => html
    .replace(/(?<=[\p{L}*] )(\d{4})(?=[（）　、，：]|\s*$)/gmu, m => stockBtn(m))
    .replace(/(?<=^\s*[•・-] )(\d{4})(?= \p{L})(?! [A-Z]{2}(?:\s|$))/gmu, m => stockBtn(m));

document.addEventListener('DOMContentLoaded', async () => {

    // ── ETF 清單（etfs.json 是唯一來源；新增 ETF 只要改那個檔）─────────
    let ETF_REGISTRY = [];
    try {
        const r = await fetch('etfs.json', { cache: 'no-cache' });
        ETF_REGISTRY = r.ok ? await r.json() : [];
    } catch (e) { ETF_REGISTRY = []; }

    // ── 網址 hash 路由 ─────────────────────────────────────────
    // Telegram 通知的連結帶 #etf=00981A、#tab=digest&dtype=tw_daily&ddate=2026-12-01（etf_registry.site_link），
    // 開頁時依 hash 切到對應的 ETF／分頁／報告；之後切換分頁、ETF、報告時同步改寫 hash（replaceState，不塞歷史紀錄），
    // 複製網址給別人就是同一個畫面。
    const parseRoute = () => Object.fromEntries(new URLSearchParams(location.hash.replace(/^#/, '')));
    let routeReady = false;   // 開頁套用完 hash 之前不改寫，避免初始化過程把 hash 洗掉
    const writeRoute = () => {
        if (!routeReady) return;
        const q = new URLSearchParams();
        if (activeTab !== 'holdings') q.set('tab', activeTab);
        if (activeTab === 'holdings' && etfSelector.value) q.set('etf', etfSelector.value);
        if (activeTab === 'digest') {
            q.set('dtype', digestType);
            if (digestEtf) q.set('detf', digestEtf);
            if (digestCurrentDate) q.set('ddate', digestCurrentDate);
        }
        if (activeTab === 'screen' && (scRoute || scSel.size)) q.set('sc', scRoute || scToken());
        if (activeTab === 'search' && searchInput.value.trim()) q.set('q', searchInput.value.trim());
        if (stCode) q.set('stock', stCode);
        const h = q.toString().replaceAll('%2C', ',').replaceAll('%3A', ':');      // sc=bb,etf:3 留原樣，看得懂也短
        if (h !== location.hash.replace(/^#/, '')) {
            history.replaceState(null, '', h ? `#${h}` : location.pathname + location.search);
        }
    };

    // ── Tab switching（WAI-ARIA tabs：role=tab / aria-selected / tabpanel + hidden）──
    // 切換分頁會抓資料，所以採「按下才切換」（方向鍵只移動焦點，Enter / 空白鍵才選取）。
    const tabBtns = [...document.querySelectorAll('.tab-btn')];
    const tabList = document.querySelector('.page-tabs');
    const appHeader   = document.querySelector('.app-header');
    const ytdRankingBar = document.getElementById('ytd-ranking-bar');

    // 每個分頁：是否顯示 ETF 標頭 / YTD 排名列，以及切到該頁時要做的事（函式在後面定義，執行時才取用）
    const TAB_CONFIG = {
        holdings: { header: true,  ytd: true,  load: () => {} },
        cross:    { header: false, ytd: true,  load: () => loadCrossData(true) },      // 強制重抓最新持股
        search:   { header: false, ytd: true,  load: () => loadCrossData(true) },      // 強制重抓最新持股
        screen:   { header: false, ytd: false, load: () => loadScreen() },
        common:   { header: false, ytd: true,  load: () => loadCommonActions(true) },  // 每次切換都強制重新抓
        digest:   { header: false, ytd: false, load: () => loadDigests(true) },
        inst:     { header: false, ytd: false, load: () => loadInst(true) },
        trust:    { header: false, ytd: false, load: () => loadTrust() },
        buyback:  { header: false, ytd: false, load: () => loadBuyback() },
        insider:  { header: false, ytd: false, load: () => loadInsider() },
        bigholder: { header: false, ytd: false, load: () => loadBigholder() },
        mainforce: { header: false, ytd: false, load: () => loadMainforce() },
        chips:    { header: false, ytd: false, load: () => loadChips() },
        bias:     { header: false, ytd: false, load: () => loadBias() },
    };

    // 瀏覽器原生支援 focusgroup 時由它處理方向鍵與 Tab 停留點；否則自己做 roving tabindex
    const nativeFocusgroup = Object.hasOwn(HTMLElement.prototype, 'focusGroup');

    let activeTab = 'holdings';

    const selectTab = (btn) => {
        activeTab = btn.dataset.tab;
        for (const b of tabBtns) {
            const selected = b === btn;
            b.ariaSelected = String(selected);
            b.toggleAttribute('focusgroupstart', selected);
            if (!nativeFocusgroup) b.tabIndex = selected ? 0 : -1;
            const panel = document.getElementById('tab-' + b.dataset.tab);
            if (panel) panel.hidden = !selected;
        }
        const cfg = TAB_CONFIG[activeTab];
        appHeader.hidden = !cfg.header;
        if (ytdRankingBar) ytdRankingBar.hidden = !cfg.ytd;
        cfg.load();
        writeRoute();
        btn.scrollIntoView({ block: 'nearest', inline: 'nearest' });   // 手機版分頁列橫向捲動時，選到的分頁要看得到
    };

    tabBtns.forEach(btn => btn.addEventListener('click', () => selectTab(btn)));

    if (!nativeFocusgroup) {
        tabBtns.forEach(b => { b.tabIndex = b.ariaSelected === 'true' ? 0 : -1; });
        tabList.addEventListener('keydown', (e) => {
            const i = tabBtns.indexOf(document.activeElement);
            if (i < 0) return;
            const n = tabBtns.length;
            const next = { ArrowRight: (i + 1) % n, ArrowLeft: (i - 1 + n) % n, Home: 0, End: n - 1 }[e.key];
            if (next === undefined) return;
            e.preventDefault();
            tabBtns[next].focus();
        });
    }

    // ── Insider tab（大股東申報交易）──────────────────────────
    // 另一個專案（WuminWu/tw-insider-transfer）部署在自己的 Cloudflare Pages，這裡用 iframe 嵌入。
    // ?embed=1：對方隱藏自己的標題、固定深色；iframe 高度與「捲到明細」由對方用 postMessage 通知。
    // 本機測試（localhost）改嵌本機的 http.server。
    const INSIDER_ORIGIN = ['localhost', '127.0.0.1'].includes(location.hostname)
        ? 'http://127.0.0.1:8765'
        : 'https://tw-insider-transfer.pages.dev';
    const insiderFrame = document.getElementById('insider-frame');
    const insiderOpen = document.getElementById('insider-open');
    if (insiderOpen) insiderOpen.href = INSIDER_ORIGIN + '/';
    // 請對方回報目前高度：iframe 載入完成、以及每次切回這個分頁時（隱藏期間寬度為 0，高度會亂掉）
    // 載入後每 0.4 秒 ping 一次，直到收到高度（最多 10 秒），避免第一則訊息遺失時 iframe 停在預設高度
    let insiderPingTimer = null;
    const pingInsider = () => {
        try { insiderFrame.contentWindow.postMessage({ src: 'etf', type: 'ping' }, INSIDER_ORIGIN); } catch (e) {}
    };
    const pingUntilSized = () => {
        clearInterval(insiderPingTimer);
        let n = 0;
        pingInsider();
        insiderPingTimer = setInterval(() => {
            if (++n >= 25) clearInterval(insiderPingTimer); else pingInsider();
        }, 400);
    };
    function loadInsider() {
        if (!insiderFrame) return;
        // 第一次切到這個分頁才載入；之後保留狀態（月份、篩選）
        if (!insiderFrame.src) {
            insiderFrame.addEventListener('load', pingUntilSized);
            insiderFrame.src = INSIDER_ORIGIN + '/?embed=1&theme=dark';
        } else {
            pingUntilSized();
        }
    }
    window.addEventListener('message', (e) => {
        if (e.origin !== INSIDER_ORIGIN || !e.data || e.data.src !== 'insider') return;
        if (e.data.type === 'height' && e.data.height > 0) {
            clearInterval(insiderPingTimer);
            insiderFrame.style.height = Math.ceil(e.data.height) + 'px';
        } else if (e.data.type === 'scroll' && typeof e.data.top === 'number') {
            const top = insiderFrame.getBoundingClientRect().top + window.scrollY + e.data.top - 12;
            if (e.data.onlyIfHidden && top - window.scrollY < window.innerHeight - 120) return;
            window.scrollTo({ top, behavior: 'smooth' });
        }
    });

    // ── Chips tab（大戶籌碼觀察表）──────────────────────────
    // 另一個專案（WuminWu/tw-big-holder-chips）部署在自己的 Cloudflare Pages，作法同大股東申報：
    // ?embed=1 隱藏對方標題、高度由對方 postMessage({src:'chips',type:'height'}) 通知；本機測試改嵌 127.0.0.1:8766。
    const CHIPS_ORIGIN = ['localhost', '127.0.0.1'].includes(location.hostname)
        ? 'http://127.0.0.1:8766'
        : 'https://tw-big-holder-chips.pages.dev';
    const chipsFrame = document.getElementById('chips-frame');
    const chipsOpen = document.getElementById('chips-open');
    if (chipsOpen) chipsOpen.href = CHIPS_ORIGIN + '/';
    let chipsPingTimer = null;
    const pingChips = () => {
        try { chipsFrame.contentWindow.postMessage({ src: 'etf', type: 'ping' }, CHIPS_ORIGIN); } catch (e) {}
    };
    const pingChipsUntilSized = () => {
        clearInterval(chipsPingTimer);
        let n = 0;
        pingChips();
        chipsPingTimer = setInterval(() => {
            if (++n >= 25) clearInterval(chipsPingTimer); else pingChips();
        }, 400);
    };
    function loadChips() {
        if (!chipsFrame) return;
        // 第一次切到這個分頁才載入（資料約 7MB）；之後保留篩選狀態
        if (!chipsFrame.src) {
            chipsFrame.addEventListener('load', pingChipsUntilSized);
            chipsFrame.src = CHIPS_ORIGIN + '/?embed=1&theme=dark';
        } else {
            pingChipsUntilSized();
        }
    }
    window.addEventListener('message', (e) => {
        if (e.origin !== CHIPS_ORIGIN || !e.data || e.data.src !== 'chips') return;
        if (e.data.type === 'height' && e.data.height > 0) {
            clearInterval(chipsPingTimer);
            chipsFrame.style.height = Math.ceil(e.data.height) + 'px';
        }
    });

    // ── Bias tab（乖離率紀錄）──────────────────────────────────
    // 另一個專案（WuminWu/market-bias-vix）部署在自己的 Cloudflare Pages，作法同大戶籌碼：
    // ?embed=1 隱藏對方標題、高度由對方 postMessage({src:'bias',type:'height'}) 通知；本機測試改嵌 127.0.0.1:8780。
    const BIAS_ORIGIN = ['localhost', '127.0.0.1'].includes(location.hostname)
        ? 'http://127.0.0.1:8780'
        : 'https://market-bias-vix.pages.dev';
    const biasFrame = document.getElementById('bias-frame');
    const biasOpen = document.getElementById('bias-open');
    if (biasOpen) biasOpen.href = BIAS_ORIGIN + '/';
    let biasPingTimer = null;
    const pingBias = () => {
        try { biasFrame.contentWindow.postMessage({ src: 'etf', type: 'ping' }, BIAS_ORIGIN); } catch (e) {}
    };
    const pingBiasUntilSized = () => {
        clearInterval(biasPingTimer);
        let n = 0;
        pingBias();
        biasPingTimer = setInterval(() => {
            if (++n >= 25) clearInterval(biasPingTimer); else pingBias();
        }, 400);
    };
    function loadBias() {
        if (!biasFrame) return;
        // 第一次切到這個分頁才載入；之後保留狀態（標的、乖離率均線、縮放區間）
        if (!biasFrame.src) {
            biasFrame.addEventListener('load', pingBiasUntilSized);
            biasFrame.src = BIAS_ORIGIN + '/?embed=1&theme=dark';
        } else {
            pingBiasUntilSized();
        }
    }
    window.addEventListener('message', (e) => {
        if (e.origin !== BIAS_ORIGIN || !e.data || e.data.src !== 'bias') return;
        if (e.data.type === 'height' && e.data.height > 0) {
            clearInterval(biasPingTimer);
            biasFrame.style.height = Math.ceil(e.data.height) + 'px';
        }
    });

    // ── Holdings tab ───────────────────────────────────────────
    const tbody       = document.getElementById('holdings-body');
    const updateBadge = document.getElementById('update-date');
    const thDiffAmount  = document.getElementById('th-diff-amount');
    const thStatus      = document.getElementById('th-status');
    const thDiffShares  = document.getElementById('th-diff-shares');

    // sortMode: 'weight' | 'amount' | 'shares' | 'status'
    let sortMode      = 'weight';
    let diffAmountDir = 1;   // 1=desc, -1=asc
    let diffSharesDir = 1;   // 1=desc, -1=asc
    // status sort cycles: 0=default, 1=positive first (新增→加碼→持平→減碼→出清), -1=negative first
    let statusDir     = 1;
    let globalData    = [];
    let costBasisData = null;   // cost_basis.json：{ETF:{code:{avgCost,shares,since}}}
    let currentEtfId  = null;
    let currentDate   = 'latest';      // 'latest' or 'YYYY-MM-DD'
    let manifest      = null;
    let manifestPromise = null;
    let historyData   = null;
    let historyPromise = null;
    let splitActions  = {};     // stock_splits.json：{代號: [[日期, 股數倍數]]}

    // status rank: higher = shown first in positive-first order
    const statusRank = (h) => {
        const prev = h.prevShares ?? 0, curr = h.shares;
        if (prev === 0 && curr > 0) return 4;  // 新增
        if (curr > prev && prev > 0) return 3; // 加碼
        if (curr === prev)           return 2; // 持平
        if (curr < prev && curr > 0) return 1; // 減碼
        if (curr === 0 && prev > 0)  return 0; // 出清
        return 2;
    };

    // badge hidden

    const formatNumber = (num, decimals = 0) =>
        Number(Math.abs(num)).toLocaleString('zh-TW', {
            minimumFractionDigits: decimals,
            maximumFractionDigits: decimals,
        });

    const renderDiff = (num, decimals = 0) => {
        const absStr = formatNumber(num, decimals);
        if (num > 0) return `<span style="color:#ff4d4d;font-weight:bold;">+${absStr}</span>`;
        if (num < 0) return `<span style="color:#4ade80;font-weight:bold;">-${absStr}</span>`;
        return `<span style="color:#6b7280;">0</span>`;
    };

    const renderStatus = (holding) => {
        const prev = holding.prevShares ?? null;
        const curr = holding.shares;
        let label = '-', style = 'color:#6b7280;';
        if (prev === null || prev === undefined) { /* keep default */ }
        else if (prev === 0 && curr > 0)  { label = '新增'; style = 'color:#a78bfa;font-weight:bold;'; }
        else if (prev > 0 && curr === 0)  { label = '出清'; style = 'color:#f97316;font-weight:bold;'; }
        else if (curr > prev)             { label = '加碼'; style = 'color:#ff4d4d;font-weight:bold;'; }
        else if (curr < prev)             { label = '減碼'; style = 'color:#4ade80;font-weight:bold;'; }
        return `<span style="${style}">${label}</span>`;
    };

    const renderTable = (holdings) => {
        tbody.replaceChildren();

        // ── 現金及其他 row（序號 0，固定在第一列）──────────────
        const cashWeight = Math.max(0, parseFloat(
            (100 - holdings.filter(h => h.shares > 0)
                .reduce((s, h) => s + (h.todayWeight || 0), 0)).toFixed(2)
        ));
        const prevCashWeight = Math.max(0, parseFloat(
            (100 - holdings.reduce((s, h) => s + (h.yestWeight || 0), 0)).toFixed(2)
        ));
        if (cashWeight > 0.01 || prevCashWeight > 0.01) {
            const cashWeightDisplay = (() => {
                if (!prevCashWeight || Math.abs(prevCashWeight - cashWeight) < 0.01)
                    return `<span class="cash-weight-pill">${cashWeight.toFixed(2)}%</span>`;
                const diff = cashWeight - prevCashWeight;
                const arrow = `<span style="color:#6b7280;">→</span>`;
                return `<span style="color:#9ca3af;font-size:0.8em;">${prevCashWeight.toFixed(2)}%</span> ${arrow} <span class="cash-weight-pill">${cashWeight.toFixed(2)}%</span> <span style="color:${diff > 0 ? '#60a5fa' : '#f59e0b'};font-size:0.8em;">(${diff > 0 ? '+' : ''}${diff.toFixed(2)}%)</span>`;
            })();
            const cashTr = document.createElement('tr');
            cashTr.className = 'cash-row';
            cashTr.innerHTML = `
                <td data-label="序號"><span style="display:inline-block;width:30px;height:30px;line-height:30px;text-align:center;border-radius:50%;background:#1e293b;color:#6b7280;font-weight:bold;">0</span></td>
                <td data-label="股票"><div class="stock-id" style="color:#60a5fa;">💰</div><div class="stock-name" style="color:#9ca3af;">現金及其他</div></td>
                <td data-label="股價" class="align-right stock-price" style="color:#4b5563;">—</td>
                <td data-label="成本價" class="align-right" style="color:#4b5563;">—</td>
                <td data-label="報酬" class="align-right" style="color:#4b5563;">—</td>
                <td data-label="股數" class="stock-shares" style="color:#4b5563;">—</td>
                <td data-label="比例" class="align-right">${cashWeightDisplay}</td>
                <td data-label="狀態" class="align-right"><span style="color:#4b5563;">—</span></td>
                <td data-label="加/減碼股數" class="align-right"><span style="color:#4b5563;">—</span></td>
                <td data-label="加/減碼金額" class="align-right"><span style="color:#4b5563;">—</span></td>
            `;
            tbody.appendChild(cashTr);
        }

        holdings.forEach((holding, index) => {
            const tr = document.createElement('tr');
            tr.className = 'clickable-stock';
            tr.dataset.code = holding.code;
            tr.dataset.name = holding.name;
            tr.addEventListener('click', (e) => {
                openHistoryModal(holding.code, holding.name, holding.shares);
            });
            tr.classList.add('row-enter');   // 進場動畫（CSS 只在使用者未要求減少動態時播放）
            tr.style.setProperty('--enter-delay', `${Math.min(0.1 + index * 0.02, 1)}s`);

            const weightDisplay = (() => {
                const prev = holding.yestWeight, curr = holding.todayWeight;
                if (!curr && curr !== 0) return '-';
                if (!prev && prev !== 0) return `<span class="weight-pill">${curr}%</span>`;
                if (prev === curr)       return `<span class="weight-pill">${curr}%</span>`;
                const color = curr > prev ? '#ff4d4d' : '#4ade80';
                return `<span style="color:#9ca3af;font-size:0.8em;">${prev}%</span> <span style="color:${color};">→</span> <span class="weight-pill">${curr}%</span>`;
            })();

            const sharesDisplay = (() => {
                const prev = holding.prevShares ?? 0, curr = holding.shares;
                const unit = holding.isFutures ? ' 口' : '';   // 期貨（安聯 00993A 的 TX）單位是口，不是股
                if (prev === 0 || prev === curr) return `<span>${formatNumber(curr)}${unit}</span>`;
                const color = curr > prev ? '#ff4d4d' : '#4ade80';
                return `<span style="color:#9ca3af;font-size:0.8em;">${formatNumber(prev)}</span> <span style="color:${color};">→</span> <span style="font-weight:600;">${formatNumber(curr)}${unit}</span>`;
            })();

            const costDisplay = (() => {
                const rec = costBasisData?.[currentEtfId]?.[String(holding.code)];
                if (!rec || !rec.avgCost) {
                    return { cost: '<span style="color:#6b7280;font-size:0.85em;">無紀錄</span>',
                             ret:  '<span style="color:#6b7280;">—</span>' };
                }
                const cost = rec.avgCost;
                const costTxt = `<span title="起算日 ${rec.since || '—'}">$${formatNumber(cost, 2)}</span>`;
                if (!holding.price || holding.shares <= 0) {
                    return { cost: costTxt, ret: '<span style="color:#6b7280;">—</span>' };
                }
                const pct = (holding.price - cost) / cost * 100;
                const color = pct >= 0 ? '#ff4d4d' : '#4ade80';
                return { cost: costTxt,
                         ret: `<span style="color:${color};font-weight:600;">${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%</span>` };
            })();

            const priceDisplay = (() => {
                const prev = holding.prevPrice || 0;
                const curr = holding.price;
                if (!prev || prev === curr) return `$${formatNumber(curr, 2)}`;
                const pct = (curr - prev) / prev * 100;
                const pctSign = pct >= 0 ? '+' : '';
                const color = pct >= 0 ? '#ff4d4d' : '#4ade80';
                return `<span style="color:#9ca3af;font-size:0.8em;">${formatNumber(prev, 2)}</span> <span style="color:${color};">→</span> <span style="font-weight:600;">$${formatNumber(curr, 2)}</span> <span style="color:${color};font-size:0.8em;">(${pctSign}${pct.toFixed(2)}%)</span>`;
            })();

            tr.innerHTML = `
                <td data-label="序號"><span style="display:inline-block;width:30px;height:30px;line-height:30px;text-align:center;border-radius:50%;background:#334155;color:#fff;font-weight:bold;">${holding.rank}</span></td>
                <td data-label="股票"><div class="stock-id">${stockBtn(holding.code)}</div><div class="stock-name">${holding.name}</div></td>
                <td data-label="股價" class="align-right stock-price">${priceDisplay}</td>
                <td data-label="成本價" class="align-right">${costDisplay.cost}</td>
                <td data-label="報酬" class="align-right">${costDisplay.ret}</td>
                <td data-label="股數" class="stock-shares">${sharesDisplay}</td>
                <td data-label="比例" class="align-right">${weightDisplay}</td>
                <td data-label="狀態" class="align-right">${renderStatus(holding)}</td>
                <td data-label="加/減碼股數" class="align-right">${renderDiff(holding.diffShares, 0)}${renderFlowTag(holding)}</td>
                <td data-label="加/減碼金額" class="align-right">$${renderDiff(holding.diffAmount, 0)}</td>
            `;
            tbody.appendChild(tr);
        });

    };

    // 載入成本價資料；到手後若持股已渲染則重繪補上成本欄
    fetch('cost_basis.json', { cache: 'no-cache' })
        .then(r => r.ok ? r.json() : null)
        .then(data => {
            costBasisData = data || {};
            if (globalData.length) applySortAndRender();
        })
        .catch(() => { costBasisData = {}; });

    // 排序狀態只寫在 <th aria-sort>；箭頭圖示由 CSS 依 aria-sort 切換（見 style.css 的 .sort-icon）
    const thWeight = document.getElementById('th-weight');
    const sortStatus = document.getElementById('sort-status');
    const setAriaSort = (headers, active, dir) => {
        for (const th of headers) {
            if (th === active) th.setAttribute('aria-sort', dir === 1 ? 'descending' : 'ascending');
            else th.removeAttribute('aria-sort');
        }
    };
    // 使用者按排序鈕後朗讀一次結果（role="status"）；資料重繪時不朗讀
    const announceSort = (th) => {
        if (!sortStatus || !th) return;
        const dir = th.getAttribute('aria-sort') === 'ascending' ? '由小到大' : '由大到小';
        sortStatus.textContent = `已依「${th.textContent.trim()}」${dir}排序`;
    };

    const sortHeaders = () => [thWeight, thStatus, thDiffShares, thDiffAmount];
    // 切換 ETF / 日期時回到預設排序（依比例由大到小）
    const resetHeaderIcons = () => setAriaSort(sortHeaders(), thWeight, 1);

    const applySortAndRender = () => {
        const sorters = {
            amount: [thDiffAmount, diffAmountDir, (a, b) => b.diffAmount - a.diffAmount],
            shares: [thDiffShares, diffSharesDir, (a, b) => b.diffShares - a.diffShares],
            status: [thStatus,     statusDir,     (a, b) => statusRank(b) - statusRank(a)],
            weight: [thWeight,     1,             (a, b) => b.todayWeight - a.todayWeight],
        };
        const [th, dir, desc] = sorters[sortMode] || sorters.weight;
        setAriaSort(sortHeaders(), th, dir);
        renderTable(globalData.toSorted((a, b) => dir * desc(a, b)));
    };

    thDiffAmount.querySelector('button').addEventListener('click', () => {
        if (sortMode === 'amount') {
            if (diffAmountDir === 1) { diffAmountDir = -1; }
            else { sortMode = 'weight'; diffAmountDir = 1; }
        } else {
            sortMode = 'amount'; diffAmountDir = 1;
        }
        applySortAndRender();
        announceSort(sortMode === 'amount' ? thDiffAmount : thWeight);
    });

    thDiffShares.querySelector('button').addEventListener('click', () => {
        if (sortMode === 'shares') {
            if (diffSharesDir === 1) { diffSharesDir = -1; }
            else { sortMode = 'weight'; diffSharesDir = 1; }
        } else {
            sortMode = 'shares'; diffSharesDir = 1;
        }
        applySortAndRender();
        announceSort(sortMode === 'shares' ? thDiffShares : thWeight);
    });

    thStatus.querySelector('button').addEventListener('click', () => {
        if (sortMode === 'status') {
            if (statusDir === 1) { statusDir = -1; }
            else { sortMode = 'weight'; statusDir = 1; }
        } else {
            sortMode = 'status'; statusDir = 1;
        }
        applySortAndRender();
        announceSort(sortMode === 'status' ? thStatus : thWeight);
    });

    // ── ETF 配息頻率（etfs.json 的 dist；來源說明在各筆 note）──────────
    const ETF_DIST = Object.fromEntries(ETF_REGISTRY.map(e => [e.code, e.dist.freq]));

    // 配息卡：下次除息日有官方公告就用公告的，沒有才用推估的（performance.py 照上一次除息日＋頻率算）；下面一行是近一年實際配了多少
    const showDist = async (etfId) => {
        const el = document.getElementById('stat-dist-next');
        const perf = await perfReady;
        if (etfId !== currentEtfId || currentDate !== 'latest') return;      // 等資料的時候已經切走
        const lines = [];
        const next = perf?.next?.[etfId];
        const guess = perf?.guess?.[etfId];
        if (next) lines.push(`下次除息 ${next[0].replaceAll('-', '/')}（${next[1] ? `${next[1]} 元` : '金額待公告'}）`);
        else if (guess) lines.push(`下次除息約 ${guess.replaceAll('-', '/')}（推估）`);
        const from = perf && `${perf.asof.slice(0, 4) - 1}${perf.asof.slice(4)}`;
        const paid = (perf?.div?.[etfId] || []).filter(d => d[0] > from);
        if (paid.length) lines.push(`近一年配 ${paid.length} 次，共 ${+paid.reduce((t, d) => t + d[1], 0).toFixed(3)} 元`);
        el.innerHTML = lines.join('<br>');
    };

    const etfSelector = document.getElementById('etf-selector');
    etfSelector.innerHTML = ETF_REGISTRY.map(e => `<option value="${e.code}">${e.code} ${e.fullName}</option>`).join('');
    const initialEtf = (parseRoute().etf || '').toUpperCase();
    if (ETF_REGISTRY.some(e => e.code === initialEtf)) etfSelector.value = initialEtf;
    const ETF_RISK = Object.fromEntries(ETF_REGISTRY.map(e => [e.code, e.risk]));
    const showRisk = (etfId) => {
        const el = document.getElementById('stat-risk');
        if (el) el.textContent = ETF_RISK[etfId] || '—';
    };

    // ── Snapshots / Manifest ───────────────────────────────────
    const loadManifest = () => {
        if (manifest) return Promise.resolve(manifest);
        if (manifestPromise) return manifestPromise;
        manifestPromise = fetch('snapshots/manifest.json')
            .then(r => r.ok ? r.json() : null)
            .then(m => { manifest = m || { dates: [], etfs: {} }; return manifest; })
            .catch(() => { manifest = { dates: [], etfs: {} }; return manifest; });
        return manifestPromise;
    };

    const refreshDatePicker = (etfId) => {
        const picker = document.getElementById('date-picker');
        if (!picker) return;
        loadManifest().then(m => {
            const etfDates = (m.etfs && m.etfs[etfId]) ? m.etfs[etfId] : [];
            // 由新到舊
            const sorted = etfDates.toSorted().reverse();
            const prevValue = picker.value;
            picker.innerHTML = '<option value="latest">最新</option>'
                + sorted.map(d => `<option value="${d}">${d}</option>`).join('');
            // 保留先前的選擇 (若該 ETF 仍有此日期)
            if (prevValue && (prevValue === 'latest' || sorted.includes(prevValue))) {
                picker.value = prevValue;
            } else {
                picker.value = 'latest';
                currentDate = 'latest';
            }
        });
    };

    const loadSnapshot = (etfId, date) => {
        currentEtfId = etfId;
        currentDate = date;
        sortMode = 'weight';
        resetHeaderIcons();
        tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;padding:2rem;">載入中，請稍候...</td></tr>';

        fetch(`snapshots/${date}.json`)
            .then(r => { if (!r.ok) throw new Error('no snapshot'); return r.json(); })
            .then(allEtfs => {
                const etfBlock = allEtfs[etfId];
                if (!etfBlock) {
                    showNoDataModal(etfId, date);
                    // revert to latest
                    document.getElementById('date-picker').value = 'latest';
                    loadData(etfId);
                    return;
                }
                renderFromSnapshot(etfId, etfBlock, date);
            })
            .catch(() => {
                showNoDataModal(etfId, date);
                document.getElementById('date-picker').value = 'latest';
                loadData(etfId);
            });
    };

    const showNoDataModal = (etfId, date) => {
        // 重用 history modal 的 DOM
        modalTitle.innerHTML = `<i class="fa-solid fa-circle-exclamation" style="color:#f59e0b;"></i> 該日期無持股資料`;
        modalBody.innerHTML = `
            <div style="text-align:center;padding:2rem 1rem;color:var(--text-secondary);">
                <i class="fa-solid fa-calendar-xmark" style="font-size:2.5rem;opacity:0.4;display:block;margin-bottom:0.75rem;"></i>
                <p style="font-size:1rem;color:var(--text-primary);margin-bottom:0.5rem;">${etfId} 於 ${date} 沒有持股資料</p>
                <p style="font-size:0.82rem;opacity:0.7;">該 ETF 可能尚未發行、或為週末/假日。<br>請改選其他日期。</p>
            </div>`;
        openModal();
    };

    const renderFromSnapshot = (etfId, block, date) => {
        const meta = block.meta || {};
        globalData = block.holdings || [];

        const elSubtitle = document.getElementById('header-subtitle');
        if (elSubtitle) {
            elSubtitle.innerHTML = `<i class="fa-solid fa-clock-rotate-left"></i> 歷史快照模式：<strong style="color:#60a5fa;">${date}</strong> &nbsp; <span style="color:var(--text-secondary);font-size:0.85em;">（股價、市值等顯示當日資料）</span>`;
        }

        const elLastUpdate = document.getElementById('last-update-time');
        if (elLastUpdate) {
            elLastUpdate.innerHTML = `<span style="font-weight:600;color:var(--text-primary);">持股資料日期：${date}</span>　<span style="color:#f59e0b;font-size:0.82em;">（歷史快照）</span>`;
        }

        const elScale = document.getElementById('etf-scale-info');
        if (elScale) {
            const fmtZhang = n => n >= 10000 ? `${(n / 10000).toFixed(1)}萬張` : `${n.toLocaleString()}張`;
            const sharesNow = meta.totalShares || 0;
            const capNow = meta.totalMarketCap || 0;
            elScale.innerHTML = renderScaleButtons(fmtZhang(sharesNow), `${capNow.toFixed(2)}億`);
            elScale.style.display = '';
        }

        // 配息資訊維持顯示
        showRisk(etfId);
        const elDistFreq = document.getElementById('stat-dist-freq');
        const elDistNext = document.getElementById('stat-dist-next');
        if (elDistFreq) elDistFreq.textContent = ETF_DIST[etfId] || '待確認';
        if (elDistNext) elDistNext.textContent = '';

        // 隱藏經理人卡（歷史模式）
        const managerCardBtn = document.getElementById('manager-card-btn');
        if (managerCardBtn) managerCardBtn.hidden = true;

        applySortAndRender();
    };

    const loadData = (etfId) => {
        currentEtfId = etfId;
        currentDate = 'latest';
        sortMode = 'weight';
        resetHeaderIcons();
        tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;padding:2rem;">載入中，請稍候...</td></tr>';
        fetch(`data_${etfId}.json`, { cache: 'no-cache' })
            .then(r => { if (!r.ok) throw new Error('無資料檔'); return r.json(); })
            .then(data => {
                const meta = data.meta;
                globalData = data.holdings;
                const elSubtitle = document.getElementById('header-subtitle');
                if (elSubtitle) {
                    const priceDateStr = meta.priceDate
                        ? `<span style="color:#6b7280;font-size:0.82em;margin-left:0.3em;">(${meta.priceDate})</span>`
                        : '';
                    let priceChangeStr = '';
                    if (meta.priceChange != null && meta.priceChange !== 0) {
                        const pc = meta.priceChange;
                        const pcSign = pc >= 0 ? '+' : '';
                        const pcColor = pc >= 0 ? '#ff4d4d' : '#4ade80';
                        let amtStr = '';
                        if (meta.prevPrice > 0) {
                            const amt = Number(meta.etfPrice) - Number(meta.prevPrice);
                            const amtSign = amt >= 0 ? '+' : '';
                            amtStr = `${amtSign}${amt.toFixed(2)}, `;
                        }
                        priceChangeStr = ` <span style="color:${pcColor};font-weight:600;font-size:0.92em;">(${amtStr}${pcSign}${pc.toFixed(2)}%)</span>`;
                    }
                    const priceStr = meta.etfPrice
                        ? ` &nbsp;|&nbsp; <i class="fa-solid fa-dollar-sign"></i> 股價：<span style="color:#60a5fa;font-weight:bold;">${Number(meta.etfPrice).toFixed(2)}</span>${priceChangeStr}${priceDateStr}`
                        : '';
                    // 淨值≈規模÷受益權單位（來源給的才算）；折溢價＝持股資料日收盤÷淨值−1，偏離 1% 以上標橘色
                    let navStr = '';
                    if (meta.nav && meta.premium != null) {
                        const p = Number(meta.premium);
                        const big = Math.abs(p) >= 1;
                        const tip = `淨值＝規模÷受益權單位數（${meta.dataDate}）；${p >= 0 ? '溢價' : '折價'}＝當天收盤÷淨值−1`;
                        navStr = ` &nbsp;|&nbsp; <span title="${esc(tip)}">淨值 ${Number(meta.nav).toFixed(2)}（${p >= 0 ? '溢價' : '折價'} `
                            + `<span style="color:${big ? '#f59e0b' : 'inherit'};font-weight:${big ? 700 : 600};">${Math.abs(p).toFixed(2)}%</span>）</span>`;
                    }
                    elSubtitle.innerHTML = `<i class="fa-solid fa-user-tie"></i> 經理人：${esc(meta.manager)}${priceStr}${navStr} &nbsp;|&nbsp; <i class="fa-solid fa-chart-line"></i> ${meta.priceDate && meta.priceDate.slice(0, 4) !== String(new Date().getFullYear()) ? `${meta.priceDate.slice(0, 4)} 全年` : '今年以來(YTD)'}含息績效：<span style="color:${meta.ytd >= 0 ? '#ff4d4d' : '#4ade80'};font-weight:bold;">${meta.ytd > 0 ? '+' : ''}${esc(meta.ytd)}%</span>`;
                }
                // badge removed
                const elLastUpdate = document.getElementById('last-update-time');
                if (elLastUpdate) {
                    const dataDateStr = meta.dataDate
                        ? `<span style="font-weight:600;color:var(--text-primary);">持股資料日期：${meta.dataDate}</span>　`
                        : '';
                    const lastUpdateStr = meta.lastUpdate ? `最後更新：${meta.lastUpdate}` : '';
                    // Special note for ETFs with inherent 1-day delay (海外 ETF 因美股盤後資料隔日才公布)
                    const GLOBAL_ETFS = ETF_REGISTRY.filter(e => e.t1).map(e => e.code);
                    let delayNote = '';
                    if (GLOBAL_ETFS.includes(etfId)) {
                        delayNote = '　<span style="color:#6b7280;font-size:0.78em;">（海外ETF，資料比台灣ETF晚1個交易日）</span>';
                    }
                    elLastUpdate.innerHTML = dataDateStr + lastUpdateStr + delayNote;
                }

                // ETF 規模資訊 (總股數 & 市值)
                const elScale = document.getElementById('etf-scale-info');
                if (elScale && meta.totalShares != null) {
                    const fmtZhang = n => n >= 10000
                        ? `${(n / 10000).toFixed(1)}萬張`
                        : `${n.toLocaleString()}張`;
                    const sharesNow = meta.totalShares || 0;
                    const sharesPrev = meta.prevTotalShares || 0;
                    const sharesDiff = sharesNow - sharesPrev;
                    let sharesDiffStr = '';
                    if (sharesDiff !== 0 && sharesPrev > 0) {
                        const arrow = sharesDiff > 0 ? '↑' : '↓';
                        const color = sharesDiff > 0 ? '#ff4d4d' : '#4ade80';
                        const sharesPct = (sharesDiff / sharesPrev * 100).toFixed(1);
                        const pctSign = sharesDiff > 0 ? '+' : '';
                        sharesDiffStr = ` <span style="color:${color};font-weight:700;">(${arrow}${fmtZhang(Math.abs(sharesDiff))}, ${pctSign}${sharesPct}%)</span>`;
                    }

                    const capNow = meta.totalMarketCap || 0;
                    const capPrev = meta.prevTotalMarketCap || 0;
                    const capDiff = capNow - capPrev;
                    let capDiffStr = '';
                    if (Math.abs(capDiff) >= 0.01 && capPrev > 0) {
                        const arrow = capDiff > 0 ? '↑' : '↓';
                        const color = capDiff > 0 ? '#ff4d4d' : '#4ade80';
                        const capPct = (capDiff / capPrev * 100).toFixed(1);
                        const pctSign = capDiff > 0 ? '+' : '';
                        capDiffStr = ` <span style="color:${color};font-weight:700;">(${arrow}${Math.abs(capDiff).toFixed(2)}億, ${pctSign}${capPct}%)</span>`;
                    }

                    elScale.innerHTML = renderScaleButtons(`${fmtZhang(sharesNow)}${sharesDiffStr}`, `${capNow.toFixed(2)}億${capDiffStr}`) + renderFlowNote(meta, sharesDiff, sharesPrev);
                    elScale.style.display = '';
                } else if (elScale) {
                    elScale.style.display = 'none';
                }

                // 資產配置面板（統一投信系來自 ezmoney 資產彙總；其他投信來自 alloc_sources.py）
                const elAA = document.getElementById('etf-asset-alloc');
                const aa = meta.assetAllocation;
                if (elAA && aa && aa.stockPct != null) {
                    const parts = [
                        { k: '股票', v: aa.stockPct, c: '#3b82f6' },
                        { k: aa.cashEstimated ? '現金及其他(推算)' : '現金', v: aa.cashPct, c: '#22c55e' },   // 安聯來源沒給現金（凱基官網抓不到時也是）→ 推算
                        { k: '附買回債券', v: aa.repoBondPct, c: '#f59e0b' },
                        { k: '期貨保證金', v: aa.futuresMarginPct, c: '#8b5cf6' },
                        { k: '應收付證券款', v: aa.netReceivablePct, c: '#94a3b8' },
                        // 淨資產 − 上面五項（統一投信系才有）：大額申購日多為尚未入帳的申購款
                        { k: '未列項目(推算)', v: Math.abs(aa.unlistedPct ?? 0) >= 1 ? aa.unlistedPct : null, c: '#64748b' },
                    ].filter(s => s.v != null && Math.abs(s.v) > 0.005);
                    const segDefs = parts.filter(s => s.v > 0);      // 負值（買了股票還沒付款）畫不進長條，只列在下面的文字
                    const sum = segDefs.reduce((a, s) => a + s.v, 0) || 1;
                    const bar = segDefs.map(s =>
                        `<div title="${s.k} ${s.v}%" style="width:${(s.v / sum * 100).toFixed(2)}%;background:${s.c};"></div>`).join('');
                    const legend = parts.map(s =>
                        `<span style="display:inline-flex;align-items:center;gap:4px;margin-right:12px;white-space:nowrap;">
                           <i style="width:9px;height:9px;border-radius:2px;background:${s.c};display:inline-block;"></i>
                           ${s.k} <b style="color:${s.v < 0 ? '#f59e0b' : 'var(--text-primary)'};">${s.v}%</b></span>`).join('')
                        + (aa.cashPct < 0 ? '<span>（現金是負的：買進的股票還沒付款）</span>' : '');
                    let futNote = '';
                    if (aa.futures && aa.futures.length) {
                        const cd = (aa.delta && aa.delta.futuresContracts) || {};
                        const list = aa.futures.map(f => {
                            // 口數（舊資料沒有 contracts 就只顯示權重）；括號為較前一日口數變化
                            let lots = '';
                            if (Number.isInteger(f.contracts)) {
                                const d = cd[f.code];
                                const dStr = d ? ` <span style="color:${d > 0 ? '#ff4d4d' : '#4ade80'};">(${d > 0 ? '↑' : '↓'}${Math.abs(d).toLocaleString()} 口)</span>` : '';
                                lots = `<b>${f.contracts.toLocaleString()} 口</b>${dStr}・`;
                            }
                            return `${f.code || ''} ${f.name} ${lots}<b>${f.weight == null ? '比例不明' : `${f.weight}%`}</b>`;
                        }).join('、');
                        futNote = `<div style="margin-top:5px;font-size:0.82em;color:#a855f7;"><i class="fa-solid fa-bolt"></i> 期貨曝險：${list}（名目本金，${aa.futures.some(f => (f.contracts || 0) < 0 || (f.weight || 0) < 0) ? '含空單' : '做多'}${aa.futures.every(f => /^(TX|MTX|TMF|MXF|TXF)/i.test(f.code || '')) ? '台股' : ''}）</div>`;
                    }
                    // 選擇權：掩護性買權策略的 ETF 每月賣出買權收權利金
                    let optNote = '';
                    if (aa.options?.length) {
                        const top = aa.options.toSorted((a, b) => Math.abs(b.weight || 0) - Math.abs(a.weight || 0)).slice(0, 3);
                        const list = top.map(o => `${esc(o.name)} <b>${o.contracts < 0 ? '賣出' : '買進'} ${Math.abs(o.contracts || 0).toLocaleString()} 口</b>`).join('、')
                            + (aa.options.length > 3 ? ` 等 ${aa.options.length} 種` : '');
                        const sold = aa.options.every(o => o.contracts < 0 && o.name.includes('買權'));
                        optNote = `<div style="margin-top:5px;font-size:0.82em;color:#f472b6;"><i class="fa-solid fa-hand-holding-dollar"></i> 選擇權：${list}（${aa.source === 'ctbc' ? '曝險' : '市值'} ${aa.optionsPct}%${sold ? '；收權利金，指數漲過履約價的部分賺不到' : ''}）</div>`;
                    }
                    // 大額申購隔天：前一日未列項目（未入帳申購款）轉入現金 → 註明現金大增不是主動拉高
                    let settledNote = '';
                    const si = aa.settledInflow;
                    if (si) {
                        settledNote = `<div style="margin-top:5px;font-size:0.82em;color:#22c55e;"><i class="fa-solid fa-coins"></i> 現金增加 ${(si.cashIncrease / 1e8).toFixed(1)}億主要是前一日的申購款入帳（未列項目 ${si.prevUnlistedPct}% → ${si.unlistedPct}%，減少 ${(si.unlistedDecrease / 1e8).toFixed(1)}億），不是經理人主動拉高現金</div>`;
                    }
                    elAA.innerHTML =
                        `<div style="font-size:0.82em;color:var(--text-secondary);margin:2px 0 4px;">
                           <i class="fa-solid fa-chart-pie"></i> 資產配置（佔淨值）</div>
                         <div style="display:flex;gap:2px;height:13px;border-radius:6px;overflow:hidden;max-width:560px;">${bar}</div>
                         <div style="margin-top:5px;font-size:0.82em;color:var(--text-secondary);line-height:1.9;">${legend}</div>
                         ${settledNote}${futNote}${optNote}`;
                    elAA.style.display = '';
                } else if (elAA) {
                    elAA.style.display = 'none';
                }
                // 00981A 專屬經理人卡片圖
                const managerCardBtn = document.getElementById('manager-card-btn');
                if (managerCardBtn) managerCardBtn.hidden = etfId !== '00981A';

                // 配息資訊
                showRisk(etfId);
                document.getElementById('stat-dist-freq').textContent = ETF_DIST[etfId] || '待確認';
                showDist(etfId);

                applySortAndRender();
            })
            .catch(err => {
                console.error(err);
                tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:#ef4444;padding:2rem;">無法載入 ${etfId} 的持股資料。</td></tr>`;
            });
    };

    etfSelector.addEventListener('change', e => {
        const id = e.target.value;
        loadData(id);
        refreshDatePicker(id);
        document.querySelectorAll('.ytd-item').forEach(el => {
            el.classList.toggle('ytd-item-active', el.dataset.etf === id);
        });
        writeRoute();
    });

    const datePicker = document.getElementById('date-picker');
    if (datePicker) {
        datePicker.addEventListener('change', e => {
            const v = e.target.value;
            if (v === 'latest') {
                loadData(currentEtfId);
            } else {
                loadSnapshot(currentEtfId, v);
            }
        });
    }

    loadData(etfSelector.value);
    refreshDatePicker(etfSelector.value);

    // ── 績效排名（performance.json：官方收盤價＋配息再投入）──────────
    const ALL_ETFS = ETF_REGISTRY.map(e => ({ id: e.code, name: e.name }));
    const perfReady = fetch('performance.json', { cache: 'no-cache' })
        .then(r => r.ok ? r.json() : null)
        .catch(() => null);
    const signPct = v => `${v >= 0 ? '+' : ''}${v.toFixed(2)}%`;
    const upDown = v => v >= 0 ? '#ff4d4d' : '#4ade80';

    perfReady.then(perf => {
        const list = document.getElementById('ytd-ranking-list');
        if (!perf) {
            list.textContent = '績效資料暫時讀不到，請稍後重新整理。';
            return;
        }
        // ETF 下拉選單依基金規模（億）由大到小重排，保留目前選取
        const cur = etfSelector.value;
        [...etfSelector.options]
            .sort((a, b) => (perf.aum[b.value] || 0) - (perf.aum[a.value] || 0))
            .forEach(o => etfSelector.appendChild(o));
        etfSelector.value = cur;

        // 跨年後、新年第一個收盤價還沒進來之前，「今年以來」其實是去年全年
        const lastYear = perf.asof.slice(0, 4) !== String(new Date().getFullYear());
        const labelOf = p => p.key === 'ytd' && lastYear ? `${perf.asof.slice(0, 4)} 全年` : p.label;

        // 每檔一個按鈕，建一次；切換期間只改數字、搬位置（重建會丟掉焦點，也沒辦法做移動動畫）
        list.innerHTML = '';
        // 已從 etfs.json 拿掉（清算下市）的 ETF 只剩歷年成績：照樣排名，但沒有持股可點
        const gone = Object.entries(perf.gone || {}).map(([id, name]) => ({ id, name: `${name}（已下市）`, gone: true }));
        const items = [...ALL_ETFS, ...gone].filter(e => perf.r[e.id]).map(e => {
            const el = document.createElement('button');
            el.type = 'button';
            el.className = 'ytd-item';
            el.disabled = !!e.gone;
            el.dataset.etf = e.id;
            el.classList.toggle('ytd-item-active', e.id === etfSelector.value);
            el.innerHTML = `<span class="ytd-rank"></span><span class="ytd-etf-id">${e.id}</span>
                <span class="ytd-etf-name">${esc(e.name)}</span><span class="ytd-value"${e.gone ? ' style="white-space:nowrap"' : ''}></span>`;   // 「（到 6/30）」不要斷行
            el.addEventListener('click', () => {
                // 走 change 事件：載入持股、更新日期下拉、標示選取、同步網址 hash 都在那裡
                etfSelector.value = e.id;
                etfSelector.dispatchEvent(new Event('change'));
            });
            return { id: e.id, el, gone: e.gone };
        });
        const bench = document.createElement('div');
        bench.className = 'ytd-item ytd-bench';
        bench.innerHTML = '<i class="fa-solid fa-chart-line" aria-hidden="true"></i><span class="ytd-etf-name">大盤</span><span class="ytd-value"></span>';

        const move = Object.hasOwn(Element.prototype, 'moveBefore')
            ? el => el.parentNode === list ? list.moveBefore(el, null) : list.append(el)
            : el => list.append(el);
        const toggle = document.getElementById('ytd-toggle');
        let shown = 0;
        const syncToggle = () => {
            const open = !list.classList.contains('ytd-collapsed');
            toggle.ariaExpanded = String(open);
            toggle.textContent = open ? '收合，只看前 5 名' : `展開全部 ${shown} 檔`;
            toggle.hidden = shown <= 5;
        };
        toggle.onclick = () => { list.classList.toggle('ytd-collapsed'); syncToggle(); };

        const seg = document.getElementById('ytd-seg');
        seg.innerHTML = perf.periods.map(p => `<button type="button" data-key="${p.key}">${labelOf(p)}</button>`).join('');

        const show = (key, first) => {
            const p = perf.periods.find(x => x.key === key);
            const market = perf.bench[key];
            seg.querySelectorAll('button').forEach(b => {
                b.classList.toggle('active', b.dataset.key === key);
                b.setAttribute('aria-pressed', b.dataset.key === key);
            });
            const has = items.filter(x => perf.r[x.id][key] != null)
                .sort((a, b) => perf.r[b.id][key] - perf.r[a.id][key]);
            const none = items.filter(x => perf.r[x.id][key] == null);
            const beat = market == null ? 0 : has.filter(x => perf.r[x.id][key] > market).length;
            const update = () => {
                has.forEach(({ id, el }, i) => {
                    const v = perf.r[id][key];
                    const rank = el.querySelector('.ytd-rank');
                    rank.className = `ytd-rank ${i < 3 ? `ytd-rank-badge ytd-rank-${i + 1}` : 'ytd-rank-num'}`;
                    rank.textContent = i + 1;
                    el.classList.toggle('ytd-item-top3', i < 3);
                    const val = el.querySelector('.ytd-value');
                    val.style.color = upDown(v);
                    const cut = perf.cut?.[key]?.[id];       // 下市／停止交易：只算到這天
                    val.textContent = signPct(v) + (perf.ipo[key]?.includes(id) ? '*' : '')
                        + (perf.liq?.[key]?.includes(id) ? '（含清算）'
                            : cut ? `（到 ${+cut.slice(5, 7)}/${+cut.slice(8)}）` : '');
                    el.hidden = false;
                });
                none.forEach(x => { x.el.hidden = true; });
                const order = has.map(x => x.el);
                if (market != null) {
                    const val = bench.querySelector('.ytd-value');
                    val.style.color = upDown(market);
                    val.textContent = signPct(market);
                    order.splice(beat, 0, bench);         // 插在贏過大盤的後面，一眼看出分界
                } else bench.remove();
                [...order, ...none.map(x => x.el)].forEach(move);
            };
            const still = first || matchMedia('(prefers-reduced-motion: reduce)').matches;
            // 只在清單自己的範圍做動畫；瀏覽器不支援就直接換。連按時前一段會被中斷，屬正常，不必報錯
            if (!still && list.startViewTransition) list.startViewTransition(update).ready.catch(() => {});
            else update();
            shown = has.length;
            syncToggle();
            const summary = market == null ? '' : `${has.length} 檔裡 ${beat} 檔贏過大盤`;
            document.getElementById('twii-ytd-display').textContent = summary;
            const missing = none.filter(x => !x.gone).length;      // 下市的在滾動期間本來就沒有，不算
            document.getElementById('ytd-note').textContent =
                `含息報酬（配息再投入），${p.from} 收盤到 ${p.to} 收盤。大盤是含息的加權股價報酬指數，會比新聞講的加權指數漲幅高。`
                + (perf.ipo[key] ? '* 這年才掛牌，從發行價算起。' : '')
                + (perf.liq?.[key] ? '「含清算」是下市後清算分配的金額也算進去了。' : '')
                + (Object.keys(perf.cut?.[key] ?? {}).some(id => !perf.liq?.[key]?.includes(id))
                    ? '「到某月某日」是下市或停止交易，只算到那天。' : '')
                + (missing ? `另有 ${missing} 檔${key === 'ytd' ? '沒有資料' : '那時還沒掛牌'}，不列。` : '');
            if (!first) document.getElementById('ytd-status').textContent = `績效排名改為${labelOf(p)}，${summary}`;
        };
        seg.addEventListener('click', e => {
            const b = e.target.closest('button');
            if (b) show(b.dataset.key);
        });
        show('ytd', true);
    });

    // ── Cross-compare tab ──────────────────────────────────────
    const ETF_LIST = ETF_REGISTRY.map(e => ({ id: e.code, name: e.name }));

    let crossSortAsc = false;
    let crossData = [];
    let crossLoaded = false;
    let globalStockMap = new Map();

    const thCrossCount = document.getElementById('th-cross-etf-count');
    thCrossCount.querySelector('button').addEventListener('click', () => {
        crossSortAsc = !crossSortAsc;
        thCrossCount.setAttribute('aria-sort', crossSortAsc ? 'ascending' : 'descending');
        renderCrossTable(crossData);
        announceSort(thCrossCount);
    });

    const renderCrossTable = (rows) => {
        const crossBody = document.getElementById('cross-body');
        const sorted = rows.toSorted((a, b) =>
            crossSortAsc ? a.etfs.length - b.etfs.length : b.etfs.length - a.etfs.length
        );
        crossBody.replaceChildren();
        sorted.forEach((row, index) => {
            const tr = document.createElement('tr');
            tr.classList.add('row-enter');   // 進場動畫（CSS 只在使用者未要求減少動態時播放）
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

    const loadCrossData = (force = false) => {
        if (crossLoaded && !force) return;
        const crossBody = document.getElementById('cross-body');
        crossBody.innerHTML = '<tr><td colspan="4" style="text-align:center;padding:2rem;">載入中，請稍候...</td></tr>';

        Promise.all(ETF_LIST.map(etf =>
            fetch(`data_${etf.id}.json`, { cache: 'no-cache' })
                .then(r => r.ok ? r.json() : null)
                .then(data => data ? { etf, holdings: data.holdings, meta: data.meta } : null)
                .catch(() => null)   // 單一 ETF 失敗不能拖累整個 Promise.all
        )).then(results => {
            const valid = results.filter(Boolean);

            // Build code → { code, name, etfs[] } map
            globalStockMap.clear();
            valid.forEach(({ etf, holdings }) => {
                holdings.filter(h => h.shares > 0).forEach(h => {
                    if (!globalStockMap.has(h.code)) {
                        globalStockMap.set(h.code, { code: h.code, name: h.name, etfs: [] });
                    }
                    globalStockMap.get(h.code).etfs.push({
                        etfId: etf.id,
                        etfName: etf.name,
                        weight: h.todayWeight,
                        yestWeight: h.yestWeight,
                    });
                });
            });

            crossData = Array.from(globalStockMap.values())
                .filter(s => s.etfs.length >= 2)
                .sort((a, b) => b.etfs.length - a.etfs.length || b.etfs[0].weight - a.etfs[0].weight);

            // Update badge and timestamp
            const crossBadge = document.getElementById('cross-badge');
            const multiCount = crossData.filter(s => s.etfs.length >= 2).length;
            crossBadge.textContent = `共 ${multiCount} 檔重複持有`;

            const dates = valid.map(v => v.meta.lastUpdate).filter(Boolean).sort();
            const elCrossUpdate = document.getElementById('cross-update-time');
            if (elCrossUpdate && dates.length) elCrossUpdate.textContent = `資料更新時間：${dates[dates.length - 1]}`;

            crossLoaded = true;
            renderCrossTable(crossData);
            if (activeTab === 'search') handleSearch();
        });
    };

    // ── Search Tab ──────────────────────────────────────────────
    const searchInput = document.getElementById('stock-search-input');
    const clearBtn = document.getElementById('clear-search-btn');
    const searchStatus = document.getElementById('search-status');
    const searchEmptyState = document.getElementById('search-empty-state');
    const searchTable = document.getElementById('search-table');
    const searchBody = document.getElementById('search-body');
    const searchResultTitle = document.getElementById('search-result-title');

    const renderSearchResults = (stock) => {
        if (!stock) {
            searchEmptyState.style.display = 'block';
            searchTable.style.display = 'none';
            searchResultTitle.textContent = '';
            searchStatus.textContent = '查無相符股票，請重新輸入代號或完整名稱。';
            return;
        }

        searchResultTitle.textContent = `- ${stock.code} ${stock.name}`;
        if (!stock.etfs.length) {                          // 上市櫃股票但沒有主動 ETF 持有，下面仍有投信買賣狀況
            searchEmptyState.style.display = 'block';
            searchTable.style.display = 'none';
            searchStatus.textContent = '目前沒有主動 ETF 持有此股票。';
            return;
        }
        searchEmptyState.style.display = 'none';
        searchTable.style.display = '';
        searchStatus.innerHTML = `找到 <strong style="color:var(--text-primary)">${stock.etfs.length}</strong> 檔 ETF 持有此股票`;

        const sortedEtfs = stock.etfs.toSorted((a, b) => b.weight - a.weight);
        searchBody.replaceChildren();

        sortedEtfs.forEach((etf, index) => {
            const tr = document.createElement('tr');
            tr.classList.add('row-enter');   // 進場動畫（CSS 只在使用者未要求減少動態時播放）
            tr.style.setProperty('--enter-delay', `${Math.min(0.05 + index * 0.015, 0.8)}s`);

            const weightDisplay = (() => {
                const prev = etf.yestWeight, curr = etf.weight;
                if (!curr && curr !== 0) return '-';
                if (prev == null || prev === undefined) return `<span class="weight-pill">${curr}%</span>`;
                if (prev === curr) return `<span class="weight-pill">${curr}%</span>`;
                const diff = curr - prev;
                const color = curr > prev ? '#ff4d4d' : '#4ade80';
                return `<span style="color:#9ca3af;font-size:0.8em;">${prev}%</span> <span style="color:${color};">→</span> <span class="weight-pill">${curr}%</span> <span style="color:${color};font-size:0.8em;">(${diff > 0 ? '+' : ''}${diff.toFixed(2)}%)</span>`;
            })();

            tr.innerHTML = `
                <td data-label="序號"><span style="display:inline-block;width:30px;height:30px;line-height:30px;text-align:center;border-radius:50%;background:#334155;color:#fff;font-weight:bold;">${index + 1}</span></td>
                <td data-label="持有 ETF"><div class="stock-id">${etf.etfId}</div><div class="stock-name">${etf.etfName}</div></td>
                <td data-label="權重佔比" class="align-right">${weightDisplay}</td>
            `;
            searchBody.appendChild(tr);
        });
    };

    // 比對順序：代號完全符合 → 名稱完全符合 → 有 ETF 持有的部分符合 → 全部上市櫃的部分符合（沒有 ETF 持有的也找得到）
    const pickStock = (query, names) => {
        if (globalStockMap.has(query) || names[query]) return query;
        const codes = Object.keys(names);
        return codes.find(c => names[c].toLowerCase() === query)
            ?? [...globalStockMap.values()].find(s => s.code.toLowerCase().includes(query) || s.name.toLowerCase().includes(query))?.code
            ?? codes.find(c => c.startsWith(query) || names[c].toLowerCase().includes(query))
            ?? null;
    };

    const handleSearch = () => {
        if (!searchInput) return;
        const query = searchInput.value.trim().toLowerCase();
        if (!query) {
            clearBtn.style.display = 'none';
            searchEmptyState.style.display = 'block';
            searchTable.style.display = 'none';
            searchResultTitle.textContent = '';
            searchStatus.textContent = '準備就緒，輸入關鍵字開始搜尋。';
            searchStockBtn.hidden = true;
            showFlow(null);
            writeRoute();
            return;
        }
        clearBtn.style.display = 'block';

        if (!crossLoaded) {
            searchStatus.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> 正在載入資料庫，請稍候...';
            return;
        }

        loadStockNames().then(names => {
            if (query !== searchInput.value.trim().toLowerCase()) return;      // 打字中，舊的結果不要蓋掉新的
            const code = pickStock(query, names);
            renderSearchResults(globalStockMap.get(code) ?? (names[code] ? { code, name: names[code], etfs: [] } : null));
            searchStockBtn.hidden = !names[code];
            if (names[code]) {
                searchStockBtn.dataset.stock = code;
                searchStockBtn.textContent = `看 ${code} ${names[code]} 個股頁`;
            }
            showFlow(names[code] ? code : null);
            writeRoute();
        });
    };

    if (searchInput) {
        searchInput.addEventListener('input', handleSearch);
        clearBtn.addEventListener('click', () => {
            searchInput.value = '';
            handleSearch();
            searchInput.focus();
        });
    }

    // ── Common Add/Reduce Tab ──────────────────────────────────
    let commonLoaded = false;
    let commonCurrentDate = 'latest';

    const classifyAction = (curr, prev) => {
        // returns 'add' (新增/加碼), 'reduce' (減碼/出清), or null
        prev = prev ?? 0;
        if (curr > prev) return 'add';        // 加碼 (含新增 prev=0)
        if (curr < prev) return 'reduce';     // 減碼 (含出清 curr=0)
        return null;
    };

    // 剛納入追蹤 / 剛掛牌的第一天：>80% 現有持股前一日為 0，整份持股都會被當成「新增」，
    // 不是真的加碼（與 daily_digest、成本價、record_common_actions 同一判定）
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
            tr.classList.add('row-enter');   // 進場動畫（CSS 只在使用者未要求減少動態時播放）
            tr.style.setProperty('--enter-delay', `${Math.min(0.05 + index * 0.015, 0.8)}s`);
            const tags = row.etfs.map(e => {
                const prev = e.yestWeight, curr = e.todayWeight;
                let weightHtml = '';
                if (curr != null) {
                    if (prev == null || prev === 0) {
                        // 新增
                        weightHtml = `<span class="etf-tag-weight" style="background:rgba(167,139,250,0.2);color:#a78bfa;">+${curr}%</span>`;
                    } else if (prev === curr) {
                        weightHtml = `<span class="etf-tag-weight">${curr}%</span>`;
                    } else {
                        const color = curr > prev ? '#ff4d4d' : '#4ade80';
                        weightHtml = `<span style="color:#9ca3af;font-size:0.78em;">${prev}%</span> <span style="color:${color};font-weight:700;">→</span> <span class="etf-tag-weight" style="color:${color};background:${curr > prev ? 'rgba(239,68,68,0.15)' : 'rgba(74,222,128,0.15)'};">${curr}%</span>`;
                    }
                } else if (prev != null && prev > 0) {
                    // 出清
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

    // side: 'add' | 'reduce' — 加碼與減碼各自獨立一張排行表
    const renderAmountTable = (rows, bodyId, side) => {
        const body = document.getElementById(bodyId);
        if (!body) return;
        body.replaceChildren();
        if (rows.length === 0) {
            body.innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--text-secondary);padding:1.5rem;">今日無${side === 'add' ? '加碼' : '減碼'}金額資料</td></tr>`;
            return;
        }
        const fmt = n => Number(Math.abs(Math.round(n))).toLocaleString('zh-TW');
        rows.forEach((r, index) => {
            const tr = document.createElement('tr');
            tr.classList.add('row-enter');   // 進場動畫（CSS 只在使用者未要求減少動態時播放）
            tr.style.setProperty('--enter-delay', `${Math.min(0.05 + index * 0.012, 0.8)}s`);

            const isAdd = side === 'add';
            const amount = isAdd ? r.addAmount : r.reduceAmount;
            const shares = isAdd ? r.addShares : r.reduceShares;
            const etfs   = isAdd ? r.addEtfs   : r.reduceEtfs;
            const color  = isAdd ? '#ff4d4d' : '#4ade80';
            const sign   = isAdd ? '+' : '-';

            // 序號排名背景：前三名做漸層
            const rankStyles = [
                'background:linear-gradient(135deg,#f59e0b,#d97706);color:#fff;box-shadow:0 2px 8px rgba(245,158,11,0.5);',
                'background:linear-gradient(135deg,#94a3b8,#64748b);color:#fff;',
                'background:linear-gradient(135deg,#cd7c2f,#a16207);color:#fff;',
            ];
            const rankStyle = rankStyles[index] || 'background:#334155;color:#fff;';

            tr.innerHTML = `
                <td data-label="序號"><span style="display:inline-block;width:30px;height:30px;line-height:30px;text-align:center;border-radius:50%;font-weight:bold;${rankStyle}">${index + 1}</span></td>
                <td data-label="股票"><div class="stock-id">${stockBtn(r.code)}</div><div class="stock-name">${r.name}</div></td>
                <td data-label="${isAdd ? '加碼' : '減碼'}金額" class="align-right"><span style="color:${color};font-weight:700;">${sign}$${fmt(amount)}</span></td>
                <td data-label="${isAdd ? '加碼' : '減碼'}股數" class="align-right"><span style="color:${color};font-weight:600;">${sign}${fmt(shares)}</span></td>
                <td data-label="ETF 數" class="align-right">
                    <span class="amount-etf-badge" style="display:inline-block;cursor:pointer;background:rgba(250,204,21,0.18);border:1px solid rgba(250,204,21,0.4);color:#facc15;width:2rem;height:2rem;line-height:1.9rem;text-align:center;border-radius:50%;font-weight:700;transition:transform 0.15s, background 0.15s;" title="點擊查看 ETF 清單">${etfs.length}</span>
                </td>
            `;
            // 點擊 badge → 開 modal 顯示該方向的 ETF 清單與各自明細
            tr.querySelector('.amount-etf-badge').addEventListener('click', e => {
                e.stopPropagation();
                openAmountEtfsModal({
                    code: r.code, name: r.name,
                    etfs: etfs,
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

    const loadCommonActions = (force = false) => {
        if (commonLoaded && !force) return;
        document.getElementById('common-add-body').innerHTML =
            '<tr><td colspan="4" style="text-align:center;padding:2rem;">載入中...</td></tr>';
        document.getElementById('common-reduce-body').innerHTML =
            '<tr><td colspan="4" style="text-align:center;padding:2rem;">載入中...</td></tr>';

        const fetchPromise = commonCurrentDate === 'latest'
            ? Promise.all(ETF_LIST.map(etf =>
                fetch(`data_${etf.id}.json`, { cache: 'no-cache' })
                    .then(r => r.ok ? r.json() : null)
                    .then(data => data ? { etf, holdings: data.holdings, meta: data.meta } : null)
                    .catch(() => null)
              ))
            : fetch(`snapshots/${commonCurrentDate}.json`)
                .then(r => r.ok ? r.json() : null)
                .then(snap => {
                    if (!snap) return [];
                    return ETF_LIST.map(etf => {
                        const block = snap[etf.id];
                        return block ? { etf, holdings: block.holdings, meta: block.meta } : null;
                    });
                })
                .catch(() => []);

        Promise.resolve(fetchPromise).then(results => {
            const valid = results.filter(r => r && !isFirstDay(r.holdings));
            const addMap = new Map();    // code -> {code, name, etfs[]}
            const reduceMap = new Map();
            const amountMap = new Map(); // code -> {code, name, totalAmount, totalShares, etfCount}

            valid.forEach(({ etf, holdings }) => {
                holdings.forEach(h => {
                    const action = classifyAction(h.shares, h.prevShares);
                    if (!action) return;
                    const target = action === 'add' ? addMap : reduceMap;
                    if (!target.has(h.code)) {
                        target.set(h.code, { code: h.code, name: h.name, etfs: [] });
                    }
                    target.get(h.code).etfs.push({
                        etfId: etf.id,
                        etfName: etf.name,
                        yestWeight: h.yestWeight,
                        todayWeight: h.todayWeight,
                    });

                    // 累計金額排行：加碼/減碼分開累計 (含單一 ETF 的變動)
                    if (!amountMap.has(h.code)) {
                        amountMap.set(h.code, {
                            code: h.code, name: h.name,
                            addAmount: 0, addShares: 0, addEtfs: [],
                            reduceAmount: 0, reduceShares: 0, reduceEtfs: [],
                        });
                    }
                    const m = amountMap.get(h.code);
                    const da = h.diffAmount || 0;
                    const ds = h.diffShares || 0;
                    const entry = { etfId: etf.id, etfName: etf.name, diffShares: ds, diffAmount: da };
                    if (action === 'add') {
                        m.addAmount += da;
                        m.addShares += ds;
                        m.addEtfs.push(entry);
                    } else {
                        m.reduceAmount += da;
                        m.reduceShares += ds;
                        m.reduceEtfs.push(entry);
                    }
                });
            });

            const addRows = Array.from(addMap.values())
                .filter(s => s.etfs.length >= 2)
                .sort((a, b) => b.etfs.length - a.etfs.length || a.code.localeCompare(b.code));
            const reduceRows = Array.from(reduceMap.values())
                .filter(s => s.etfs.length >= 2)
                .sort((a, b) => b.etfs.length - a.etfs.length || a.code.localeCompare(b.code));

            renderCommonRows(addRows, 'common-add-body', 'linear-gradient(135deg,#ef4444,#b91c1c)');
            renderCommonRows(reduceRows, 'common-reduce-body', 'linear-gradient(135deg,#22c55e,#15803d)');

            // 累計加碼金額排行（由高到低）
            const addAmountRows = Array.from(amountMap.values())
                .filter(r => r.addAmount > 0)
                .sort((a, b) => b.addAmount - a.addAmount);
            renderAmountTable(addAmountRows, 'common-amount-add-body', 'add');

            // 累計減碼金額排行（絕對值由高到低）
            const reduceAmountRows = Array.from(amountMap.values())
                .filter(r => r.reduceAmount < 0)
                .sort((a, b) => a.reduceAmount - b.reduceAmount);
            renderAmountTable(reduceAmountRows, 'common-amount-reduce-body', 'reduce');

            const badge = document.getElementById('common-badge');
            if (badge) badge.textContent = `加碼 ${addRows.length} 檔 / 減碼 ${reduceRows.length} 檔`;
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
    };

    const commonDatePicker = document.getElementById('common-date-picker');
    if (commonDatePicker) {
        commonDatePicker.addEventListener('change', e => {
            commonCurrentDate = e.target.value;
            loadCommonActions(true);
        });
    }
    refreshCommonDatePicker();

    // ── 三大法人買賣超 tab ─────────────────────────────────────
    // institutional.py 每日產生 institutional/index.json（每日摘要）與 institutional/{日期}.json（單日明細）
    const INST_PARTIES = [['foreign', '外資'], ['trust', '投信'], ['dealer', '自營商']];
    const INST_MAIN_FUT = ['臺股期貨', '小型臺指期貨', '微型臺指期貨'];
    const INST_EQUIV_W = { '臺股期貨': 1, '小型臺指期貨': 0.25, '微型臺指期貨': 0.05 };
    let instIndex = null;
    const instDays = {};            // 日期 → 單日資料（Promise 快取）
    let instDate = null;
    let instParty = 'total', instSort = 'amt', instMkt = 'all', instLimit = 30, instTrendLimit = 30;

    const instEsc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const instCls = v => v > 0 ? 'inst-pos' : v < 0 ? 'inst-neg' : 'inst-zero';
    const instSign = (v, s) => (v > 0 ? '+' : '') + s;
    const instYi = v => (v / 1e8).toLocaleString('zh-TW', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const instNum = v => Math.round(v).toLocaleString('zh-TW');
    const instCell = (v, text, extra = '') => `<td class="align-right ${instCls(v)} ${extra}">${instSign(v, text)}</td>`;
    const instAmt = v => {
        const a = Math.abs(v);
        const s = a >= 1e8 ? (a / 1e8).toFixed(2) + ' 億' : Math.round(a / 1e4).toLocaleString('zh-TW') + ' 萬';
        return (v < 0 ? '-' : v > 0 ? '+' : '') + s;
    };

    const instLoadDay = date => {
        if (!instDays[date]) {
            instDays[date] = fetch(`institutional/${date}.json`, { cache: 'no-cache' })
                .then(r => r.ok ? r.json() : null).catch(() => null);
        }
        return instDays[date];
    };

    const instRenderSummary = day => {
        const body = document.getElementById('inst-summary-body');
        const s = (day && day.summary) || {};
        if (!s.twse && !s.tpex) {
            body.innerHTML = '<tr><td colspan="6" class="inst-empty">該日現貨資料尚未公布</td></tr>';
            return;
        }
        const get = (m, p, k) => ((s[m] || {})[p] || {})[k] || 0;
        body.innerHTML = [...INST_PARTIES, ['total', '三大法人合計']].map(([p, label]) => {
            const a = get('twse', p, 'net'), b = get('tpex', p, 'net');
            const buy = get('twse', p, 'buy') + get('tpex', p, 'buy');
            const sell = get('twse', p, 'sell') + get('tpex', p, 'sell');
            return `<tr class="${p === 'total' ? 'inst-total-row' : ''}">
                <td>${label}</td>
                ${s.twse ? instCell(a, instYi(a)) : '<td class="align-right inst-zero">—</td>'}
                ${s.tpex ? instCell(b, instYi(b)) : '<td class="align-right inst-zero">—</td>'}
                ${instCell(a + b, instYi(a + b), 'inst-strong')}
                <td class="align-right inst-hide-sm">${instYi(buy)}</td>
                <td class="align-right inst-hide-sm">${instYi(sell)}</td>
            </tr>`;
        }).join('');
    };

    const instRenderMargin = day => {
        const body = document.getElementById('inst-margin-body');
        const m = (day && day.margin) || {};
        if (!m.twse && !m.tpex) {
            body.innerHTML = '<tr><td colspan="5" class="inst-empty">該日融資融券資料尚未公布</td></tr>';
            return;
        }
        const val = (mk, k, f) => m[mk] ? m[mk][k][f] : null;
        const both = m.twse && m.tpex;
        const sum = (k, f) => both ? val('twse', k, f) + val('tpex', k, f) : null;
        const na = '<td class="align-right inst-zero">—</td>';
        const plain = v => v == null ? na : `<td class="align-right">${v}</td>`;
        const yiK = v => v == null ? null : instYi(v * 1000);         // 千元 → 億元
        const row = (label, k, fmt) => {
            const tot = sum(k, 'bal'), diff = both ? tot - sum(k, 'prev') : null;
            return `<tr><td>${label}</td>
                ${plain(val('twse', k, 'bal') == null ? null : fmt(val('twse', k, 'bal')))}
                ${plain(val('tpex', k, 'bal') == null ? null : fmt(val('tpex', k, 'bal')))}
                ${tot == null ? na : `<td class="align-right inst-strong">${fmt(tot)}</td>`}
                ${diff == null ? na : instCell(diff, fmt(diff))}
            </tr>`;
        };
        const ratio = mk => {
            const ml = mk === 'all' ? sum('margin_lots', 'bal') : val(mk, 'margin_lots', 'bal');
            const sl = mk === 'all' ? sum('short_lots', 'bal') : val(mk, 'short_lots', 'bal');
            return ml ? (sl / ml * 100).toFixed(2) + '%' : null;
        };
        body.innerHTML =
            row('融資餘額（億元）', 'margin_amt', yiK) +
            row('融資餘額（張）', 'margin_lots', instNum) +
            row('融券餘額（張）', 'short_lots', instNum) +
            `<tr><td>券資比</td>${plain(ratio('twse'))}${plain(ratio('tpex'))}${plain(both ? ratio('all') : null)}${na}</tr>`;
    };

    const instRenderFutures = (day, prev) => {
        const body = document.getElementById('inst-futures-body');
        const fut = (day && day.futures) || null;
        if (!fut) {
            body.innerHTML = '<tr><td colspan="8" class="inst-empty">該日期貨資料尚未公布</td></tr>';
            return;
        }
        const showAll = document.getElementById('inst-fut-all').checked;
        const key = r => r.name + '|' + r.party;
        const prevMap = {};
        ((prev && prev.futures) || []).forEach(r => { prevMap[key(r)] = r; });
        const names = [];
        fut.forEach(r => { if (!names.includes(r.name)) names.push(r.name); });
        const list = showAll ? names : INST_MAIN_FUT.filter(n => names.includes(n));

        // 大台約當（每身份別加權合計）
        const equiv = (rows, party) => {
            let v = 0, has = false;
            rows.forEach(r => { if (r.party === party && INST_EQUIV_W[r.name] != null) { v += r.oi_net * INST_EQUIV_W[r.name]; has = true; } });
            return has ? v : null;
        };
        const fmtEq = v => v.toLocaleString('zh-TW', { maximumFractionDigits: 1 });

        let html = '';
        list.forEach(name => {
            INST_PARTIES.forEach(([p, label], i) => {
                const r = fut.find(x => x.name === name && x.party === p);
                if (!r) return;
                const pr = prevMap[key(r)];
                const diff = pr ? r.oi_net - pr.oi_net : null;
                html += `<tr class="${i === 0 ? 'inst-group-start' : ''}">
                    ${i === 0 ? `<td rowspan="3" class="inst-fut-name">${instEsc(name)}</td>` : ''}
                    <td>${label}</td>
                    ${instCell(r.oi_net, instNum(r.oi_net), 'inst-strong')}
                    ${diff == null ? '<td class="align-right inst-zero">—</td>' : instCell(diff, instNum(diff))}
                    <td class="align-right">${instNum(r.oi_long)}</td>
                    <td class="align-right">${instNum(r.oi_short)}</td>
                    ${instCell(r.trade_net, instNum(r.trade_net), 'inst-hide-sm')}
                    ${instCell(r.oi_net_amt, instYi(r.oi_net_amt * 1000), 'inst-hide-sm')}
                </tr>`;
            });
        });
        INST_PARTIES.forEach(([p, label], i) => {
            const v = equiv(fut, p);
            if (v == null) return;
            const pv = prev && prev.futures ? equiv(prev.futures, p) : null;
            const diff = pv == null ? null : v - pv;
            html += `<tr class="inst-equiv ${i === 0 ? 'inst-group-start' : ''}">
                ${i === 0 ? '<td rowspan="3" class="inst-fut-name">大台約當</td>' : ''}
                <td>${label}</td>
                ${instCell(v, fmtEq(v), 'inst-strong')}
                ${diff == null ? '<td class="align-right inst-zero">—</td>' : instCell(diff, fmtEq(diff))}
                <td class="align-right inst-zero">—</td>
                <td class="align-right inst-zero">—</td>
                <td class="align-right inst-hide-sm inst-zero">—</td>
                <td class="align-right inst-hide-sm inst-zero">—</td>
            </tr>`;
        });
        body.innerHTML = html;
    };

    const instRenderStocks = day => {
        const buyBody = document.getElementById('inst-buy-body');
        const sellBody = document.getElementById('inst-sell-body');
        const badge = document.getElementById('inst-stock-badge');
        const more = document.getElementById('inst-more');
        const st = day && day.stocks;
        if (!st || !st.rows) {
            const msg = '<tr><td colspan="8" class="inst-empty">該日個股資料尚未公布</td></tr>';
            buyBody.innerHTML = msg; sellBody.innerHTML = msg;
            if (badge) badge.textContent = '';
            more.style.display = 'none';
            return;
        }
        const noEtf = document.getElementById('inst-no-etf').checked;
        const q = document.getElementById('inst-stock-search').value.trim().toLowerCase();
        const rows = [];
        st.rows.forEach(([code, name, mkt, close, f, t, d]) => {
            if (instMkt !== 'all' && String(mkt) !== instMkt) return;
            if (noEtf && code.startsWith('00')) return;
            if (q && !code.toLowerCase().includes(q) && !name.toLowerCase().includes(q)) return;
            const sh = instParty === 'total' ? f + t + d : instParty === 'foreign' ? f : instParty === 'trust' ? t : d;
            if (!sh) return;
            rows.push({ code, name, mkt, close, f, t, d, sh, amt: sh * close });
        });
        const k = instSort === 'amt' ? 'amt' : 'sh';
        const buys = rows.filter(r => r.sh > 0).sort((a, b) => b[k] - a[k]);
        const sells = rows.filter(r => r.sh < 0).sort((a, b) => a[k] - b[k]);
        const lots = v => instNum(v / 1000);
        const tr = (r, i) => `<tr>
            <td class="inst-rank">${i + 1}</td>
            <td>${stockBtn(r.code, 'trust-code')} ${instEsc(r.name)}${r.mkt === 1 ? ' <span class="inst-tag">櫃</span>' : ''}</td>
            <td class="align-right">${r.close.toLocaleString('zh-TW')}</td>
            ${instCell(r.sh, lots(r.sh), 'inst-strong')}
            ${instCell(r.amt, instAmt(r.amt).replace(/^[+-]/, ''), 'inst-strong')}
            ${instCell(r.f, lots(r.f), 'inst-hide-sm')}
            ${instCell(r.t, lots(r.t), 'inst-hide-sm')}
            ${instCell(r.d, lots(r.d), 'inst-hide-sm')}
        </tr>`;
        const empty = '<tr><td colspan="8" class="inst-empty">無符合的個股</td></tr>';
        buyBody.innerHTML = buys.slice(0, instLimit).map(tr).join('') || empty;
        sellBody.innerHTML = sells.slice(0, instLimit).map(tr).join('') || empty;
        if (badge) badge.textContent = `買超 ${buys.length} 檔／賣超 ${sells.length} 檔`;
        more.style.display = (buys.length > instLimit || sells.length > instLimit) ? '' : 'none';
    };

    const instRenderTrend = () => {
        const body = document.getElementById('inst-trend-body');
        const badge = document.getElementById('inst-trend-badge');
        const items = instIndex || [];
        if (badge) badge.textContent = `共 ${items.length} 天`;
        const dash = '<td class="align-right inst-zero">—</td>';
        const shown = Math.max(instTrendLimit, items.findIndex(it => it.date === instDate) + 1);   // 選到的日期一定要在表內
        body.innerHTML = items.slice(0, shown).map(it => {
            const sp = it.spot, fu = it.futures;
            const spotCells = sp
                ? ['foreign', 'trust', 'dealer', 'total'].map(p => instCell(sp[p], instYi(sp[p]), p === 'total' ? 'inst-strong' : '')).join('')
                : dash.repeat(4);
            const futCells = fu
                ? INST_PARTIES.map(([p]) => instCell(fu[p].tx, instNum(fu[p].tx))).join('') +
                  instCell(fu.foreign.tx_equiv, fu.foreign.tx_equiv.toLocaleString('zh-TW', { maximumFractionDigits: 1 }), 'inst-strong')
                : dash.repeat(4);
            const mg = it.margin;
            const mgCells = mg
                ? `<td class="align-right">${instYi(mg.margin_amt.bal * 1000)}</td>` +
                  instCell(mg.margin_amt.bal - mg.margin_amt.prev, instYi((mg.margin_amt.bal - mg.margin_amt.prev) * 1000)) +
                  `<td class="align-right">${instNum(mg.short_lots.bal)}</td>` +
                  instCell(mg.short_lots.bal - mg.short_lots.prev, instNum(mg.short_lots.bal - mg.short_lots.prev))
                : dash.repeat(4);
            return `<tr class="inst-trend-row ${it.date === instDate ? 'inst-selected' : ''}" data-date="${it.date}">
                <td class="inst-date">${it.date.slice(5)}${it.complete ? '' : ' <span class="inst-tag">未齊</span>'}</td>
                ${spotCells}${futCells}${mgCells}
            </tr>`;
        }).join('') || '<tr><td colspan="13" class="inst-empty">尚無資料</td></tr>';
        const tMore = document.getElementById('inst-trend-more');
        if (tMore) tMore.style.display = items.length > shown ? '' : 'none';
    };

    const instRenderDay = async () => {
        if (!instDate) return;
        const idx = (instIndex || []).findIndex(it => it.date === instDate);
        const prevDate = idx >= 0 && instIndex[idx + 1] ? instIndex[idx + 1].date : null;
        const [day, prev] = await Promise.all([instLoadDay(instDate), prevDate ? instLoadDay(prevDate) : null]);
        if (!day) return;
        const upd = document.getElementById('inst-update-time');
        if (upd) upd.textContent = `資料日期 ${day.date}（更新於 ${day.updated || '—'}）`;
        instRenderSummary(day);
        instRenderMargin(day);
        instRenderFutures(day, prev);
        instRenderStocks(day);
        instRenderTrend();
    };

    const loadInst = (force = false) => {
        if (instIndex && !force) { instRenderDay(); return; }
        fetch('institutional/index.json', { cache: 'no-cache' })
            .then(r => r.ok ? r.json() : [])
            .then(items => {
                instIndex = items || [];
                const badge = document.getElementById('inst-badge');
                if (!instIndex.length) {
                    if (badge) badge.textContent = '無資料';
                    document.getElementById('inst-update-time').textContent = '目前尚無資料，收盤後會自動產生。';
                    return;
                }
                if (badge) badge.textContent = `共 ${instIndex.length} 天`;
                // 重新抓 index 時，最新一天的明細可能剛補齊：丟掉它的快取
                delete instDays[instIndex[0].date];
                if (!instDate || !instIndex.some(it => it.date === instDate)) instDate = instIndex[0].date;
                const picker = document.getElementById('inst-date-picker');
                picker.innerHTML = instIndex.map(it => `<option value="${it.date}">${it.date}</option>`).join('');
                picker.value = instDate;
                instRenderDay();
            })
            .catch(() => {
                const upd = document.getElementById('inst-update-time');
                if (upd) upd.textContent = '載入失敗，請稍後再試。';
            });
    };

    const instSetDate = date => {
        instDate = date;
        instLimit = 30;
        const picker = document.getElementById('inst-date-picker');
        if (picker) picker.value = date;
        instRenderDay();
    };
    document.getElementById('inst-date-picker')?.addEventListener('change', e => instSetDate(e.target.value));
    document.getElementById('inst-trend-body')?.addEventListener('click', e => {
        const row = e.target.closest('tr[data-date]');
        if (!row) return;
        instSetDate(row.dataset.date);
        document.getElementById('tab-inst').scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    const instSeg = (id, attr, set) => {
        const seg = document.getElementById(id);
        if (!seg) return;
        seg.addEventListener('click', e => {
            const b = e.target.closest('button');
            if (!b) return;
            seg.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
            set(b.dataset[attr]);
            instLimit = 30;
            instLoadDay(instDate).then(instRenderStocks);
        });
    };
    instSeg('inst-party-seg', 'party', v => { instParty = v; });
    instSeg('inst-sort-seg', 'sort', v => { instSort = v; });
    instSeg('inst-mkt-seg', 'mkt', v => { instMkt = v; });
    const instRerenderStocks = () => { if (instDate) instLoadDay(instDate).then(instRenderStocks); };
    document.getElementById('inst-no-etf')?.addEventListener('change', () => { instLimit = 30; instRerenderStocks(); });
    document.getElementById('inst-stock-search')?.addEventListener('input', () => { instLimit = 30; instRerenderStocks(); });
    document.getElementById('inst-more')?.addEventListener('click', () => { instLimit += 30; instRerenderStocks(); });
    document.getElementById('inst-fut-all')?.addEventListener('change', instRenderDay);
    document.getElementById('inst-trend-more')?.addEventListener('click', () => { instTrendLimit += 60; instRenderTrend(); });

    // ── 投信持股比例排行（trust_holding_rank.py 產生 trust_holding.json）────
    let trustData = null;
    let trustSort = 'ratio', trustDir = -1;          // -1 遞減、1 遞增
    let trustFilter = 'all', trustCap = 0, trustMkt = 'all', trustLimit = 50;
    const TRUST_FILTERS = {
        all:     () => true,
        active:  r => r.nonPassive >= 8,
        selling: r => r.nonPassive >= 8 && r.chg20 < -1,
    };
    const trustMd = d => d.slice(5).replace('-', '/');
    const trustSigned = (v, unit) => v == null ? '<td class="align-right inst-zero">—</td>'
        : `<td class="align-right ${instCls(v)}">${instSign(v, v.toFixed(1))}${unit}</td>`;

    const trustRenderRank = () => {
        if (!trustData) return;
        const q = document.getElementById('trust-search').value.trim().toLowerCase();
        const rows = trustData.rows.filter(r => TRUST_FILTERS[trustFilter](r)
            && r.cap >= trustCap && (trustMkt === 'all' || r.mkt === Number(trustMkt))
            && (!q || r.code.includes(q) || r.name.toLowerCase().includes(q)));
        rows.sort((a, b) => {
            const x = a[trustSort], y = b[trustSort];
            if (x == null || y == null) return (x == null) - (y == null);   // 沒資料的排最後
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
    };

    const trustRenderStudy = () => {
        const verdict = ([b, t]) => Math.abs(t) < 2 ? '看不出差異'
            : `<strong class="${b < 0 ? 'inst-neg' : 'inst-pos'}">${b < 0 ? '多' : '少'}跌 ${Math.abs(b).toFixed(1)}%</strong>`;
        const med = x => x ? `<td class="align-right ${instCls(x[2])}">${instSign(x[2], x[2].toFixed(1))}%</td>`
            : '<td class="align-right inst-zero">—</td>';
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

    const loadTrust = () => {
        fetch('trust_holding.json', { cache: 'no-cache' })
            .then(r => r.ok ? r.json() : Promise.reject(new Error(r.status)))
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
    };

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
    document.getElementById('trust-more')?.addEventListener('click', () => { trustLimit += 100; trustRenderRank(); });
    document.querySelector('#trust-table thead')?.addEventListener('click', e => {
        const th = e.target.closest('th[data-sort]');
        if (!th) return;
        const key = th.dataset.sort;
        if (key === trustSort) trustDir = -trustDir;
        else { trustSort = key; trustDir = (key === 'chg20' || key === 'sincePeak') ? 1 : -1; }   // 增減／跌幅：最差的先看
        trustRenderRank();
    });

    // ── 庫藏股（buyback.py 產生 buyback.json、buyback_history.json）──────────
    const BB_PURPOSE = { 1: '給員工', 2: '股權轉換', 3: '註銷' };
    const BB_CONDS = [
        ['big',   '預定佔股本 ≥1%',    r => r.pctPlan >= 1],
        ['range', '現價在區間內',      r => r.pos >= 0 && r.pos <= 1],
        ['keep',  '過去執行率 ≥80%',   r => r.histRate >= 80],
        ['etf',   '主動 ETF 有持有',   r => r.etfs > 0],
        ['etfUp', 'ETF 近 20 日加碼',  r => r.etfNet > 0],
        ['trust', '投信近 20 日加碼',  r => r.trustChg > 0],
        ['long',  '還剩 14 天以上',    r => r.left >= 14],
    ];
    const bbDays = (a, b) => Math.round((Date.parse(b) - Date.parse(a)) / 864e5);
    const bbLots = v => instNum(v / 1000);
    const bbRows = d => d.rows.map(a => Object.fromEntries(d.cols.map((k, i) => [k, a[i]])));
    const bbMatch = (r, q) => !q || r.code.startsWith(q) || r.name.toLowerCase().includes(q);
    let bbData = null, bbHist = null, bbLimit = 30, bbHistLimit = 50;
    let bbPurpose = 0, bbMkt = 'all', bbSort = 'cost', bbDir = -1;

    document.getElementById('bb-conds')?.insertAdjacentHTML('beforeend', BB_CONDS.map(([id, label]) =>
        `<label class="inst-check"><input type="checkbox" value="${id}"> ${label} <span class="bb-count" data-cond="${id}"></span></label>`).join(''));

    // 一案一個 <tr>，只建一次；篩選、排序時搬動同一批元素，焦點不會跑掉
    const bbRowEl = r => {
        const tr = document.createElement('tr');
        const posText = r.pos == null ? '' : r.pos > 1 ? '超出上限' : r.pos < 0 ? '低於下限' : '';
        const dot = r.pos == null ? '' : `<i style="left:${Math.min(Math.max(r.pos, 0), 1) * 100}%"></i>`;
        const tag = `<span class="inst-tag ${r.purpose === 3 ? 'bb-cancel' : ''}">${BB_PURPOSE[r.purpose] ?? '其他'}</span>`;
        tr.innerHTML = `
            <td>${stockBtn(r.code, 'trust-code')}<span class="bb-name">${instEsc(r.name)}</span>${r.mkt ? '<span class="inst-tag">櫃</span>' : ''}${tag}</td>
            <td class="align-right inst-strong">${r.pctPlan == null ? '—' : r.pctPlan.toFixed(2) + '%'}<small>${bbLots(r.shares)} 張</small></td>
            <td class="align-right inst-hide-sm">${r.cost == null ? '—' : r.cost.toFixed(1)}</td>
            <td class="align-right"><span class="bb-price">${r.close ?? '—'}${posText ? `<em>${posText}</em>` : ''}</span><span class="bb-range" aria-hidden="true">${dot}</span><small>${r.lo}～${r.hi}</small></td>
            ${r.since == null ? '<td class="align-right inst-zero">—</td>' : instCell(r.since, r.since.toFixed(1) + '%')}
            <td class="align-right">${r.left} 天<small>${r.wait > 0 ? `${trustMd(r.start)} 起` : `到 ${trustMd(r.end)}`}</small></td>
            <td class="align-right inst-hide-sm">${r.bought == null ? '<span class="inst-zero">未申報</span>'
                : `${r.bought.toFixed(0)}%<small>${trustMd(r.progress.date)} 申報</small>`}</td>
            <td class="align-right inst-hide-sm">${r.histRate == null ? '<span class="inst-zero">第一次</span>' : `${r.histRate}%<small>(${r.histN} 次)</small>`}</td>
            <td class="align-right inst-hide-sm">${r.etfs ? `<button type="button" class="trust-code" data-etf="${r.code}" title="看是哪幾檔主動 ETF 持有">${r.etfs} 檔</button>` : '<span class="inst-zero">—</span>'}${
                r.etfNet ? `<small class="${instCls(r.etfNet)}">${instSign(r.etfNet, instNum(r.etfNet))} 張</small>` : ''}</td>`;
        return tr;
    };

    const bbRender = () => {
        if (!bbData) return;
        const q = document.getElementById('bb-search').value.trim().toLowerCase();
        const on = [...document.querySelectorAll('#bb-conds input:checked')].map(x => x.value);
        const base = bbData.list.filter(r => (!bbPurpose || r.purpose === bbPurpose)
            && (bbMkt === 'all' || r.mkt === Number(bbMkt)) && bbMatch(r, q));
        const pass = (r, ids) => BB_CONDS.every(([id, , f]) => !ids.includes(id) || f(r));
        const rows = base.filter(r => pass(r, on)).sort((a, b) => {
            const x = a[bbSort], y = b[bbSort];
            if (x == null || y == null) return (x == null) - (y == null) || a.code.localeCompare(b.code);
            return (x - y) * bbDir || a.code.localeCompare(b.code);
        });
        // 每個條件旁邊的數字：再勾（或已勾）它會剩幾檔
        document.querySelectorAll('#bb-conds [data-cond]').forEach(s => {
            s.textContent = base.filter(r => pass(r, [...on, s.dataset.cond])).length;
        });
        const body = document.getElementById('bb-body');
        body.replaceChildren(...rows.slice(0, bbLimit).map(r => r.el));
        document.getElementById('bb-more').hidden = rows.length <= bbLimit;
        if (!rows.length) body.innerHTML = '<tr><td colspan="9" class="inst-empty">沒有符合條件的股票</td></tr>';
        document.getElementById('bb-badge').textContent = `${rows.length} / ${bbData.list.length} 案`;
        document.querySelectorAll('#bb-table th[data-sort]').forEach(th => {
            if (th.dataset.sort === bbSort) th.setAttribute('aria-sort', bbDir < 0 ? 'descending' : 'ascending');
            else th.removeAttribute('aria-sort');
        });
    };

    const bbRenderHist = () => {
        if (!bbHist) return;
        const q = document.getElementById('bb-hist-search').value.trim().toLowerCase();
        const y = document.getElementById('bb-hist-year').value;
        // 沒搜尋時不列執行中的（上面那張表就是）；查某一家公司時才列出全部
        const rows = bbHist.filter(r => (q || r.done || r.end < bbData.date) && (!y || r.board.startsWith(y)) && bbMatch(r, q));
        document.getElementById('bb-hist-badge').textContent = `${instNum(rows.length)} 案`;
        document.getElementById('bb-hist-body').innerHTML = rows.slice(0, bbHistLimit).map(r => {
            const rate = r.done ? r.bought / r.shares * 100 : null;
            const state = r.end >= bbData.date ? '執行中' : '未申報結果';
            return `<tr>
                <td class="inst-date">${r.board.replaceAll('-', '/')}</td>
                <td>${stockBtn(r.code, 'trust-code')}<span class="bb-name">${instEsc(r.name)}</span><span class="inst-tag ${r.purpose === 3 ? 'bb-cancel' : ''}">${BB_PURPOSE[r.purpose] ?? '其他'}</span></td>
                <td class="align-right inst-hide-sm">${bbLots(r.shares)}</td>
                ${r.done ? `<td class="align-right inst-hide-sm">${bbLots(r.bought)}</td>
                <td class="align-right ${rate >= 80 ? 'inst-strong' : rate < 50 ? 'inst-zero' : ''}">${rate.toFixed(0)}%</td>
                <td class="align-right">${r.avg ? r.avg.toLocaleString('zh-TW') : '—'}</td>`
                : `<td class="align-right inst-zero inst-hide-sm">—</td><td class="align-right inst-zero">${state}</td><td class="align-right inst-zero">—</td>`}
                <td class="align-right inst-hide-sm">${r.lo}～${r.hi}</td>
                <td class="align-right inst-hide-sm">${r.done ? (r.amount / 1e8).toFixed(2) : '—'}</td>
                <td class="align-right">${r.done && r.pctCap != null ? r.pctCap.toFixed(2) + '%' : '—'}</td>
            </tr>`;
        }).join('') || '<tr><td colspan="9" class="inst-empty">沒有符合的紀錄</td></tr>';
        document.getElementById('bb-hist-more').hidden = rows.length <= bbHistLimit;
        // 只剩一家公司時，給一行總結
        const done = rows.filter(r => r.done);
        const one = q && new Set(rows.map(r => r.code)).size === 1;
        document.getElementById('bb-hist-summary').textContent = !one ? '' :
            `${rows[0].code} ${rows[0].name}：${y ? `${y} 年` : '歷來'} ${rows.length} 案`
            + (done.length ? `，已結案 ${done.length} 案平均執行率 ${(done.reduce((s, r) => s + Math.min(r.bought / r.shares, 1), 0) / done.length * 100).toFixed(0)}%`
                + `，合計買回 ${(done.reduce((s, r) => s + r.amount, 0) / 1e8).toFixed(1)} 億元`
                + `（其中註銷案 ${done.filter(r => r.purpose === 3).length} 案）` : '');
    };

    const bbRenderStudy = s => {
        document.getElementById('bb-study-card').hidden = !s;
        if (!s) return;
        // 同時看了 30 個左右的數字，|t| 要到 3 才上色；其餘當成看不出差異
        const cell = c => !c || c[0] == null ? '<td class="align-right inst-zero">—</td>'
            : `<td class="align-right ${Math.abs(c[1]) >= 3 ? instCls(c[0]) + ' inst-strong' : 'inst-zero'}" title="t 值 ${c[1]}">${instSign(c[0], c[0].toFixed(1))}%</td>`;
        const all = s.rows[0];
        document.getElementById('bb-study').innerHTML = `
            <p class="bb-lead">單獨當買進訊號<strong>沒有用</strong>：公告隔天平均比同類股票多漲 ${all[2][0].toFixed(1)}%，但公告多在收盤後，隔天收盤才買的話，之後 20 個交易日只多 ${all[4][0].toFixed(1)}%，不夠付來回約 0.6% 的交易成本。期滿後 5 天平均少 ${Math.abs(s.expiry[3][0]).toFixed(1)}%，持有中的可以留意期滿日。</p>
            <div class="table-container" role="region" aria-label="庫藏股選股檢驗" tabindex="0"><table class="inst-table bb-table">
                <thead>
                    <tr><th rowspan="2" scope="col">條件</th><th rowspan="2" scope="col" class="align-right inst-hide-sm">案數</th><th rowspan="2" scope="col" class="align-right">公告隔日</th><th colspan="3" scope="colgroup" class="inst-group">隔日收盤買進後</th></tr>
                    <tr><th scope="col" class="align-right">5 日</th><th scope="col" class="align-right">20 日</th><th scope="col" class="align-right">60 日</th></tr>
                </thead>
                <tbody>${[...s.rows, s.expiry].map(([name, n, ...c]) => `<tr><td class="bb-wrap">${instEsc(name)}</td><td class="align-right inst-hide-sm">${instNum(n)}</td>${c.map(cell).join('')}</tr>`).join('')}</tbody>
            </table></div>
            <p class="inst-note">${s.from.replace('-', '/')}～${s.to.replaceAll('-', '/')}，近 20 日平均成交值 1 千萬以上的股票。數字是贏過「同一天、前 60 日漲跌與成交值相近的股票」多少（未扣交易成本）；灰字＝統計上看不出差異。「買回期滿後」從期滿日收盤起算。已下市的公司查不到，結果會略偏樂觀。</p>`;
    };

    const loadBuyback = () => {
        const json = r => r.ok ? r.json() : Promise.reject(new Error(r.status));
        fetch('buyback.json', { cache: 'no-cache' }).then(json).then(d => {
            const list = bbRows(d).map(r => {
                r.pos = r.close == null || r.hi <= r.lo ? null : (r.close - r.lo) / (r.hi - r.lo);
                r.left = bbDays(d.date, r.end);
                r.wait = bbDays(d.date, r.start);
                r.bought = r.progress ? r.progress.bought / r.shares * 100 : null;
                r.el = bbRowEl(r);
                return r;
            });
            bbData = { ...d, list };
            const age = bbDays(d.date, new Date().toISOString().slice(0, 10));
            document.getElementById('bb-update-time').textContent =
                `${d.date} 查詢公開資訊觀測站，股價 ${d.priceDate}` + (age > 5 ? `　⚠ 已 ${age} 天沒有更新` : '');
            bbRender();
            bbRenderStudy(d.study);
            return bbHist ? null : fetch('buyback_history.json', { cache: 'no-cache' }).then(json).then(h => {
                bbHist = bbRows(h).reverse();                       // 新的在前
                const years = [...new Set(bbHist.map(r => r.board.slice(0, 4)))];
                document.getElementById('bb-hist-year').insertAdjacentHTML('beforeend', years.map(v => `<option>${v}</option>`).join(''));
                bbRenderHist();
            }).catch(() => { document.getElementById('bb-hist-badge').textContent = '載入失敗'; });
        }).catch(() => {
            document.getElementById('bb-badge').textContent = '無資料';
            document.getElementById('bb-update-time').textContent = '載入失敗，請稍後再試。';
        });
    };

    const bbReset = () => { bbLimit = 30; bbRender(); };
    const bbSeg = (id, set) => document.getElementById(id)?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        b.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
        set(b.dataset.v);
        bbReset();
    });
    bbSeg('bb-purpose-seg', v => { bbPurpose = Number(v); });
    bbSeg('bb-mkt-seg', v => { bbMkt = v; });
    document.getElementById('bb-search')?.addEventListener('input', bbReset);
    document.getElementById('bb-conds')?.addEventListener('change', bbReset);
    document.getElementById('bb-more')?.addEventListener('click', () => { bbLimit += 100; bbRender(); });
    document.querySelector('#bb-table thead')?.addEventListener('click', e => {
        const th = e.target.closest('th[data-sort]');
        if (!th) return;
        const key = th.dataset.sort;
        if (key === bbSort) bbDir = -bbDir;
        else { bbSort = key; bbDir = (key === 'left' || key === 'pos') ? 1 : -1; }   // 快期滿的、靠近下限的先看
        bbRender();
    });
    const bbHistReset = () => { bbHistLimit = 50; bbRenderHist(); };
    document.getElementById('bb-hist-search')?.addEventListener('input', bbHistReset);
    document.getElementById('bb-hist-year')?.addEventListener('change', bbHistReset);
    document.getElementById('bb-hist-more')?.addEventListener('click', () => { bbHistLimit += 100; bbRenderHist(); });
    document.getElementById('bb-body')?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (b?.dataset.etf) {
            document.getElementById('stock-search-input').value = b.dataset.etf;
            selectTab(document.getElementById('tabbtn-search'));
        }
    });

    // ── 大量持股申報（bigholder_export.py 產生 bigholder.json）────────────────
    const BH_MKT = [null, '櫃', '興', '公'];
    const BH_KIND = { new: '初次超過 5%', exit: '全數出清', same: '股數不變', na: '未寫前次' };
    const BH_SEG = { all: () => true, new: r => r.kind === 'new', up: r => r.kind === 'up', down: r => r.kind === 'down' || r.kind === 'exit' };
    const bhYear = String(new Date().getFullYear());
    const bhMd = d => d.startsWith(bhYear) ? trustMd(d) : d.replaceAll('-', '/');
    const bhPct = v => v == null ? '—' : `${v.toFixed(2)}%`;
    const bhMoney = v => v >= 1e8 ? `${(v / 1e8).toFixed(2)} 億` : `${instNum(v / 1e4)} 萬`;
    const bhUrl = src => {
        const [co, day, key] = src.split('|');
        return `https://mopsov.twse.com.tw/mops/web/ajax_t59sb21?ST=1&firstin=true&co_id=${co}&TYPEK=all&DATE1=${day}&SKEY=${key}&step=2`;
    };
    // 資金：申報書填的是累計時（add 有值）另外寫這次增加多少；每股一律是這次買進的均價，對不上當期股價的沒有
    const bhFunds = r => `${r.add ? '累計 ' : ''}${bhMoney(r.funds)}`;
    const bhUnit = r => r.unit ? `這次${r.add ? ` +${bhMoney(r.add)}，` : ''}≈每股 ${r.unit.toLocaleString('zh-TW')} 元` : '';
    let bhData = null, bhSeg = 'all', bhLimit = 50;

    const bhWho = (r, q) => {
        if (!r.who.length) return '<span class="inst-zero">請看原文</span>';
        if (r.who.length === 1) return `<span class="bh-who">${instEsc(r.who[0][0])}</span>`;
        // 共同取得人：收合起來；搜尋到其中某一位時自動展開，看得到他個人的股數
        const hit = q && r.who.some(w => w[0].toLowerCase().includes(q));
        return `<details class="bh-who"${hit ? ' open' : ''}><summary>${instEsc(r.who[0][0])} 等 ${r.who.length} 人</summary><ul>${r.who.map(([n, sh, p, diff]) =>
            `<li>${instEsc(n)}${sh == null ? '' : `<small>${bbLots(sh)} 張${p == null ? '' : `・${bhPct(p)}`}${
                diff ? `・<span class="${instCls(diff)}">${instSign(diff, bbLots(diff))}</span>` : ''}</small>`}</li>`).join('')}</ul></details>`;
    };

    const bhRowHtml = (r, q) => {
        const trade = !r.to ? '' : r.from === r.to ? bhMd(r.to) : `${bhMd(r.from)}～${bhMd(r.to)}`;
        const how = [r.method, trade && `交易 ${trade}`].filter(Boolean).join('・');
        const funds = r.funds >= 1e4 ? `${bhFunds(r)}<small>${bhUnit(r)}</small>` : '<span class="inst-zero">—</span>';
        const change = r.kind === 'raw' ? '<span class="inst-zero">無法解析</span>'
            : r.diff && r.kind !== 'exit' ? `<span class="${instCls(r.diff)}">${instSign(r.diff, bbLots(r.diff))}</span>`
            : r.kind === 'up' || r.kind === 'down' ? `<span class="${r.kind === 'up' ? 'inst-pos' : 'inst-neg'}">${r.kind === 'up' ? '增加' : '減少'}</span>`
            : `<span class="bh-label ${{ new: 'inst-pos', exit: 'inst-neg' }[r.kind] ?? 'inst-zero'}">${BH_KIND[r.kind]}</span>`;
        return `<tr>
            <td class="inst-date">${trustMd(r.date)}${r.date.startsWith(bhYear) ? '' : `<small>${r.date.slice(0, 4)}</small>`}<small><a href="${bhUrl(r.src)}" target="_blank" rel="noopener" aria-label="${r.code} ${instEsc(r.name)} ${r.date} 申報原文">原文</a></small></td>
            <td>${stockBtn(r.code, 'trust-code')}<span class="bb-name">${instEsc(r.name)}</span>${
                BH_MKT[r.mkt] ? `<span class="inst-tag">${BH_MKT[r.mkt]}</span>` : ''}${r.fix ? '<span class="inst-tag">更正</span>' : ''}</td>
            <td class="bh-holder">${bhWho(r, q)}${how ? `<small>${instEsc(how)}</small>` : ''}${
                r.funds >= 1e4 ? `<small class="bh-only-sm">資金 ${bhFunds(r)}${r.unit ? `（${bhUnit(r)}）` : ''}</small>` : ''}${
                r.control ? `<small class="bh-control"><i class="fa-solid fa-chess-king" aria-hidden="true"></i> 經營權訊號：${instEsc(r.control)}</small>` : ''}</td>
            <td class="align-right">${change}${r.shares ? `<small title="${r.shares.toLocaleString('zh-TW')} 股">共 ${bbLots(r.shares)}</small>` : ''}</td>
            <td class="align-right inst-strong">${bhPct(r.pct)}${r.prevPct ? `<small>前次 ${bhPct(r.prevPct)}</small>` : ''}</td>
            <td class="align-right inst-hide-sm">${funds}</td>
        </tr>`;
    };

    const bhRender = () => {
        if (!bhData) return;
        const q = document.getElementById('bh-search').value.trim().toLowerCase();
        const ctl = document.getElementById('bh-control').checked;
        const rows = bhData.filter(r => BH_SEG[bhSeg](r) && (!ctl || r.control)
            && (bbMatch(r, q) || r.who.some(w => w[0].toLowerCase().includes(q))));
        document.getElementById('bh-badge').textContent = `${instNum(rows.length)} 筆`;
        document.getElementById('bh-body').innerHTML = rows.slice(0, bhLimit).map(r => bhRowHtml(r, q)).join('')
            || '<tr><td colspan="6" class="inst-empty">沒有符合的申報</td></tr>';
        document.getElementById('bh-more').hidden = rows.length <= bhLimit;
    };

    const loadBigholder = () => {
        fetch('bigholder.json', { cache: 'no-cache' }).then(r => r.ok ? r.json() : Promise.reject(new Error(r.status))).then(d => {
            bhData = bbRows(d);
            const age = bbDays(d.date, new Date().toISOString().slice(0, 10));
            document.getElementById('bh-update-time').textContent =
                `已查到 ${d.date} 的公告` + (age > 4 ? `　⚠ 已 ${age} 天沒有更新` : '');
            bhRender();
        }).catch(() => {
            document.getElementById('bh-badge').textContent = '無資料';
            document.getElementById('bh-update-time').textContent = '載入失敗，請稍後再試。';
        });
    };

    const bhReset = () => { bhLimit = 50; bhRender(); };
    document.getElementById('bh-seg')?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        b.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
        bhSeg = b.dataset.v;
        bhReset();
    });
    document.getElementById('bh-search')?.addEventListener('input', bhReset);
    document.getElementById('bh-control')?.addEventListener('change', bhReset);
    document.getElementById('bh-more')?.addEventListener('click', () => { bhLimit += 100; bhRender(); });

    // ── 主力買賣超占比（chip_export.py 產生 chip.json）─────────────────
    // 排名與摘要都在匯出端算好了，這裡只負責畫；名稱旁的標籤借用選股的 screener.json（讀不到就不標）。
    let mfData = null, mfTags = {}, mfView = '1';
    const MF_TAGS = [['bb', '庫藏股'], ['etfUp', 'ETF加碼'], ['trUp', '投信買'], ['disp', '處置']];
    const mfTagMap = d => {
        const at = MF_TAGS.map(([id, label]) => [d.conds.findIndex(c => c.id === id), label]).filter(([i]) => i >= 0);
        // q 的第 i 個字元＝第 i 個條件的級數，大於 0＝至少過第一級門檻
        return Object.fromEntries(bbRows(d).map(r => [r.code, at.filter(([i]) => r.q.charCodeAt(i) - 35 > 0).map(a => a[1])]));
    };
    const mfStock = (code, name) => `<td>${stockBtn(code, 'trust-code')}<span class="bb-name">${instEsc(name)}</span>${
        (mfTags[code] ?? []).map(t => `<span class="inst-tag">${t}</span>`).join('')}</td>`;
    const mfPct = (v, digits = 2) => v == null ? '—' : v.toFixed(digits) + '%';
    const mfChg = (v, extra = '') => v == null ? `<td class="align-right inst-zero ${extra}">—</td>`
        : instCell(v, v.toFixed(2) + '%', extra);
    const mfTable = (label, head, body) => `<div class="table-container" role="region" aria-label="${label}" tabindex="0">
        <table class="inst-table bb-table"><thead><tr>${head.map(([t, cls = '']) => `<th scope="col" class="${cls}">${t}</th>`).join('')
        }</tr></thead><tbody>${body || `<tr><td colspan="${head.length}" class="inst-empty">沒有符合的股票</td></tr>`}</tbody></table></div>`;

    // 排名表。multi＝期間超過 1 天才有「買超天數」「最大單日」可看
    const mfRankTable = (label, rows, multi, q) => mfTable(label,
        [['#'], ['股票'], ['占比', 'align-right'], ['買超(張)', 'align-right'], ['當日漲幅', 'align-right'],
         ...(multi ? [['買超天數', 'align-right'], ['最大單日', 'align-right inst-hide-sm']] : []),
         ['週轉率', 'align-right inst-hide-sm'], ['自由流通(張)', 'align-right inst-hide-sm']],
        rows.map((r, i) => [r, i + 1]).filter(([r]) => bbMatch(r, q)).map(([r, no]) => `<tr>
            <td class="inst-date">${no}</td>${mfStock(r.code, r.name)}
            <td class="align-right inst-strong">${mfPct(r.pct)}</td>
            <td class="align-right">${instNum(r.lots)}</td>
            ${mfChg(r.chg)}
            ${multi ? `<td class="align-right">${r.up}/${r.days}</td><td class="align-right inst-hide-sm" title="最大單日買超占期間淨買超的比例，越低表示買得越分散">${mfPct(r.max1, 0)}</td>` : ''}
            <td class="align-right inst-hide-sm">${mfPct(r.turn, 1)}</td>
            <td class="align-right inst-hide-sm">${instNum(r.float)}</td>
        </tr>`).join(''));

    const mfDigest = q => {
        const g = mfData.digest;
        const section = (title, html) => `<h3 class="mf-title">${title}</h3>${html}`;
        const fresh = g.new.map(a => Object.fromEntries(mfData.cols.map((k, i) => [k, a[i]])));
        const all = mfTable('各期間都上榜',
            [['股票'], ...g.allPeriods.map(n => [`${n} 日`, 'align-right']), ['當日漲幅', 'align-right']],
            g.all.filter(r => bbMatch(r, q)).map(r => `<tr>${mfStock(r.code, r.name)}
                ${r.pct.map(v => `<td class="align-right">${mfPct(v, 1)}</td>`).join('')}${mfChg(r.chg)}</tr>`).join(''));
        const quiet = g.quiet === null ? '<p class="inst-note">缺股價資料，這一天無法判斷。</p>' : mfTable('吃貨多但股價沒漲',
            [['股票'], [`${g.quietDays} 日占比`, 'align-right'], [`${g.quietDays} 日股價`, 'align-right'], ['買超天數', 'align-right']],
            g.quiet.filter(r => bbMatch(r, q)).map(r => `<tr>${mfStock(r.code, r.name)}
                <td class="align-right inst-strong">${mfPct(r.pct)}</td>${mfChg(r.rise)}
                <td class="align-right">${r.up}/${r.days}</td></tr>`).join(''));
        return section(`新進 ${g.newDays} 日榜（前 ${g.newLookback} 個交易日的每一份榜單都沒有它）`,
                mfRankTable('新進榜', fresh, g.newDays > 1, q))
            + section(`${g.allPeriods.join('／')} 日榜全上`, all)
            + section(`${g.quietDays} 日榜中，${g.quietDays} 日股價漲不到 ${g.quietMaxPct}%`, quiet);
    };

    const mfRender = () => {
        if (!mfData) return;
        const q = document.getElementById('mf-search').value.trim().toLowerCase();
        const box = document.getElementById('mf-content');
        const badge = document.getElementById('mf-badge');
        if (mfView === 'digest') {
            box.innerHTML = mfDigest(q);
            badge.textContent = mfData.date;
            return;
        }
        const v = mfData.rank[mfView];
        const rows = v.rows.map(a => Object.fromEntries(mfData.cols.map((k, i) => [k, a[i]])));
        box.innerHTML = mfRankTable(`${mfView} 日排名`, rows, v.days > 1, q);
        badge.textContent = v.days > 1 ? `${v.since.slice(5).replace('-', '/')}～${mfData.date.slice(5).replace('-', '/')}` : mfData.date;
    };

    const loadMainforce = () => {
        const json = r => r.ok ? r.json() : Promise.reject(new Error(r.status));
        Promise.all([
            fetch('chip.json', { cache: 'no-cache' }).then(json),
            fetch('screener.json', { cache: 'no-cache' }).then(json).then(mfTagMap).catch(() => ({})),
        ]).then(([d, tags]) => {
            mfData = d;
            mfTags = tags;
            const age = bbDays(d.date, new Date().toISOString().slice(0, 10));
            document.getElementById('mf-update-time').textContent =
                `資料日期 ${d.date}` + (age > 4 ? `　⚠ 已 ${age} 天沒有更新` : '');
            mfRender();
        }).catch(() => {
            document.getElementById('mf-badge').textContent = '無資料';
            document.getElementById('mf-update-time').textContent = '載入失敗，請稍後再試。';
        });
    };

    document.getElementById('mf-seg')?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        b.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
        mfView = b.dataset.v;
        mfRender();
    });
    document.getElementById('mf-search')?.addEventListener('input', mfRender);

    // ── 選股（screener.py 產生 screener.json、screener_history.json）──────────
    // 條件的定義只在 screener.py。每檔股票的 q 是一個字串，第 i 個字元＝第 i 個條件的「級數」（數值落在第幾級門檻）；
    // 門檻選單的第 j 項和級數一比就知道符不符合，所以換門檻不必重新下載。
    let scData = null, scHist = null, scSort = 'value', scDir = -1, scLimit = 30, scH = 1, scMkt = 'all';
    let scSel = new Set();                 // 勾選的條件代號
    const scThr = {};                      // 代號 → 目前選第幾級門檻（沒勾的也記得）
    let scRoute = null;                    // 網址帶來、資料還沒載入所以還沒套用的條件
    let scSweepId = null;                  // 「換個門檻會怎樣」看哪個條件
    const scTried = new Set();             // 這次開頁試過哪些組合
    let scLong = null;                     // 長期驗證過的組合（screener_longtest.json）

    // sel＝[[第幾個條件, 第幾級門檻, 是不是「大於等於」], …] 的歷史成績，和 screener.py 的 score() 同一套算法（tests/test_screener.py 會核對兩邊）。
    // rows：每週一列 [日期, 大盤報酬, 各條件的級數字串, 各股報酬]，報酬單位 0.1%；days＝抱幾天，相鄰幾週的持有期間重疊，所以 t 用 Newey-West。
    const scScore = (rows, sel, first, h, days) => {
        const weeks = [];
        for (const [date, index, levels, ret] of rows) {
            if (date < first || !ret[h]) continue;
            let sum = 0, cnt = 0, all = 0, allCnt = 0, picked = 0;
            const picks = sel.map(([i, j, ge]) => [levels[i], j, ge]);
            for (let i = 0; i < ret[h].length; i++) {
                const hit = picks.every(([text, j, ge]) => { const q = text.charCodeAt(i) - 35; return ge ? q > j : q <= j; }), v = ret[h][i];
                if (hit) picked++;
                if (v == null) continue;
                all += v; allCnt++;
                if (hit) { sum += v; cnt++; }
            }
            if (cnt) weeks.push({ date, picked, own: sum / cnt / 10, ex: (sum / cnt - all / allCnt) / 10, mk: index[h] == null ? null : (sum / cnt - index[h]) / 10 });
        }
        const k = weeks.length;
        if (!k) return { k, weeks };
        const mean = a => a.length ? a.reduce((s, v) => s + v, 0) / a.length : null;
        const ex = weeks.map(w => w.ex), avg = mean(ex), u = ex.map(v => v - avg);
        const lag = Math.min(Math.floor(days / 5), k - 1);
        let v = u.reduce((s, a) => s + a * a, 0);
        for (let j = 1; j <= lag; j++) {
            let c = 0;
            for (let i = j; i < k; i++) c += u[i] * u[i - j];
            v += 2 * (1 - j / (lag + 1)) * c;
        }
        v /= k;
        const half = Math.floor(k / 2);
        return {
            k, weeks, ex: avg, n: mean(weeks.map(w => w.picked)), own: mean(weeks.map(w => w.own)),
            mk: mean(weeks.map(w => w.mk).filter(x => x != null)),
            t: k > 2 && v > 0 ? avg / Math.sqrt(v / k) : null,
            a: mean(ex.slice(0, half)), b: mean(ex.slice(half)),
        };
    };

    const scPct = v => v == null ? '—' : instSign(v, v.toFixed(1)) + '%';
    const scCond = id => scData.conds.find(c => c.id === id);
    const scStep = (c, j) => `${c.steps[j]}${c.unit}`;
    const scText = (c, j = scThr[c.id]) => c.steps.length ? `${c.pre}${scStep(c, j)}${c.post}` : c.pre;
    const scPick = (c, j = scThr[c.id]) => [scData.conds.indexOf(c), j, c.dir === 'ge'];
    const scPicks = () => [...scSel].map(id => scPick(scCond(id)));
    const scHit = (q, sel) => sel.every(([i, j, ge]) => { const k = q.charCodeAt(i) - 35; return ge ? k > j : k <= j; });
    // 從哪一天起才有資料；「近 N 天沒有申報」要再往後 N 天才數得完
    const scSince = (c, j = scThr[c.id]) => c.lag ? new Date(dayMs(c.from) + c.steps[j] * 864e5).toISOString().slice(0, 10) : c.from;
    const scFirst = pairs => pairs.map(([c, j]) => scSince(c, j)).sort().at(-1) || '';
    const scRun = pairs => scScore(scHist.rows, pairs.map(([c, j]) => scPick(c, j)), scFirst(pairs), scH, scHist.horizons[scH]);
    // 網址裡的寫法：bb,etf:3,trUp:0.5（和預設門檻相同就省略數字）
    const scToken = () => [...scSel].map(id => { const c = scCond(id), j = scThr[id]; return j === c.def ? id : `${id}:${c.steps[j]}`; }).join(',');

    // 一句話判讀 → [類別, 文字]。門檻刻意保守：樣本只有一年左右，相鄰幾週又重疊
    const scVerdict = s => {
        if (!s.k) return ['none', '過去沒有股票同時符合這些條件，無從驗證。'];
        if (s.k < 12) return ['none', `樣本太少：只有 ${s.k} 週可以驗證，看不出好壞。`];
        if (s.n < 3) return ['none', `平均每週只選出 ${s.n.toFixed(1)} 檔，結果容易被一兩檔左右，看不出好壞。`];
        if (s.t == null || Math.abs(s.t) < 2) return ['none', `看不出差異：和同一天隨便買沒有明顯不同（平均 ${scPct(s.ex)}）。`];
        if (s.a * s.b <= 0 || Math.min(Math.abs(s.a), Math.abs(s.b)) < Math.max(Math.abs(s.a), Math.abs(s.b)) / 4) {
            return ['warn', `不穩定：差距集中在${Math.abs(s.a) > Math.abs(s.b) ? '前' : '後'}半段（前半 ${scPct(s.a)}、後半 ${scPct(s.b)}），不能當成會持續。`];
        }
        // 頁面同時列 21 個條件，光靠運氣就會有一個 |t| 到 2，所以要到 3 才算數
        if (Math.abs(s.t) < 3) return ['weak', `${s.ex > 0 ? '略好' : '略差'} ${scPct(s.ex)}，但差距不夠明顯，可能只是巧合。`];
        if (s.ex < 0) return ['bad', `過去表現較差：平均比全部股票少 ${Math.abs(s.ex).toFixed(1)}%，前後半段都輸。`];
        if (s.ex < 0.6) return ['warn', `略好 ${scPct(s.ex)}，但扣掉買賣一趟約 0.6% 的成本就沒了。`];
        return ['good', `過去表現較好：平均比全部股票多 ${s.ex.toFixed(1)}%，前後半段都贏。但只有約一年的資料，不保證以後也會。`];
    };

    const SC_KIND = { good: '較好', bad: '較差', warn: '不穩定', weak: '可能是巧合', none: '看不出差異' };
    const scKindText = (kind, s) => s.k < 12 || s.n < 3 ? '樣本太少' : SC_KIND[kind];

    // 判讀一組條件＋門檻。說「較好／較差」之前多看一步：前後一級門檻要有同樣的結果，否則多半是剛好挑到那個數字
    const scStride = c => Math.max(1, Math.ceil(c.steps.length / 10));
    const scJudge = pairs => {
        const s = scRun(pairs), [kind, line] = scVerdict(s);
        if (kind !== 'good' && kind !== 'bad') return { s, kind, line };
        for (const [c, j] of pairs) {
            const near = [j - scStride(c), j + scStride(c)].filter(k => c.steps[k] !== undefined)
                .map(k => scRun(pairs.map(p => p[0] === c ? [c, k] : p))).filter(x => x.k >= 12 && x.n >= 3);
            if (near.length && !near.some(x => scVerdict(x)[0] === kind)) {
                return { s, kind: 'weak', line: `${SC_KIND[kind]} ${scPct(s.ex)}，但「${scText(c, j)}」換成前後一級門檻就看不到了，多半是剛好挑到這個數字。` };
            }
        }
        return { s, kind, line };
    };

    // 換個門檻會怎樣：其他條件不動，只換這一個的門檻。真的有用的條件，門檻鬆緊一點結果應該差不多；
    // 只有某一級特別突出，多半是剛好挑到
    let scSweepOpen = false;
    const scSweepHtml = () => {
        scSweepOpen = document.querySelector('.sc-sweep')?.open ?? scSweepOpen;      // 重畫前記住是展開還是收起
        const nums = [...scSel].map(scCond).filter(c => c.steps.length);
        if (!nums.length) return '';
        const c = nums.find(x => x.id === scSweepId) || nums.at(-1), now = scThr[c.id], n = c.steps.length;
        // 選單太長就挑 10 級左右來比，目前這級一定在內
        const every = scStride(c), steps = c.steps.map((_, j) => j).filter(j => n <= 12 || j % every === 0 || j === now || j === n - 1);
        const others = [...scSel].filter(id => id !== c.id).map(id => [scCond(id), scThr[id]]);
        const rows = steps.map(j => { const s = scRun([...others, [c, j]]); return { j, s, kind: scVerdict(s)[0], ok: s.k >= 12 && s.n >= 3 }; });
        const valid = rows.filter(x => x.ok), at = valid.findIndex(x => x.j === now), cur = valid[at];
        let note = '樣本夠的門檻太少，比不出來。';
        if (cur && valid.length >= 3) {
            const near = [valid[at - 1], valid[at + 1]].filter(Boolean), avg = near.reduce((a, x) => a + x.s.ex, 0) / near.length;
            const same = valid.filter(x => x.s.ex * cur.s.ex > 0).length;
            note = Math.abs(cur.s.ex) >= 1 && avg * Math.sign(cur.s.ex) < Math.abs(cur.s.ex) / 2
                ? `⚠ 只有「${scStep(c, now)}」特別突出，前後一級平均只有 ${scPct(avg)}，多半是剛好挑到。`
                : `${valid.length} 級門檻裡有 ${same} 級方向相同，前後一級平均 ${scPct(avg)}。`;
        }
        const count = j => scData.list.filter(r => scHit(r.q, [...others, [c, j]].map(([x, k]) => scPick(x, k)))).length;
        return `<details class="sc-sweep" ${scSweepOpen ? 'open' : ''}><summary><b>換個門檻會怎樣</b><span>${note}</span></summary>
            ${nums.length > 1 ? `<div class="inst-seg sc-sweep-seg" aria-label="看哪個條件">${nums.map(x => `<button type="button" data-sweep="${x.id}" class="${x === c ? 'active' : ''}">${instEsc(x.pre.replace(/[ ≥≤]+$/, ''))}</button>`).join('')}</div>` : ''}
            <div class="table-container"><table class="inst-table bb-table">
                <thead><tr><th scope="col">${instEsc(c.pre.replace(/[ ≥≤]+$/, ''))}</th><th scope="col" class="align-right">今天</th><th scope="col" class="align-right inst-hide-sm">平均每週</th><th scope="col" class="align-right">比全部股票</th><th scope="col" class="align-right">前半 / 後半</th><th scope="col" class="align-right">判讀</th></tr></thead>
                <tbody>${rows.map(({ j, s, kind, ok }) => `<tr class="${j === now ? 'sc-now' : ''}">
                    <td><button type="button" class="stock-link" data-step="${j}" data-for="${c.id}" ${j === now ? 'aria-current="true"' : ''}>${scStep(c, j)}</button>${j === now ? ' <small>目前</small>' : ''}</td>
                    <td class="align-right">${count(j)} 檔</td><td class="align-right inst-hide-sm">${s.k ? `${s.n.toFixed(0)} 檔` : '—'}</td>
                    <td class="align-right ${ok ? instCls(s.ex) : 'inst-zero'}">${scPct(s.ex)}</td><td class="align-right inst-zero">${s.k ? `${scPct(s.a)} / ${scPct(s.b)}` : '—'}</td>
                    <td class="align-right sc-${kind}">${scKindText(kind, s)}</td></tr>`).join('')}</tbody></table></div>
            <p class="inst-note">其他勾選的條件不變，只換這一個。點門檻可以直接套用。</p></details>`;
    };

    // 長期驗證過的組合：用 2011 年以來的官方資料在本機跑出來的研究結果，不在每日排程裡，所以是固定數字；
    // 即時的是「今天幾檔」和上線後的累計成績（scData.live，screener_live.py 每天算）
    const scLongSel = set => set.sc.split(',').map(p => { const [id, v] = p.split(':'), c = scCond(id); return [c, c?.steps.indexOf(Number(v)) ?? -1]; });
    const scLongUsable = set => scLongSel(set).every(([c, j]) => c?.from && j >= 0);
    const scLongNow = () => scLong?.sets.find(set => { const sel = scLongSel(set); return sel.length === scSel.size && sel.every(([c, j]) => scSel.has(c?.id) && scThr[c.id] === j); });
    const scRenderLong = () => {
        const box = document.getElementById('sc-long');
        const sets = (scLong?.sets || []).filter(scLongUsable);
        box.hidden = !sets.length;
        if (!sets.length) return;
        const open = box.querySelector('details')?.open, now = scLongNow();
        const num = (p, set) => `<i class="${instCls(p.ex)}">${scPct(p.ex)}</i> <small>${set.per === 'year' ? '每年' : '每次'}</small>`;
        box.innerHTML = `
            <h3 class="inst-h3">長期驗證過的組合 <small>${instEsc(scLong.span)}</small></h3>
            <p class="inst-note">點一下就套用。數字是比「同一天全部股票」多賺多少，已扣買賣成本。最右邊那期是條件全部定案後才打開來看的，最接近真實情況。</p>
            <div class="sc-sets">${sets.map(set => {
                const n = scData.list.filter(r => scHit(r.q, scLongSel(set).map(([c, j]) => scPick(c, j)))).length;
                return `<div class="sc-set-box"><button type="button" class="sc-set" data-long="${set.id}" aria-pressed="${set === now}">
                    <b>${instEsc(set.name)}</b><span class="badge">今天 ${n} 檔</span>
                    <small>${scLongSel(set).map(([c, j]) => instEsc(scText(c, j))).join('、')}</small>
                    <span class="sc-set-nums">${set.periods.map((p, i) => `<span><small>${instEsc(scLong.labels[i])}</small>${num(p, set)}</span>`).join('')}</span>
                </button><p class="inst-note">${instEsc(set.how)}。<span class="sc-warn">${instEsc(set.warn)}</span></p>${
                    scData.live?.[set.id] ? `<p class="inst-note sc-live">${instEsc(scData.live[set.id].text)}</p>` : ''}</div>`;
            }).join('')}</div>
            <details ${open ? 'open' : ''}><summary><b>逐年成績與作法</b></summary>
                <div class="table-container" role="region" aria-label="長期驗證逐年成績" tabindex="0"><table class="inst-table bb-table">
                    <thead><tr><th scope="col">年</th>${sets.map(set => `<th scope="col" class="align-right">${instEsc(set.name)}${set.per === 'year' ? '' : '<small>每次比全部股票多</small>'}</th>`).join('')}<th scope="col" class="align-right">全部股票</th><th scope="col" class="align-right">大盤含息</th></tr></thead>
                    <tbody>${scLong.years.map((y, i) => `<tr><td>${y.y}${y.note ? `<small>${instEsc(y.note)}</small>` : ''}</td>${sets.map(set => {
                        const v = set.years[i], won = v > (set.per === 'year' ? y.all : 0);
                        return `<td class="align-right ${won ? 'inst-strong' : 'inst-zero'}">${scPct(v)}</td>`;
                    }).join('')}<td class="align-right inst-zero">${scPct(y.all)}</td><td class="align-right inst-zero">${scPct(y.mk)}</td></tr>`).join('')}</tbody>
                </table></div>
                <p class="inst-note">粗體＝那年贏過全部股票。</p>
                ${scLong.notes.map(t => `<p class="inst-note">${instEsc(t)}</p>`).join('')}
            </details>`;
    };

    const scRenderRecord = () => {
        const box = document.getElementById('sc-stats'), text = document.getElementById('sc-verdict');
        text.className = 'bb-lead';
        box.hidden = true;
        if (!scSel.size) { text.textContent = '勾選上面的條件，這裡會算出「過去一年每週都照這組條件選，之後表現如何」。'; return; }
        if (!scHist) { text.textContent = scHist === false ? '歷史樣本載入失敗，請稍後再試。' : '歷史樣本載入中...'; return; }
        const days = scHist.horizons[scH];
        const { s, kind, line } = scJudge([...scSel].map(id => [scCond(id), scThr[id]]));
        scTried.add([...scSel].sort().map(id => `${id}:${scThr[id]}`).join());
        text.className = `bb-lead sc-${kind}`;
        text.textContent = line;
        if (!s.k) return;
        const top = Math.max(...s.weeks.map(w => Math.abs(w.ex)), 1);
        const bars = s.weeks.map(w => `<span title="${w.date.replaceAll('-', '/')} 選出 ${w.picked} 檔：抱 ${days} 日 ${scPct(w.own)}，比全部股票 ${scPct(w.ex)}"><i class="${w.ex < 0 ? 'down' : 'up'}" style="height:${(Math.abs(w.ex) / top * 50).toFixed(1)}%"></i></span>`).join('');
        const stat = (label, value, cls, sub) => `<div><dt>${label}</dt><dd class="${cls}">${value}</dd><small>${sub}</small></div>`;
        box.innerHTML = `
            <dl class="sc-stats">
                ${stat('比全部股票', scPct(s.ex), instCls(s.ex), s.t == null ? '' : `t 值 ${s.t.toFixed(1)}`)}
                ${stat('比大盤', scPct(s.mk), s.mk == null ? '' : instCls(s.mk), '加權指數')}
                ${stat('平均報酬', scPct(s.own), instCls(s.own), `抱 ${days} 個交易日`)}
                ${stat('前半／後半', `${scPct(s.a)} / ${scPct(s.b)}`, '', '比全部股票')}
                ${stat('平均選出', `${s.n.toFixed(0)} 檔`, '', `${s.k} 週`)}
            </dl>
            <div class="sc-bars" role="img" aria-label="每週選出的股票比全部股票多或少，共 ${s.k} 週，最好 ${scPct(Math.max(...s.weeks.map(w => w.ex)))}、最差 ${scPct(Math.min(...s.weeks.map(w => w.ex)))}">${bars}</div>
            <div class="sc-axis"><span>${s.weeks[0].date.replaceAll('-', '/')}</span><span>每週比全部股票多（紅）或少（綠），最高 ±${top.toFixed(0)}%</span><span>${s.weeks.at(-1).date.replaceAll('-', '/')}</span></div>
            <p class="inst-note">每週最後一個交易日選股，下一個交易日收盤買進，那天漲停的當作買不到。未扣買賣一趟約 0.6% 的成本；已下市的公司不在內，結果會略偏樂觀。${
                scTried.size >= 5 ? `<strong>你已經試了 ${scTried.size} 組條件。就算全都沒用，平均也會有 ${Math.max(1, Math.round(scTried.size * 0.05))} 組左右碰巧看起來有效。</strong>` : ''}</p>${scSweepHtml()}`;
        box.hidden = false;
    };

    const scRowEl = r => {
        if (r.el) return r.el;
        const tr = r.el = document.createElement('tr');
        const two = (v, text, sub) => v == null ? '<td class="align-right inst-zero">—' : `<td class="align-right">${text}${sub == null ? '' : `<small class="${instCls(sub[0])}">${sub[1]}</small>`}`;
        const code = stockBtn(r.code, 'trust-code');
        tr.innerHTML = `
            <td>${code}<span class="bb-name">${instEsc(r.name)}</span>${r.mkt ? '<span class="inst-tag">櫃</span>' : ''}${r.bb ? '<span class="inst-tag bb-cancel sc-only-sm">庫藏股</span>' : ''}${r.disp ? `<span class="inst-tag sc-disp">處置到 ${trustMd(r.disp)}</span>` : ''}<small>${r.close ?? '—'}</small></td>
            ${r.ret20 == null ? '<td class="align-right inst-zero">—</td>' : instCell(r.ret20, r.ret20.toFixed(1) + '%')}
            <td class="align-right inst-hide-sm">${r.high60 == null ? '—' : r.high60.toFixed(1) + '%'}</td>
            <td class="align-right inst-hide-sm">${r.value.toLocaleString('zh-TW', { maximumFractionDigits: 1 })}</td>
            <td class="align-right inst-hide-sm">${r.cap == null ? '—' : instNum(r.cap)}</td>
            ${two(r.etfs || null, `${r.etfs} 檔`, r.etfNet ? [r.etfNet, `${instSign(r.etfNet, instNum(r.etfNet))} 張`] : null)}</td>
            ${two(r.trustPct, `${(r.trustPct ?? 0).toFixed(1)}%`, r.trust20 ? [r.trust20, scPct(r.trust20)] : null)}</td>
            ${r.foreign20 == null ? '<td class="align-right inst-zero">—</td>' : instCell(r.foreign20, r.foreign20.toFixed(1) + '%')}
            ${two(r.big, `${(r.big ?? 0).toFixed(1)}%`, r.bigChg ? [r.bigChg, instSign(r.bigChg, r.bigChg.toFixed(1))] : null).replace('align-right', 'align-right inst-hide-sm')}</td>
            <td class="align-right inst-hide-sm">${r.bb ? `<button type="button" class="trust-code" data-bb="${r.code}" title="看歷次庫藏股">${BB_PURPOSE[r.bb[0]] ?? '其他'} ${r.bb[2].toFixed(2)}%</button><small>到 ${trustMd(r.bb[1])}</small>` : '<span class="inst-zero">—</span>'}</td>`;
        return tr;
    };

    const scRender = () => {
        if (!scData) return;
        const q = document.getElementById('sc-search').value.trim().toLowerCase();
        const sel = scPicks();
        const base = scData.list.filter(r => (scMkt === 'all' || r.mkt === Number(scMkt)) && bbMatch(r, q));
        const rows = base.filter(r => scHit(r.q, sel)).sort((a, b) => {
            const x = a[scSort], y = b[scSort];
            if (x == null || y == null) return (x == null) - (y == null) || b.value - a.value;
            return (x - y) * scDir || b.value - a.value;
        });
        scData.conds.forEach(c => {                            // 每個條件旁邊的數字：用目前的門檻，再勾（或已勾）它會剩幾檔
            const n = document.querySelector(`#sc-groups [data-cond="${c.id}"]`);
            if (n && c.from) n.textContent = (scSel.has(c.id) ? rows : rows.filter(r => scHit(r.q, [scPick(c)]))).length;
        });
        const body = document.getElementById('sc-body');
        body.replaceChildren(...rows.slice(0, scLimit).map(scRowEl));
        if (!rows.length) body.innerHTML = '<tr><td colspan="10" class="inst-empty">沒有同時符合的股票，少勾一個條件或放寬門檻試試</td></tr>';
        document.getElementById('sc-more').hidden = rows.length <= scLimit;
        document.getElementById('sc-badge').textContent = `${rows.length} / ${scData.list.length} 檔`;
        document.getElementById('sc-clear').hidden = !scSel.size;
        const jump = document.getElementById('sc-jump');
        jump.hidden = !scSel.size;
        jump.textContent = `看 ${rows.length} 檔 ↓`;
        document.querySelectorAll('#sc-table th[data-sort]').forEach(th => {
            if (th.dataset.sort === scSort) th.setAttribute('aria-sort', scDir < 0 ? 'descending' : 'ascending');
            else th.removeAttribute('aria-sort');
        });
    };

    const scRenderEach = () => {
        if (!scHist) return;
        const days = scHist.horizons[scH];
        const cell = v => v == null ? '<td class="align-right inst-zero">—</td>' : `<td class="align-right inst-zero">${scPct(v)}</td>`;
        const body = scData.conds.filter(c => c.from).map(c => {
            const { s, kind } = scJudge([[c, scThr[c.id]]]);
            const cls = kind === 'good' ? 'inst-pos inst-strong' : kind === 'bad' ? 'inst-neg inst-strong' : 'inst-zero';
            return `<tr><td class="bb-wrap">${instEsc(scText(c))}</td>
                <td class="align-right ${cls}">${scPct(s.ex)}</td>${cell(s.a)}${cell(s.b)}
                <td class="align-right inst-hide-sm">${s.t == null ? '—' : s.t.toFixed(1)}</td>
                <td class="align-right inst-hide-sm">${s.k}</td>
                <td class="align-right sc-${kind}">${scKindText(kind, s)}</td></tr>`;
        }).join('');
        document.getElementById('sc-each').innerHTML = `
            <p class="bb-lead">每週都買進所有符合的股票、抱 ${days} 個交易日，平均比同一天全部股票多或少多少。用的是你目前設定的門檻。前後半段差很多的，多半是剛好碰上那段行情。</p>
            <div class="table-container" role="region" aria-label="每個條件單獨的成績" tabindex="0"><table class="inst-table bb-table">
                <thead><tr><th scope="col">條件</th><th scope="col" class="align-right">比全部股票</th><th scope="col" class="align-right">前半段</th><th scope="col" class="align-right">後半段</th><th scope="col" class="align-right inst-hide-sm">t 值</th><th scope="col" class="align-right inst-hide-sm">週數</th><th scope="col" class="align-right">判讀</th></tr></thead>
                <tbody>${body}</tbody></table></div>
            <p class="inst-note">各條件的資料起點不同（主動 ETF 從 2026/4、千張大戶從 2026/7、大股東申報從 2026/9），不能直接互比。庫藏股另有 2015 年以來的檢驗，樣本多得多，請以「庫藏股」分頁的結論為準；營收與處置股有 2011 年以來的檢驗，看最上面「長期驗證過的組合」。</p>`;
    };

    const scUpdate = () => { scLimit = 30; scRender(); scRenderRecord(); scRenderLong(); writeRoute(); };
    const scSyncBoxes = () => {
        document.querySelectorAll('#sc-groups input').forEach(b => { b.checked = scSel.has(b.value); });
        document.querySelectorAll('#sc-groups select').forEach(b => { b.value = scThr[b.dataset.thr]; });
    };
    // 網址 #tab=screen&sc=bb,etf:3：勾選的條件與門檻都在網址裡，可以加書籤或傳給別人。
    // 舊網址用「.」分隔、沒有門檻（sc=bb.etf3），照樣認得
    const scParse = v => {
        const parts = /[,:]/.test(v) ? v.split(',') : v.split('.');
        scSel = new Set();
        for (const part of parts) {
            const [id, value] = part === 'etf3' ? ['etf', '3'] : part.split(':');
            const c = scCond(id);
            if (!c?.from) continue;
            const j = value === undefined ? c.def : c.steps.indexOf(Number(value));
            if (j < 0) continue;                                  // 選單裡沒有的門檻：略過這個條件，不要默默換成別的數字
            scSel.add(id);
            scThr[id] = j;
        }
    };
    const scApplyRoute = v => {
        scRoute = v || '';
        if (!scData) return;                                      // 等 loadScreen 拿到條件清單再套用
        scParse(scRoute);
        scRoute = null;
        scSyncBoxes();
        scUpdate();
        scRenderEach();
    };

    const loadScreen = () => {
        const json = r => r.ok ? r.json() : Promise.reject(new Error(r.status));
        fetch('screener.json', { cache: 'no-cache' }).then(json).then(d => {
            scData = { ...d, list: bbRows(d).map(r => ({ ...r, bbLeft: r.bb ? bbDays(d.date, r.bb[1]) : null })) };
            for (const c of d.conds) scThr[c.id] = Math.min(scThr[c.id] ?? c.def, Math.max(c.steps.length - 1, 0));
            scSel = new Set([...scSel].filter(id => scCond(id)?.from));
            if (scRoute != null) { scParse(scRoute); scRoute = null; }
            const groups = Map.groupBy ? Map.groupBy(d.conds, c => c.group) : d.conds.reduce((m, c) => m.set(c.group, [...(m.get(c.group) || []), c]), new Map());
            document.getElementById('sc-groups').innerHTML = [...groups].map(([g, list]) =>
                `<fieldset class="bb-conds"><legend>${instEsc(g)}</legend>${list.map(c =>
                    `<div class="sc-cond" title="${instEsc(c.hint)}"><label class="inst-check"><input type="checkbox" value="${c.id}" ${c.from ? '' : 'disabled'}> ${instEsc(c.pre)}</label>${
                        c.steps.length ? `<select data-thr="${c.id}" aria-label="${instEsc(c.pre)}的門檻" ${c.from ? '' : 'disabled'}>${c.steps.map((_, j) => `<option value="${j}">${scStep(c, j)}</option>`).join('')}</select>${instEsc(c.post)}` : ''
                    } <span class="bb-count" data-cond="${c.id}"></span></div>`).join('')}</fieldset>`).join('');
            scSyncBoxes();
            const age = bbDays(d.date, new Date().toISOString().slice(0, 10));
            document.getElementById('sc-update-time').textContent = `資料日期 ${d.date}；條件可複選，要同時符合；數字可以改` + (age > 5 ? `　⚠ 已 ${age} 天沒有更新` : '');
            scRender();
            scRenderRecord();
            if (scLong) scRenderLong();
            else fetch('screener_longtest.json', { cache: 'no-cache' }).then(json).then(l => { scLong = l; scRenderLong(); }).catch(() => {});
            writeRoute();                                  // 從別處帶條件過來時，資料還沒到就先勾好了，網址這時才補得上
            if (scHist) return;
            fetch('screener_history.json', { cache: 'no-cache' }).then(json)
                .then(h => {
                    // 條件或門檻改版、兩個檔案一新一舊時級數會對不上，寧可不顯示
                    if (h.ver !== scData.ver) throw new Error('ver');
                    scHist = h;
                    scRenderEach();
                }).catch(() => { scHist = false; document.getElementById('sc-each').innerHTML = '<p class="inst-note">歷史樣本載入失敗，請稍後再試。</p>'; })
                .finally(scRenderRecord);
        }).catch(() => {
            document.getElementById('sc-badge').textContent = '無資料';
            document.getElementById('sc-update-time').textContent = '載入失敗，請稍後再試。';
        });
    };

    const scSeg = (id, set) => document.getElementById(id)?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        b.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
        set(b.dataset.v);
    });
    scSeg('sc-mkt-seg', v => { scMkt = v; scLimit = 30; scRender(); });
    scSeg('sc-h-seg', v => { scH = Number(v); scRenderRecord(); scRenderEach(); });
    document.getElementById('sc-groups')?.addEventListener('change', e => {
        const id = e.target.dataset.thr;
        if (id) {                                                 // 改門檻＝要用這個條件，順便勾起來
            scThr[id] = Number(e.target.value);
            scSel.add(id);
            scSweepId = id;
            scSyncBoxes();
            scRenderEach();
        } else {
            scSel[e.target.checked ? 'add' : 'delete'](e.target.value);
            if (e.target.checked) scSweepId = e.target.value;
        }
        scUpdate();
    });
    document.getElementById('sc-long')?.addEventListener('click', e => {
        const set = scLong?.sets.find(x => x.id === e.target.closest('[data-long]')?.dataset.long);
        if (!set) return;
        if (set === scLongNow()) scSel.clear();                   // 再按一次＝取消
        else { scSel = new Set(); for (const [c, j] of scLongSel(set)) { scSel.add(c.id); scThr[c.id] = j; } }
        scSyncBoxes();
        scUpdate();
        scRenderEach();
        document.querySelector(`#sc-long [data-long="${set.id}"]`)?.focus();
    });
    document.getElementById('sc-stats')?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (b?.dataset.sweep) { scSweepId = b.dataset.sweep; scRenderRecord(); }
        else if (b?.dataset.step) { scThr[b.dataset.for] = Number(b.dataset.step); scSweepId = b.dataset.for; scSyncBoxes(); scRenderEach(); scUpdate(); }
    });
    document.getElementById('sc-clear')?.addEventListener('click', () => {          // 勾選和調過的門檻一起還原
        scSel.clear();
        for (const c of scData?.conds || []) scThr[c.id] = c.def;
        scSyncBoxes();
        scUpdate();
        scRenderEach();
    });
    document.getElementById('sc-jump')?.addEventListener('click', () => document.getElementById('sc-list-card').scrollIntoView({ block: 'start' }));
    document.getElementById('sc-search')?.addEventListener('input', () => { scLimit = 30; scRender(); });
    document.getElementById('sc-more')?.addEventListener('click', () => { scLimit += 100; scRender(); });
    document.querySelector('#sc-table thead')?.addEventListener('click', e => {
        const th = e.target.closest('th[data-sort]');
        if (!th) return;
        const key = th.dataset.sort;
        if (key === scSort) scDir = -scDir;
        else { scSort = key; scDir = key === 'bbLeft' ? 1 : -1; }       // 庫藏股：快期滿的先看
        scRender();
    });
    document.getElementById('sc-body')?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (b?.dataset.bb) {
            document.getElementById('bb-hist-search').value = b.dataset.bb;
            document.getElementById('bb-hist-year').value = '';
            selectTab(document.getElementById('tabbtn-buyback'));
            bbHistReset();
            document.getElementById('bb-history-card').scrollIntoView({ block: 'start' });
        }
    });

    // ── Daily Digest tab ───────────────────────────────────────
    const DIGEST_FILES = {
        tw_daily:  'digests.json',
        ov_daily:  'digests_overseas.json',
        tw_weekly: 'digests_weekly.json',
        ov_weekly: 'digests_weekly_overseas.json',
        tw_nonactive: 'digests_nonactive.json',    // 投信買賣超扣掉主動／被動 ETF 的多空一覽（non_active_report.py）
    };
    let digestType = 'tw_daily';    // 報告類型（日報/週報 × 台股/海外）
    let digestData = null;          // { 'YYYY-MM-DD': text }
    let digestDates = [];           // sorted desc
    let digestCurrentDate = null;
    // 個別 ETF 日報／週報：etf_reports/{代號}.json（etf_reports.py 由 snapshots 產生），格式 {daily:{日期:文字}, weekly:{...}}
    const ETF_KIND = { etf_daily: 'daily', etf_weekly: 'weekly' };
    let digestEtf = '';             // '' = 全市場彙總；否則是 ETF 代號（此時 digestType 為 etf_daily / etf_weekly）
    let etfReportIndex = null;      // etf_reports/index.json 的 etfs
    const etfReportCache = {};      // 代號 → { at, data }

    // 「非主動 ETF 買賣超」：🟥多（買）整塊標紅、🟩空（賣）整塊標綠，一眼分出多空（台股習慣：紅買綠賣）
    const escHtml = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    const colorizeNonActive = text => {
        let cur = '';
        return text.split('\n').map(line => {
            const e = escHtml(line);
            if (/^(🟥多 |🧭 🟥)/.test(line)) { cur = 'dg-buy'; return `<span class="dg-buy">${e}</span>`; }
            if (/^(🟩空 |🧭 🟩)/.test(line)) { cur = 'dg-sell'; return `<span class="dg-sell">${e}</span>`; }
            if (cur && /^　/.test(line)) return `<span class="dg-sub ${cur}-sub">${e}</span>`;   // 該檔的第二行（主動、基金、漲跌）
            cur = '';
            return e;
        }).join('\n');
    };

    // 日報（台股）頁上放一個入口，連到同一天（沒有就連最新一天）的「投信多空一覽」，不必自己去下拉找
    let naDates = null;                 // digests_nonactive.json 有哪些日期（載一次）
    const loadNaDates = () => naDates ? Promise.resolve(naDates)
        : fetch('digests_nonactive.json', { cache: 'no-cache' })
            .then(r => r.ok ? r.json() : {})
            .catch(() => ({}))
            .then(d => (naDates = Object.keys(d || {}).sort().reverse()));
    const updateNaLink = date => {
        const box = document.getElementById('digest-na-link');
        if (!box) return;
        box.hidden = true;
        if (digestType !== 'tw_daily') return;
        loadNaDates().then(dates => {
            if (digestType !== 'tw_daily' || !dates.length) return;
            const target = dates.includes(date) ? date : dates[0];
            const btn = box.querySelector('button');
            btn.dataset.date = target;
            btn.textContent = `📊 看 ${target.slice(5).replace('-', '/')} 投信多空一覽（誰在買、誰在賣，扣掉主動／被動 ETF）→`;
            box.hidden = false;
        });
    };
    document.getElementById('digest-na-link')?.addEventListener('click', e => {
        const btn = e.target.closest('button');
        if (!btn) return;
        digestType = 'tw_nonactive';
        digestData = null;
        digestCurrentDate = btn.dataset.date;
        const tp = document.getElementById('digest-type-picker');
        if (tp) tp.value = 'tw_nonactive';
        loadDigests(true);
        writeRoute();
    });

    const renderDigest = () => {
        const na = digestType === 'tw_nonactive';
        const ttl = document.getElementById('digest-title');
        const sub = document.getElementById('digest-sub');
        const eName = digestEtf ? (etfReportIndex?.[digestEtf]?.name || '') : '';
        const eWord = digestType === 'etf_weekly' ? '週報' : '日報';
        if (ttl) ttl.textContent = digestEtf ? `${digestEtf} ${eName} ${eWord}`
            : na ? '投信多空一覽' : '主動 ETF 經理人都在買什麼';
        if (sub) sub.textContent = digestEtf ? '這一檔的持股異動、買賣超金額與前十大持股；收盤後由持股快照自動產生'
            : na ? '投信買賣超扣掉主動／被動 ETF；晚間資料齊了才更新'
                 : '每日收盤後由經理人持股異動自動彙整';
        const pre = document.getElementById('digest-text');
        const badge = document.getElementById('digest-badge');
        if (!pre) return;
        if (!digestData || digestDates.length === 0) {
            pre.textContent = digestEtf
                ? (digestType === 'etf_weekly'
                    ? '這檔 ETF 還沒有週報（需要「本週」與「上週」都有持股資料，且該週已結束）。'
                    : '這檔 ETF 還沒有日報資料。')
                : '目前尚無分析資料。收盤後產生第一份分析後即會出現。';
            if (badge) badge.textContent = '無資料';
            return;
        }
        const d = digestCurrentDate && digestData[digestCurrentDate]
            ? digestCurrentDate : digestDates[0];
        const txt = digestData[d] || '（該日無分析）';
        pre.innerHTML = linkStocks(digestType === 'tw_nonactive' ? colorizeNonActive(txt) : escHtml(txt));
        updateNaLink(d);
        const unit = digestType.endsWith('weekly') ? '週' : '天';
        if (badge) badge.textContent = `共 ${digestDates.length} ${unit}`;
    };

    const loadEtfReport = code => {
        const hit = etfReportCache[code];
        if (hit && Date.now() - hit.at < 5 * 60 * 1000) return Promise.resolve(hit.data);   // 日報↔週報切換不必重抓
        return fetch(`etf_reports/${code}.json`, { cache: 'no-cache' })
            .then(r => r.ok ? r.json() : null)
            .then(data => { if (data) etfReportCache[code] = { at: Date.now(), data }; return data; });
    };

    const loadDigests = (force = false) => {
        if (digestData && !force) { renderDigest(); return; }
        const pre = document.getElementById('digest-text');
        if (pre) pre.textContent = '載入中...';
        const etfAtStart = digestEtf, typeAtStart = digestType;
        const source = etfAtStart
            ? loadEtfReport(etfAtStart).then(rep => rep ? (rep[ETF_KIND[typeAtStart]] || {}) : null)
            : fetch(DIGEST_FILES[digestType], { cache: 'no-cache' })
                .then(r => r.ok ? r.json() : null);
        source
            .then(data => {
                if (etfAtStart !== digestEtf || typeAtStart !== digestType) return;   // 載入途中使用者又換了

                digestData = data || {};
                digestDates = Object.keys(digestData).sort().reverse();   // 最新在前
                if (!digestCurrentDate || !digestData[digestCurrentDate]) {
                    digestCurrentDate = digestDates[0] || null;
                }
                const picker = document.getElementById('digest-date-picker');
                if (picker) {
                    picker.innerHTML = digestDates
                        .map(d => `<option value="${d}">${d}</option>`).join('');
                    if (digestCurrentDate) picker.value = digestCurrentDate;
                }
                renderDigest();
            })
            .catch(() => {
                if (pre) pre.textContent = '載入失敗，請稍後再試。';
            });
    };

    const digestDatePicker = document.getElementById('digest-date-picker');
    if (digestDatePicker) {
        digestDatePicker.addEventListener('change', e => {
            digestCurrentDate = e.target.value;
            renderDigest();
            writeRoute();
        });
    }

    const digestTypePicker = document.getElementById('digest-type-picker');
    const digestEtfPicker = document.getElementById('digest-etf-picker');
    const aggTypeOptions = digestTypePicker ? digestTypePicker.innerHTML : '';   // 彙總模式的 5 種報告
    // 選了個別 ETF 時，「報告」只剩日報／週報兩項；選回「全部」就還原。兩個下拉的選取值都由這裡對齊狀態
    const syncDigestPickers = () => {
        if (digestTypePicker) {
            digestTypePicker.innerHTML = digestEtf
                ? '<option value="etf_daily">日報</option><option value="etf_weekly">週報</option>'
                : aggTypeOptions;
            digestTypePicker.value = digestType;
        }
        if (digestEtfPicker && digestEtfPicker.value !== digestEtf) digestEtfPicker.value = digestEtf;
    };
    const initEtfPicker = () => {
        if (!digestEtfPicker) return;
        fetch('etf_reports/index.json', { cache: 'no-cache' })
            .then(r => r.ok ? r.json() : null)
            .then(d => {
                etfReportIndex = (d && d.etfs) || {};
                const codes = Object.keys(etfReportIndex).sort();
                const opt = c => `<option value="${c}">${escHtml(c)} ${escHtml(etfReportIndex[c].name)}</option>`;
                const grp = (label, g) => {
                    const cs = codes.filter(c => (etfReportIndex[c].group || 'tw') === g);
                    return cs.length ? `<optgroup label="${label}">${cs.map(opt).join('')}</optgroup>` : '';
                };
                digestEtfPicker.innerHTML = '<option value="">全部（市場彙總）</option>'
                    + grp('台股型', 'tw') + grp('海外／混合型', 'overseas');
                digestEtfPicker.value = digestEtf;
                if (digestEtf && activeTab === 'digest') renderDigest();   // 標題要用到 ETF 名稱
            })
            .catch(() => {});
    };
    if (digestTypePicker) {
        digestTypePicker.addEventListener('change', e => {
            digestType = e.target.value;
            digestData = null;          // 換類型 → 重抓對應檔案
            digestCurrentDate = null;
            loadDigests(true);
            writeRoute();
        });
    }
    if (digestEtfPicker) {
        digestEtfPicker.addEventListener('change', e => {
            digestEtf = e.target.value;
            // 日報↔週報的選擇帶著走：看著週報換 ETF，還是週報
            const weekly = digestType.endsWith('weekly');
            digestType = digestEtf ? (weekly ? 'etf_weekly' : 'etf_daily') : (weekly ? 'tw_weekly' : 'tw_daily');
            digestData = null;
            digestCurrentDate = null;
            syncDigestPickers();
            loadDigests(true);
            writeRoute();
        });
    }
    initEtfPicker();

    // ── Stock History Modal（原生 <dialog>，見 index.html #history-modal）──────────
    // showModal() 由瀏覽器處理：焦點限制在視窗內、Esc / 返回手勢關閉、背景頁面不可操作、關閉後焦點回原處。
    const modalDialog = document.getElementById('history-modal');
    const modalTitle = document.getElementById('history-modal-title');
    const modalBody = document.getElementById('history-modal-body');
    const openModal = () => { if (!modalDialog.open) modalDialog.showModal(); };
    // closedby="any"（點背景關閉）Safari 尚未支援：只在缺少時補上，並以游標座標判斷，避免點到視窗內邊距也被關掉
    const lightDismissFallback = (dialog) => {
        if ('closedBy' in HTMLDialogElement.prototype) return;
        const outside = (e) => {
            const r = dialog.getBoundingClientRect();
            return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
        };
        let pressedOutside = false;
        dialog.addEventListener('pointerdown', (e) => { pressedOutside = outside(e); });
        dialog.addEventListener('pointerup', (e) => { if (pressedOutside && outside(e)) dialog.close(); });
    };
    lightDismissFallback(modalDialog);

    // ── 近一年股價＋基金規模走勢（點標題列的「基金規模」或「市值」開啟）──────────────
    // 資料：scale_history/<代號>.json（scale_history.py 產生），一列＝[日期, 收盤價, 張, 億, 來源]，
    // 來源 0＝投信每日公布、1＝估計（集保每週單位數 × 收盤價）→ 畫虛線空心點。
    // 股價與規模單位不同，畫成上下兩張、共用時間軸與十字線，不用雙 Y 軸（兩邊刻度可任意拉，會看出不存在的關係）。
    const scaleModal = document.getElementById('scale-modal');
    const scaleTitle = document.getElementById('scale-modal-title');
    const scaleChart = document.getElementById('scale-chart');
    const scaleNote = document.getElementById('scale-note');
    const scaleTable = document.getElementById('scale-table');
    const SCALE_COLORS = { price: '#338ced', size: '#e76624' };
    const scaleState = { code: null, rows: [], months: 12, metric: 'units' };
    lightDismissFallback(scaleModal);

    const dayMs = (d) => Date.parse(`${d}T00:00:00Z`);
    // 月/日；和最新資料不同年才加年份（近一年的起點和今天常是同一個月日）
    const shortDay = (d) => `${d.slice(0, 4) === scaleState.rows.at(-1)?.[0].slice(0, 4) ? '' : `${d.slice(0, 4)}/`}${+d.slice(5, 7)}/${+d.slice(8, 10)}`;

    // 整數好讀的刻度：回傳涵蓋 lo～hi 的刻度值
    const niceTicks = (lo, hi, count = 4) => {
        if (hi - lo < Math.abs(hi) * 0.002) { const pad = Math.abs(hi) * 0.01 || 1; lo -= pad; hi += pad; }
        const raw = (hi - lo) / count;
        const mag = 10 ** Math.floor(Math.log10(raw));
        const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(v => v >= raw * 0.999);
        const ticks = [];
        for (let i = Math.floor(lo / step + 1e-9); i * step < hi + step * 0.999; i++) ticks.push(i * step);
        return { ticks, digits: Math.max(0, -Math.floor(Math.log10(step) + 1e-9) + (step / mag === 2.5 ? 1 : 0)) };
    };

    // 時間軸刻度：一個月一格，太擠就隔月；區間不到兩個月改用每週一格
    const timeTicks = (t0, t1, width) => {
        const out = [];
        const DAY = 864e5;
        if (t1 - t0 < 60 * DAY) {
            const step = Math.max(1, Math.ceil((t1 - t0) / DAY / Math.max(1, Math.floor(width / 48)))) * DAY;
            for (let t = t0; t <= t1; t += step) out.push([t, shortDay(new Date(t).toISOString())]);
            return out;
        }
        const d = new Date(t0);
        const months = [];
        for (let y = d.getUTCFullYear(), m = d.getUTCMonth() + 1; Date.UTC(y, m, 1) <= t1; m++) months.push(new Date(Date.UTC(y, m, 1)));
        const every = Math.ceil(months.length / Math.max(1, Math.floor(width / 46)));
        months.forEach((m, i) => {
            if (i % every === 0) out.push([+m, m.getUTCMonth() === 0 ? `${m.getUTCFullYear()}/1` : `${m.getUTCMonth() + 1}月`]);
        });
        return out;
    };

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
        const xTicks = timeTicks(t0, t1, width - M.left - M.right);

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

            // 一段的任一端是估計值就畫虛線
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
        const etf = ETF_REGISTRY.find(e => e.code === code);
        scaleChart.setAttribute('aria-label', `${code} ${etf?.fullName || ''} 股價與基金規模走勢圖，按左右鍵逐日查看`);

        // 十字線：對齊最近的交易日，兩張圖一起動；規模沒有當天數字時，顯示最近一次公布的（附日期）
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
        scaleChart.onpointerleave = (e) => { if (e.pointerType === 'mouse') hide(); };   // 觸控放開後留著，讓人讀數字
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
        if (scaleChart.clientWidth === scaleWidth) return;   // 只有寬度變了才重畫（重畫本身會改高度）
        scaleWidth = scaleChart.clientWidth;
        renderScaleChart();
    }).observe(scaleChart);

    const openScaleModal = (code, metric) => {
        const etf = ETF_REGISTRY.find(e => e.code === code);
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
                if (scaleState.code !== code) return;   // 等待期間已改開別檔
                scaleState.rows = data?.rows || [];
                if (scaleState.rows.length) renderScaleChart();
                else scaleChart.innerHTML = '<p class="scale-empty">這檔 ETF 還沒有歷史走勢資料</p>';
            });
    };
    document.getElementById('etf-scale-info')?.addEventListener('click', (e) => {
        const b = e.target.closest('.scale-open');
        if (b) openScaleModal(currentEtfId, b.dataset.metric);
    });

    // ── 個股頁（stock_pages.py 產生 stock/<代號末兩碼>.json）──────────────────────
    // 全站的股票代號都是 <button data-stock>，點了開這個視窗；關掉就回到原本的位置。網址帶 stock=2383，可以直接連過來。
    const stockModal = document.getElementById('stock-modal');
    const stockChart = document.getElementById('stock-chart');
    const stockTop = document.getElementById('stock-top');
    const stockSections = document.getElementById('stock-sections');
    const stockPacks = {};                       // 末兩碼 → { at, data: Promise }
    let stCode = null, stData = null, stDays = 60;
    lightDismissFallback(stockModal);

    const stockPack = code => {
        const key = code.slice(-2), hit = stockPacks[key];
        if (hit && Date.now() - hit.at < 5 * 60 * 1000) return hit.data;
        const data = fetch(`stock/${key}.json`, { cache: 'no-cache' }).then(r => r.ok ? r.json() : Promise.reject(new Error(r.status)));
        data.catch(() => { delete stockPacks[key]; });
        stockPacks[key] = { at: Date.now(), data };
        return data;
    };
    const stSum = (a, n) => a.slice(-n).reduce((s, v) => s + (v || 0), 0);
    const stMd = d => d.slice(5).replace('-', '/');
    const stYmd = d => d.replaceAll('-', '/');
    const stLots = v => v == null ? '—' : instNum(v);
    const stSigned = v => v == null ? '—' : instSign(v, instNum(v));
    const BH_WORD = { new: '初次申報', up: '增加', down: '減少', exit: '降到 5% 以下' };

    const renderStockTop = () => {
        const { s, date, conds } = stData;
        const cap = s.sh / 1000;                                             // 股本（張）
        const pct = v => v / cap * 100;
        const held = (s.etf || []).filter(e => e[1] > 0 || e[2] > 0);
        const e20 = stSum(s.e, 20), t20 = stSum(s.t, 20), f20 = stSum(s.f, 20);
        const w = (s.w || []).filter(Boolean), big = w.at(-1), bigChg = w.length > 4 ? big[0] - w.at(-5)[0] : null;
        const active = (s.bb || []).filter(b => !b[7] && b[3] >= date);
        const since = new Date(dayMs(date) - 30 * 864e5).toISOString().slice(0, 10);
        const sales = (s.ins || []).filter(r => r[5] && r[0] >= since);
        const tile = (label, value, sub, cls = '') => `<div><dt>${label}</dt><dd>${value}</dd><small class="${cls}">${sub}</small></div>`;
        const last = s.p.findLastIndex(v => v != null), price = s.p[last], prev = s.p.slice(0, Math.max(last, 0)).findLast(v => v != null);
        const chg = price && prev ? (price / prev - 1) * 100 : null;
        document.getElementById('stock-title').innerHTML = `${stCode} ${instEsc(s.n)} <span class="inst-tag">${s.m ? '上櫃' : '上市'}</span>`
            + (price ? ` <span class="st-price">${price.toLocaleString('zh-TW')} <b class="${instCls(chg)}">${chg == null ? '' : instSign(chg, chg.toFixed(2)) + '%'}</b></span>` : '');
        stockTop.innerHTML = `
            <h2 class="inst-h3">投信目前持股與加減碼（張）</h2>
            ${flStatusHtml(s)}
            <p class="st-conds"><button type="button" class="inst-tag" data-goflow="${stCode}">看期間明細與是哪些 ETF →</button></p>
            <dl class="sc-stats st-tiles">
                ${tile('主動 ETF 持有', `${held.length} 檔`, e20 ? `20 日 ${stSigned(e20)} 張` : '20 日沒有增減', instCls(e20))}
                ${tile('投信持股', s.tp == null ? '—' : `${s.tp.toFixed(1)}%`, `20 日 ${scPct(pct(t20))}`, instCls(t20))}
                ${tile('外資 20 日', scPct(pct(f20)), `${stSigned(f20)} 張`, instCls(f20))}
                ${tile('千張大戶', big ? `${big[0].toFixed(1)}%` : '—', bigChg == null ? '' : `4 週 ${instSign(bigChg, bigChg.toFixed(1))} 個百分點`, bigChg == null ? '' : instCls(bigChg))}
                ${tile('庫藏股', active.length ? '實施中' : s.bb ? `做過 ${s.bb.length} 次` : '沒做過', active.length ? `${BB_PURPOSE[active[0][1]] ?? '其他'}，到 ${stMd(active[0][3])}` : s.bb ? `最近 ${stYmd(s.bb[0][0])}` : '')}
                ${tile('大股東申報賣出', sales.length ? `${sales.length} 筆` : '沒有', '近 30 天')}
            </dl>
            ${s.mask == null ? '<p class="inst-note">近 20 日平均成交值不到 1 千萬元，不在選股表裡。</p>' : `
            <p class="st-conds"><span>符合的選股條件（預設門檻）</span>${conds.map(([id, label], i) => s.mask >> i & 1 ? `<button type="button" class="inst-tag" data-gocond="${id}" title="看還有哪些股票符合">${instEsc(label)}</button>` : '').join('') || '沒有'}</p>`}`;
    };

    // 上下幾張小圖共用時間軸與十字線：股價是線，買賣超是長條（紅買綠賣），大戶是每週一點
    const renderStockChart = () => {
        const width = stockChart.clientWidth;
        if (!stData || !width) return;
        const { s, days: allDays, weeks } = stData;
        const from = Math.max(0, allDays.length - stDays), days = allDays.slice(from), n = days.length;
        const cut = a => a.slice(from);
        const M = { left: 46, right: 10 }, step = (width - M.left - M.right) / n;
        const X = i => M.left + (i + .5) * step;
        const price = cut(s.p), series = { e: cut(s.e), t: cut(s.t), f: cut(s.f), d: cut(s.d) };
        const chips = (s.w || []).map((w, i) => w && { i: days.findLastIndex(d => d <= weeks[i]), v: w[0], d: weeks[i] }).filter(w => w && w.i >= 0);
        const short = v => Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(Math.abs(v) >= 100000 ? 0 : 1)}萬` : instNum(v);
        const head = (name, unit, stat) => `<div class="scale-head"><strong>${name}</strong><span class="scale-unit">（${unit}）</span><span class="scale-stat">${stat}</span></div>`;
        const svg = (h, body) => `<svg width="${width}" height="${h}" viewBox="0 0 ${width} ${h}" aria-hidden="true">${body}<line class="scale-cross" y1="0" y2="${h}" visibility="hidden"/></svg>`;
        const grid = (y, label) => `<line class="scale-grid" x1="${M.left}" x2="${width - M.right}" y1="${y}" y2="${y}"/><text class="scale-tick" x="${M.left - 6}" y="${y + 4}" text-anchor="end">${label}</text>`;
        const line = (pts, Y, h) => {
            const { ticks, digits } = niceTicks(Math.min(...pts.map(p => p.v)), Math.max(...pts.map(p => p.v)), h > 100 ? 4 : 2);
            const lo = ticks[0], hi = ticks.at(-1), y = v => 8 + (hi - v) / (hi - lo) * (h - 16);
            return { y, grid: ticks.map(v => grid(y(v), v.toLocaleString('zh-TW', { minimumFractionDigits: digits, maximumFractionDigits: digits }))).join('') };
        };
        const path = (pts, y) => pts.map((p, k) => `${k ? 'L' : 'M'}${X(p.i).toFixed(1)},${y(p.v).toFixed(1)}`).join('');
        const parts = [];

        const pp = price.map((v, i) => ({ i, v })).filter(p => p.v != null);
        if (pp.length) {
            const H = width < 480 ? 150 : 180, { y, grid: g } = line(pp, null, H);
            // s.bb 新的在前。提前買滿的案件查不到哪天結束，下一案開始就當它結束了，陰影不要疊在一起
            const spans = (s.bb || []).map((b, k, all) => [b[2], k && all[k - 1][2] <= b[3] ? days[days.findIndex(d => d >= all[k - 1][2]) - 1] || '' : b[3]])
                .filter(([a, z]) => z >= days[0] && a <= days.at(-1)).map(([start, end]) => {
                const a = Math.max(0, days.findIndex(d => d >= start)), z = days.findLastIndex(d => d <= end);
                return z < a ? '' : `<rect class="st-bb" x="${X(a) - step / 2}" y="0" width="${(z - a + 1) * step}" height="${H}"/>`;
            }).join('');
            const chg = (pp.at(-1).v / pp[0].v - 1) * 100;
            parts.push(head('股價', '元', `${pp[0].v.toLocaleString('zh-TW')} → <b>${pp.at(-1).v.toLocaleString('zh-TW')}</b> <b class="${instCls(chg)}">${instSign(chg, chg.toFixed(1))}%</b>${spans ? ' <span class="st-key-bb">庫藏股買回期間</span>' : ''}`)
                + svg(H, `${spans}${g}<path class="scale-line" d="${path(pp, y)}" stroke="${SCALE_COLORS.price}"/><circle class="scale-dot" cx="${X(pp.at(-1).i)}" cy="${y(pp.at(-1).v)}" r="4" fill="${SCALE_COLORS.price}"/>`));
        }
        for (const [key, name] of [['e', '主動 ETF 增減'], ['t', '投信買賣超'], ['f', '外資買賣超']]) {
            const a = series[key], up = Math.max(0, ...a), down = Math.min(0, ...a), total = stSum(a, n), H = 74;
            if (!up && !down) { parts.push(head(name, '張', '這段期間沒有')); continue; }
            const y = v => 6 + (up - v) / (up - down) * (H - 12), bw = Math.max(1, Math.min(step - 1, 14));
            const bars = a.map((v, i) => v ? `<rect class="${v > 0 ? 'st-up' : 'st-down'}" x="${(X(i) - bw / 2).toFixed(1)}" width="${bw.toFixed(1)}" y="${Math.min(y(v), y(0)).toFixed(1)}" height="${Math.max(1, Math.abs(y(v) - y(0))).toFixed(1)}"/>` : '').join('');
            // 最大買超、賣超各標一個刻度；離零線太近就不標，免得字疊在一起
            const marks = [up, down].filter(v => v && Math.abs(y(v) - y(0)) >= 14).map(v => grid(y(v), short(v))).join('');
            parts.push(head(name, '張', `合計 <b class="${instCls(total)}">${stSigned(total)}</b>`) + svg(H, `${marks}${grid(y(0), '0')}${bars}`));
        }
        if (chips.length > 1) {
            const H = 84, { y, grid: g } = line(chips, null, H), c = chips.at(-1).v - chips[0].v;
            parts.push(head('千張大戶持股', '%，每週', `${chips[0].v.toFixed(1)} → <b>${chips.at(-1).v.toFixed(1)}</b> <b class="${instCls(c)}">${instSign(c, c.toFixed(1))}</b>`)
                + svg(H, `${g}<path class="scale-line" d="${path(chips, y)}" stroke="${SCALE_COLORS.size}"/>${chips.map(p => `<circle cx="${X(p.i).toFixed(1)}" cy="${y(p.v).toFixed(1)}" r="2.5" fill="${SCALE_COLORS.size}"/>`).join('')}`));
        }
        // 時間軸：每月第一個交易日標月份
        const months = days.map((d, i) => [d, i]).filter(([d, i]) => i && d.slice(5, 7) !== days[i - 1].slice(5, 7));
        const axis = `<svg width="${width}" height="16" aria-hidden="true">${months.map(([d, i]) => `<text class="scale-tick" x="${X(i)}" y="12" text-anchor="middle">${+d.slice(5, 7) === 1 ? `${d.slice(0, 4)}/1` : `${+d.slice(5, 7)}月`}</text>`).join('')}</svg>`;
        stockChart.innerHTML = parts.map(p => `<div class="scale-panel">${p}</div>`).join('') + axis + '<div class="scale-tip" role="status" hidden></div>';
        stockChart.setAttribute('aria-label', `${stCode} ${s.n} 股價、主動 ETF、投信、外資與大戶走勢，按左右鍵逐日查看`);

        const tip = stockChart.querySelector('.scale-tip'), crosses = [...stockChart.querySelectorAll('.scale-cross')];
        let cur = -1;
        const show = i => {
            cur = Math.max(0, Math.min(n - 1, i));
            crosses.forEach(l => { l.setAttribute('x1', X(cur)); l.setAttribute('x2', X(cur)); l.setAttribute('visibility', 'visible'); });
            const prev = price.slice(0, cur).findLast(v => v != null), chg = price[cur] && prev ? (price[cur] / prev - 1) * 100 : null;
            const row = (label, v, cls = instCls(v)) => `<div class="st-tip-row"><span>${label}</span><b class="${cls}">${v}</b></div>`;
            const num = (label, v) => row(label, v == null ? '—' : `${stSigned(v)} 張`, v == null ? '' : instCls(v));
            const w = chips.findLast(c => c.i <= cur);
            tip.innerHTML = `<div class="scale-tip-date">${stYmd(days[cur])}（${'日一二三四五六'[new Date(dayMs(days[cur])).getUTCDay()]}）</div>`
                + row('股價', price[cur] == null ? '沒有成交' : `${price[cur].toLocaleString('zh-TW')}${chg == null ? '' : ` ${instSign(chg, chg.toFixed(1))}%`}`, chg == null ? '' : instCls(chg))
                + num('主動 ETF', series.e[cur]) + num('投信', series.t[cur]) + num('外資', series.f[cur]) + num('自營商', series.d[cur])
                + (w ? row(`千張大戶 ${stMd(w.d)}`, `${w.v.toFixed(1)}%`, '') : '');
            tip.hidden = false;
            const tw = tip.offsetWidth, x = X(cur);
            tip.style.left = `${x + 12 + tw > width ? Math.max(0, x - 12 - tw) : x + 12}px`;
        };
        const hide = () => { cur = -1; tip.hidden = true; crosses.forEach(l => l.setAttribute('visibility', 'hidden')); };
        stockChart.onpointermove = stockChart.onpointerdown = e => show(Math.floor((e.clientX - stockChart.getBoundingClientRect().left - M.left) / step));
        stockChart.onpointerleave = e => { if (e.pointerType === 'mouse') hide(); };      // 觸控放開後留著，讓人讀數字
        stockChart.onblur = hide;
        stockChart.onkeydown = e => {
            const at = cur < 0 ? n - 1 : cur;
            const to = { ArrowLeft: cur < 0 ? at : at - 1, ArrowRight: at + 1, Home: 0, End: n - 1 }[e.key];
            if (to === undefined) return;
            e.preventDefault();
            show(to);
        };
    };

    const renderStockSections = () => {
        const { s, date, weeks } = stData;
        const last = s.p.findLast(v => v != null);
        const sec = (title, body, wide = '') => `<section class="st-sec ${wide}"><h2 class="inst-h3">${title}</h2>${body}</section>`;
        const table = (heads, rows, more = 0) => `<div class="table-container"><table class="inst-table bb-table"><thead><tr>${heads.map((h, i) => `<th scope="col" ${i ? 'class="align-right"' : ''}>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>${more > 0 ? `<button type="button" class="inst-more" data-more>再看 ${more} 筆</button>` : ''}`;
        const fold = (rows, n) => rows.map((r, i) => i < n ? r : r.replace('<tr', '<tr hidden'));
        const td = (v, cls = '') => `<td class="align-right ${cls}">${v}</td>`;
        const num = v => td(stSigned(v), instCls(v));
        const none = t => `<p class="inst-note">${t}</p>`;

        const flow = [['外資', s.f], ['投信', s.t], ['　其中主動 ETF', s.e], ['自營商', s.d]]
            .map(([k, a]) => `<tr><td>${k}</td>${[5, 20, 60].map(n => num(stSum(a, n))).join('')}</tr>`);
        const etf = (s.etf || []).map(([c, lots, w, chg, cost]) => {
            const e = ETF_REGISTRY.find(x => x.code === c), gain = cost && last && lots ? (last / cost - 1) * 100 : null;
            return `<tr><td><button type="button" class="trust-code" data-goetf="${c}" title="看這檔 ETF 的持股">${c}</button><span class="bb-name">${instEsc(e?.shortName || e?.name || '')}</span></td>
                ${td(lots ? stLots(lots) : '<span class="inst-zero">已賣光</span>')}${td(lots ? `${w.toFixed(2)}%` : '—')}${num(chg)}
                <td class="align-right">${cost ? `${cost.toLocaleString('zh-TW')}${gain == null ? '' : `<small class="${instCls(gain)}">${instSign(gain, gain.toFixed(1))}%</small>`}` : '—'}</td></tr>`;
        });
        const chips = (s.w || []).map((w, i) => w && [weeks[i], ...w]).filter(Boolean).reverse()
            .map(([d, a, b, n]) => `<tr><td>${stYmd(d)}</td>${td(`${a.toFixed(2)}%`)}${td(`${b.toFixed(2)}%`)}${td(instNum(n))}</tr>`);
        const done = (s.bb || []).filter(b => b[7]);
        const bb = (s.bb || []).map(([board, why, , end, lots, lo, hi, ok, got, avg, cap]) => `<tr>
            <td>${stYmd(board)}<small>${BB_PURPOSE[why] ?? '其他'}　${lo}～${hi} 元</small></td>${td(stLots(lots))}
            ${ok ? td(`${(got / lots * 100).toFixed(0)}%`, got / lots >= .8 ? 'inst-strong' : '') + td(avg ? avg.toLocaleString('zh-TW') : '—') + td(cap == null ? '—' : `${cap.toFixed(2)}%`)
                : `<td class="align-right" colspan="3">${end >= date ? `執行中，到 ${stMd(end)}${s.prog ? `<small>${stMd(s.prog[0])} 申報已買 ${stLots(s.prog[1])} 張</small>` : ''}` : '沒有申報結果'}</td>`}</tr>`);
        const ins = (s.ins || []).map(([d, who, name, how, lots, sale]) => `<tr><td>${stYmd(d)}<small>${instEsc(who)}　${instEsc(name)}</small></td><td class="align-right ${sale ? 'inst-neg' : ''}">${instEsc(how)}</td>${td(stLots(lots))}</tr>`);
        const bh = (s.bh || []).map(([d, kind, p, prev, lots, who]) => `<tr><td>${stYmd(d)}<small>${instEsc(who)}</small></td>${td(BH_WORD[kind] ?? '其他')}<td class="align-right">${p == null ? '—' : `${p.toFixed(2)}%`}${prev == null ? '' : `<small>前次 ${prev.toFixed(2)}%</small>`}</td>${td(stLots(lots))}</tr>`);

        stockSections.innerHTML = `<div class="st-grid">
            ${sec('主動 ETF', etf.length ? table(['ETF', '持有(張)', '權重', '近 20 日(張)', '估計成本'], fold(etf, 8), etf.length - 8) : none('沒有主動 ETF 持有。'))}
            ${sec('法人買賣超合計（張）', table(['', '5 日', '20 日', '60 日'], flow) + none('投信買賣超包含主動 ETF、共同基金與被動 ETF。'))}
            ${sec('大戶（集保每週）', chips.length ? table(['週', '千張以上', '400 張以上', '股東人數'], fold(chips, 5), chips.length - 5) : none('沒有集保資料。'))}
            ${sec('庫藏股', bb.length ? (done.length ? none(`已結案 ${done.length} 次，平均執行率 ${(done.reduce((a, b) => a + Math.min(b[8] / b[4], 1), 0) / done.length * 100).toFixed(0)}%。`) : '') + table(['決議日', '預定(張)', '執行率', '均價', '佔股本'], fold(bb, 5), bb.length - 5) : none('2000 年以來沒有買過庫藏股。'))}
            ${sec('大股東、董監申報轉讓', ins.length ? table(['申報日', '方式', '張'], fold(ins, 5), ins.length - 5) : none('近幾個月沒有申報。'))}
            ${sec('大量持股申報（5% 以上）', bh.length ? table(['公告日', '類別', '持股', '張'], fold(bh, 5), bh.length - 5) : none('2024 年 5 月以來沒有申報。'))}
        </div>
        <p class="inst-note">資料日期 ${stYmd(date)}。股價是官方收盤價，換算過分割與配股，沒有還原現金股利。主動 ETF 的估計成本用平均成本法推算，開始追蹤以前就持有的算不出來，顯示 —。投信持股比例是券商估計值。申報類最多列最近 12 筆。</p>`;
    };

    const openStock = code => {
        stCode = code;
        stData = null;
        document.getElementById('stock-title').textContent = code;
        stockTop.innerHTML = '<p class="scale-empty"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> 載入中...</p>';
        stockChart.innerHTML = stockSections.innerHTML = '';
        document.getElementById('stock-range').hidden = true;
        if (!stockModal.open) stockModal.showModal();
        document.getElementById('stock-body').scrollTop = 0;
        writeRoute();
        stockPack(code).then(d => {
            if (stCode !== code) return;                    // 等待期間已改開別檔
            const s = d.stocks[code];
            if (!s) { stockTop.innerHTML = `<p class="scale-empty">沒有 ${code} 的資料，這裡只收上市櫃普通股。</p>`; return; }
            stData = { s, date: d.date, days: d.days, weeks: d.weeks, conds: d.conds };
            document.getElementById('stock-range').hidden = false;
            renderStockTop();
            renderStockChart();
            renderStockSections();
        }).catch(() => { if (stCode === code) stockTop.innerHTML = '<p class="scale-empty">載入失敗，請稍後再試。</p>'; });
    };
    stockModal.addEventListener('close', () => {
        if (stockModal.open) return;                        // 關閉事件晚一步才到，這時可能已經開了下一檔
        stCode = stData = null;
        writeRoute();
    });
    stockModal.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        if (b.dataset.n) {
            stDays = Number(b.dataset.n);
            b.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
            renderStockChart();
        } else if ('more' in b.dataset) {
            b.parentElement.querySelectorAll('tr[hidden]').forEach(r => { r.hidden = false; });
            b.remove();
        } else if (b.dataset.goetf) {
            stockModal.close();
            etfSelector.value = b.dataset.goetf;
            etfSelector.dispatchEvent(new Event('change'));
            selectTab(document.getElementById('tabbtn-holdings'));
        } else if (b.dataset.gocond) {
            stockModal.close();
            selectTab(document.getElementById('tabbtn-screen'));
            scApplyRoute(b.dataset.gocond);
        } else if (b.dataset.goflow) {
            stockModal.close();
            searchInput.value = b.dataset.goflow;
            selectTab(document.getElementById('tabbtn-search'));
            handleSearch();
            flowCard.scrollIntoView({ block: 'start' });
        }
    });
    let stockWidth = 0;
    new ResizeObserver(() => {
        if (stockChart.clientWidth === stockWidth) return;      // 只有寬度變了才重畫（重畫本身會改高度）
        stockWidth = stockChart.clientWidth;
        renderStockChart();
    }).observe(stockChart);
    // capture：持股清單整列也能點（開加減碼紀錄），點到代號時只開個股頁
    document.addEventListener('click', e => {
        const b = e.target.closest?.('[data-stock]');
        if (!b) return;
        e.stopPropagation();
        openStock(b.dataset.stock);
    }, true);

    // 股票搜尋：沒有主動 ETF 持有的股票也找得到、也能開個股頁
    let stockNames = null;
    const loadStockNames = () => stockNames ??= fetch('stock/index.json', { cache: 'no-cache' })
        .then(r => r.ok ? r.json() : {}).catch(() => ({}));
    const searchStockBtn = document.getElementById('search-open-stock');

    // ── 股票搜尋：投信買賣狀況（trust_view.py 算好放在 stock/<末兩碼>.json 的 fl）──────────
    // 看的順序：結論 → 主動／被動／一般基金／外資 → 加碼與減碼 → 指數換股 → 還壓在上面的量
    const flowCard = document.getElementById('flow-card');
    const flowBody = document.getElementById('flow-body');
    const flowNow = document.getElementById('flow-now');
    let flCode = null, flData = null, flDays = 20;

    const showFlow = code => {
        if (!code) { flCode = flData = null; flowCard.hidden = true; return; }
        if (code === flCode && flData) return;
        flCode = code;
        flData = null;
        flowCard.hidden = false;
        document.getElementById('flow-title').textContent = code;
        flowNow.innerHTML = '';
        flowBody.innerHTML = '<p class="scale-empty"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> 載入中...</p>';
        stockPack(code).then(d => {
            if (flCode !== code) return;
            const s = d.stocks[code];
            if (!s) { flowBody.innerHTML = `<p class="scale-empty">沒有 ${code} 的資料，這裡只收上市櫃普通股。</p>`; return; }
            flData = { s, date: d.date, days: d.days };
            document.getElementById('flow-title').textContent = `${code} ${s.n}`;
            flowNow.innerHTML = `<h3 class="inst-h3">目前持股與加減碼（張）<small>資料到 ${stMd(d.date)}</small></h3>${flStatusHtml(s)}`;
            renderFlow();
        }).catch(() => { if (flCode === code) flowBody.innerHTML = '<p class="scale-empty">載入失敗，請稍後再試。</p>'; });
    };

    const flSum = a => a.reduce((x, v) => x + (v || 0), 0);
    const flSigned = v => instSign(v, instNum(v));
    const flNum = v => `<td class="align-right ${instCls(v)}">${flSigned(v)}</td>`;
    const flTable = (heads, rows) => `<div class="table-container"><table class="inst-table"><thead><tr>${heads.map((h, i) => `<th scope="col" class="${i ? 'align-right' : ''}${h === '收盤' ? ' inst-hide-sm' : ''}">${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
    const flEtf = c => `<button type="button" class="trust-code" data-goetf="${c}" title="看這檔 ETF 的持股">${c}</button><span class="bb-name">${instEsc(ETF_REGISTRY.find(e => e.code === c)?.shortName ?? '')}</span>`;
    // 目前持股與加減碼（搜尋分頁、個股頁共用）。持有張數是現在的值，走勢用每天的買賣超往回推
    const flSpark = (now, flows) => {
        const hist = [now];
        for (let i = flows.length - 1; i > 0; i--) hist.unshift(hist[0] - flows[i]);
        const top = Math.max(...hist), bottom = Math.min(...hist), w = 90, h = 22;
        const range = Math.max(top - bottom, Math.abs(now) * .05, 1), mid = (top + bottom) / 2;      // 變動不到持股 5% 看起來就該是平的
        const points = hist.map((v, i) => `${(i / (hist.length - 1) * (w - 2) + 1).toFixed(1)},${(h / 2 - (v - mid) / range * (h - 4)).toFixed(1)}`).join(' ');
        return `<svg class="fl-spark ${instCls(hist.at(-1) - hist[0])}" width="${w}" height="${h}" aria-hidden="true"><polyline points="${points}"/></svg>`;
    };
    // 「連 3 天賣」；和狀況的方向相反寫「但近 3 天在賣」，停手／沒動作寫「近 3 天小賣」（同 trust_view.streak_text）
    const flStreak = (label, tone, streak) => {
        const n = Math.abs(streak), word = streak > 0 ? '買' : '賣';
        if (/停手|沒有/.test(label)) return `近 ${n} 天小${word}`;
        return tone === (streak > 0 ? 'inst-neg' : 'inst-pos') ? `但近 ${n} 天在${word}` : `連 ${n} 天${word}`;
    };
    const flStatusHtml = s => {
        const fl = s.fl;
        if (!fl?.st) return '<p class="inst-note">沒有投信持股或買賣紀錄。</p>';
        const zero = Array(40).fill(0);
        const a = fl.a || zero, pa = fl.pa || zero, t = s.t.slice(-40).map(v => v || 0);
        const flows = { a, p: pa, g: t.map((v, i) => v - a[i] - pa[i]), t };
        const [aNow, pNow, gNow] = fl.now;
        const held = { a: aNow, p: pNow, g: gNow, t: gNow == null ? null : aNow + pNow + gNow };
        const rows = [['a', '主動 ETF'], ['p', '被動 ETF'], ['g', '一般基金'], ['t', '投信合計']].map(([key, name]) => {
            const x = flows[key], now = held[key], [label, streak] = fl.st[key];
            const tone = /^(加碼中|轉為加碼|開始加碼)$/.test(label) ? 'inst-pos' : /^(減碼中|轉為減碼|開始減碼)$/.test(label) ? 'inst-neg' : '';
            const approx = key === 'g' || key === 't' ? '<span class="fl-approx">約</span> ' : '';
            return `<tr${key === 't' ? ' class="inst-total-row"' : ''}><td>${name}</td>
                <td class="align-right">${now == null ? '—' : approx + instNum(now)}</td>
                ${flNum(x.at(-1))}${flNum(flSum(x.slice(-5)))}${flNum(flSum(x.slice(-20)))}
                <td class="align-right inst-hide-sm">${now == null ? '' : flSpark(now, x)}</td>
                <td class="align-right"><b class="${tone}">${label}</b>${Math.abs(streak) > 1 ? `<small>${flStreak(label, tone, streak)}</small>` : ''}</td></tr>`;
        });
        const fund = fl.fund, [byBroker, byFund] = fl.gx || [];
        const how = [byBroker == null ? '' : `券商的投信總持股扣掉 ETF（${instNum(byBroker)}）`,
            byFund == null ? '' : `公會月底前十大合計加上之後的買賣超（${instNum(byFund)}）`].filter(Boolean);
        const note = `一般基金沒有每日持股${how.length ? `，持有是推估值：${how.join('、')}${how.length > 1 ? '，取高的' : ''}，都偏低` : '，這檔兩種推估都算不出來，只看得到買賣超'}。`
            + (fund?.lots ? `公會 ${+fund.m.slice(4)} 月底有 ${fund.n} 檔基金把它列進前十大，合計 ${instNum(fund.lots)} 張，主要是 ${fund.top.map(([name, n]) => `${instEsc(name)} ${instNum(n)}`).join('、')}。` : '最新的公會月報沒有基金把它列進前十大。');
        return `<div class="table-container"><table class="inst-table fl-now"><thead><tr><th scope="col">族群</th>${['持有', '今日', '5 日', '20 日', '2 個月走勢', '狀況']
            .map((h, i) => `<th scope="col" class="align-right${i === 4 ? ' inst-hide-sm' : ''}">${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>
            <p class="inst-note">${note}</p>
            ${fund ? flFundHtml(fund) : ''}`;
    };

    // 一般基金每月變化（公會前十大）：歷月合計＋最新月份變動最多的基金
    const flFundHtml = fund => {
        const month = m => `${m.slice(0, 4)}/${+m.slice(4)}`;
        const hist = fund.hist.slice(-12);
        const rows = hist.map(([m, lots, n], i) => `<tr><td>${month(m)}</td><td class="align-right">${instNum(lots)}</td>
            ${i ? flNum(lots - hist[i - 1][1]) : '<td class="align-right">—</td>'}<td class="align-right">${n}</td></tr>`).reverse();
        const cell = (v, none) => `<td class="align-right">${v == null ? `<span class="inst-zero">${none}</span>` : instNum(v)}</td>`;
        const moves = fund.moves.map(([name, before, now]) => `<tr><td class="fl-fund">${instEsc(name)}</td>${cell(before, '未進榜')}${cell(now, '掉出')}${flNum((now || 0) - (before || 0))}</tr>`);
        const head = cols => `<div class="table-container"><table class="inst-table"><thead><tr>${cols.map((h, i) => `<th scope="col"${i ? ' class="align-right"' : ''}>${h}</th>`).join('')}</tr></thead><tbody>`;
        const prev = hist.at(-2);
        return `<details class="flow-daily"><summary>一般基金每月變化：${hist.slice(-3).map(([m, lots]) => `${+m.slice(4)} 月 ${instNum(lots)}`).join(' → ')} 張</summary>
            <div class="st-grid">
                <section class="st-sec">${head(['月份', '前十大合計(張)', '增減', '基金數'])}${rows.join('')}</tbody></table></div></section>
                ${moves.length && prev ? `<section class="st-sec">${head([`${+fund.m.slice(4)} 月變動最多的基金`, `${+prev[0].slice(4)} 月`, `${+fund.m.slice(4)} 月`, '增減'])}${moves.join('')}</tbody></table></div></section>` : ''}
            </div>
            <p class="inst-note">只算基金「前十大持股」：掉出前十大不等於賣光（也可能只是跌價），實際持有會比表上多。每月第 10 個營業日左右更新。</p></details>`;
    };

    const FL_HEADS = ['期間', '收盤', '漲跌', '投信', '主動 ETF', '被動 ETF', '一般基金等', '外資'];

    const renderFlow = () => {
        const { s, date, days } = flData, fl = s.fl || {};
        const n = flDays, d = days.slice(-n), label = { 10: '2 週', 20: '1 個月', 40: '2 個月' }[n];
        const zero = Array(40).fill(0);
        const a = (fl.a || zero).slice(-n), pa = (fl.pa || zero).slice(-n);
        const t = s.t.slice(-n).map(v => v || 0), f = s.f.slice(-n).map(v => v || 0);
        const other = t.map((v, i) => v - a[i] - pa[i]);
        const filled = [];                                             // 沒成交的日子沿用前一天收盤
        s.p.reduce((last, v) => { filled.push(v ?? last); return v ?? last; }, null);
        const p = filled.slice(-n), base = filled.at(-n - 1) ?? p[0];
        const pct = (now, was) => now && was ? (now / was - 1) * 100 : null;
        const pctCell = v => `<td class="align-right ${instCls(v)}">${v == null ? '—' : instSign(v, v.toFixed(1)) + '%'}</td>`;
        const row = (name, idx) => `<tr><td>${name}</td><td class="align-right inst-hide-sm">${p[idx.at(-1)]?.toLocaleString('zh-TW') ?? '—'}</td>
            ${pctCell(pct(p[idx.at(-1)], idx[0] ? p[idx[0] - 1] : base))}${[t, a, pa, other, f].map(x => flNum(flSum(idx.map(i => x[i])))).join('')}</tr>`;

        // 一句結論
        const total = flSum(t), parts = [['主動 ETF', flSum(a)], ['被動 ETF', flSum(pa)], ['一般基金等', flSum(other)]].filter(x => x[1]);
        const bySize = sign => parts.filter(x => Math.sign(x[1]) === sign).sort((x, y) => Math.abs(y[1]) - Math.abs(x[1]));
        const side = v => `${v > 0 ? '買超' : '賣超'} <b class="${instCls(v)}">${instNum(Math.abs(v))}</b> 張`;
        const amount = t.reduce((x, v, i) => x + v * (p[i] || 0), 0) / 1e5;                  // 張 × 元 → 億
        const main = bySize(Math.sign(total)), against = bySize(-Math.sign(total));
        let text = total ? `近 ${label}投信淨${side(total)}（約 ${Math.abs(amount).toFixed(1)} 億）` : `近 ${label}投信沒有淨買賣`;
        if (total && main.length) text += `，主要是${main[0][0]}（${flSigned(main[0][1])}）`;
        if (total && against.length) text += `；${against.map(([k, v]) => `${k}${k.endsWith('ETF') ? ' ' : ''}反向${side(v)}`).join('、')}`;
        const fsum = flSum(f), chg = pct(p.at(-1), base), t5 = flSum(t.slice(-5));
        text += `。外資同期${fsum ? side(fsum) : '沒有淨買賣'}${chg == null ? '' : `，股價 ${instSign(chg, chg.toFixed(1))}%`}。`;
        if (total && Math.sign(t5) === -Math.sign(total) && Math.abs(t5) >= Math.max(50, Math.abs(total) * .1)) text += `<strong>最近 5 天投信轉為${side(t5)}。</strong>`;

        const tile = (name, v, sub = '') => `<div><dt>${name}</dt><dd class="${instCls(v)}">${flSigned(v)}</dd><small>${sub}</small></div>`;

        const weeks = [];
        d.forEach((day, i) => {
            const key = dayMs(day) - (new Date(dayMs(day)).getUTCDay() + 6) % 7 * 864e5;      // 那一週的星期一
            if (weeks.at(-1)?.key !== key) weeks.push({ key, idx: [] });
            weeks.at(-1).idx.push(i);
        });
        const span = idx => idx.length > 1 ? `${stMd(d[idx[0]])}<span class="inst-hide-sm">–${stMd(d[idx.at(-1)])}</span>` : stMd(d[idx[0]]);
        const all = d.map((_, i) => i);
        const weekRows = [...weeks.map(w => row(span(w.idx), w.idx)), row('<b>合計</b>', all).replace('<tr', '<tr class="inst-total-row"')];
        const dayRows = all.toReversed().map(i => row(stMd(d[i]), [i]));

        // 主動 ETF 加碼與減碼：[ETF, 期初, 期末, 賣, 賣均價, 賣出損益%, 買, 買均價, 判讀]
        const etfRows = fl.etf?.[n] || [];
        const tags = x => x.filter(k => k !== '加碼' && k !== '減碼').map(k => `<span class="inst-tag">${k}</span>`).join('');
        const etfTable = buying => {
            const rows = etfRows.filter(r => (r[2] !== r[1] || r[3] && r[6]) && (r[2] > r[1]) === buying).sort((x, y) => Math.abs(y[2] - y[1]) - Math.abs(x[2] - x[1]));
            if (!rows.length) return `<p class="inst-note">這段期間沒有主動 ETF ${buying ? '加碼' : '減碼'}。</p>`;
            return flTable(['ETF', '淨張數', buying ? '買均價' : '賣均價', '持有'], rows.map(([c, start, end, sold, sellPx, pl, bought, buyPx, k]) => {
                const price = buying ? buyPx : sellPx;
                const both = sold && bought ? `<small>買 ${instNum(bought)}／賣 ${instNum(sold)}</small>` : '';
                return `<tr><td>${flEtf(c)}${tags(k)}</td><td class="align-right ${instCls(end - start)}">${flSigned(end - start)}${both}</td>
                    <td class="align-right">${price?.toLocaleString('zh-TW') ?? '—'}${!buying && pl != null ? `<small class="${instCls(pl)}">${instSign(pl, pl)}%</small>` : ''}</td>
                    <td class="align-right">${end ? instNum(end) : '<span class="inst-zero">已賣光</span>'}</td></tr>`;
            }));
        };

        // 還壓在上面的量
        const last = p.at(-1), held = fl.hold || [], weight = Object.fromEntries((s.etf || []).map(e => [e[0], e[2]]));
        const topRows = held.slice(0, 8).map(([c, lots, cost, seeded]) =>
            `<tr><td>${flEtf(c)}</td><td class="align-right">${instNum(lots)}</td><td class="align-right">${weight[c] ? weight[c].toFixed(2) + '%' : '—'}</td>
                <td class="align-right">${cost ? cost.toLocaleString('zh-TW') + (seeded ? '~' : '') : '—'}</td>${pctCell(pct(last, cost))}</tr>`);
        const sl = fl.sl;
        const notes = [...(fl.sn || []),
            fl.pm ? `${stYmd(fl.pm)} 以前有些被動 ETF 缺存檔，那段的被動買賣會算在「一般基金等」。` : '',
            fl.old ? `持股還沒更新到最新：${fl.old.map(([c, day]) => `${c}（到 ${stMd(day)}）`).join('、')}` : ''].filter(Boolean);

        flowBody.innerHTML = `
            <p class="flow-summary">${text}</p>
            <dl class="sc-stats st-tiles">
                ${tile('投信', total, `${instSign(amount, amount.toFixed(1))} 億`)}${tile('主動 ETF', flSum(a))}${tile('被動 ETF', flSum(pa))}${tile('一般基金等', flSum(other))}${tile('外資', fsum)}
            </dl>
            ${sl ? `<div class="flow-alert"><strong>停損週訊號</strong>：近 5 天投信賣掉原持股 ${sl.sold}%，賣價比近 40 天買超日的均價低 15% 以上。
                歷史上類似情況，之後 20 個交易日再淨賣：一半不超過 <b>${instNum(sl.mid)}</b> 張、四分之三不超過 <b>${instNum(sl.high)}</b> 張（推估，只有一年樣本）。</div>` : ''}
            <h3 class="inst-h3">每週（張）</h3>
            ${flTable(FL_HEADS, weekRows)}
            <details class="flow-daily"><summary>逐日明細</summary>${flTable(['日期', ...FL_HEADS.slice(1)], dayRows)}</details>
            <div class="st-grid">
                <section class="st-sec"><h3 class="inst-h3 inst-buy">主動 ETF 加碼</h3>${etfTable(true)}</section>
                <section class="st-sec"><h3 class="inst-h3 inst-sell">主動 ETF 減碼</h3>${etfTable(false)}</section>
                <section class="st-sec"><h3 class="inst-h3">被動 ETF 與指數換股</h3>
                    <p class="inst-note">${fl.ph ? `目前持有：${fl.ph.map(([c, lots]) => `${c} ${instNum(lots)} 張`).join('、')}` : '收錄的被動 ETF 目前沒有持有。'}</p>
                    ${fl.pn ? `<ul class="flow-notes">${fl.pn.map(x => `<li>${instEsc(x)}</li>`).join('')}</ul>` : ''}
                </section>
                <section class="st-sec"><h3 class="inst-h3">主動 ETF 主要持有者</h3>
                    ${topRows.length ? flTable(['持有最多的主動 ETF', '張', '權重', '估計成本', '帳面'], topRows) : '<p class="inst-note">沒有主動 ETF 持有。</p>'}
                </section>
            </div>
            ${notes.length ? `<ul class="flow-notes">${notes.map(x => `<li>${instEsc(x)}</li>`).join('')}</ul>` : ''}
            <p class="inst-note">資料日期 ${stYmd(date)}。「一般基金等」＝投信買賣超 − 主動 ETF − 被動 ETF（收錄規模 500 億以上的 15 檔），主要是共同基金，也含沒收錄的小型被動 ETF。被動 ETF 因申購造成的整份清單縮放不算買賣。「停損?」「換股?」「贖回?」是照規則推測，不是事實；均價與成本用收盤價推算，「~」表示追蹤前就持有、用首日收盤代替。</p>`;
    };

    document.getElementById('flow-period').addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        flDays = Number(b.dataset.n);
        b.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
        if (flData) renderFlow();
    });
    flowCard.addEventListener('click', e => {
        const b = e.target.closest('button[data-goetf]');
        if (!b) return;
        etfSelector.value = b.dataset.goetf;
        etfSelector.dispatchEvent(new Event('change'));
        selectTab(document.getElementById('tabbtn-holdings'));
    });

    // 經理人卡片放大圖（原生 <dialog>）：按鈕以 command="show-modal" 宣告式開啟（見 index.html）；
    // 點圖片或背景任何地方都關閉（沿用舊行為），Esc 由瀏覽器處理
    const lightbox = document.getElementById('lightbox');
    if (lightbox) {
        lightbox.addEventListener('click', () => lightbox.close());
        // 不支援 Invoker Commands 的瀏覽器（Safari 26.2 以前等）才補 click；支援的瀏覽器若也綁會重複觸發
        if (!('commandForElement' in HTMLButtonElement.prototype)) {
            document.getElementById('manager-card-btn')?.addEventListener('click', () => lightbox.showModal());
        }
    }

    const loadHistory = () => {
        if (historyData) return Promise.resolve(historyData);
        if (historyPromise) return historyPromise;
        const splitsReady = fetch('stock_splits.json', { cache: 'no-cache' })
            .then(r => r.ok ? r.json() : {})
            .then(d => { splitActions = d.actions || {}; })
            .catch(() => {});
        historyPromise = fetch('history.json', { cache: 'no-cache' })
            .then(r => r.ok ? r.json() : {})
            .then(d => splitsReady.then(() => d))
            .then(d => { historyData = d; return d; })
            .catch(() => { historyData = {}; return {}; });
        return historyPromise;
    };

    const fmt = n => Number(Math.abs(n)).toLocaleString('zh-TW');

    const openHistoryModal = (code, name, shares) => {
        modalTitle.innerHTML = `<i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i> ${code} ${name} <span style="color:var(--text-secondary);font-size:0.82em;font-weight:400;margin-left:0.4em;">@ ${currentEtfId}</span>`;
        modalBody.innerHTML = '<p style="color:var(--text-secondary);text-align:center;padding:1rem;"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> 載入中...</p>';
        openModal();

        loadHistory().then(data => {
            const records = data?.[currentEtfId]?.[code] || [];
            if (!records.length) {
                modalBody.innerHTML = `
                    <div style="text-align:center;padding:2rem 1rem;color:var(--text-secondary);">
                        <i class="fa-solid fa-circle-info" style="font-size:2rem;opacity:0.4;display:block;margin-bottom:0.75rem;"></i>
                        近期無加減碼紀錄
                        <p style="font-size:0.78rem;margin-top:0.5rem;opacity:0.6;">（${currentEtfId} 對 ${code} ${name} 尚未出現股數變動）</p>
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

            // 配股／分割前的股數乘上倍數再加總，累計才是同一種單位；各列仍是當時實際股數
            const actions = splitActions[code] || [];
            const toNow = d => actions.reduce((f, [day, k]) => d < day ? f * k : f, 1);
            const applied = actions.filter(([day]) => records.some(r => r[0] < day));
            const totalShares = Math.round(records.reduce((s, r) => s + r[1] * toNow(r[0]), 0));
            const totalAmount = records.reduce((s, r) => s + r[2], 0);
            const totalSharesColor = totalShares >= 0 ? '#ff4d4d' : '#4ade80';
            const totalSharesSign = totalShares >= 0 ? '+' : '-';
            const totalAmtColor = totalAmount >= 0 ? '#ff4d4d' : '#4ade80';
            const totalAmtSign = totalAmount >= 0 ? '+' : '-';

            // 紀錄只有「變動」，開始記錄前就有的部位不在加總裡，所以淨加減可以是負的；用目前持股回推期初一起顯示
            let startShares = Math.round(shares - totalShares);
            if (applied.length && Math.abs(startShares) < 10) startShares = 0;   // 倍數四捨五入留下的幾股零頭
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

    // 點擊累計金額排行的 ETF 數 badge 開啟 modal，列出該股有變動的所有 ETF
    const openAmountEtfsModal = (row) => {
        modalTitle.innerHTML = `<i class="fa-solid fa-coins" style="color:#facc15;"></i> ${row.code} ${row.name} <span style="color:var(--text-secondary);font-size:0.82em;font-weight:400;margin-left:0.4em;">變動 ETF 清單</span>`;

        // 依加減碼金額簽號值由大到小排序：買最多放上面、賣最多放下面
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


    // ── 套用網址 hash（放最後：分頁的載入函式都定義好了）─────────────
    const applyRoute = () => {
        const r = parseRoute();
        const etf = (r.etf || '').toUpperCase();
        if (ETF_REGISTRY.some(e => e.code === etf) && etfSelector.value !== etf) {
            etfSelector.value = etf;
            etfSelector.dispatchEvent(new Event('change'));
        }
        const detf = (r.detf || '').toUpperCase();
        if (ETF_KIND[r.dtype] && /^[0-9A-Z]{4,8}$/.test(detf)) {
            if (r.dtype !== digestType || detf !== digestEtf) {
                digestEtf = detf;
                digestType = r.dtype;
                digestData = null;
                digestCurrentDate = null;
                syncDigestPickers();
            }
        } else if (DIGEST_FILES[r.dtype] && (r.dtype !== digestType || digestEtf)) {
            digestEtf = '';
            digestType = r.dtype;
            digestData = null;
            digestCurrentDate = null;   // 換報告類型：沒指定日期就看最新一份
            syncDigestPickers();
        }
        if (/^\d{4}-\d{2}-\d{2}$/.test(r.ddate || '')) digestCurrentDate = r.ddate;
        if (r.tab === 'screen') scApplyRoute(r.sc);
        if (r.tab === 'search' && r.q && r.q !== searchInput.value.trim()) { searchInput.value = r.q; handleSearch(); }
        const btn = tabBtns.find(b => b.dataset.tab === (r.tab || (etf ? 'holdings' : '')));
        if (btn && (btn.dataset.tab !== activeTab || btn.dataset.tab === 'digest')) selectTab(btn);
        if (/^\d{4}$/.test(r.stock || '')) { if (r.stock !== stCode) openStock(r.stock); }
        else if (stCode) stockModal.close();
    };
    applyRoute();
    routeReady = true;
    writeRoute();
    window.addEventListener('hashchange', applyRoute);   // 同一頁再點通知連結、或手動改網址
});
