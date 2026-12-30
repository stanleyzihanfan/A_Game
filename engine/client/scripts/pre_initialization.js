// -- Pre-initialization bootstrap ----------------------------------------------
// Sets up global error handlers, the client log WebSocket, the main menu /
// connect screen seam, the THREE.js scene, and finally bootstraps the game
// socket once the screen provider resolves connection details.
window.onerror = function(msg, src, line, col, err) {
    const div = document.getElementById("errorlog");
    if (div) div.innerText += `ERROR: ${msg}\n  at ${src}:${line}:${col}\n`;
    // Startup problems happen before initialization.js installs its console
    // overrides, so report them on the on-screen banner too — otherwise a
    // broken mod is only visible in the terminal.
    showClientNotice(`ERROR: ${msg}`, "error");
    return false;
};
window.onunhandledrejection = function(e) {
    const div = document.getElementById("errorlog");
    if (div) div.innerText += `UNHANDLED PROMISE: ${e.reason}\n`;
    showClientNotice(`UNHANDLED PROMISE: ${e.reason}`, "error");
};

//Globals
/**
 * Helper function to encode messages using msgpack
 * @param {*} msg Message to encode
 * @returns Msgpack encoded message
 */
function encode(msg){
    return msgpack.encode(msg);
}

// -- On-screen notices ----------------------------------------------------------
// A small always-available banner for problems the player must see: mod load
// errors, startup failures, and the reason a connection dropped. Created
// lazily but attached directly to <body> so it sits above everything,
// including the menu and connect-screen overlays.
function ensureNoticeArea() {
    let area = document.getElementById("core-notices");
    if (area) return area;
    area = document.createElement("div");
    area.id = "core-notices";
    area.style.cssText = `
        position: fixed; left: 12px; bottom: 12px; z-index: 3000;
        display: flex; flex-direction: column; gap: 6px;
        max-width: min(90vw, 520px); pointer-events: none;
    `;
    document.body.appendChild(area);
    return area;
}

/**
 * Show a notice on screen.
 * @param {string} text  Message to display
 * @param {"error"|"warn"|"info"} [level]  Severity / styling
 * @param {number} [durationMs]  Auto-dismiss after this long (0 = sticky)
 */
function showClientNotice(text, level = "error", durationMs = 9000) {
    if (!document.body) return null;
    const area = ensureNoticeArea();
    const el = document.createElement("div");
    const palette = {
        error: { bg: "rgba(60,12,12,0.96)", border: "#c33", color: "#fff" },
        warn:  { bg: "rgba(60,45,8,0.96)",  border: "#c93", color: "#fff" },
        info:  { bg: "rgba(12,24,40,0.96)", border: "#48c", color: "#fff" },
    }[level] || { bg: "rgba(0,0,0,0.9)", border: "#666", color: "#fff" };
    el.style.cssText = `
        background: ${palette.bg}; border: 1px solid ${palette.border};
        border-left: 4px solid ${palette.border};
        color: ${palette.color}; font: 13px monospace; padding: 8px 10px;
        border-radius: 4px; white-space: pre-wrap; word-break: break-word;
        pointer-events: auto; box-shadow: 0 2px 10px rgba(0,0,0,0.6);
    `;
    el.textContent = text;
    // Click to dismiss early.
    el.addEventListener("click", () => el.remove());
    area.appendChild(el);
    if (durationMs > 0) setTimeout(() => el.remove(), durationMs);
    return el;
}
window.showClientNotice = showClientNotice;

// -- Client log socket ----------------------------------------------------------
// Separate, independent WebSocket to the same merged server (this launcher),
// used only for console.log/warn/error + window.onerror/onunhandledrejection.
// Kept fully separate from the game `socket` — mods still report to the game
// server explicitly via their own ops. Both live on one origin now, so the
// path /clientlog works whether this process is a host or an asset-only client.
let logSocket = null;
let logSocketReady = false;
const logQueue = [];
const LOG_QUEUE_MAX = 500;

function initLogSocket() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    // __PROTEAN_BASE is injected by whichever game served this page (see
    // client/launcher.py). It is non-empty when the launcher routes the page
    // under /lane/<token>/, where a root-absolute "/clientlog" would reach the
    // router instead of this page's own game.
    const base = (window.__PROTEAN_BASE || "").replace(/\/+$/, "");
    logSocket = new WebSocket(`${proto}//${location.host}${base}/clientlog`);
    logSocket.onopen = () => {
        logSocketReady = true;
        while (logQueue.length) {
            logSocket.send(logQueue.shift());
        }
    };
    logSocket.onclose = () => { logSocketReady = false; };
}

