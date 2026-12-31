// js/tabs/holdings.js — 首頁持股清單、歷史快照、成本價、配息、績效排名與經理人燈箱
import { loadManifest, loadPerformance } from '../core/api.js';
import {
    announceSort, esc, formatNumber, renderDiff, renderFlowNote, renderFlowTag,
    renderScaleButtons, renderStatus, setAriaSort, stockBtn,
} from '../core/fmt.js';
import { app } from '../core/state.js';
import { showNoDataModal } from '../modals/history-modal.js';

export function initHoldings() {
    const ETF_REGISTRY = app.registry;
    const tbody = document.getElementById('holdings-body');
    const thDiffAmount = document.getElementById('th-diff-amount');
    const thStatus = document.getElementById('th-status');
    const thDiffShares = document.getElementById('th-diff-shares');
    const thWeight = document.getElementById('th-weight');
    const etfSelector = document.getElementById('etf-selector');

    let sortMode = 'weight';
    let diffAmountDir = 1;
    let diffSharesDir = 1;
    let statusDir = 1;
    let globalData = [];
    let costBasisData = null;
    let currentEtfId = null;
    let currentDate = 'latest';

    const statusRank = (h) => {
        const prev = h.prevShares ?? 0, curr = h.shares;
        if (prev === 0 && curr > 0) return 4;
        if (curr > prev && prev > 0) return 3;
        if (curr === prev) return 2;
        if (curr < prev && curr > 0) return 1;
        if (curr === 0 && prev > 0) return 0;
        return 2;
    };

    const renderTable = (holdings) => {
        tbody.replaceChildren();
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
            tr.addEventListener('click', () => {
                app.openHistoryModal(holding.code, holding.name, holding.shares);
            });
            tr.classList.add('row-enter');
            tr.style.setProperty('--enter-delay', `${Math.min(0.1 + index * 0.02, 1)}s`);

            const weightDisplay = (() => {
                const prev = holding.yestWeight, curr = holding.todayWeight;
                if (!curr && curr !== 0) return '-';
                if (!prev && prev !== 0) return `<span class="weight-pill">${curr}%</span>`;
                if (prev === curr) return `<span class="weight-pill">${curr}%</span>`;
                const color = curr > prev ? '#ff4d4d' : '#4ade80';
                return `<span style="color:#9ca3af;font-size:0.8em;">${prev}%</span> <span style="color:${color};">→</span> <span class="weight-pill">${curr}%</span>`;
            })();

            const sharesDisplay = (() => {
                const prev = holding.prevShares ?? 0, curr = holding.shares;
                const unit = holding.isFutures ? ' 口' : '';
                if (prev === 0 || prev === curr) return `<span>${formatNumber(curr)}${unit}</span>`;
                const color = curr > prev ? '#ff4d4d' : '#4ade80';
                return `<span style="color:#9ca3af;font-size:0.8em;">${formatNumber(prev)}</span> <span style="color:${color};">→</span> <span style="font-weight:600;">${formatNumber(curr)}${unit}</span>`;
            })();

            const costDisplay = (() => {
                const rec = costBasisData?.[currentEtfId]?.[String(holding.code)];
                if (!rec || !rec.avgCost) {
                    return { cost: '<span style="color:#6b7280;font-size:0.85em;">無紀錄</span>', ret: '<span style="color:#6b7280;">—</span>' };
                }
                const cost = rec.avgCost;
                const costTxt = `<span title="起算日 ${rec.since || '—'}">$${formatNumber(cost, 2)}</span>`;
                if (!holding.price || holding.shares <= 0) {
                    return { cost: costTxt, ret: '<span style="color:#6b7280;">—</span>' };
                }
                const pct = (holding.price - cost) / cost * 100;
                const color = pct >= 0 ? '#ff4d4d' : '#4ade80';
                return { cost: costTxt, ret: `<span style="color:${color};font-weight:600;">${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%</span>` };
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

    const sortHeaders = () => [thWeight, thStatus, thDiffShares, thDiffAmount];
    const resetHeaderIcons = () => setAriaSort(sortHeaders(), thWeight, 1);

    const applySortAndRender = () => {
        const sorters = {
            amount: [thDiffAmount, diffAmountDir, (a, b) => b.diffAmount - a.diffAmount],
            shares: [thDiffShares, diffSharesDir, (a, b) => b.diffShares - a.diffShares],
            status: [thStatus, statusDir, (a, b) => statusRank(b) - statusRank(a)],
            weight: [thWeight, 1, (a, b) => b.todayWeight - a.todayWeight],
        };
        const [th, dir, desc] = sorters[sortMode] || sorters.weight;
        setAriaSort(sortHeaders(), th, dir);
        renderTable(globalData.toSorted((a, b) => dir * desc(a, b)));
    };

    fetch('cost_basis.json', { cache: 'no-cache' })
        .then(r => (r.ok ? r.json() : null))
        .then(data => {
            costBasisData = data || {};
            if (globalData.length) applySortAndRender();
        })
        .catch(() => { costBasisData = {}; });

    thDiffAmount.querySelector('button').addEventListener('click', () => {
        if (sortMode === 'amount') {
            if (diffAmountDir === 1) diffAmountDir = -1;
            else { sortMode = 'weight'; diffAmountDir = 1; }
        } else { sortMode = 'amount'; diffAmountDir = 1; }
        applySortAndRender();
        announceSort(sortMode === 'amount' ? thDiffAmount : thWeight);
    });
    thDiffShares.querySelector('button').addEventListener('click', () => {
        if (sortMode === 'shares') {
            if (diffSharesDir === 1) diffSharesDir = -1;
            else { sortMode = 'weight'; diffSharesDir = 1; }
        } else { sortMode = 'shares'; diffSharesDir = 1; }
        applySortAndRender();
        announceSort(sortMode === 'shares' ? thDiffShares : thWeight);
    });
    thStatus.querySelector('button').addEventListener('click', () => {
        if (sortMode === 'status') {
            if (statusDir === 1) statusDir = -1;
            else { sortMode = 'weight'; statusDir = 1; }
        } else { sortMode = 'status'; statusDir = 1; }
        applySortAndRender();
        announceSort(sortMode === 'status' ? thStatus : thWeight);
    });

    const ETF_DIST = Object.fromEntries(ETF_REGISTRY.map(e => [e.code, e.dist.freq]));
    const ETF_RISK = Object.fromEntries(ETF_REGISTRY.map(e => [e.code, e.risk]));
    const perfReady = loadPerformance();

    const showDist = async (etfId) => {
        const el = document.getElementById('stat-dist-next');
        const perf = await perfReady;
        if (etfId !== currentEtfId || currentDate !== 'latest') return;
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

    const showRisk = (etfId) => {
        const el = document.getElementById('stat-risk');
        if (el) el.textContent = ETF_RISK[etfId] || '—';
    };

    etfSelector.innerHTML = ETF_REGISTRY.map(e => `<option value="${e.code}">${e.code} ${e.fullName}</option>`).join('');
    const initialEtf = (app.parseRoute().etf || '').toUpperCase();
    if (ETF_REGISTRY.some(e => e.code === initialEtf)) etfSelector.value = initialEtf;

    const refreshDatePicker = (etfId) => {
        const picker = document.getElementById('date-picker');
        if (!picker) return;
        loadManifest().then(m => {
            const etfDates = (m.etfs && m.etfs[etfId]) ? m.etfs[etfId] : [];
            const sorted = etfDates.toSorted().reverse();
            const prevValue = picker.value;
            picker.innerHTML = '<option value="latest">最新</option>'
                + sorted.map(d => `<option value="${d}">${d}</option>`).join('');
            if (prevValue && (prevValue === 'latest' || sorted.includes(prevValue))) {
                picker.value = prevValue;
            } else {
                picker.value = 'latest';
                currentDate = 'latest';
            }
        });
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
            elScale.innerHTML = renderScaleButtons(fmtZhang(meta.totalShares || 0), `${(meta.totalMarketCap || 0).toFixed(2)}億`);
            elScale.style.display = '';
        }
        showRisk(etfId);
        const elDistFreq = document.getElementById('stat-dist-freq');
        const elDistNext = document.getElementById('stat-dist-next');
        if (elDistFreq) elDistFreq.textContent = ETF_DIST[etfId] || '待確認';
        if (elDistNext) elDistNext.textContent = '';
        const managerCardBtn = document.getElementById('manager-card-btn');
        if (managerCardBtn) managerCardBtn.hidden = true;
        applySortAndRender();
    };

    const loadSnapshot = (etfId, date) => {
        currentEtfId = etfId;
        app.currentEtfId = etfId;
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

    const loadData = (etfId) => {
        currentEtfId = etfId;
        app.currentEtfId = etfId;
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
                        ? `<span style="color:#6b7280;font-size:0.82em;margin-left:0.3em;">(${meta.priceDate})</span>` : '';
                    let priceChangeStr = '';
                    if (meta.priceChange != null && meta.priceChange !== 0) {
                        const pc = meta.priceChange;
                        const pcSign = pc >= 0 ? '+' : '';
                        const pcColor = pc >= 0 ? '#ff4d4d' : '#4ade80';
                        let amtStr = '';
                        if (meta.prevPrice > 0) {
                            const amt = Number(meta.etfPrice) - Number(meta.prevPrice);
                            amtStr = `${amt >= 0 ? '+' : ''}${amt.toFixed(2)}, `;
                        }
                        priceChangeStr = ` <span style="color:${pcColor};font-weight:600;font-size:0.92em;">(${amtStr}${pcSign}${pc.toFixed(2)}%)</span>`;
                    }
                    const priceStr = meta.etfPrice
                        ? ` &nbsp;|&nbsp; <i class="fa-solid fa-dollar-sign"></i> 股價：<span style="color:#60a5fa;font-weight:bold;">${Number(meta.etfPrice).toFixed(2)}</span>${priceChangeStr}${priceDateStr}` : '';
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
                const elLastUpdate = document.getElementById('last-update-time');
                if (elLastUpdate) {
                    const dataDateStr = meta.dataDate
                        ? `<span style="font-weight:600;color:var(--text-primary);">持股資料日期：${meta.dataDate}</span>　` : '';
                    const lastUpdateStr = meta.lastUpdate ? `最後更新：${meta.lastUpdate}` : '';
                    const GLOBAL_ETFS = ETF_REGISTRY.filter(e => e.t1).map(e => e.code);
                    const delayNote = GLOBAL_ETFS.includes(etfId)
                        ? '　<span style="color:#6b7280;font-size:0.78em;">（海外ETF，資料比台灣ETF晚1個交易日）</span>' : '';
                    elLastUpdate.innerHTML = dataDateStr + lastUpdateStr + delayNote;
                }
                const elScale = document.getElementById('etf-scale-info');
                if (elScale && meta.totalShares != null) {
                    const fmtZhang = n => n >= 10000 ? `${(n / 10000).toFixed(1)}萬張` : `${n.toLocaleString()}張`;
                    const sharesNow = meta.totalShares || 0, sharesPrev = meta.prevTotalShares || 0;
                    const sharesDiff = sharesNow - sharesPrev;
                    let sharesDiffStr = '';
                    if (sharesDiff !== 0 && sharesPrev > 0) {
                        const arrow = sharesDiff > 0 ? '↑' : '↓';
                        const color = sharesDiff > 0 ? '#ff4d4d' : '#4ade80';
                        sharesDiffStr = ` <span style="color:${color};font-weight:700;">(${arrow}${fmtZhang(Math.abs(sharesDiff))}, ${sharesDiff > 0 ? '+' : ''}${(sharesDiff / sharesPrev * 100).toFixed(1)}%)</span>`;
                    }
                    const capNow = meta.totalMarketCap || 0, capPrev = meta.prevTotalMarketCap || 0;
                    const capDiff = capNow - capPrev;
                    let capDiffStr = '';
                    if (Math.abs(capDiff) >= 0.01 && capPrev > 0) {
                        const arrow = capDiff > 0 ? '↑' : '↓';
                        const color = capDiff > 0 ? '#ff4d4d' : '#4ade80';
                        capDiffStr = ` <span style="color:${color};font-weight:700;">(${arrow}${Math.abs(capDiff).toFixed(2)}億, ${capDiff > 0 ? '+' : ''}${(capDiff / capPrev * 100).toFixed(1)}%)</span>`;
                    }
                    elScale.innerHTML = renderScaleButtons(`${fmtZhang(sharesNow)}${sharesDiffStr}`, `${capNow.toFixed(2)}億${capDiffStr}`) + renderFlowNote(meta, sharesDiff, sharesPrev);
                    elScale.style.display = '';
                } else if (elScale) {
                    elScale.style.display = 'none';
                }

                const elAA = document.getElementById('etf-asset-alloc');
                const aa = meta.assetAllocation;
                if (elAA && aa && aa.stockPct != null) {
                    const parts = [
                        { k: '股票', v: aa.stockPct, c: '#3b82f6' },
                        { k: aa.cashEstimated ? '現金及其他(推算)' : '現金', v: aa.cashPct, c: '#22c55e' },
                        { k: '附買回債券', v: aa.repoBondPct, c: '#f59e0b' },
                        { k: '期貨保證金', v: aa.futuresMarginPct, c: '#8b5cf6' },
                        { k: '應收付證券款', v: aa.netReceivablePct, c: '#94a3b8' },
                        { k: '未列項目(推算)', v: Math.abs(aa.unlistedPct ?? 0) >= 1 ? aa.unlistedPct : null, c: '#64748b' },
                    ].filter(s => s.v != null && Math.abs(s.v) > 0.005);
                    const segDefs = parts.filter(s => s.v > 0);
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
                        // 轉倉那幾天同一契約有兩個月份：合成一筆，口數變化才對得上（與 asset_allocation.merge_futures 相同）
                        const byCode = {};
                        aa.futures.forEach(f => (byCode[f.code] ??= []).push(f));
                        const merged = Object.values(byCode).map(rows => rows.length === 1 ? rows[0] : {
                            ...rows[0],
                            contracts: rows.every(f => Number.isInteger(f.contracts)) ? rows.reduce((a, f) => a + f.contracts, 0) : null,
                            weight: rows.every(f => f.weight != null) ? +rows.reduce((a, f) => a + f.weight, 0).toFixed(2) : null,
                        });
                        const list = merged.map(f => {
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
                    let optNote = '';
                    if (aa.options?.length) {
                        const top = aa.options.toSorted((a, b) => Math.abs(b.weight || 0) - Math.abs(a.weight || 0)).slice(0, 3);
                        const list = top.map(o => `${esc(o.name)} <b>${o.contracts < 0 ? '賣出' : '買進'} ${Math.abs(o.contracts || 0).toLocaleString()} 口</b>`).join('、')
                            + (aa.options.length > 3 ? ` 等 ${aa.options.length} 種` : '');
                        const sold = aa.options.every(o => o.contracts < 0 && o.name.includes('買權'));
                        optNote = `<div style="margin-top:5px;font-size:0.82em;color:#f472b6;"><i class="fa-solid fa-hand-holding-dollar"></i> 選擇權：${list}（${aa.source === 'ctbc' ? '曝險' : '市值'} ${aa.optionsPct}%${sold ? '；收權利金，指數漲過履約價的部分賺不到' : ''}）</div>`;
                    }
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
                const managerCardBtn = document.getElementById('manager-card-btn');
                if (managerCardBtn) managerCardBtn.hidden = etfId !== '00981A';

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

    const selectEtf = (id) => {
        if (!ETF_REGISTRY.some(e => e.code === id)) return;
        if (etfSelector.value !== id) etfSelector.value = id;
        loadData(id);
        refreshDatePicker(id);
        document.querySelectorAll('.ytd-item').forEach(el => {
            el.classList.toggle('ytd-item-active', el.dataset.etf === id);
        });
        app.writeRoute();
    };
    app.selectEtf = selectEtf;

    etfSelector.addEventListener('change', e => selectEtf(e.target.value));
    document.getElementById('date-picker')?.addEventListener('change', e => {
        const v = e.target.value;
        if (v === 'latest') loadData(currentEtfId);
        else loadSnapshot(currentEtfId, v);
    });
    document.getElementById('etf-scale-info')?.addEventListener('click', (e) => {
        const b = e.target.closest('.scale-open');
        if (b) app.openScaleModal(currentEtfId, b.dataset.metric);
    });

    // 經理人卡片放大圖
    const lightbox = document.getElementById('lightbox');
    if (lightbox) {
        lightbox.addEventListener('click', () => lightbox.close());
        if (!('commandForElement' in HTMLButtonElement.prototype)) {
            document.getElementById('manager-card-btn')?.addEventListener('click', () => lightbox.showModal());
        }
    }

    loadData(etfSelector.value);
    refreshDatePicker(etfSelector.value);

    // ── 績效排名（performance.json）──────────
    const ALL_ETFS = ETF_REGISTRY.map(e => ({ id: e.code, name: e.name }));
    const signPct = v => `${v >= 0 ? '+' : ''}${v.toFixed(2)}%`;
    const upDown = v => v >= 0 ? '#ff4d4d' : '#4ade80';

    perfReady.then(perf => {
        const list = document.getElementById('ytd-ranking-list');
        if (!perf) {
            list.textContent = '績效資料暫時讀不到，請稍後重新整理。';
            return;
        }
        const cur = etfSelector.value;
        [...etfSelector.options]
            .sort((a, b) => (perf.aum[b.value] || 0) - (perf.aum[a.value] || 0))
            .forEach(o => etfSelector.appendChild(o));
        etfSelector.value = cur;

        const lastYear = perf.asof.slice(0, 4) !== String(new Date().getFullYear());
        const labelOf = p => p.key === 'ytd' && lastYear ? `${perf.asof.slice(0, 4)} 全年` : p.label;

        list.innerHTML = '';
        const gone = Object.entries(perf.gone || {}).map(([id, name]) => ({ id, name: `${name}（已下市）`, gone: true }));
        const items = [...ALL_ETFS, ...gone].filter(e => perf.r[e.id]).map(e => {
            const el = document.createElement('button');
            el.type = 'button';
            el.className = 'ytd-item';
            el.disabled = !!e.gone;
            el.dataset.etf = e.id;
            el.classList.toggle('ytd-item-active', e.id === etfSelector.value);
            el.innerHTML = `<span class="ytd-rank"></span><span class="ytd-etf-id">${e.id}</span>
                <span class="ytd-etf-name">${esc(e.name)}</span><span class="ytd-value"${e.gone ? ' style="white-space:nowrap"' : ''}></span>`;
            el.addEventListener('click', () => selectEtf(e.id));
            return { id: e.id, el, gone: e.gone };
        });
        const bench = document.createElement('div');
        bench.className = 'ytd-item ytd-bench';
        bench.innerHTML = '<i class="fa-solid fa-chart-line" aria-hidden="true"></i><span class="ytd-etf-name">大盤</span><span class="ytd-value"></span>';

        const move = Object.hasOwn(Element.prototype, 'moveBefore')
            ? el => (el.parentNode === list ? list.moveBefore(el, null) : list.append(el))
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
                    const cut = perf.cut?.[key]?.[id];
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
                    order.splice(beat, 0, bench);
                } else bench.remove();
                [...order, ...none.map(x => x.el)].forEach(move);
            };
            const still = first || matchMedia('(prefers-reduced-motion: reduce)').matches;
            if (!still && list.startViewTransition) list.startViewTransition(update).ready.catch(() => {});
            else update();
            shown = has.length;
            syncToggle();
            const summary = market == null ? '' : `${has.length} 檔裡 ${beat} 檔贏過大盤`;
            document.getElementById('twii-ytd-display').textContent = summary;
            const missing = none.filter(x => !x.gone).length;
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
}
