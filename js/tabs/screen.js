// js/tabs/screen.js — 選股條件與歷史成績（screener.json、screener_history.json、screener_longtest.json）
import {
    BB_PURPOSE, bbDays, bbMatch, bbRows, dayMs, instCell, instCls, instEsc, instNum, instSign, scPct, stockBtn, trustMd,
} from '../core/fmt.js';
import { app } from '../core/state.js';

let initialized = false;
let scData = null, scHist = null, scHistPromise = null, scSort = 'value', scDir = -1, scLimit = 30, scH = 1, scMkt = 'all';
let scSel = new Set();
const scThr = {};
let scRoute = null;
let scSweepId = null;
const scTried = new Set();
let scLong = null;
let scSweepOpen = false;

// sel＝[[第幾個條件, 第幾級門檻, 是不是「大於等於」], …] 的歷史成績，和 screener.py 的 score() 同一套算法（tests/test_screener.py 核對）。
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
    const mean = a => (a.length ? a.reduce((s, v) => s + v, 0) / a.length : null);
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

const scCond = id => scData.conds.find(c => c.id === id);
const scStep = (c, j) => `${c.steps[j]}${c.unit}`;
const scText = (c, j = scThr[c.id]) => (c.steps.length ? `${c.pre}${scStep(c, j)}${c.post}` : c.pre);
const scPick = (c, j = scThr[c.id]) => [scData.conds.indexOf(c), j, c.dir === 'ge'];
const scPicks = () => [...scSel].map(id => scPick(scCond(id)));
const scHit = (q, sel) => sel.every(([i, j, ge]) => { const k = q.charCodeAt(i) - 35; return ge ? k > j : k <= j; });
const scSince = (c, j = scThr[c.id]) => (c.lag ? new Date(dayMs(c.from) + c.steps[j] * 864e5).toISOString().slice(0, 10) : c.from);
const scFirst = pairs => pairs.map(([c, j]) => scSince(c, j)).sort().at(-1) || '';
const scRun = pairs => scScore(scHist.rows, pairs.map(([c, j]) => scPick(c, j)), scFirst(pairs), scH, scHist.horizons[scH]);
const scToken = () => [...scSel].map(id => { const c = scCond(id), j = scThr[id]; return j === c.def ? id : `${id}:${c.steps[j]}`; }).join(',');

// 一句話判讀 → [類別, 文字]
const scVerdict = s => {
    if (!s.k) return ['none', '過去沒有股票同時符合這些條件，無從驗證。'];
    if (s.k < 12) return ['none', `樣本太少：只有 ${s.k} 週可以驗證，看不出好壞。`];
    if (s.n < 3) return ['none', `平均每週只選出 ${s.n.toFixed(1)} 檔，結果容易被一兩檔左右，看不出好壞。`];
    if (s.t == null || Math.abs(s.t) < 2) return ['none', `看不出差異：和同一天隨便買沒有明顯不同（平均 ${scPct(s.ex)}）。`];
    if (s.a * s.b <= 0 || Math.min(Math.abs(s.a), Math.abs(s.b)) < Math.max(Math.abs(s.a), Math.abs(s.b)) / 4) {
        return ['warn', `不穩定：差距集中在${Math.abs(s.a) > Math.abs(s.b) ? '前' : '後'}半段（前半 ${scPct(s.a)}、後半 ${scPct(s.b)}），不能當成會持續。`];
    }
    if (Math.abs(s.t) < 3) return ['weak', `${s.ex > 0 ? '略好' : '略差'} ${scPct(s.ex)}，但差距不夠明顯，可能只是巧合。`];
    if (s.ex < 0) return ['bad', `過去表現較差：平均比全部股票少 ${Math.abs(s.ex).toFixed(1)}%，前後半段都輸。`];
    if (s.ex < 0.6) return ['warn', `略好 ${scPct(s.ex)}，但扣掉買賣一趟約 0.6% 的成本就沒了。`];
    return ['good', `過去表現較好：平均比全部股票多 ${s.ex.toFixed(1)}%，前後半段都贏。但只有約一年的資料，不保證以後也會。`];
};

const SC_KIND = { good: '較好', bad: '較差', warn: '不穩定', weak: '可能是巧合', none: '看不出差異' };
const scKindText = (kind, s) => (s.k < 12 || s.n < 3 ? '樣本太少' : SC_KIND[kind]);

const scStride = c => Math.max(1, Math.ceil(c.steps.length / 10));
const scJudge = pairs => {
    const s = scRun(pairs), [kind, line] = scVerdict(s);
    if (kind !== 'good' && kind !== 'bad') return { s, kind, line };
    for (const [c, j] of pairs) {
        const near = [j - scStride(c), j + scStride(c)].filter(k => c.steps[k] !== undefined)
            .map(k => scRun(pairs.map(p => (p[0] === c ? [c, k] : p)))).filter(x => x.k >= 12 && x.n >= 3);
        if (near.length && !near.some(x => scVerdict(x)[0] === kind)) {
            return { s, kind: 'weak', line: `${SC_KIND[kind]} ${scPct(s.ex)}，但「${scText(c, j)}」換成前後一級門檻就看不到了，多半是剛好挑到這個數字。` };
        }
    }
    return { s, kind, line };
};