function sendClientLog(level, timestamp, args) {
    const payload = encode({
        level,
        timestamp,
        playerName,
        args: args.map(a => {
            try { return typeof a === "string" ? a : JSON.stringify(a); }
            catch { return String(a); }
        })
    });
    if (logSocketReady) {
        logSocket.send(payload);
    } else {
        if (logQueue.length < LOG_QUEUE_MAX) logQueue.push(payload);
    }
}

initLogSocket();

// -- Mod load report ------------------------------------------------------------
// Mod discovery/loading happens in the server process before the browser ever
// connects, so a mod that fails to load would otherwise be invisible to the
// player. The merged server exposes the report at /mod_status; fetch it and put
// every error and warning on screen.
let modStatusPromise = null;
/**
 * Fetch this process's mod load report.
 * @returns {Promise<{errors: string[], warnings: string[], loaded: string[], mode: string}>}
 */
function fetchModStatus() {
    if (!modStatusPromise) {
        // Through proteanURL, not a bare "/mod_status": this page's own game is
        // under __PROTEAN_BASE (see the asset-URL note below), and a root path
        // would ask whoever owns the origin root for its report instead.
        modStatusPromise = fetch(proteanURL("mod_status"), { cache: "no-store" })
            .then(r => r.ok ? r.json() : { errors: [], warnings: [], loaded: [], mode: "unknown" })
            .catch(() => ({ errors: [], warnings: [], loaded: [], mode: "unknown" }));
    }
    return modStatusPromise;
}
window.fetchModStatus = fetchModStatus;

/**
 * Put every mod load error/warning from this process on the on-screen banner.
 * @param {boolean} [sticky]  Keep them until clicked (errors) vs auto-dismiss
 */
function surfaceModStatus(sticky = true) {
    fetchModStatus().then(status => {
        (status.errors || []).forEach(e => showClientNotice(`Mod error: ${e}`, "error", sticky ? 0 : 12000));
        (status.warnings || []).forEach(w => showClientNotice(`Mod warning: ${w}`, "warn", sticky ? 0 : 12000));
    });
}
window.surfaceModStatus = surfaceModStatus;

// -- Main menu / connection screens ---------------------------------------------
// Three optional provider seams, all filled by a mod's client_preload script
// (which runs before this file):
//
//   window.connectMenuProvider()   -> { url, playerName, password } to connect
//                                     now, { lan: true } to hand off to the LAN
//                                     screen, or falsy to continue downward
//   window.connectLanProvider()    -> { url, playerName, password } for a LAN
//                                     game, or null to go back to the menu
//   window.connectScreenProvider() -> { url, playerName, password } for any
//                                     server the player names themselves
//
// A menu mod may install only the menu provider and delegate to the others
// (connect_lan owns the LAN screen, connect_screen owns the Multiplayer one).
// The bootstrap drives the sequence:
//
//   menu (if present) -> [Singleplayer: connect to the socket on this origin]
//                     -> [LAN: LAN screen -> connect]
//                     -> [Multiplayer: connect screen -> connect]
//                     -> open the game socket
//
// Either screen may resolve null, meaning the player backed out: the bootstrap
// then re-shows the menu rather than opening a socket or stranding them.
//
// returnToScreen() is the return path: a mod calls it to bring one of these
// screens back after a disconnect, instead of making the player reload.
function menuProvider() {
    return typeof window.connectMenuProvider === "function" ? window.connectMenuProvider : null;
}
function lanProvider() {
    return typeof window.connectLanProvider === "function" ? window.connectLanProvider : null;
}
function connectProvider() {
    return typeof window.connectScreenProvider === "function" ? window.connectScreenProvider : null;
}

/**
 * Resolve a connection, driving the menu and/or screens as needed.
 *
 * Loops rather than recursing: a screen that resolves null sends the player
 * back to the menu, and from there they may pick again. Each pass is one
 * deliberate choice, so this terminates whenever the player actually chooses.
 *
 * @returns {Promise<{url: string, playerName: string, password: string}>}
 */
