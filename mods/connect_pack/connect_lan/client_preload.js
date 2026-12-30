/**
 * LAN Screen mod (preload).
 *
 * The screen a player sees after choosing LAN in the main menu, and the one
 * they are returned to if their LAN game later drops them.
 *
 * Why a lane needs its own screen
 * -------------------------------
 * The main menu's LAN branch connects straight into the game with no prompt at
 * all, which meant two things were never chosen:
 *
 *   - the player name came from localStorage, silently inherited from whatever
 *     the player last typed into the Multiplayer connect screen, and
 *   - the password was hardcoded to "" (see startSingleplayer in connect_menu).
 *
 * A guest who reused that inherited name was then refused by the connect guard
 * with "Player already online", which is indistinguishable from being kicked.
 * Asking for a name and a password at the top of the LAN path is what fixes
 * that at the source: every player in this world has a name they actually
 * chose, and a password they actually set.
 *
 * Why there is no server-link field
 * ---------------------------------
 * The connect screen shows a server-link input because a Multiplayer player
 * has to say WHICH server. A LAN host does not: this page was served BY the
 * game it is joining, on the very origin whose /server socket it speaks to.
 * So the address is derived here (see gameSocketURL) and never displayed --
 * showing an editable field the player must not change would only invite them
 * to break it. The share panel shows the OTHER direction: the link guests use
 * to reach this game.
 *
 * The share link is the lobby's answer, not this page's guess: the game
 * instance listens on loopback, so the only usable address is the lobby's lane
 * route, and only the lobby knows its own public port and this machine's
 * interfaces (GET /api/lane/<token>/links).
 *
 * Why a PRELOAD script:
 * It must exist before the bootstrap opens any socket, exactly like the connect
 * screen. As a preload it is injected by whichever process served the page, is
 * not namespaced, and never travels over the wire.
 *
 * The contract with the bootstrap (pre_initialization.js):
 *   - window.connectLanProvider(notice) is awaited when present.
 *   - It resolves with { url, playerName, password, lan: true }, or with null
 *     when the player backs out to the main menu (the bootstrap then re-shows
 *     the menu rather than opening a socket).
 *
 * The contract with connect_menu:
 *   - The menu's LAN branch resolves null with { lan: true }, which tells the
 *     bootstrap to hand off here instead of to the Multiplayer connect screen.
 */

