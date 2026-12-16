/**
 * Pause menu mod (client).
 *
 * An in-game Escape menu with two options:
 *   - Pause / Resume   (singleplayer only — the host owns the world's clock)
 *   - Return to menu   (tears the session down and shows the main menu again)
 *
 * This is a normal `client_js` mod, not a preload: it only matters once the
 * player is in a world, so it streams in with the rest of the in-game mods.
 *
 * Pausing does NOT stop the server process or the network. It asks the server
 * to zero its tick rate (`pause_menu:setPaused` through the send buffer), which
 * makes `core.py` skip the tick step. The engine keeps sending display data, so
 * the camera and renderer stay live — the WORLD freezes, the application does
 * not. That is why this is offered only when this client is hosting.
 *
 * Return to menu uses the engine's `window.returnToScreen("menu")` seam. The
 * socket is closed deliberately first, and the engine's close handler is told
 * not to treat it as a lost connection (see `leavingGame` in initialization.js).
 */

(() => {
    const NS = "pause_menu";
    const OVERLAY_ID = "pause-menu-overlay";

    // -- State ------------------------------------------------------------------
    let overlay = null;
    let pausedBadge = null;
    let pauseButton = null;
    let isHost = false;
    let isPaused = false;
    let menuOpen = false;

    // -- Styles -----------------------------------------------------------------
    /**
     * Inject this mod's stylesheet.
     */
    function injectStyles() {
        const style = document.createElement("style");
        style.id = `${NS}-styles`;
        style.textContent = `
            #${OVERLAY_ID} {
                position: fixed; inset: 0;
                background: rgba(6, 8, 12, 0.82);
                backdrop-filter: blur(2px);
                display: none; align-items: center; justify-content: center;
                z-index: 2000;
            }
            #${OVERLAY_ID}.pause-visible { display: flex; }
            .pause-box {
                background: #10131a; border: 1px solid #39404f; border-radius: 10px;
                padding: 24px; width: min(90vw, 380px);
                font: 14px monospace; color: #e8ecf4;
                display: flex; flex-direction: column; gap: 10px;
                box-shadow: 0 20px 60px rgba(0,0,0,0.7);
            }
            .pause-title {
                font: bold 20px monospace; letter-spacing: 2px; text-align: center;
                margin: 0 0 6px; color: #fff;
            }
            .pause-btn {
                padding: 12px; font: 14px monospace; cursor: pointer;
                background: #1d2532; color: #e8ecf4;
                border: 1px solid #39404f; border-radius: 6px; text-align: center;
                transition: background 0.12s, border-color 0.12s;
            }
            .pause-btn:hover:not(:disabled) { background: #27313f; border-color: #5b6b86; }
            .pause-btn:disabled { opacity: 0.4; cursor: not-allowed; }
            .pause-hint {
                color: #7d8798; font-size: 11px; text-align: center; margin-top: 4px;
            }
            /* Persistent badge so the player knows the world is frozen. */
            #${NS}-paused-badge {
                position: fixed; top: 10px; left: 50%; transform: translateX(-50%);
                background: rgba(30, 40, 60, 0.92); border: 1px solid #4a6280;
                color: #cfe0f5; font: 12px monospace; padding: 5px 12px;
                border-radius: 20px; z-index: 1999; display: none;
                pointer-events: none;
            }
            #${NS}-paused-badge.visible { display: block; }
            @media (pointer: coarse) {
                .pause-btn { padding: 16px; font-size: 16px; min-height: 48px; }
            }
        `;
        document.head.appendChild(style);
    }

    // -- Build the overlay ------------------------------------------------------
    /**
     * Build the pause overlay and badge, and wire their buttons.
     */
    function buildOverlay() {
        overlay = document.createElement("div");
        overlay.id = OVERLAY_ID;
        overlay.innerHTML = `
            <div class="pause-box">
                <h1 class="pause-title">PAUSED</h1>
                <button class="pause-btn" data-action="pause">Resume</button>
                <button class="pause-btn" data-action="menu">Return to Menu</button>
                <div class="pause-hint">Esc to resume</div>
            </div>
        `;
        document.body.appendChild(overlay);

        pausedBadge = document.createElement("div");
        pausedBadge.id = `${NS}-paused-badge`;
        pausedBadge.textContent = "PAUSED";
        document.body.appendChild(pausedBadge);

        pauseButton = overlay.querySelector('[data-action="pause"]');
        overlay.querySelector('[data-action="menu"]').addEventListener("click", returnToMenu);
        pauseButton.addEventListener("click", togglePause);
    }

    // -- Open / close -----------------------------------------------------------
    /**
     * Open the menu and release pointer lock so the buttons are clickable.
     */
    function openMenu() {
        if (menuOpen) return;
        menuOpen = true;
        // Release the mouse so the player can click the buttons; the click-to-
        // lock listener is still on the canvas, so don't re-lock while open.
        if (document.pointerLockElement) document.exitPointerLock();
        overlay.classList.add("pause-visible");
        updatePauseButton();
    }

    /**
     * Hide the menu.
     */
    function closeMenu() {
        if (!menuOpen) return;
        menuOpen = false;
        overlay.classList.remove("pause-visible");
    }

    /**
     * Sync the pause button's label/enabled state and the hint text with the
     * current host-ness and pause state.
     */
    function updatePauseButton() {
        if (!pauseButton) return;
        pauseButton.disabled = !isHost;
        pauseButton.textContent = isPaused ? "Resume" : "Pause";
        const hint = overlay.querySelector(".pause-hint");
        if (hint) {
            hint.textContent = isHost
                ? "Esc to resume"
                : "Only the host can pause a multiplayer game";
        }
    }

    // -- Send helper -------------------------------------------------------------
    /**
     * Queue a pause request into the send buffer.
     *
     * addToSendBuffer() auto-prefixes an unqualified key with the ACTIVE
     * namespace, and throws if no namespace is active. DOM event handlers run
     * long after the mod's script finished eval()ing, so the namespace stack is
     * empty by then — the call would throw and the request would silently never
     * leave the client. Wrap the write in this mod's namespace so the queueing
     * happens exactly as it does at load time.
     * @param {boolean} paused - Desired paused state to request from the server
     */
    function sendPause(paused) {
        gameState.pushNamespace(NS);
        try {
            gameState.addToSendBuffer("setPaused", paused);
        } finally {
            gameState.popNamespace();
        }
    }

    // -- Pause / resume ---------------------------------------------------------
    /**
     * Request the opposite of the current paused state from the server.
     */
    function togglePause() {
        if (!isHost) return;
        const want = !isPaused;
        // Send the request on this tick's buffer; the server applies it and
        // broadcasts the real state back, which is what updates our UI.
        sendPause(want);
        // Close the menu when resuming, so the player lands straight back in.
        if (!want) closeMenu();
    }

    // -- Return to menu ---------------------------------------------------------
    /**
     * Resume the world if needed, then leave the game and show the menu.
     */
    function returnToMenu() {
        closeMenu();
        // If the world is paused, resume it before leaving: otherwise the local
        // server stays frozen at tickRate 0 and the next singleplayer game
        // would start paused.
        if (isHost && isPaused) {
            sendPause(false);
            // Give the buffer one tick to flush before tearing down.
            setTimeout(() => doReturn(), 100);
            return;
        }
        doReturn();
    }

    /**
     * Tear down the in-game UI and return to the main menu.
     */
    function doReturn() {
        // Tear the UI down first so nothing draws over the menu.
        try { uiRegistry.unmountAll(); } catch (e) { /* nothing mounted */ }
        // Mark the disconnect as deliberate so the engine doesn't show a
        // "lost connection" notice for a departure the player asked for.
        window.leavingGame = true;
        try { if (socket) socket.close(1000, "Returned to menu"); } catch (e) { /* already closed */ }
        window.returnToScreen("menu");
    }

    // -- Escape key -------------------------------------------------------------
    // Registered in the CAPTURE phase so the menu sees Escape before the game's
    // input handlers, and stops it from also reaching the world.
    document.addEventListener("keydown", (e) => {
        if (e.key !== "Escape") return;
        e.preventDefault();
        e.stopPropagation();
        if (menuOpen) closeMenu();
        else openMenu();
    }, true);

    // -- Server state -----------------------------------------------------------
    /**
     * core:tick — mirror the server's authoritative pause state.
     *
     * The server broadcasts core-level pause state each tick; mirror it so the
     * button label and the on-screen badge are always truthful.
     * @param {GameState} gamestate
     * @param {Registry} wsRegistry
     */
    function onTick(gamestate, wsRegistry) {
        const seen = gamestate.readServerMessages("isPaused");
        if (seen.length) {
            isPaused = !!seen[seen.length - 1];
            if (pausedBadge) pausedBadge.classList.toggle("visible", isPaused && !menuOpen);
            if (menuOpen) updatePauseButton();
        }
        // Drop the badge while the overlay is open (the overlay says it already).
        if (pausedBadge) pausedBadge.classList.toggle("visible", isPaused && !menuOpen);
    }

    // -- Init -------------------------------------------------------------------
    window.addEventListener("DOMContentLoaded", () => {
        // Guard against the script streaming in before <body> exists.
        injectStyles();
        buildOverlay();
    });

    // If the DOM is already ready (the normal case: scripts stream after load),
    // build immediately instead of waiting for an event that already fired.
    if (document.readyState !== "loading") {
        injectStyles();
        buildOverlay();
    }

    // Ask the engine whether this process is authoritative. Done once at load;
    // a game never changes host-ness mid-session.
    fetch("/mod_status", { cache: "no-store" })
        .then(r => r.ok ? r.json() : null)
        .then(status => {
            isHost = !!status && status.mode === "host";
            if (pauseButton) updatePauseButton();
        })
        .catch(() => { isHost = false; if (pauseButton) updatePauseButton(); });

    wsRegistry.register_handler("core:tick", onTick, "pause-tick-ui");

    console.log(`[${NS}] pause menu installed.`);
})();