async function resolveConnection() {
    const showMenu = menuProvider();
    // 1. Menu, if a mod provides one. It may answer with a full connection
    //    (singleplayer), route to a specific screen ({ lan: true }), or resolve
    //    falsy for the generic connect screen.
    if (showMenu) {
        for (;;) {
            const choice = await showMenu();
            if (choice && choice.url) return choice;
            // LAN: its own screen, because its server is this origin and only
            // the name and password are in question.
            if (choice && choice.lan) {
                const showLan = lanProvider();
                if (!showLan) break; // no LAN screen installed: fall back below
                const lanInfo = await showLan();
                if (lanInfo && lanInfo.url) return lanInfo;
                continue; // backed out of the LAN screen: back to the menu
            }
            break; // Multiplayer (or no menu at all): generic connect screen
        }
    }
    // 2. Connect screen.
    const showConnect = connectProvider();
    if (!showConnect) {
        throw new Error(
            "No connect screen provider found. A mod that declares 'client_preload_js' must install itself on window.connectScreenProvider."
        );
    }
    const info = await showConnect();
    if (info && info.url) return info;
    // The player backed out of the connect screen: offer the menu again if
    // there is one, so closing a screen is never a dead end.
    if (showMenu) return resolveConnection();
    throw new Error("No server was chosen.");
}

// -- Sequential dynamic script loader ------------------------------------------
// Loads scripts one at a time, waiting for each to finish before starting the
// next. Ensures the socket is initialized before all scripts that require it run.
function loadScriptSequential(srcList) {
    return srcList.reduce((chain, src) => chain.then(() => new Promise((resolve, reject) => {
        // A script already present is normally skipped (e.g. after a
        // return-to-menu). But a <script> tag can also exist WITHOUT having run:
        // main.js is loaded right next to resolveConnection(), which waits for
        // the player to pick a game, and in the meantime the CDN's async loader
        // injects that same URL from its own copy of the list. That copy is a
        // script tag that never executes (its inner script had already run), so
        // "tag exists" would skip main.js forever -- no tick loop, no input, and
        // a client that looks connected but is silent. Only a tag that has
        // really run is trusted; otherwise the script is loaded directly.
        const existing = document.querySelector(`script[data-core-src="${src}"]`);
        if (existing && existing.dataset.loaded === "1") { resolve(); return; }
        const s = document.createElement("script");
        s.dataset.coreSrc = src;
        s.src = src;
        s.onload = () => { s.dataset.loaded = "1"; resolve(); };
        s.onerror = () => reject(new Error(`Failed to load script: ${src}`));
        document.head.appendChild(s);
    })), Promise.resolve());
}

// -- Mod assets (textures, models, audio) ----------------------------------------
// A mod ships its art as ordinary files inside its own folder. The engine
// serves those files over HTTP (the catch-all route in client/launcher.py), so
// the only thing a mod's client code needs is to turn a reference like
// "textures/brick.png" into a URL the browser can fetch.
//
// Why not just write a literal URL? Two reasons, both real bugs otherwise:
//
//   1. On a launcher-served page (the URL is /lane/<token>/) the mod's file is
//      NOT on the page's own host — the router owns /lane/<token>/ but never
//      served this mod. A page-relative "mymod/tex.png" would ask the router and
//      get nothing. Resolving against __PROTEAN_BASE points at the right place.
//   2. Mods can live inside a modpack, so their folder path isn't their name.
//      `pAssetURL(modID, path)` asks the server where that mod actually is.
//
// The bundle map is fetched ONCE per page load and shared by every mod.
let bundleMapPromise = null;

/**
 * Return the URL prefix this page is served under ("" or "/lane/<token>").
 * @returns {string}
 */
function proteanBasePath() {
    return (window.__PROTEAN_BASE || "").replace(/\/+$/, "");
}

/**
 * Build a page URL from an already-known relative path.
 * @param {string} relPath  Path relative to whatever serves this page
 * @returns {string}
 */
function proteanURL(relPath) {
    const clean = String(relPath).replace(/^\/+/, "");
    const base = proteanBasePath();
    return base ? `${base}/${clean}` : clean;
}

/**
 * Resolve a file inside a mod to a URL the browser can fetch.
 *
 * Examples (assuming modID "example_assets" holding "textures/crate.png"):
 *
 *   served at http://127.0.0.1:8001/
 *     pAssetURL("example_assets", "textures/crate.png")
 *       -> "example_assets/textures/crate.png"
 *
 *   served through the launcher at http://host:8000/lane/calm-otter-a3f2/
 *     pAssetURL("example_assets", "textures/crate.png")
 *       -> "/lane/calm-otter-a3f2/example_assets/textures/crate.png"
 *
 * An absolute URL (http://, https://, //, or data:) is returned untouched, so a
 * mod may point at a CDN if it really wants to. Relative paths are always
 * resolved against the page, never against the current directory — a mod must
 * not have to know which HTML page is running.
 *
 * @param {string} modID    The modID from that mod's manifest.json
 * @param {string} relPath  Path to the file, relative to the mod's own folder
 * @returns {Promise<string>} Resolves to the URL. Never rejects: an unknown mod
 *          still yields a URL, which 404s visibly instead of failing silently.
 */
