"""Browser-side JS payloads injected by Playwright."""

INIT_SCRIPT_HOOKS = """(() => {
    const wrapCanvas = (proto) => {
        const origFill = proto.fillText;
        proto.fillText = function(text, ...args) {
            if (text) console.log('CANVAS_TEXT: ' + text);
            return origFill.apply(this, [text, ...args]);
        };
        const origStroke = proto.strokeText;
        proto.strokeText = function(text, ...args) {
            if (text) console.log('CANVAS_TEXT: ' + text);
            return origStroke.apply(this, [text, ...args]);
        };
    };
    if (window.CanvasRenderingContext2D) wrapCanvas(CanvasRenderingContext2D.prototype);

    const OrigWorker = window.Worker;
    window.Worker = function(scriptURL, options) {
        console.log('INTERCEPT_WORKER: ' + scriptURL);
        return new OrigWorker(scriptURL, options);
    };
    window.Worker.prototype = OrigWorker.prototype; 
})();"""

COLLECT_STORAGE = """async () => {
    const results = { local: [], session: [], cache: [], indexedDB: [], serviceWorkers: [], discoveredUrls: [] };

    try {
        for (let i = 0; i < localStorage.length; i++) {
            const k = localStorage.key(i);
            if (k !== null) results.local.push([k, localStorage.getItem(k) || '']);
        }
    } catch (e) {}

    try {
        for (let i = 0; i < sessionStorage.length; i++) {
            const k = sessionStorage.key(i);
            if (k !== null) results.session.push([k, sessionStorage.getItem(k) || '']);
        }
    } catch (e) {}

    try {
        if ('caches' in window) {
            const cacheKeys = await caches.keys();
            for (const cacheName of cacheKeys) {
                const cache = await caches.open(cacheName);
                const requests = await cache.keys();
                for (const req of requests) {
                    results.discoveredUrls.push(req.url);
                    try {
                        const resp = await cache.match(req);
                        if (resp) {
                            const text = await resp.text();
                            results.cache.push({ url: req.url, cacheName, text });
                        }
                    } catch (err) {}
                }
            }
        }
    } catch (e) {}

    try {
        if ('indexedDB' in window && indexedDB.databases) {
            const dbs = await indexedDB.databases();
            for (const dbInfo of dbs) {
                if (!dbInfo.name) continue;
                await new Promise((resolve) => {
                    const req = indexedDB.open(dbInfo.name, dbInfo.version);
                    req.onsuccess = () => {
                        const db = req.result;
                        try {
                            const storeNames = Array.from(db.objectStoreNames);
                            if (storeNames.length === 0) { db.close(); resolve(); return; }
                            let completed = 0;
                            for (const sName of storeNames) {
                                try {
                                    const tx = db.transaction(sName, 'readonly');
                                    const allReq = tx.objectStore(sName).getAll();
                                    allReq.onsuccess = () => {
                                        try {
                                            results.indexedDB.push({
                                                dbName: dbInfo.name, storeName: sName,
                                                data: JSON.stringify(allReq.result)
                                            });
                                        } catch (e) {}
                                        completed++;
                                        if (completed === storeNames.length) { db.close(); resolve(); }
                                    };
                                    allReq.onerror = () => {
                                        completed++;
                                        if (completed === storeNames.length) { db.close(); resolve(); }
                                    };
                                } catch (e) {
                                    completed++;
                                    if (completed === storeNames.length) { db.close(); resolve(); }
                                }
                            }
                        } catch (e) { db.close(); resolve(); }
                    };
                    req.onerror = () => resolve();
                    req.onblocked = () => resolve();
                });
            }
        }
    } catch (e) {}

    try {
        if ('serviceWorker' in navigator) {
            const registrations = await navigator.serviceWorker.getRegistrations();
            for (const reg of registrations) {
                const swUrls = [];
                if (reg.active && reg.active.scriptURL) swUrls.push(reg.active.scriptURL);
                if (reg.installing && reg.installing.scriptURL) swUrls.push(reg.installing.scriptURL);
                if (reg.waiting && reg.waiting.scriptURL) swUrls.push(reg.waiting.scriptURL);
                results.serviceWorkers.push({ scope: reg.scope, scripts: swUrls });
                for (const u of swUrls) results.discoveredUrls.push(u);
            }
        }
    } catch (e) {}

    return results;
}"""

EXPAND_DETAILS = "document.querySelectorAll('details').forEach(d => d.open = true);"
SCROLL_TO_BOTTOM = "window.scrollTo(0, document.body.scrollHeight);"

DISCOVER_DOM_URLS = """() => {
    const urls = new Set();
    const visited = new WeakSet();

    function extractFromRoot(root) {
        if (visited.has(root)) return;
        visited.add(root);

        root.querySelectorAll('a[href], link[href], area[href]').forEach(el => urls.add(el.getAttribute('href')));
        root.querySelectorAll('script[src], img[src], iframe[src], source[src], embed[src], video[src], audio[src], track[src], object[data]').forEach(el => {
            urls.add(el.getAttribute('src') || el.getAttribute('data'));
        });
        root.querySelectorAll('form[action]').forEach(el => urls.add(el.getAttribute('action')));
        root.querySelectorAll('button[formaction], input[formaction]').forEach(el => urls.add(el.getAttribute('formaction')));

        root.querySelectorAll('[srcset]').forEach(el => {
            const srcset = el.getAttribute('srcset');
            if (srcset) {
                srcset.split(',').forEach(part => {
                    const urlMatch = part.trim().split(' ')[0];
                    if (urlMatch) urls.add(urlMatch);
                });
            }
        });

        root.querySelectorAll('[style*="url"]').forEach(el => {
            const style = el.getAttribute('style');
            const matches = style.match(/url\(['"]?(.*?)['"]?\)/g);
            if (matches) {
                matches.forEach(match => {
                    urls.add(match.replace(/url\(['"]?/, '').replace(/['"]?\)/, ''));
                });
            }
        });

        root.querySelectorAll('meta[content]').forEach(el => {
            const content = el.getAttribute('content');
            if (content.includes('url=')) {
                const urlMatch = content.split('url=')[1]?.replace(/['"]/g, '');
                if (urlMatch) urls.add(urlMatch);
            } else if (content.startsWith('/') || content.startsWith('http')) {
                urls.add(content);
            }
        });

        root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) extractFromRoot(el.shadowRoot); });
        root.querySelectorAll('iframe').forEach(frame => {
            try {
                if (frame.contentDocument) extractFromRoot(frame.contentDocument);
            } catch (e) {
                // cross-origin — inaccessible from here, skip
            }
        });
    }

    extractFromRoot(document);
    return Array.from(urls).filter(Boolean);
}"""
