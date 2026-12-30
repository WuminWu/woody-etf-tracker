// js/tabs/search.js — 股票搜尋 ＋ 投信買賣狀況（trust_view.py 產生 stock/<末兩碼>.json 的 fl）
import { loadStockNames, stockPack } from '../core/api.js';
import {
    dayMs, flNum, flSigned, flStatusHtml, flSum, instCls, instEsc, instNum, instSign, stMd, stYmd,
} from '../core/fmt.js';
import { app } from '../core/state.js';
import { loadCrossData } from './cross.js';

let initialized = false;
let searchInput, clearBtn, searchStatus, searchEmptyState, searchTable, searchBody, searchResultTitle, searchStockBtn;
let flowCard, flowBody, flowNow;
let flCode = null, flData = null, flDays = 20;

const FL_HEADS = ['期間', '收盤', '漲跌', '投信', '主動 ETF', '被動 ETF', '一般基金等', '外資', '自營商'];
const flTable = (heads, rows) => `<div class="table-container"><table class="inst-table"><thead><tr>${heads.map((h, i) => `<th scope="col" class="${i ? 'align-right' : ''}${h === '收盤' ? ' inst-hide-sm' : ''}">${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
const flEtf = c => `<button type="button" class="trust-code" data-goetf="${c}" title="看這檔 ETF 的持股">${c}</button><span class="bb-name">${instEsc(app.registry.find(e => e.code === c)?.shortName ?? '')}</span>`;

const renderFlow = () => {
    const { s, date, days } = flData, fl = s.fl || {};
    const n = flDays, d = days.slice(-n), label = { 10: '2 週', 20: '1 個月', 40: '2 個月' }[n];
    const zero = Array(40).fill(0);
    const a = (fl.a || zero).slice(-n), pa = (fl.pa || zero).slice(-n);
    const t = s.t.slice(-n).map(v => v || 0), f = s.f.slice(-n).map(v => v || 0), dl = (s.d || zero).slice(-n).map(v => v || 0);
    const other = t.map((v, i) => v - a[i] - pa[i]);
    const filled = [];
    s.p.reduce((last, v) => { filled.push(v ?? last); return v ?? last; }, null);
    const p = filled.slice(-n), base = filled.at(-n - 1) ?? p[0];
    const pct = (now, was) => now && was ? (now / was - 1) * 100 : null;
    const pctCell = v => `<td class="align-right ${instCls(v)}">${v == null ? '—' : instSign(v, v.toFixed(1)) + '%'}</td>`;
    const row = (name, idx) => `<tr><td>${name}</td><td class="align-right inst-hide-sm">${p[idx.at(-1)]?.toLocaleString('zh-TW') ?? '—'}</td>
        ${pctCell(pct(p[idx.at(-1)], idx[0] ? p[idx[0] - 1] : base))}${[t, a, pa, other, f, dl].map(x => flNum(flSum(idx.map(i => x[i])))).join('')}</tr>`;

    const total = flSum(t), parts = [['主動 ETF', flSum(a)], ['被動 ETF', flSum(pa)], ['一般基金等', flSum(other)]].filter(x => x[1]);
    const bySize = sign => parts.filter(x => Math.sign(x[1]) === sign).sort((x, y) => Math.abs(y[1]) - Math.abs(x[1]));
    const side = v => `${v > 0 ? '買超' : '賣超'} <b class="${instCls(v)}">${instNum(Math.abs(v))}</b> 張`;
    const amt = x => x.reduce((acc, v, i) => acc + v * (p[i] || 0), 0) / 1e5;
    const amount = amt(t), fAmt = amt(f), dAmt = amt(dl);
    const main = bySize(Math.sign(total)), against = bySize(-Math.sign(total));
    let text = total ? `近 ${label}投信淨${side(total)}（約 ${Math.abs(amount).toFixed(1)} 億）` : `近 ${label}投信沒有淨買賣`;
    if (total && main.length) text += `，主要是${main[0][0]}（${flSigned(main[0][1])}）`;
    if (total && against.length) text += `；${against.map(([k, v]) => `${k}${k.endsWith('ETF') ? ' ' : ''}反向${side(v)}`).join('、')}`;
    const fsum = flSum(f), dsum = flSum(dl), chg = pct(p.at(-1), base), t5 = flSum(t.slice(-5));
    text += `。外資同期${fsum ? side(fsum) : '沒有淨買賣'}、自營商${dsum ? side(dsum) : '沒有淨買賣'}${chg == null ? '' : `，股價 ${instSign(chg, chg.toFixed(1))}%`}。`;
    if (total && Math.sign(t5) === -Math.sign(total) && Math.abs(t5) >= Math.max(50, Math.abs(total) * .1)) text += `<strong>最近 5 天投信轉為${side(t5)}。</strong>`;

    const tile = (name, v, sub = '') => `<div><dt>${name}</dt><dd class="${instCls(v)}">${flSigned(v)}</dd><small>${sub}</small></div>`;

    const weeks = [];
    d.forEach((day, i) => {
        const key = dayMs(day) - (new Date(dayMs(day)).getUTCDay() + 6) % 7 * 864e5;
        if (weeks.at(-1)?.key !== key) weeks.push({ key, idx: [] });
        weeks.at(-1).idx.push(i);
    });
    const span = idx => idx.length > 1 ? `${stMd(d[idx[0]])}<span class="inst-hide-sm">–${stMd(d[idx.at(-1)])}</span>` : stMd(d[idx[0]]);
    const all = d.map((_, i) => i);
    const weekRows = [...weeks.map(w => row(span(w.idx), w.idx)), row('<b>合計</b>', all).replace('<tr', '<tr class="inst-total-row"')];
    const dayRows = all.toReversed().map(i => row(stMd(d[i]), [i]));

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
            ${tile('投信', total, `${instSign(amount, amount.toFixed(1))} 億`)}${tile('主動 ETF', flSum(a))}${tile('被動 ETF', flSum(pa))}${tile('一般基金等', flSum(other))}${tile('外資', fsum, `${instSign(fAmt, fAmt.toFixed(1))} 億`)}${tile('自營商', dsum, `${instSign(dAmt, dAmt.toFixed(1))} 億`)}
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

export const showFlow = code => {
    if (!initialized) initSearch();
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

const renderSearchResults = (stock) => {
    if (!stock) {
        searchEmptyState.style.display = 'block';
        searchTable.style.display = 'none';
        searchResultTitle.textContent = '';
        searchStatus.textContent = '查無相符股票，請重新輸入代號或完整名稱。';
        return;
    }
    searchResultTitle.textContent = `- ${stock.code} ${stock.name}`;
    if (!stock.etfs.length) {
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
        tr.classList.add('row-enter');
        tr.style.setProperty('--enter-delay', `${Math.min(0.05 + index * 0.015, 0.8)}s`);
        const weightDisplay = (() => {
            const prev = etf.yestWeight, curr = etf.weight;
            if (!curr && curr !== 0) return '-';
            if (prev == null || prev === curr) return `<span class="weight-pill">${curr}%</span>`;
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

const pickStock = (query, names) => {
    if (app.globalStockMap.has(query) || names[query]) return query;
    const codes = Object.keys(names);
    return codes.find(c => names[c].toLowerCase() === query)
        ?? [...app.globalStockMap.values()].find(s => s.code.toLowerCase().includes(query) || s.name.toLowerCase().includes(query))?.code
        ?? codes.find(c => c.startsWith(query) || names[c].toLowerCase().includes(query))
        ?? null;
};

export const handleSearch = () => {
    if (!initialized) initSearch();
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
        app.writeRoute();
        return;
    }
    clearBtn.style.display = 'block';
    loadStockNames().then(names => {
        if (searchInput.value.trim().toLowerCase() !== query) return;
        const code = pickStock(query, names);
        const stock = code ? (app.globalStockMap.get(code) || { code, name: names[code], etfs: [] }) : null;
        renderSearchResults(stock);
        const tw = stock && /^\d{4}$/.test(stock.code);
        searchStockBtn.hidden = !tw;
        searchStockBtn.dataset.stock = tw ? stock.code : '';
        showFlow(tw ? stock.code : null);
        app.writeRoute();
    });
};

export function initSearch() {
    if (initialized) return;
    initialized = true;
    searchInput = document.getElementById('stock-search-input');
    clearBtn = document.getElementById('clear-search-btn');
    searchStatus = document.getElementById('search-status');
    searchEmptyState = document.getElementById('search-empty-state');
    searchTable = document.getElementById('search-table');
    searchBody = document.getElementById('search-body');
    searchResultTitle = document.getElementById('search-result-title');
    searchStockBtn = document.getElementById('search-open-stock');
    flowCard = document.getElementById('flow-card');
    flowBody = document.getElementById('flow-body');
    flowNow = document.getElementById('flow-now');

    searchInput?.addEventListener('input', handleSearch);
    clearBtn?.addEventListener('click', () => {
        searchInput.value = '';
        handleSearch();
        searchInput.focus();
    });

    document.getElementById('flow-period')?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        flDays = Number(b.dataset.n);
        b.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
        if (flData) renderFlow();
    });
    flowCard?.addEventListener('click', e => {
        const b = e.target.closest('button[data-goetf]');
        if (!b) return;
        app.selectEtf(b.dataset.goetf);
        app.selectTab('holdings');
    });

    app.showFlow = showFlow;
    app.handleSearch = handleSearch;
    app.jumpSearchStock = (code, { scrollFlow = false } = {}) => {
        searchInput.value = code;
        app.selectTab('search');
        handleSearch();
        if (scrollFlow) flowCard.scrollIntoView({ block: 'start' });
    };
}

export function loadSearch(force = false) {
    initSearch();
    return loadCrossData(force);
}
