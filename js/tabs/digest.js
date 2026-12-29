// js/tabs/digest.js — 每日分析（市場日報／週報／非主動殘留／個別 ETF 報告）
import { escHtml, linkStocks } from '../core/fmt.js';
import { app } from '../core/state.js';

export const DIGEST_FILES = {
    tw_daily: 'digests.json',
    ov_daily: 'digests_overseas.json',
    tw_weekly: 'digests_weekly.json',
    ov_weekly: 'digests_weekly_overseas.json',
    tw_nonactive: 'digests_nonactive.json',
};
export const ETF_KIND = { etf_daily: 'daily', etf_weekly: 'weekly' };

let initialized = false;
let digestType = 'tw_daily';
let digestData = null;
let digestDates = [];
let digestCurrentDate = null;
let digestEtf = '';
let etfReportIndex = null;
const etfReportCache = {};
let naDates = null;
let aggTypeOptions = '';
let digestTypePicker, digestEtfPicker, digestDatePicker;

const colorizeNonActive = text => {
    let cur = '';
    return text.split('\n').map(line => {
        const e = escHtml(line);
        if (/^(🟥多 |🧭 🟥)/.test(line)) { cur = 'dg-buy'; return `<span class="dg-buy">${e}</span>`; }
        if (/^(🟩空 |🧭 🟩)/.test(line)) { cur = 'dg-sell'; return `<span class="dg-sell">${e}</span>`; }
        if (cur && /^　/.test(line)) return `<span class="dg-sub ${cur}-sub">${e}</span>`;
        cur = '';
        return e;
    }).join('\n');
};

const loadNaDates = () => naDates ? Promise.resolve(naDates)
    : fetch('digests_nonactive.json', { cache: 'no-cache' })
        .then(r => (r.ok ? r.json() : {}))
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
    const d = digestCurrentDate && digestData[digestCurrentDate] ? digestCurrentDate : digestDates[0];
    const txt = digestData[d] || '（該日無分析）';
    pre.innerHTML = linkStocks(digestType === 'tw_nonactive' ? colorizeNonActive(txt) : escHtml(txt));
    updateNaLink(d);
    const unit = digestType.endsWith('weekly') ? '週' : '天';
    if (badge) badge.textContent = `共 ${digestDates.length} ${unit}`;
};

const loadEtfReport = code => {
    const hit = etfReportCache[code];
    if (hit && Date.now() - hit.at < 5 * 60 * 1000) return Promise.resolve(hit.data);
    return fetch(`etf_reports/${code}.json`, { cache: 'no-cache' })
        .then(r => (r.ok ? r.json() : null))
        .then(data => { if (data) etfReportCache[code] = { at: Date.now(), data }; return data; });
};

const syncDigestPickers = () => {
    if (digestTypePicker) {
        digestTypePicker.innerHTML = digestEtf
            ? '<option value="etf_daily">日報</option><option value="etf_weekly">週報</option>'
            : aggTypeOptions;
        digestTypePicker.value = digestType;
    }
    if (digestEtfPicker && digestEtfPicker.value !== digestEtf) digestEtfPicker.value = digestEtf;
};

export function initDigest() {
    if (initialized) return;
    initialized = true;
    digestDatePicker = document.getElementById('digest-date-picker');
    digestTypePicker = document.getElementById('digest-type-picker');
    digestEtfPicker = document.getElementById('digest-etf-picker');
    aggTypeOptions = digestTypePicker ? digestTypePicker.innerHTML : '';

    document.getElementById('digest-na-link')?.addEventListener('click', e => {
        const btn = e.target.closest('button');
        if (!btn) return;
        digestType = 'tw_nonactive';
        digestData = null;
        digestCurrentDate = btn.dataset.date;
        if (digestTypePicker) digestTypePicker.value = 'tw_nonactive';
        loadDigests(true);
        app.writeRoute();
    });

    digestDatePicker?.addEventListener('change', e => {
        digestCurrentDate = e.target.value;
        renderDigest();
        app.writeRoute();
    });

    digestTypePicker?.addEventListener('change', e => {
        digestType = e.target.value;
        digestData = null;
        digestCurrentDate = null;
        loadDigests(true);
        app.writeRoute();
    });

    digestEtfPicker?.addEventListener('change', e => {
        digestEtf = e.target.value;
        const weekly = digestType.endsWith('weekly');
        digestType = digestEtf ? (weekly ? 'etf_weekly' : 'etf_daily') : (weekly ? 'tw_weekly' : 'tw_daily');
        digestData = null;
        digestCurrentDate = null;
        syncDigestPickers();
        loadDigests(true);
        app.writeRoute();
    });

    if (digestEtfPicker) {
        fetch('etf_reports/index.json', { cache: 'no-cache' })
            .then(r => (r.ok ? r.json() : null))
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
                if (digestEtf && app.activeTab === 'digest') renderDigest();
            })
            .catch(() => {});
    }

    app.getDigestState = () => ({ type: digestType, etf: digestEtf, date: digestCurrentDate });
    app.applyDigestRoute = (r) => {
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
            digestCurrentDate = null;
            syncDigestPickers();
        }
        if (/^\d{4}-\d{2}-\d{2}$/.test(r.ddate || '')) digestCurrentDate = r.ddate;
    };
}

export function loadDigests(force = false) {
    initDigest();
    if (digestData && !force) { renderDigest(); return; }
    const pre = document.getElementById('digest-text');
    if (pre) pre.textContent = '載入中...';
    const etfAtStart = digestEtf, typeAtStart = digestType;
    const source = etfAtStart
        ? loadEtfReport(etfAtStart).then(rep => (rep ? (rep[ETF_KIND[typeAtStart]] || {}) : null))
        : fetch(DIGEST_FILES[digestType], { cache: 'no-cache' }).then(r => (r.ok ? r.json() : null));
    source
        .then(data => {
            if (etfAtStart !== digestEtf || typeAtStart !== digestType) return;
            digestData = data || {};
            digestDates = Object.keys(digestData).sort().reverse();
            if (!digestCurrentDate || !digestData[digestCurrentDate]) {
                digestCurrentDate = digestDates[0] || null;
            }
            if (digestDatePicker) {
                digestDatePicker.innerHTML = digestDates.map(d => `<option value="${d}">${d}</option>`).join('');
                if (digestCurrentDate) digestDatePicker.value = digestCurrentDate;
            }
            renderDigest();
        })
        .catch(() => {
            if (pre) pre.textContent = '載入失敗，請稍後再試。';
        });
}
