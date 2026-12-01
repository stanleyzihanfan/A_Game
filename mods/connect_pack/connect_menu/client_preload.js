/**
 * Main Menu mod (preload).
 *
 * The central launcher screen. This is the first thing a player sees from
 * `launch_client.py`, and it is what makes the two old launch scripts one.
 *
 *   Singleplayer  -> asks the local process to become the authoritative server
 *                    (PUT /local_host with the launch token printed at startup),
 *                    then resolves with a connection back to this same origin.
 *   Multiplayer   -> resolves with nothing, which tells the engine bootstrap to
 *                    fall through to the connect screen (connect_screen mod).
 *
 * Why a PRELOAD script:
 * Same reason as the connect screen — it must exist before the bootstrap opens
 * any socket. Preload scripts are injected by the client asset server, are not
 * namespaced, and are never streamed over the network, so this menu is always
 * the LOCAL one. A player connecting to a remote server still sees their own
 * menu; only the connect_screen and the in-game mods come from wherever they go.
 *
 * The contract with the bootstrap (pre_initialization.js):
 *   - window.connectMenuProvider() is awaited when present.
 *   - Resolve with { url, playerName, password } to connect immediately.
 *   - Resolve with null/undefined to continue to window.connectScreenProvider.
 *
 * Singleplayer and multiplayer use the same port because the servers are
 * merged: the game socket lives at /server on the origin that served this page.
 */

