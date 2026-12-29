// js/tabs/bigholder.js — 大量持股申報（首載 bigholder_recent.json ~385 KB，搜尋／展開更早時懶載 bigholder_archive.json）
import { bbDays, bbLots, bbMatch, bbRows, instCls, instEsc, instNum, instSign, stockBtn, trustMd } from '../core/fmt.js';
import { hasWatch, onWatchChange, syncDom } from '../core/watchlist.js';

const BH_MKT = [null, '櫃', '興', '公'];
const BH_KIND = { new: '初次超過 5%', exit: '全數出清', same: '股數不變', na: '未寫前次' };
const BH_SEG = { all: () => true, new: r => r.kind === 'new', up: r => r.kind === 'up', down: r => r.kind === 'down' || r.kind === 'exit' };
const bhYear = String(new Date().getFullYear());
const bhMd = d => (d.startsWith(bhYear) ? trustMd(d) : d.replaceAll('-', '/'));
const bhPct = v => (v == null ? '—' : `${v.toFixed(2)}%`);
const bhMoney = v => (v >= 1e8 ? `${(v / 1e8).toFixed(2)} 億` : `${instNum(v / 1e4)} 萬`);
const bhUrl = src => {
    const [co, day, key] = src.split('|');
    return `https://mopsov.twse.com.tw/mops/web/ajax_t59sb21?ST=1&firstin=true&co_id=${co}&TYPEK=all&DATE1=${day}&SKEY=${key}&step=2`;
};
const bhFunds = r => `${r.add ? '累計 ' : ''}${bhMoney(r.funds)}`;
const bhUnit = r => (r.unit ? `這次${r.add ? ` +${bhMoney(r.add)}，` : ''}≈每股 ${r.unit.toLocaleString('zh-TW')} 元` : '');

let initialized = false;
let bhData = null, bhSeg = 'all', bhLimit = 50;
let bhHasArchive = false, bhArchiveLoaded = false, bhArchiveLoading = false;
let bhTotalCount = 0;

const bhWho = (r, q) => {
    if (!r.who.length) return '<span class="inst-zero">請看原文</span>';
    if (r.who.length === 1) return `<span class="bh-who">${instEsc(r.who[0][0])}</span>`;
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

const ensureArchive = () => {
    if (!bhHasArchive || bhArchiveLoaded || bhArchiveLoading) return;
    bhArchiveLoading = true;
    const more = document.getElementById('bh-more');
    if (more) more.textContent = '載入歷史申報中...';
    fetch('bigholder_archive.json', { cache: 'no-cache' })
        .then(r => (r.ok ? r.json() : Promise.reject(new Error(r.status))))
        .then(d => {
            bhData = [...(bhData || []), ...bbRows(d)];
            bhArchiveLoaded = true;
            bhArchiveLoading = false;
            bhRender();
        })
        .catch(() => {
            bhArchiveLoading = false;
            bhRender();
        });
};

const bhRender = () => {
    if (!bhData) return;
    const q = document.getElementById('bh-search').value.trim().toLowerCase();
    const ctl = document.getElementById('bh-control').checked;
    const watchOnly = document.getElementById('bh-watch')?.checked || false;
    // 搜尋或篩自選時自動補載更早歷史，確保結果涵蓋全量紀錄
    if ((q || ctl || watchOnly) && bhHasArchive && !bhArchiveLoaded) ensureArchive();

    const rows = bhData.filter(r => BH_SEG[bhSeg](r) && (!ctl || r.control) && (!watchOnly || hasWatch(r.code))
        && (bbMatch(r, q) || r.who.some(w => w[0].toLowerCase().includes(q))));
    const moreLabel = bhHasArchive && !bhArchiveLoaded
        ? `（近一年；全量 ${instNum(bhTotalCount)} 筆）` : '';
    document.getElementById('bh-badge').textContent = `${instNum(rows.length)} 筆${moreLabel}`;
    document.getElementById('bh-body').innerHTML = rows.slice(0, bhLimit).map(r => bhRowHtml(r, q)).join('')
        || '<tr><td colspan="6" class="inst-empty">沒有符合的申報</td></tr>';
    syncDom();
    const moreBtn = document.getElementById('bh-more');
    const canMore = rows.length > bhLimit || (bhHasArchive && !bhArchiveLoaded);
    moreBtn.hidden = !canMore;
    if (canMore && !bhArchiveLoading) {
        moreBtn.textContent = rows.length > bhLimit ? '顯示更多' : '載入更早歷史申報（含 2024 起全部）';
    }
};

const bhReset = () => { bhLimit = 50; bhRender(); };

export function initBigholder() {
    if (initialized) return;
    initialized = true;
    document.getElementById('bh-seg')?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        b.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('active', x === b));
        bhSeg = b.dataset.v;
        bhReset();
    });
    document.getElementById('bh-search')?.addEventListener('input', bhReset);
    document.getElementById('bh-control')?.addEventListener('change', bhReset);
    document.getElementById('bh-watch')?.addEventListener('change', bhReset);
    onWatchChange(() => { if (bhData) bhRender(); });
    document.getElementById('bh-more')?.addEventListener('click', () => {
        if (bhHasArchive && !bhArchiveLoaded && bhLimit >= (bhData?.length || 0)) {
            bhLimit += 100;
            ensureArchive();
        } else {
            bhLimit += 100;
            bhRender();
            if (bhHasArchive && !bhArchiveLoaded && bhLimit >= (bhData?.length || 0)) ensureArchive();
        }
    });
}

export function loadBigholder() {
    initBigholder();
    const json = r => (r.ok ? r.json() : Promise.reject(new Error(r.status)));
    // 載入近一年精簡版（~385 KB）；搜尋／展開更早時由 ensureArchive 懶載 bigholder_archive.json
    fetch('bigholder_recent.json', { cache: 'no-cache' })
        .then(json)
        .then(d => {
            bhData = bbRows(d);
            bhHasArchive = Boolean(d.hasArchive);
            bhArchiveLoaded = !bhHasArchive;
            bhTotalCount = d.totalCount || bhData.length;
            const age = bbDays(d.date, new Date().toISOString().slice(0, 10));
            document.getElementById('bh-update-time').textContent =
                `已查到 ${d.date} 的公告` + (age > 4 ? `　⚠ 已 ${age} 天沒有更新` : '');
            bhRender();
        }).catch(() => {
            document.getElementById('bh-badge').textContent = '無資料';
            document.getElementById('bh-update-time').textContent = '載入失敗，請稍後再試。';
        });
}