(() => {
    const NS = "connect_lan";
    const SCREEN_ID = "lan-connect-overlay";

    // -- Back off if another provider owns the LAN screen ----------------------
    if (typeof window.connectLanProvider === "function") {
        console.warn(`[${NS}] A LAN-screen provider is already installed; not creating a second screen.`);
        return;
    }

    // -- Styles ----------------------------------------------------------------
    /**
     * Inject this mod's stylesheet.
     *
     * A preload is not auto-namespaced, so it registers its own styles rather
     * than relying on the engine's styles.css.
     */
    function injectStyles() {
        const style = document.createElement("style");
        style.id = `${NS}-styles`;
        style.textContent = `
            #${SCREEN_ID} {
                position: fixed; inset: 0;
                background: radial-gradient(circle at 50% 30%, #182030 0%, #07090d 70%);
                display: none; align-items: center; justify-content: center;
                z-index: 1150;
            }
            #${SCREEN_ID}.lan-visible { display: flex; }
            .lan-box {
                background: #10131a; border: 1px solid #39404f; border-radius: 10px;
                padding: 24px; width: min(90vw, 460px);
                font: 14px monospace; color: #e8ecf4;
                display: flex; flex-direction: column; gap: 10px;
                box-shadow: 0 20px 60px rgba(0,0,0,0.7);
            }
            .lan-title {
                font: bold 20px monospace; letter-spacing: 2px; text-align: center;
                margin: 0; color: #fff;
            }
            .lan-subtitle {
                text-align: center; color: #7d8798; font-size: 11px; margin: -4px 0 6px;
                line-height: 1.5;
            }
            .lan-box label { color: #ccc; }
            .lan-box input {
                padding: 9px; font: 14px monospace;
                background: #000; color: #0f0; border: 1px solid #39404f; border-radius: 5px;
                min-width: 0;
            }
            .lan-box input[readonly] { color: #7fd6a0; }
            .lan-link-row { display: flex; align-items: center; gap: 8px; }
            .lan-link-row input { flex: 1; }
            .lan-copy {
                padding: 9px 12px; font: 12px monospace; cursor: pointer;
                background: #23303f; color: #e8ecf4; border: 1px solid #39404f;
                border-radius: 5px; white-space: nowrap;
            }
            .lan-copy:hover { background: #2d3d50; }
            .lan-copy.done { background: #1f5136; border-color: #2f7a52; }
            .lan-alts { display: flex; flex-wrap: wrap; gap: 6px; }
            .lan-alts button {
                font: 11px monospace; padding: 5px 9px; cursor: pointer;
                background: #1a222d; color: #9fb4d4; border: 1px solid #2b3341;
                border-radius: 4px;
            }
            .lan-alts button:hover { background: #23303f; color: #e8ecf4; }
            .lan-share {
                display: flex; flex-direction: column; gap: 8px;
                border: 1px solid #2f6ea8; background: #111a26;
                border-radius: 7px; padding: 12px;
            }
            .lan-share .hint { color: #9fb4d4; font-size: 11px; line-height: 1.5; }
            .lan-actions { display: flex; gap: 8px; margin-top: 4px; }
            .lan-btn {
                flex: 1; padding: 11px; font: 14px monospace; cursor: pointer;
                border: 1px solid #39404f; border-radius: 6px;
            }
            .lan-btn.primary { background: #2a6; color: #fff; border-color: #2a6; }
            .lan-btn.primary:hover { background: #3b7; }
            .lan-btn.secondary { background: #1d2532; color: #e8ecf4; }
            .lan-btn.secondary:hover { background: #27313f; border-color: #5b6b86; }
            /* Rejection / validation text. Reserve the lines so the box does not
               jump when a message appears. */
            .lan-error {
                color: #ff5555; font-size: 12px; line-height: 1.5;
                min-height: 16px; white-space: pre-wrap;
            }
            .lan-status { color: #9fb4d4; font-size: 11px; text-align: center; min-height: 14px; }
            @media (pointer: coarse) {
                .lan-box { padding: 18px; gap: 12px; }
                .lan-box input, .lan-btn { padding: 12px; font-size: 16px; min-height: 44px; }
            }
            @supports (padding: env(safe-area-inset-top)) {
                .lan-box {
                    padding-left: max(24px, env(safe-area-inset-left));
                    padding-right: max(24px, env(safe-area-inset-right));
                    padding-top: max(24px, env(safe-area-inset-top));
                    padding-bottom: max(24px, env(safe-area-inset-bottom));
                }
            }
        `;
        document.head.appendChild(style);
    }

    // -- Build the overlay ------------------------------------------------------
    /**
     * Build the LAN screen overlay and append it to <body>.
     *
     * @returns {HTMLDivElement} The overlay element
     */
    function buildOverlay() {
        const overlay = document.createElement("div");
        overlay.id = SCREEN_ID;
        overlay.innerHTML = `
            <div class="lan-box">
                <h1 class="lan-title">LAN</h1>
                <div class="lan-subtitle">Play here with others on your network</div>

                <div class="lan-share" id="lan-share">
                    <label for="lan-url-input">Share this link</label>
                    <div class="lan-link-row">
                        <input type="text" id="lan-url-input" readonly spellcheck="false">
                        <button type="button" class="lan-copy" id="lan-copy">Copy</button>
                    </div>
                    <div class="lan-alts" id="lan-alts"></div>
                    <div class="hint" id="lan-share-hint">
                        They open their own launcher, choose Multiplayer, and paste this.
                    </div>
                </div>

                <label for="lan-name-input">Your player name</label>
                <input type="text" id="lan-name-input" placeholder="Enter a name"
                       autocomplete="off" spellcheck="false">

                <label for="lan-password-input">Password</label>
                <input type="password" id="lan-password-input" placeholder="Set a password"
                       autocomplete="new-password">

                <div class="lan-status" id="lan-status"></div>
                <div class="lan-error" id="lan-error"></div>

                <div class="lan-actions">
                    <button type="button" class="lan-btn secondary" id="lan-back">Back</button>
                    <button type="button" class="lan-btn primary" id="lan-play">Start playing</button>
                </div>
            </div>
        `;
        document.body.appendChild(overlay);
        return overlay;
    }

    // -- Address helpers -------------------------------------------------------
    /**
     * The WebSocket URL of the game that served this page.
     *
     * This is the whole reason this screen needs no server-link input: the page
     * came from its own game, so the socket is on the page's origin. The
     * /lane/<token> prefix (when the launcher routed this page) is carried in
     * __PROTEAN_BASE, injected by whichever process served it.
     *
     * @returns {string} ws(s):// URL ending in /server
     */
    function gameSocketURL() {
        const proto = location.protocol === "https:" ? "wss:" : "ws:";
        const base = (window.__PROTEAN_BASE || "").replace(/\/+$/, "");
        return `${proto}//${location.host}${base}/server`;
    }

    /**
     * The lane token this page belongs to, if it has one.
     *
     * @returns {string|null} null when this page was not served through the
     *     lobby's /lane/<token> route (e.g. a `--mode host` process), which
     *     means there is no share link to fetch.
     */
    function laneToken() {
        const base = (window.__PROTEAN_BASE || "").replace(/\/+$/, "");
        return base.split("/").filter(Boolean).pop() || null;
    }

    // -- Overlay wiring --------------------------------------------------------
    let overlay = null;
    let urlInput = null;
    let copyBtn = null;
    let altsEl = null;
    let shareHint = null;
    let nameInput = null;
    let passwordInput = null;
    let playBtn = null;
    let backBtn = null;
    let statusEl = null;
    let errorEl = null;

    /**
     * Set the status line text.
     * @param {string} text
     */
    function setStatus(text) { if (statusEl) statusEl.textContent = text || ""; }
    /**
     * Set the error line text.
     * @param {string} text
     */
    function setError(text) { if (errorEl) errorEl.textContent = text || ""; }

    /**
     * Show the screen.
     */
    function show() { if (overlay) overlay.classList.add("lan-visible"); }
    /**
     * Hide the screen.
     */
    function hide() { if (overlay) overlay.classList.remove("lan-visible"); }

    const LOCAL_ONLY_HINT =
        "This launcher is local-only, so no one else can reach it. "
        + "Restart it with --lan to hand out a join link.";

    // -- Share link ------------------------------------------------------------
    /**
     * Fetch the addresses another player can use to join this game.
     *
     * Never throws: a LAN screen that cannot fetch a link is still a screen
     * worth showing (the host can play alone, or reach this game another way),
     * so a failure degrades to a hint rather than blocking the path.
     *
     * @returns {Promise<{links?: {label: string, url: string}[], local_only?: boolean,
     *                    hint?: string, unavailable?: string}>}
     */
    async function fetchShareLinks() {
        const token = laneToken();
        if (!token) {
            return {
                local_only: true,
                hint: "This launcher cannot produce a join link. "
                    + "Run launch_client.py without --mode host.",
            };
        }
        try {
            const res = await fetch(`/api/lane/${encodeURIComponent(token)}/links`,
                                    { cache: "no-store" });
            const data = await res.json().catch(() => ({}));
            if (!res.ok || !data.ok) {
                return { unavailable: data.message
                    || `Could not get a join link (HTTP ${res.status}).` };
            }
            return data;
        } catch (err) {
            return { unavailable: err && err.message
                ? `Could not get a join link: ${err.message}`
                : "Could not get a join link." };
        }
    }

    /**
     * Render the share panel for whatever the lobby answered.
     *
     * @param {{links?: {label: string, url: string}[], local_only?: boolean,
     *          hint?: string, unavailable?: string}} data
     */
    function renderSharePanel(data) {
        altsEl.innerHTML = "";
        const hideLink = (message) => {
            urlInput.value = "";
            urlInput.hidden = true;
            copyBtn.hidden = true;
            shareHint.textContent = message;
        };

        if (data.unavailable) {
            hideLink(data.unavailable);
            return;
        }
        if (data.local_only) {
            // Nothing to share. Say why rather than showing a URL that cannot
            // connect -- a dead link is worse than an explanation.
            hideLink(data.hint || LOCAL_ONLY_HINT);
            return;
        }
        const links = data.links || [];
        if (!links.length) {
            hideLink("No network address found. Is this machine on a network?");
            return;
        }
        urlInput.hidden = false;
        copyBtn.hidden = false;
        const [best, ...rest] = links;
        urlInput.value = best.url;
        shareHint.textContent = links.length > 1
            ? "They open their own launcher, choose Multiplayer, and paste "
              + "whichever of these addresses they can reach."
            : "They open their own launcher, choose Multiplayer, and paste this.";

        // Alternative addresses, for multi-homed machines where the guessed
        // interface is not the one the guest can reach.
        for (const link of rest) {
            const b = document.createElement("button");
            b.type = "button";
            b.textContent = link.label;
            b.title = link.url;
            b.addEventListener("click", () => {
                urlInput.value = link.url;
                copyBtn.classList.remove("done");
                copyBtn.textContent = "Copy";
            });
            altsEl.appendChild(b);
        }
    }

    /**
     * Copy the join link to the clipboard (with a select+execCommand fallback
     * for non-secure contexts, where the clipboard API is unavailable).
     */
    async function copyLink() {
        if (!urlInput.value) return;
        try {
            if (navigator.clipboard && window.isSecureContext) {
                await navigator.clipboard.writeText(urlInput.value);
            } else {
                urlInput.select();
                document.execCommand("copy");
            }
            copyBtn.classList.add("done");
            copyBtn.textContent = "Copied";
        } catch (e) {
            urlInput.select();
            copyBtn.textContent = "Press Ctrl+C";
        }
    }

    // -- Player identity -------------------------------------------------------
    /**
     * The name this screen should start with.
     *
     * The remembered name is only a CONVENIENCE here, never a default that is
     * submitted unseen: it is put in the box and left for the player to keep or
     * change. The bug this screen exists for was a LAN host silently inheriting
     * a name (and so colliding with the guest who typed it). Showing it makes
     * the inheritance visible and correctable instead of invisible.
     *
     * @returns {string}
     */
    function rememberedName() {
        try {
            return localStorage.getItem("playerName") || "";
        } catch (e) {
            // Storage can be unavailable (private mode, blocked cookies).
            return "";
        }
    }

    /**
     * Create the overlay on first use and cache every control it owns.
     *
     * Kept as one place rather than split between "build" and "bind": the
     * references and the element have to come into existence together, or a
     * later call finds an overlay whose controls were never captured.
     */
    function ensureOverlay() {
        if (overlay) return;
        injectStyles();
        overlay = buildOverlay();
        urlInput = overlay.querySelector("#lan-url-input");
        copyBtn = overlay.querySelector("#lan-copy");
        altsEl = overlay.querySelector("#lan-alts");
        shareHint = overlay.querySelector("#lan-share-hint");
        nameInput = overlay.querySelector("#lan-name-input");
        passwordInput = overlay.querySelector("#lan-password-input");
        playBtn = overlay.querySelector("#lan-play");
        backBtn = overlay.querySelector("#lan-back");
        statusEl = overlay.querySelector("#lan-status");
        errorEl = overlay.querySelector("#lan-error");
    }

    // -- Provider --------------------------------------------------------------
    /**
     * Show the LAN screen and resolve with the player's connection details.
     *
     * Re-showable, like the connect screen: after hiding on submit this
     * detaches its listeners, so a second call rewires them rather than
     * reusing a settled promise. That is what lets a dropped LAN session come
     * straight back here with the reason it dropped.
     *
     * @param {string} [notice] - Why the screen is being shown again (a
     *     disconnect reason). Shown in the error line.
     * @returns {Promise<{url: string, playerName: string, password: string,
     *                    lan: true}|null>} null when the player goes back
     */
    function showLanScreen(notice) {
        return new Promise((resolve) => {
            ensureOverlay();

            // Seed the name once per visit, and only if the box is empty, so a
            // re-opened screen keeps what the player typed.
            if (!nameInput.value) nameInput.value = rememberedName();
            // The password is never remembered: it is not persisted anywhere
            // (same rule as the Multiplayer connect screen).
            passwordInput.value = "";
            setError(notice || "");
            setStatus("");

            const url = gameSocketURL();
            show();
            nameInput.focus();
            nameInput.select();

            // The link is fetched in the background: the player can start
            // typing their name immediately, and a slow lobby never blocks the
            // screen. Rendering it later is invisible to someone mid-keystroke.
            fetchShareLinks().then((data) => {
                if (!overlay.classList.contains("lan-visible")) return;
                renderSharePanel(data);
            });

            let settled = false;

            /**
             * Finish this visit: detach listeners, hide, resolve.
             * @param {object|null} value - Connection details, or null to go back
             */
            function finish(value) {
                if (settled) return;
                settled = true;
                detach();
                hide();
                resolve(value);
            }

            /**
             * Validate the inputs and resolve with the connection details.
             */
            function submit() {
                const playerName = nameInput.value.trim();
                const password = passwordInput.value; // not trimmed: spaces may be intentional
                if (!playerName) {
                    setError("Please enter a player name.");
                    nameInput.focus();
                    return;
                }
                // Fail here, in the screen, rather than letting the server
                // reject the name: a name that is already in play is the one
                // rejection this screen exists to prevent, and telling the
                // player before a socket is opened is the clearest place to do
                // it. (The server still enforces it; this is not the only gate.)
                try {
                    localStorage.setItem("playerName", playerName);
                } catch (e) {
                    // Storage unavailable: the session still works, the name
                    // just is not remembered for next time.
                }
                finish({ url, playerName, password, lan: true });
            }

            /**
             * Leave the screen without connecting.
             */
            function back() { finish(null); }

            /**
             * Submit on Enter in either field.
             * @param {KeyboardEvent} e
             */
            function onKeydown(e) {
                if (e.key === "Enter") {
                    e.preventDefault();
                    submit();
                } else if (e.key === "Escape") {
                    e.preventDefault();
                    back();
                }
            }

            /**
             * Detach this invocation's listeners (safe to call repeatedly).
             */
            function detach() {
                playBtn.removeEventListener("click", submit);
                backBtn.removeEventListener("click", back);
                copyBtn.removeEventListener("click", copyLink);
                nameInput.removeEventListener("keydown", onKeydown);
                passwordInput.removeEventListener("keydown", onKeydown);
            }

            // Clear anything left by a previous invocation before adding ours.
            detach();
            playBtn.addEventListener("click", submit);
            backBtn.addEventListener("click", back);
            copyBtn.addEventListener("click", copyLink);
            nameInput.addEventListener("keydown", onKeydown);
            passwordInput.addEventListener("keydown", onKeydown);
        });
    }

    // -- Install ---------------------------------------------------------------
    // Build now, so the screen exists (hidden) before the player can reach the
    // menu, and so a missing control fails loudly at load instead of on click.
    ensureOverlay();

    window.connectLanProvider = showLanScreen;

    // Hide via the DOM (not the closure) so the engine can hide this screen
    // when it shows a different one; the closure's hide only exists while a
    // connection attempt is pending.
    const hideScreen = () => {
        const el = document.getElementById(SCREEN_ID);
        if (el) el.classList.remove("lan-visible");
    };
    if (typeof window.registerScreenHider === "function") {
        window.registerScreenHider("lan", hideScreen);
    } else {
        (window.__screenHiderQueue = window.__screenHiderQueue || []).push(["lan", hideScreen]);
    }
    console.log(`[${NS}] LAN screen installed (preload).`);
})();
