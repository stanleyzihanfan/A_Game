/**
 * Connection Screen mod (preload).
 *
 * This script runs BEFORE the bootstrap scripts (pre_initialization.js,
 * main.js). It owns everything about the pre-connection screen:
 *
 *   - the overlay markup (server link, player name, password, connect button);
 *   - the presentation logic (show / hide / validation / error text);
 *   - the provider that returns the resolved connect info to the bootstrap.
 *
 * Why a PRELOAD script and not client_js:
 * The normal mod client_js scripts are streamed over the WebSocket AFTER the
 * user connects (and after the connect-guard decides). The connect screen has
 * to exist BEFORE any connection is made, so it cannot be a normal mod script.
 * The engine's client asset server (client/launcher.py) reads this mod's
 * "client_preload_js" from its manifest and injects it into the page early,
 * so it can host the screen and provide the connect info that the bootstrap
 * collects before opening the socket.
 *
 * The contract with the bootstrap (pre_initialization.js):
 *   - The bootstrap calls window.connectScreenProvider() and awaits it.
 *   - The provider resolves with { url, playerName, password } (url already
 *     normalized to its WebSocket form) or rejects with an Error.
 *
 * The mod provides a namespaced mount so it is discoverable, and it is
 * defensive: if another provider already claimed the connect screen, it backs
 * off rather than duplicating the UI.
 */