function pAssetURL(modID, relPath) {
    const path = String(relPath == null ? "" : relPath).replace(/^\/+/, "");
    if (/^(?:[a-z][a-z0-9+.-]*:|\/\/)/i.test(path)) return Promise.resolve(path);
    if (!bundleMapPromise) {
        // Resolve through the page's own origin so this works under a lane
        // prefix too. A failed fetch leaves an empty map: URLs then fall back
        // to "<modID>/<path>", which is correct for a loose (unpacked) mod.
        bundleMapPromise = fetch(proteanURL("mods/bundles"), { cache: "no-store" })
            .then(r => r.ok ? r.json() : { bundles: {} })
            .catch(() => ({ bundles: {} }));
    }
    return bundleMapPromise.then(map => {
        const folder = (map && map.bundles && map.bundles[modID]) || modID;
        return proteanURL(`${folder}/${path}`);
    });
}

/**
 * Load a texture and register it with THREE's texture cache.
 *
 * This is only a thin convenience over THREE.TextureLoader. The important part
 * is that it returns the *shared* texture instance for a given URL, so ten
 * objects that use "brick.png" download it once and share one GPU upload.
 *
 * @param {string} url  Absolute or page-relative texture URL
 * @param {THREE.TextureLoader} [loader]  Optional shared loader instance
 * @returns {THREE.Texture} The texture (image arrives asynchronously)
 */
function pLoadTexture(url, loader) {
    const texLoader = loader || window.__proteanTextureLoader ||
        (window.__proteanTextureLoader = new THREE.TextureLoader());
    // THREE.TextureLoader caches by URL internally, so this is already
    // deduplicated; we keep one shared instance for the same reason.
    return texLoader.load(url);
}

// Expose on window so streamed mod scripts (eval'd) can reach them.
window.proteanBasePath = proteanBasePath;
window.proteanURL = proteanURL;
window.pAssetURL = pAssetURL;
window.pLoadTexture = pLoadTexture;

// -- Globals shared across scripts -----------------------------------------------
// These stay as top-level let/const so later classic <script> tags can see
// them as bare identifiers, same pattern as before.
let socket = null;                 // game socket, assigned when a connection resolves
const wsRegistry = new Registry(); // WebSocket op handler registry
const gameState = new GameState(); // central client-side game state store
let playerName = "";
let playerPassword = "";

// -- THREE.js scene setup was moved into the scene_setup mod --------------------
// (mods/scene_setup/client.js). It owns the scene, renderer, camera, lighting,
// grid floor, and voxel geometry/materials. Those objects are attached to
// `window` so the mod's other client scripts can still reference them as bare
// globals, and so main.js's render loop can use them at runtime.

// -- Bootstrap: resolve connection, open socket, then load the rest in order ---
/**
 * Bring up the session. Safe to call again after a disconnect: a resolved
 * connection replaces the old socket, and whichever server we connect to
 * streams its own mod scripts for this connection.
 */
async function bootstrap() {
    // Report mod load problems as soon as the page is up.
    surfaceModStatus();

    // Load bootstrap scripts and wait for the player to pick a connection
    // concurrently, so a slow menu does not stall the script loads.
    const [, connectInfo] = await Promise.all([
        loadScriptSequential([
            "client/scripts/initialization.js",
            "client/scripts/main.js"
        ]),
        resolveConnection()
    ]);

    playerName = connectInfo.playerName;
    playerPassword = connectInfo.password;
    // Where this session came from: a LAN screen reports { lan: true }, a
    // singleplayer join reports { local: true }, and the connect screen is the
    // remote fallback. Used only to choose the return screen on a drop.
    openGameSocket(connectInfo.url,
                   connectInfo.lan ? "lan"
                       : (connectInfo.local ? "singleplayer" : "remote"));
}

/**
 * Open the game socket and wire its handlers.
 *
 * @param {string} url  Already-normalized WebSocket URL
 * @param {"singleplayer"|"lan"|"remote"} [kind]  What kind of session this is.
 *     Remembered so a drop can return to the screen the player came from (see
 *     onSocketClose): a refused LAN join comes back to the LAN screen, not to
 *     the mode chooser. Defaults to whatever the current session already is.
 */
