// js/core/embed.js — 跨專案 iframe 分頁統一橋接（高度同步、捲動、防無限套娃、雙向 openStock/focusStock 與自選同步）
export function createEmbeddedTab({
    frameId, openId, srcKey, prodOrigin, localPort,
    allowScroll = false, onOpenStock = null, getWatchList = null, onToggleWatch = null,
}) {
    const isLocal = ['localhost', '127.0.0.1'].includes(location.hostname);
    const origin = isLocal ? `http://127.0.0.1:${localPort}` : prodOrigin;
    const frame = document.getElementById(frameId);
    const openLink = document.getElementById(openId);
    if (openLink) openLink.href = origin + '/';

    let timer = null;
    let loaded = false;
    let pendingFocus = null;

    const post = (payload) => {
        try { frame?.contentWindow?.postMessage({ src: 'etf', ...payload }, origin); } catch {}
    };
    const ping = () => post({ type: 'ping' });
    const pingUntilSized = () => {
        clearInterval(timer);
        let n = 0;
        ping();
        timer = setInterval(() => {
            if (++n >= 25) clearInterval(timer); else ping();
        }, 400);
    };
    const syncWatchlist = (codes) => {
        if (!loaded || !Array.isArray(codes)) return;
        post({ type: 'syncWatchlist', codes });
    };

    window.addEventListener('message', (e) => {
        if (e.origin !== origin || !e.data || e.data.src !== srcKey) return;
        if (e.data.type === 'height' && e.data.height > 0) {
            clearInterval(timer);
            if (frame) frame.style.height = Math.ceil(e.data.height) + 'px';
        } else if (allowScroll && e.data.type === 'scroll' && typeof e.data.top === 'number' && frame) {
            const top = frame.getBoundingClientRect().top + window.scrollY + e.data.top - 12;
            if (e.data.onlyIfHidden && top - window.scrollY < window.innerHeight - 120) return;
            window.scrollTo({ top, behavior: 'smooth' });
        } else if (e.data.type === 'openStock' && /^\d{4}$/.test(e.data.code || '') && onOpenStock) {
            onOpenStock(e.data.code);
        } else if (e.data.type === 'toggleWatch' && /^\d{4}$/.test(e.data.code || '') && onToggleWatch) {
            onToggleWatch(e.data.code);
        }
    });

    const load = () => {
        if (!frame) return;
        if (origin === location.origin) {
            console.error(`[embed:${srcKey}] origin (${origin}) 與母站相同，已中止載入以避免無限套娃`);
            return;
        }
        if (!frame.src) {
            frame.addEventListener('load', () => {
                loaded = true;
                pingUntilSized();
                if (getWatchList) syncWatchlist(getWatchList());
                if (pendingFocus) {
                    const code = pendingFocus;
                    pendingFocus = null;
                    post({ type: 'focusStock', code });
                }
            });
            const extra = (srcKey === 'chips' && pendingFocus) ? `&q=${encodeURIComponent(pendingFocus)}` : '';
            frame.src = `${origin}/?embed=1&theme=dark${extra}`;
        } else {
            pingUntilSized();
            if (loaded && getWatchList) syncWatchlist(getWatchList());
            if (loaded && pendingFocus) {
                const code = pendingFocus;
                pendingFocus = null;
                post({ type: 'focusStock', code });
            }
        }
    };

    return {
        load,
        send: post,
        syncWatchlist,
        focusStock(code) {
            const c = String(code || '').trim();
            if (!/^\d{4}$/.test(c)) return;
            if (loaded && frame?.src) {
                post({ type: 'focusStock', code: c });
                pingUntilSized();
            } else {
                pendingFocus = c;
                load();
            }
        },
    };
}
