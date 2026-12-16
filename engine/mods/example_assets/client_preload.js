/**
 * Example Assets — preload (runs BEFORE the socket, before any mod streams in).
 *
 * Why a separate preload script: this mod shows its icon on the connect screen,
 * which exists before a connection is made. Normal client_js only arrives over
 * the WebSocket after the player connects, so it is too late for that. A
 * `client_preload_js` is injected into the page by the asset server instead.
 *
 * It demonstrates the SECOND asset pattern a mod needs: images that are not
 * three.js textures (UI, CSS backgrounds, favicons). These are plain <img>/CSS
 * URLs, and they are resolved exactly the same way — pAssetURL(modID, path) —
 * so they work on a launcher-served page too.
 *
 * A preload script is NOT eval()'d inside a mod namespace, so it must be fully
 * self-contained (an IIFE) and must clean up after itself.
 */
(function () {
    "use strict";

    const NS = "example_assets";
    const ICON_PATH = "ui/example_icon.png";

    // -- Put the icon on the page ------------------------------------------------
    // pAssetURL is defined by pre_initialization.js, which runs AFTER this file
    // (the asset server injects preloads right after <body>). So we must wait for
    // it. There is no event for "engine globals are ready", so poll briefly and
    // give up rather than hang or throw.
    /**
     * Poll until the engine's asset API exists, then run fn.
     * @param {() => void} fn - Callback to run once the engine is ready
     * @param {number} attemptsLeft - Remaining poll attempts before giving up
     */
    function whenEngineReady(fn, attemptsLeft) {
        if (typeof window.pAssetURL === "function") { fn(); return; }
        if (attemptsLeft <= 0) {
            console.warn(`[${NS}] engine asset API never became available; UI icon skipped`);
            return;
        }
        setTimeout(() => whenEngineReady(fn, attemptsLeft - 1), 20);
    }

    whenEngineReady(function () {
        window.pAssetURL(NS, ICON_PATH).then(url => {
            // -- 1. An <img> in the corner ------------------------------------
            // Reuse an existing element on re-attach so a menu round-trip never
            // stacks duplicate icons.
            let img = document.getElementById("example-assets-badge");
            if (!img) {
                img = document.createElement("img");
                img.id = "example-assets-badge";
                img.alt = "example assets";
                img.title = `Loaded from ${url}`;
                img.style.cssText = `
                    position: fixed; right: 12px; top: 12px;
                    width: 48px; height: 48px; border-radius: 50%;
                    z-index: 2500; pointer-events: none; opacity: 0.85;
                    image-rendering: pixelated;
                `;
                document.body.appendChild(img);
            }
            img.src = url;
            console.log(`[${NS}] UI icon loaded from ${url}`);

            // -- 2. The same bytes as a CSS background -------------------------
            // Demonstrates that a mod asset is just a URL: anything the browser
            // can load from a URL works. url("...") needs no fetch of its own —
            // the browser reuses the cached image.
            const style = document.getElementById("example-assets-style");
            if (!style) {
                const el = document.createElement("style");
                el.id = "example-assets-style";
                el.textContent = `
                    /* Visible marker so you can tell the mod is loaded at all. */
                    #example-assets-badge {
                        box-shadow: 0 2px 10px rgba(0,0,0,0.6);
                    }
                `;
                document.head.appendChild(el);
            }
        }).catch(err => {
            console.warn(`[${NS}] could not resolve UI icon: ${err}`);
        });
    });
})();