const scSweepHtml = () => {
    scSweepOpen = document.querySelector('.sc-sweep')?.open ?? scSweepOpen;
    const nums = [...scSel].map(scCond).filter(c => c.steps.length);
    if (!nums.length) return '';
    const c = nums.find(x => x.id === scSweepId) || nums.at(-1), now = scThr[c.id], n = c.steps.length;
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

const ensureScreenHistory = () => {
    if (scHist || !scData) return Promise.resolve(scHist);
    if (scHistPromise) return scHistPromise;
    const json = r => (r.ok ? r.json() : Promise.reject(new Error(r.status)));
    scHistPromise = fetch('screener_history.json', { cache: 'no-cache' }).then(json)
        .then(h => {
            if (h.ver !== scData.ver) throw new Error('ver');
            scHist = h;
            scRenderEach();
            return scHist;
        }).catch(() => {
            scHist = false;
            scHistPromise = null;
            const el = document.getElementById('sc-each');
            if (el) el.innerHTML = '<p class="inst-note">歷史樣本載入失敗，請稍後再試。</p>';
            return false;
        }).finally(() => {
            scRenderRecord();
        });
    return scHistPromise;
};

const scRenderRecord = () => {
    const box = document.getElementById('sc-stats'), text = document.getElementById('sc-verdict');
    text.className = 'bb-lead';
    box.hidden = true;
    if (!scSel.size) { text.textContent = '勾選上面的條件，這裡會算出「過去一年每週都照這組條件選，之後表現如何」。'; return; }
    if (!scHist) {
        if (scHist === false) { text.textContent = '歷史樣本載入失敗，請稍後再試。'; return; }
        text.textContent = '歷史樣本載入中...';
        ensureScreenHistory();
        return;
    }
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
    const two = (v, text, sub) => (v == null ? '<td class="align-right inst-zero">—' : `<td class="align-right">${text}${sub == null ? '' : `<small class="${instCls(sub[0])}">${sub[1]}</small>`}`);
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
    scData.conds.forEach(c => {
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
    const cell = v => (v == null ? '<td class="align-right inst-zero">—</td>' : `<td class="align-right inst-zero">${scPct(v)}</td>`);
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

const scUpdate = () => { scLimit = 30; scRender(); scRenderRecord(); scRenderLong(); app.writeRoute(); };
const scSyncBoxes = () => {
    document.querySelectorAll('#sc-groups input').forEach(b => { b.checked = scSel.has(b.value); });
    document.querySelectorAll('#sc-groups select').forEach(b => { b.value = scThr[b.dataset.thr]; });
};
const scParse = v => {
    const parts = /[,:]/.test(v) ? v.split(',') : v.split('.');
    scSel = new Set();
    for (const part of parts) {
        const [id, value] = part === 'etf3' ? ['etf', '3'] : part.split(':');
        const c = scCond(id);
        if (!c?.from) continue;
        const j = value === undefined ? c.def : c.steps.indexOf(Number(value));
        if (j < 0) continue;
        scSel.add(id);
        scThr[id] = j;
    }
};

export const scApplyRoute = v => {
    scRoute = v || '';
    if (!scData) return;
    scParse(scRoute);
    scRoute = null;
    scSyncBoxes();
    scUpdate();
    scRenderEach();
};

export const getScreenToken = () => (scRoute || (scSel.size ? scToken() : ''));

export function initScreen() {
    if (initialized) return;
    initialized = true;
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
        if (id) {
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
        if (set === scLongNow()) scSel.clear();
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
    document.getElementById('sc-clear')?.addEventListener('click', () => {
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
        else { scSort = key; scDir = key === 'bbLeft' ? 1 : -1; }
        scRender();
    });
    document.getElementById('sc-body')?.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (b?.dataset.bb) app.jumpBuybackHist(b.dataset.bb);
    });
    document.getElementById('sc-each-details')?.addEventListener('toggle', e => {
        if (e.target.open) ensureScreenHistory();
    });

    app.applyScreenRoute = scApplyRoute;
    app.getScreenToken = getScreenToken;
}

export function loadScreen() {
    initScreen();
    const json = r => (r.ok ? r.json() : Promise.reject(new Error(r.status)));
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
        app.writeRoute();
        // 按需懶載：僅在已勾選條件（含 #tab=screen&sc=... 帶條件進入）或已展開「單獨成績」時才抓 2.2 MB 歷史樣本
        if (scSel.size || document.getElementById('sc-each-details')?.open) ensureScreenHistory();
    }).catch(() => {
        document.getElementById('sc-badge').textContent = '無資料';
        document.getElementById('sc-update-time').textContent = '載入失敗，請稍後再試。';
    });
}