function openGameSocket(url, kind) {
    if (kind) lastConnectKind = kind;
    if (socket) {
        // Detach the old socket so its close handler cannot fire a spurious
        // "connection lost" notice for a session we are deliberately leaving.
        socket.onopen = socket.onmessage = socket.onclose = null;
        try { socket.close(); } catch (e) { /* already closed */ }
    }
    socket = new WebSocket(url);
    socket.binaryType = "arraybuffer";
    socket.onopen = onSocketOpen;
    socket.onmessage = onSocketMessage;
    socket.onclose = onSocketClose;
    // Leftover buffers belong to the previous session.
    gameState.set(["core:server_receive_buffer"], [], true);
    gameState.set(["core:initialized"], false, true);
}
window.openGameSocket = openGameSocket;

/**
 * Hide any pre-game screens that are currently showing, except `keep`.
 *
 * Providers register a hider with registerScreenHider(name, fn). Callers use
 * this before showing a new screen so a previous one does not linger behind it.
 *
 * Preload scripts are injected BEFORE this file, so `window.registerScreenHider`
 * does not exist yet when they run. Preloads therefore either call it directly
 * (when present) or push onto `window.__screenHiderQueue`; both are honoured
 * here so registration order never matters.
 *
 * @param {"menu"|"connect"} [keep]  Screen to leave alone
 */
const screenHiders = {};
function registerScreenHider(name, fn) { screenHiders[name] = fn; }
function dismissScreens(keep) {
    for (const [name, hide] of Object.entries(screenHiders)) {
        if (name === keep) continue;
        try { hide(); } catch (e) { console.warn(`[core] hiding ${name} failed:`, e); }
    }
}
// Adopt anything a preload queued up before this file ran.
if (Array.isArray(window.__screenHiderQueue)) {
    for (const [name, fn] of window.__screenHiderQueue) {
        if (typeof fn === "function") screenHiders[name] = fn;
    }
    window.__screenHiderQueue = [];
}
window.registerScreenHider = registerScreenHider;
window.dismissScreens = dismissScreens;

/**
 * Return to a screen after a disconnect or from an in-game menu.
 *
 * @param {"menu"|"lan"|"connect"} name  Which provider to show. A plain
 *     disconnect goes to the menu; a mod that knows which KIND of session
 *     dropped can name "lan" or "connect" to reopen that exact screen, with
 *     the name already typed still in it.
 * @param {string} [notice]        Optional message to surface first (e.g. why)
 */
function returnToScreen(name, notice) {
    if (notice) showClientNotice(notice, "warn", 12000);
    let provider;
    if (name === "menu") provider = menuProvider();
    else if (name === "lan") provider = lanProvider() || connectProvider();
    else provider = connectProvider();
    if (!provider) {
        // No such provider: the only safe fallback is a fresh page. That also
        // resets the socket, the mod registry, and every mod's state.
        showClientNotice(`Cannot return to ${name} (no provider installed); reloading.`, "warn");
        location.reload();
        return;
    }
    // Reset gameplay state so the client-side mods start from a clean slate.
    gameState.set(["core:initialized"], false, true);
    // Hide any screen left over from the last attempt. The connect screen is
    // deliberately kept open underneath the menu when the player picks
    // Multiplayer, so returning to the menu after a failure would otherwise
    // leave a stale connect screen dangling behind it.
    if (typeof window.dismissScreens === "function") window.dismissScreens(name);
    Promise.resolve(provider(notice)).then(info => {
        // A screen may resolve with connection details (reconnect) or with a
        // falsy value (it handled navigation itself, e.g. by reloading).
        if (info && info.url) {
            playerName = info.playerName;
            playerPassword = info.password;
            openGameSocket(info.url,
                           info.lan ? "lan"
                               : (info.local ? "singleplayer" : "remote"));
            return;
        }
        // The player backed out of the screen. Offer the menu again rather than
        // leaving them on a hidden screen with no socket.
        if (name !== "menu") {
            window.returnToScreen("menu");
        }
    }).catch(err => {
        // The player backed out, or the screen failed; stay where we are.
        console.warn(`[core] ${name} provider rejected:`, err && err.message ? err.message : err);
    });
}
window.returnToScreen = returnToScreen;

bootstrap().catch(err => {
    console.error("Bootstrap failed:", err);
    const div = document.getElementById("errorlog");
    if (div) div.innerText += `BOOTSTRAP ERROR: ${err}\n`;
    showClientNotice(`Could not start: ${err && err.message ? err.message : err}`, "error", 0);
});