(() => {
    const NS = "connect_menu";
    const SCREEN_ID = "main-menu-overlay";

    // -- Back off if another provider owns the menu ----------------------------
    if (typeof window.connectMenuProvider === "function") {
        console.warn(`[${NS}] A menu provider is already installed; not creating a second menu.`);
        return;
    }

    // -- Styles ----------------------------------------------------------------
    function injectStyles() {
        const style = document.createElement("style");
        style.id = `${NS}-styles`;
        style.textContent = `
            #main-menu-overlay {
                position: fixed; inset: 0;
                background: radial-gradient(circle at 50% 30%, #182030 0%, #07090d 70%);
                display: none; align-items: center; justify-content: center;
                z-index: 1100;
            }
            #main-menu-overlay.menu-visible { display: flex; }
            .menu-box {
                background: #10131a; border: 1px solid #39404f; border-radius: 10px;
                padding: 28px 26px; width: min(90vw, 460px);
                font: 14px monospace; color: #e8ecf4;
                display: flex; flex-direction: column; gap: 12px;
                box-shadow: 0 20px 60px rgba(0,0,0,0.7);
            }
            .menu-title {
                font: bold 26px monospace; letter-spacing: 3px; text-align: center;
                margin: 0 0 4px; color: #fff;
            }
            .menu-subtitle {
                text-align: center; color: #7d8798; font-size: 12px; margin: -6px 0 10px;
            }
            .menu-btn {
                padding: 14px; font: 15px monospace; cursor: pointer;
                background: #1d2532; color: #e8ecf4;
                border: 1px solid #39404f; border-radius: 6px;
                text-align: left; transition: background 0.12s, border-color 0.12s;
            }
            .menu-btn:hover:not(:disabled) { background: #27313f; border-color: #5b6b86; }
            .menu-btn:disabled { opacity: 0.45; cursor: not-allowed; }
            .menu-btn .hint { display: block; color: #7d8798; font-size: 11px; margin-top: 4px; }
            .menu-status { color: #9fb4d4; min-height: 16px; font-size: 12px; text-align: center; }
            .menu-error { color: #ff5555; min-height: 16px; font-size: 12px; text-align: center; }
            /* Mobile: bigger tap targets, respect the safe area. */
            @media (pointer: coarse) {
                .menu-box { padding: 20px 18px; gap: 14px; }
                .menu-btn { padding: 18px 14px; font-size: 16px; min-height: 52px; }
            }
            @supports (padding: env(safe-area-inset-top)) {
                .menu-box {
                    padding-left: max(26px, env(safe-area-inset-left));
                    padding-right: max(26px, env(safe-area-inset-right));
                    padding-top: max(28px, env(safe-area-inset-top));
                    padding-bottom: max(28px, env(safe-area-inset-bottom));
                }
            }
        `;
        document.head.appendChild(style);
    }

    let overlay = null;
    let statusEl = null;
    let errorEl = null;
    let singleBtn = null;

    // -- Build the overlay ------------------------------------------------------
    function buildOverlay() {
        overlay = document.createElement("div");
        overlay.id = SCREEN_ID;
        overlay.innerHTML = `
            <div class="menu-box">
                <h1 class="menu-title">A_GAME</h1>
                <div class="menu-subtitle">voxel sandbox</div>

                <button class="menu-btn" id="menu-singleplayer">
                    Singleplayer
                    <span class="hint">Host a game on this machine and join it</span>
                </button>

                <button class="menu-btn" id="menu-multiplayer">
                    Multiplayer
                    <span class="hint">Connect to a server</span>
                </button>

                <div class="menu-status" id="menu-status"></div>
                <div class="menu-error" id="menu-error"></div>
            </div>
        `;
        document.body.appendChild(overlay);
        statusEl = overlay.querySelector("#menu-status");
        errorEl = overlay.querySelector("#menu-error");
        singleBtn = overlay.querySelector("#menu-singleplayer");
        return overlay;
    }

    function showMenu() { overlay.classList.add("menu-visible"); }
    function hideMenu() { overlay.classList.remove("menu-visible"); }
    function setStatus(text) { if (statusEl) statusEl.textContent = text || ""; }
    function setError(text) { if (errorEl) errorEl.textContent = text || ""; }

    // -- Local player name ------------------------------------------------------
    function localPlayerName() {
        return localStorage.getItem("playerName") || "Player";
    }

    // -- Singleplayer: join the game this page was served from ----------------
    /**
     * Build the connection details for playing here.
     *
     * This page is served BY the game it belongs to. Under the multi-player
     * launcher every player gets their own game instance and their page comes
     * from it, so "Singleplayer" is simply connecting to the socket on this same
     * origin. There is nothing to promote and no token to present.
     *
     * (This used to PUT /local_host to turn the shared launcher process into the
     * game server. That model is gone: promoting one shared process would have
     * moved every player's page into a single world. See server/instances.py.)
     *
     * @returns {{url: string, playerName: string, password: string, local: boolean}}
     */
    function startSingleplayer() {
        // Assets and the game server share one origin, so the socket is always
        // relative to the page that served this menu. __PROTEAN_BASE carries the
        // /lane/<token> prefix when the launcher is routing this page.
        const proto = location.protocol === "https:" ? "wss:" : "ws:";
        const base = (window.__PROTEAN_BASE || "").replace(/\/+$/, "");
        return {
            url: `${proto}//${location.host}${base}/server`,
            playerName: localPlayerName(),
            // connect_guard accepts a blank password for a brand-new player name.
            password: "",
            local: true,
        };
    }

    // -- Provider ---------------------------------------------------------------
    /**
     * Show the menu and resolve the player's choice.
     *
     * Resolves with connection details for Singleplayer, or with null for
     * Multiplayer so the bootstrap continues to the connect screen.
     *
     * @returns {Promise<{url: string, playerName: string, password: string}|null>}
     */
    function showMenuAndChoose() {
        return new Promise((resolve, reject) => {
            setError("");
            setStatus("");
            showMenu();

            // Stop gameplay keys reaching the world while the menu is up.
            function swallowKeys(e) { e.stopPropagation(); }

            async function onSingleplayer() {
                singleBtn.disabled = true;
                setError("");
                setStatus("Starting game…");
                try {
                    // No server is started here: this page IS the game's own
                    // page, so Singleplayer is just connecting to it.
                    const info = startSingleplayer();
                    cleanup();
                    hideMenu();
                    resolve(info);
                } catch (err) {
                    singleBtn.disabled = false;
                    setStatus("");
                    setError(err && err.message ? err.message : String(err));
                }
            }

            function onMultiplayer() {
                // Leave the menu open underneath while the connect screen
                // renders on top (it has a higher z-index), so backing out of
                // the connect screen is not a dead end in the DOM. The bootstrap
                // only re-shows the menu on an explicit return.
                cleanup();
                hideMenu();
                resolve(null);
            }

            function onKeydown(e) {
                swallowKeys(e);
                if (e.key === "1") onSingleplayer();
                if (e.key === "2") onMultiplayer();
            }

            function cleanup() {
                singleBtn.removeEventListener("click", onSingleplayer);
                multiplayerBtn.removeEventListener("click", onMultiplayer);
                document.removeEventListener("keydown", onKeydown, true);
            }

            const multiplayerBtn = overlay.querySelector("#menu-multiplayer");
            singleBtn.addEventListener("click", onSingleplayer);
            multiplayerBtn.addEventListener("click", onMultiplayer);
            // Capture phase so the menu sees keys before the game input handlers.
            document.addEventListener("keydown", onKeydown, true);
        });
    }

    // -- Install ----------------------------------------------------------------
    injectStyles();
    buildOverlay();

    // Singleplayer is always available here: this page was served by the game it
    // belongs to, so connecting to it needs no promotion and cannot fail for
    // lack of permission. A page-only client (`--mode client`) has no game to
    // serve it from in the first place, so there is nothing to disable.

    window.connectMenuProvider = showMenuAndChoose;
    // Let the engine hide this menu when it shows a different screen, so the
    // menu never lingers behind the connect screen or the game.
    // Preloads run before the engine's pre_initialization.js, so the seam may
    // not exist yet; queue it and let the engine adopt the queue on load.
    if (typeof window.registerScreenHider === "function") {
        window.registerScreenHider("menu", hideMenu);
    } else {
        (window.__screenHiderQueue = window.__screenHiderQueue || []).push(["menu", hideMenu]);
    }
    console.log(`[${NS}] main menu installed (preload).`);
})();