(() => {
    // -- Namespace -------------------------------------------------------------
    // This is a PRELOAD script, so it does not get auto-namespaced by the mod
    // loader (that only happens for client_js streamed through load_mod_js).
    // Declared here for clarity and to namespace the mount id.
    const NS = "connect_screen";
    const SCREEN_ID = "server-connect-overlay";

    // -- Back off if another provider owns the connect screen ------------------
    // Preload scripts all run before the bootstrap. If the engine (or another
    // preload mod) already installed a connect screen, we do not duplicate it.
    if (!!window.connectScreenProvider) {
        console.warn(`[${NS}] A connect-screen provider is already installed; not creating a second screen.`);
        return;
    }

    // -- Inject this mod's styles ---------------------------------------------
    /**
     * Inject this mod's stylesheet.
     *
     * The preload script is NOT auto-namespaced, so it must register styles
     * itself. It appends a <style> element rather than relying on the engine's
     * styles.css (the engine no longer ships connect-screen CSS).
     */
    function injectStyles() {
        const style = document.createElement("style");
        style.id = `${NS}-styles`;
        style.textContent = `
            #server-connect-overlay {
                position: fixed; inset: 0;
                background: rgba(0,0,0,0.85);
                display: none; align-items: center; justify-content: center;
                z-index: 1000;
            }
            #server-connect-overlay.connect-visible { display: flex; }
            .connect-box {
                background: #111; border: 1px solid #444; border-radius: 8px;
                padding: 24px; width: min(90vw, 420px);
                font: 14px monospace; color: #fff;
                display: flex; flex-direction: column; gap: 10px;
            }
            .connect-title { font: bold 18px monospace; color: #fff; text-align: center; margin-bottom: 4px; }
            .connect-box label { color: #ccc; }
            .connect-box input {
                padding: 8px; font: 14px monospace;
                background: #000; color: #0f0; border: 1px solid #444; border-radius: 4px;
            }
            .connect-btn {
                padding: 8px; font: 14px monospace; cursor: pointer;
                background: #2a6; color: #fff; border: none; border-radius: 4px;
            }
            .connect-btn:hover { background: #3b7; }
            .connect-error { color: #ff4444; min-height: 16px; }
            /* Mobile: keep the connect form usable on small/touch screens. The box
               already uses min(90vw, 420px); these bump tap targets and respect
               the device safe area so inputs/button aren't hidden by a notch or
               home indicator. */
            @media (pointer: coarse) {
                .connect-box { padding: 18px; gap: 12px; }
                .connect-box input, .connect-btn { padding: 12px; font-size: 16px; min-height: 44px; }
            }
            @supports (padding: env(safe-area-inset-top)) {
                .connect-box {
                    padding-left: max(24px, env(safe-area-inset-left));
                    padding-right: max(24px, env(safe-area-inset-right));
                    padding-top: max(24px, env(safe-area-inset-top));
                    padding-bottom: max(24px, env(safe-area-inset-bottom));
                }
            }
        `;
        document.head.appendChild(style);
    }

    // -- Build the overlay -------------------------------------------------------
    /**
     * Build the connect-screen overlay and append it to <body>.
     * @returns {HTMLDivElement} The overlay element
     */
    function buildOverlay() {
        const overlay = document.createElement("div");
        overlay.id = SCREEN_ID;
        overlay.innerHTML = `
            <div class="connect-box">
                <h1 class="connect-title">Connect</h1>

                <label for="server-url-input">Server link</label>
                <input type="text" id="server-url-input" placeholder="ws://192.168.0.122:8001/lane/xxxx/server">

                <label for="player-name-input">Player name</label>
                <input type="text" id="player-name-input" placeholder="Enter a name">

                <label for="player-password-input">Password</label>
                <input type="password" id="player-password-input" placeholder="Password">

                <button class="connect-btn" id="server-url-submit">Connect</button>
                <div class="connect-error" id="server-url-error"></div>
            </div>
        `;

        // Keep the IDs the bootstrap may reference, and attach to <body> AFTER
        // the other body content so it sits on top (z-index handles stacking).
        document.body.appendChild(overlay);
        return overlay;
    }

    // -- URL normalization (moved from pre_initialization.js) --------------------
    /**
     * Normalize a user-entered server link into a game WebSocket URL.
     *
     * The link a launcher hands out ALREADY ends in /server
     * ("ws://192.168.0.122:8001/lane/<token>/server"), so appending another one
     * -- as this used to do unconditionally -- asked the server for a route
     * that does not exist. The lobby had to special-case that URL
     * ("/lane/<tok>/server/server") to keep the join alive at all, and a
     * dedicated server, which has no such case, just refused it.
     *
     * A link that already names the game socket is therefore used as it is;
     * anything else gets the "/server" it is missing. Trailing slashes are
     * stripped either way.
     *
     * @param {string} input - Raw link as typed by the player
     * @returns {string} ws(s):// URL ending in /server
     */
    function normalizeServerURL(input) {
        if (typeof input !== "string") throw new TypeError("Input must be string!");
        let url = input.trim().replace(/\/+$/, "");      // strip trailing slash(es)
        if (!url) throw new Error("URL cannot be empty");
        url = url.replace(/^https/, "wss").replace(/^http/, "ws");
        // Case-insensitive: a link copied out of a chat client can be
        // capitalised, and "/Server" names the same route.
        if (/\/server$/i.test(url)) return url;
        return url + "/server";
    }

    // -- Provider ---------------------------------------------------------------
    /**
     * Show the connect screen and resolve with the player's connection details.
     *
     * The bootstrap awaits this. It shows the screen, collects the inputs, and
     * resolves with { url, playerName, password }.
     *
     * Optional argument: `notice` is shown in the error line when the screen is
     * re-opened after a disconnect (the bootstrap passes the reason). The screen
     * is deliberately RE-SHOWABLE: after hiding on submit it detaches its
     * listeners, so a second call must rewire them rather than reuse the closed
     * promise. That is what lets a dropped connection return the player here
     * instead of stranding them on a frozen world.
     * @param {string} [notice] - Message to show in the error line
     * @returns {Promise<{url: string, playerName: string, password: string}>}
     */
    function getServerURL(notice) {
        return new Promise((resolve, reject) => {
            const overlay = document.getElementById(SCREEN_ID);
            if (!overlay) {
                reject(new Error("Connect screen overlay not found"));
                return;
            }
            const input = document.getElementById("server-url-input");
            const nameInput = document.getElementById("player-name-input");
            const passwordInput = document.getElementById("player-password-input");
            const button = document.getElementById("server-url-submit");
            const errorDiv = document.getElementById("server-url-error");

            // Only seed fields that are empty, so a re-opened screen keeps what
            // the player already typed instead of resetting it.
            //
            // Deliberately NOT defaulted to location.host: this page may be
            // served by the launcher's router, whose host:port is a lobby, not a
            // game. Defaulting to it would silently aim every "Multiplayer"
            // attempt at the wrong server. The placeholder on the input says what
            // a link looks like instead.
            if (!input.value) {
                input.value = localStorage.getItem("serverURL") || "";
            }
            if (!nameInput.value) nameInput.value = localStorage.getItem("playerName") || "";
            errorDiv.innerText = notice || "";

            /**
             * Show the overlay.
             */
            function show() { overlay.classList.add("connect-visible"); }
            /**
             * Hide the overlay.
             */
            function hide() { overlay.classList.remove("connect-visible"); }
            show();
            if (!notice) input.focus();

            /**
             * Validate the inputs and resolve the provider promise with them.
             */
            function submit() {
                const raw = input.value.trim();
                const playerName = nameInput.value.trim();
                const password = passwordInput.value; // not trimmed — spaces may be intentional

                if (!raw) {
                    errorDiv.innerText = "Please enter a server link.";
                    return;
                }
                let normalized;
                try {
                    normalized = normalizeServerURL(raw);
                } catch (e) {
                    errorDiv.innerText = `Invalid URL: ${e.message}`;
                    return;
                }

                localStorage.setItem("serverURL", raw);
                localStorage.setItem("playerName", playerName);
                // password intentionally not persisted

                hide();
                detach();
                resolve({ url: normalized, playerName, password });
            }
            /**
             * Submit when the player presses Enter in any field.
             * @param {KeyboardEvent} e - The keydown event
             */
            function onKeydown(e) {
                if (e.key === "Enter") submit();
            }
            /**
             * Detach this invocation's listeners (safe to call repeatedly).
             */
            function detach() {
                button.removeEventListener("click", submit);
                input.removeEventListener("keydown", onKeydown);
                nameInput.removeEventListener("keydown", onKeydown);
                passwordInput.removeEventListener("keydown", onKeydown);
            }

            // Clear any listeners left by a previous invocation before adding.
            detach();
            button.addEventListener("click", submit);
            input.addEventListener("keydown", onKeydown);
            nameInput.addEventListener("keydown", onKeydown);
            passwordInput.addEventListener("keydown", onKeydown);
        });
    }

    // -- Install ----------------------------------------------------------------
    injectStyles();
    buildOverlay();

    // Expose the provider to the bootstrap. Use a distinct, namespaced global so
    // other preload mods can coexist.
    window.connectScreenProvider = getServerURL;
    // Let the engine hide this screen when it shows a different one. Resolved
    // through the DOM rather than the closure above, because that `hide` only
    // exists while a connection attempt is pending.
    /**
     * Hide the connect screen via the DOM.
     */
    const hideScreen = () => {
        const el = document.getElementById(SCREEN_ID);
        if (el) el.classList.remove("connect-visible");
    };
    if (typeof window.registerScreenHider === "function") {
        window.registerScreenHider("connect", hideScreen);
    } else {
        (window.__screenHiderQueue = window.__screenHiderQueue || []).push(["connect", hideScreen]);
    }
    console.log(`[${NS}] connect screen installed (preload).`);
})();
