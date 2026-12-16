/**
 * Main Menu mod (preload).
 *
 * The only menu in the game. There is no launcher page: the address a player
 * opens starts a game and sends them straight into it, so this menu is served
 * BY the game it belongs to. It is therefore the one place the choice between
 * Singleplayer, LAN and Multiplayer is made.
 *
 *   Singleplayer  -> play here: connect to the socket on this same origin.
 *   LAN           -> the same game, plus a share link others can join with.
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
    /**
     * Inject this mod's stylesheet.
     */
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
            /* A button that stays visible but cannot be used (LAN without --lan).
               Greyed out rather than removed, so the option is still explained and
               the reason is available on hover (and on keyboard focus). */
            .menu-btn.is-unavailable,
            .menu-btn.is-unavailable:disabled {
                background: #14181f; color: #6b7484; border-color: #2b313d;
                border-style: dashed; cursor: not-allowed; opacity: 0.75;
            }
            .menu-btn.is-unavailable .hint { color: #5f6877; }
            .menu-btn.is-unavailable:hover:not(:disabled),
            .menu-btn.is-unavailable:focus-visible { border-color: #4a5263; }
            .menu-status { color: #9fb4d4; min-height: 16px; font-size: 12px; text-align: center; }
            .menu-error { color: #ff5555; min-height: 16px; font-size: 12px; text-align: center; }
            /* LAN share panel: shown after choosing LAN, before entering. */
            .menu-links {
                display: none; flex-direction: column; gap: 8px;
                border: 1px solid #2f6ea8; background: #111a26;
                border-radius: 7px; padding: 12px;
            }
            .menu-links.visible { display: flex; }
            .menu-links .label { color: #9fb4d4; font-size: 11px; line-height: 1.5; }
            .menu-links .link-row { display: flex; align-items: center; gap: 8px; }
            .menu-links input {
                flex: 1; min-width: 0; padding: 9px; font: 12px monospace;
                background: #000; color: #7fd6a0; border: 1px solid #39404f; border-radius: 5px;
            }
            .menu-links .copy {
                padding: 9px 12px; font: 12px monospace; cursor: pointer;
                background: #23303f; color: #e8ecf4; border: 1px solid #39404f;
                border-radius: 5px; white-space: nowrap;
            }
            .menu-links .copy:hover { background: #2d3d50; }
            .menu-links .copy.done { background: #1f5136; border-color: #2f7a52; }
            .menu-links .alts { display: flex; flex-wrap: wrap; gap: 6px; }
            .menu-links .alts button {
                font: 11px monospace; padding: 5px 9px; cursor: pointer;
                background: #1a222d; color: #9fb4d4; border: 1px solid #2b3341; border-radius: 4px;
            }
            .menu-links .alts button:hover { background: #23303f; color: #e8ecf4; }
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
    let lanBtn = null;
    // -- Build the overlay ------------------------------------------------------
    /**
     * Build the main-menu overlay and append it to <body>.
     * @returns {HTMLDivElement} The overlay element
     */
    function buildOverlay() {
        overlay = document.createElement("div");
        overlay.id = SCREEN_ID;
        overlay.innerHTML = `
            <div class="menu-box">
                <h1 class="menu-title">A_GAME</h1>
                <div class="menu-subtitle">voxel sandbox</div>

                <button class="menu-btn" id="menu-singleplayer">
                    Singleplayer
                    <span class="hint">Play here</span>
                </button>

                <button class="menu-btn" id="menu-lan" aria-describedby="menu-lan-hint">
                    LAN
                    <span class="hint" id="menu-lan-hint">Play here and share a link for others to join</span>
                </button>

                <button class="menu-btn" id="menu-multiplayer">
                    Multiplayer
                    <span class="hint">Connect to a server</span>
                </button>

                <div class="menu-links" id="menu-lan-links">
                    <div class="label" id="menu-lan-label"></div>
                    <div class="link-row">
                        <input type="text" id="menu-lan-url" readonly spellcheck="false">
                        <button class="copy" id="menu-lan-copy">Copy</button>
                    </div>
                    <div class="alts" id="menu-lan-alts"></div>
                    <div class="label">
                        The other player opens their own launcher, chooses Multiplayer,
                        and pastes this as the server link.
                    </div>
                    <button class="copy" id="menu-lan-go">Start playing</button>
                </div>

                <div class="menu-status" id="menu-status"></div>
                <div class="menu-error" id="menu-error"></div>
            </div>
        `;
        document.body.appendChild(overlay);
        statusEl = overlay.querySelector("#menu-status");
        errorEl = overlay.querySelector("#menu-error");
        singleBtn = overlay.querySelector("#menu-singleplayer");
        lanBtn = overlay.querySelector("#menu-lan");
        return overlay;
    }

    /**
     * Show the menu.
     */
    function showMenu() { overlay.classList.add("menu-visible"); }
    /**
     * Hide the menu.
     */
    function hideMenu() { overlay.classList.remove("menu-visible"); }
    /**
     * Set the status line text.
     * @param {string} text - Status text (empty clears it)
     */
    function setStatus(text) { if (statusEl) statusEl.textContent = text || ""; }
    /**
     * Set the error line text.
     * @param {string} text - Error text (empty clears it)
     */
    function setError(text) { if (errorEl) errorEl.textContent = text || ""; }

    // -- Local player name ------------------------------------------------------
    /**
     * Read the remembered player name, defaulting to "Player".
     * @returns {string}
     */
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

    // -- LAN: same game as Singleplayer, plus a link for others ----------------
    /**
     * The token that identifies this page's lane, if it has one.
     *
     * @returns {string|null} "" segments removed; null when this page was not
     *     served through the lobby's /lane/<token> route.
     */
    function laneToken() {
        const base = (window.__PROTEAN_BASE || "").replace(/\/+$/, "");
        return base.split("/").filter(Boolean).pop() || null;
    }

    const LOCAL_ONLY_HINT =
        "This launcher is local-only, so no one else can reach it. "
        + "Restart it with --lan to hand out a join link.";

    /**
     * Ask the lobby whether this launcher can hand out a join link at all.
     *
     * `--lan` is a launch-time decision (the lobby either binds every interface
     * or it does not), so the menu asks once, up front, instead of only finding
     * out when the player clicks LAN. The answer is the same field the share
     * panel reads: `local_only` with a `hint` explaining what to do about it.
     *
     * Never throws: any failure to answer leaves LAN as it was (usable), which
     * is the old behaviour and still safe -- the click path re-checks.
     *
     * @returns {Promise<{available: boolean, hint: string}>}
     */
    async function probeLanAvailability() {
        const token = laneToken();
        if (!token) {
            // No /lane/<token> prefix: this page is served by something that is
            // not the multi-player lobby (e.g. `--mode host`), so there is no
            // lobby route to hand out.
            return {
                available: false,
                hint: "This launcher cannot produce a join link. "
                    + "Run launch_client.py without --mode host.",
            };
        }
        try {
            const res = await fetch(`/api/lane/${encodeURIComponent(token)}/links`, { cache: "no-store" });
            const data = await res.json().catch(() => ({}));
            if (!res.ok || !data.ok) {
                return { available: true, hint: "" };
            }
            if (data.local_only) {
                return { available: false, hint: data.hint || LOCAL_ONLY_HINT };
            }
            return { available: true, hint: "" };
        } catch (err) {
            return { available: true, hint: "" };
        }
    }

    /**
     * Flag the LAN button as unavailable: still visible and still reads LAN, but
     * greyed out, inert, and explaining on hover why it cannot be used.
     *
     * The hint lives in both `title` (the tooltip the player asked for) and the
     * button's own hint line, so it is readable without a mouse too.
     *
     * @param {string} hint Why LAN is unavailable, and what to do instead.
     */
    function markLanUnavailable(hint) {
        const hintEl = overlay.querySelector("#menu-lan-hint");
        if (hintEl) hintEl.textContent = hint;
        lanBtn.title = `${hint} (Launch with --lan.)`;
        lanBtn.disabled = true;
        lanBtn.classList.add("is-unavailable");
        lanBtn.setAttribute("aria-disabled", "true");
        // A disabled button cannot be hovered meaningfully on touch and cannot
        // take focus, so keep the tooltip reachable from the keyboard.
        lanBtn.tabIndex = 0;
    }

    /**
     * Fetch the addresses another player can use to join this game.
     *
     * The lobby owns this answer: the game instance listens on loopback, so the
     * only usable address is the lobby's lane route, and only the lobby knows
     * its own public port and which interfaces this machine has.
     *
     * @returns {Promise<{links: {label: string, url: string}[], hint: string}>}
     */
    async function fetchShareLinks() {
        const token = laneToken();
        if (!token) {
            // No /lane/<token> prefix: this page is served by something that is
            // not the multi-player lobby (e.g. `--mode host`), so there is no
            // lobby route to hand out.
            throw new Error("This launcher cannot produce a join link. Run launch_client.py without --mode host.");
        }
        // The links endpoint lives on the lobby, which is the origin root.
        const res = await fetch(`/api/lane/${encodeURIComponent(token)}/links`, { cache: "no-store" });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) {
            throw new Error(data.message || `Could not get a join link (HTTP ${res.status}).`);
        }
        // A local-only launcher answers with no links on purpose: it listens on
        // loopback, so there is nothing it could honestly hand out. That is a
        // state to explain, not a failure -- the panel still opens, without a
        // link, so choosing LAN falls back to playing locally.
        if (data.local_only) {
            return data;
        }
        if (!data.links || !data.links.length) {
            throw new Error("No network address found. Is this machine on a network?");
        }
        return data;
    }

    /**
     * Show the share panel and resolve once the player is ready to play.
     *
     * Resolves immediately if the player would rather just play locally, so LAN
     * is never a dead end: it is Singleplayer with a courtesy step. A
     * local-only launcher gets the same treatment, with the panel explaining
     * why there is no link instead of showing an empty field.
     *
     * @param {{links: {label: string, url: string}[], local_only?: boolean, hint?: string}} data
     * @returns {Promise<void>}
     */
    function showLinkPanel(data) {
        return new Promise((resolve) => {
            const panel = overlay.querySelector("#menu-lan-links");
            const labelEl = overlay.querySelector("#menu-lan-label");
            const urlEl = overlay.querySelector("#menu-lan-url");
            const copyBtn = overlay.querySelector("#menu-lan-copy");
            const altsEl = overlay.querySelector("#menu-lan-alts");
            const goBtn = overlay.querySelector("#menu-lan-go");

            altsEl.innerHTML = "";
            if (data.local_only) {
                // Nothing to share: hide the link row rather than offer a read-only
                // field holding a URL that cannot connect. "Start playing" stays,
                // so LAN is still Singleplayer.
                labelEl.textContent =
                    data.hint || LOCAL_ONLY_HINT;
                urlEl.value = "";
                urlEl.hidden = true;
                copyBtn.hidden = true;
                goBtn.textContent = "Play";
            } else {
                urlEl.hidden = false;
                copyBtn.hidden = false;
                goBtn.textContent = "Start playing";
                const [best, ...rest] = data.links;
                urlEl.value = best.url;
                labelEl.textContent =
                    data.links.length > 1
                        ? "Share this link (pick the address your friend can reach):"
                        : "Share this link:";

                // Alternative addresses, for multi-homed machines where the guessed
                // interface is not the one the guest can reach.
                for (const link of rest) {
                    const b = document.createElement("button");
                    b.type = "button";
                    b.textContent = link.label;
                    b.title = link.url;
                    b.addEventListener("click", () => {
                        urlEl.value = link.url;
                        copyBtn.classList.remove("done");
                        copyBtn.textContent = "Copy";
                    });
                    altsEl.appendChild(b);
                }
            }

            /**
             * Copy the join link to the clipboard (with a select+execCommand
             * fallback for non-secure contexts).
             */
            async function copy() {
                try {
                    // Clipboard API needs a secure context; fall back to select.
                    if (navigator.clipboard && window.isSecureContext) {
                        await navigator.clipboard.writeText(urlEl.value);
                    } else {
                        urlEl.select();
                        document.execCommand("copy");
                    }
                    copyBtn.classList.add("done");
                    copyBtn.textContent = "Copied";
                } catch (e) {
                    urlEl.select();
                    copyBtn.textContent = "Press Ctrl+C";
                }
            }

            /**
             * Detach the panel's listeners, hide it, and resolve.
             */
            function go() {
                copyBtn.removeEventListener("click", copy);
                goBtn.removeEventListener("click", go);
                panel.classList.remove("visible");
                resolve();
            }

            copyBtn.addEventListener("click", copy);
            goBtn.addEventListener("click", go);

            setStatus("");
            panel.classList.add("visible");
            setStatus(data.local_only ? "Playing alone on this machine." : "Others can join with that link.");
        });
    }

    // -- Provider ---------------------------------------------------------------
    /**
     * Show the menu and resolve the player's choice.
     *
     * Resolves with connection details for Singleplayer or LAN, or with null for
     * Multiplayer so the bootstrap continues to the connect screen.
     *
     * @returns {Promise<{url: string, playerName: string, password: string}|null>}
     */
    function showMenuAndChoose() {
        return new Promise((resolve, reject) => {
            setError("");
            setStatus("");
            showMenu();

            // Whether --lan was passed. Unknown (null) until the lobby answers;
            // until then LAN behaves exactly as it always did.
            let lanAvailable = null;

            // Ask the lobby whether a join link is possible, and grey the LAN
            // button out if it is not. Runs alongside the player's first click,
            // so the button is still fully usable when LAN is possible.
            probeLanAvailability().then((res) => {
                if (lanAvailable !== null) return; // the menu is already resolving
                lanAvailable = res.available;
                if (!res.available) markLanUnavailable(res.hint);
            });

            /**
             * Stop gameplay keys reaching the world while the menu is up.
             * @param {KeyboardEvent} e - The keydown event
             */
            function swallowKeys(e) { e.stopPropagation(); }

            /**
             * Resolve with the connection details for playing here.
             */
            async function onSingleplayer() {
                singleBtn.disabled = true;
                lanBtn.disabled = true;
                setError("");
                setStatus("Entering your game…");
                try {
                    // No server is started here: this page IS the game's own
                    // page, so Singleplayer is just connecting to it.
                    const info = startSingleplayer();
                    cleanup();
                    hideMenu();
                    resolve(info);
                } catch (err) {
                    singleBtn.disabled = false;
                    // LAN stays greyed out when it is greyed out by --lan, not
                    // by this failure: re-enabling it would undo the lock.
                    if (lanAvailable !== false) lanBtn.disabled = false;
                    setStatus("");
                    setError(err && err.message ? err.message : String(err));
                }
            }

            /**
             * LAN is Singleplayer plus a link: fetch the shareable addresses,
             * show them, and once the host is ready, enter the SAME game
             * Singleplayer would have entered.
             *
             * It deliberately builds its connection with startSingleplayer() so
             * the two cannot drift.
             */
            async function onLan() {
                // Greyed out means it was launched without --lan: the port is
                // closed to other machines, so there is no link to find. The
                // button already shows why on hover; the keyboard shortcut must
                // not sneak past it.
                if (lanAvailable === false) return;
                lanBtn.disabled = true;
                singleBtn.disabled = true;
                setError("");
                setStatus("Finding your join link…");
                let data;
                try {
                    data = await fetchShareLinks();
                } catch (err) {
                    if (lanAvailable !== false) lanBtn.disabled = false;
                    singleBtn.disabled = false;
                    setStatus("");
                    setError(err && err.message ? err.message : String(err));
                    return;
                }
                await showLinkPanel(data);
                cleanup();
                hideMenu();
                resolve(startSingleplayer());
            }

            /**
             * Close the menu and resolve with null so the bootstrap proceeds to
             * the connect screen.
             */
            function onMultiplayer() {
                // Leave the menu open underneath while the connect screen
                // renders on top (it has a higher z-index), so backing out of
                // the connect screen is not a dead end in the DOM. The bootstrap
                // only re-shows the menu on an explicit return.
                cleanup();
                hideMenu();
                resolve(null);
            }

            /**
             * Keyboard shortcuts 1-3 for the three menu entries.
             * @param {KeyboardEvent} e - The keydown event
             */
            function onKeydown(e) {
                swallowKeys(e);
                // Keys 1-3. Ignored while the share panel has focus so typing a
                // number into the link field is not read as a menu choice.
                const panelOpen = overlay.querySelector("#menu-lan-links").classList.contains("visible");
                if (panelOpen) return;
                if (e.key === "1") onSingleplayer();
                if (e.key === "2") onLan(); // no-op while LAN is greyed out
                if (e.key === "3") onMultiplayer();
            }

            /**
             * Detach this invocation's listeners (safe to call repeatedly).
             */
            function cleanup() {
                singleBtn.removeEventListener("click", onSingleplayer);
                lanBtn.removeEventListener("click", onLan);
                multiplayerBtn.removeEventListener("click", onMultiplayer);
                document.removeEventListener("keydown", onKeydown, true);
            }

            const multiplayerBtn = overlay.querySelector("#menu-multiplayer");
            singleBtn.addEventListener("click", onSingleplayer);
            lanBtn.addEventListener("click", onLan);
            multiplayerBtn.addEventListener("click", onMultiplayer);
            // Capture phase so the menu sees keys before the game input handlers.
            document.addEventListener("keydown", onKeydown, true);
        });
    }

    // -- Install ----------------------------------------------------------------
    injectStyles();
    buildOverlay();

    // Singleplayer is always available here: this page was served by the game it
    // belongs to (opening the launcher address starts that game), so connecting
    // to it needs no promotion and cannot fail for lack of permission. A
    // page-only client (`--mode client`) has no game to serve it from in the
    // first place, so there is nothing to disable.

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
