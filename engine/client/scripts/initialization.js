// -- WebSocket bootstrap -------------------------------------------------------
// Raw message handler before the client is initialized.
let WSConnectStartTime = -1;

// Set while the client is deliberately tearing a session down (return to menu),
// so the socket's close handler does not report it as a lost connection.
let leavingGame = false;

// Which kind of session the current socket was opened for: "singleplayer",
// "lan", or "remote". onSocketClose uses it to decide which screen to come back
// to -- a LAN drop returns to the LAN screen (name still filled in so only the
// refused field has to change), not to the mode chooser.
let lastConnectKind = null;


function initClient() {
    // -- Console overrides (timestamp + forward to server) --------------------
    function formatCustom(date) {
        const year = date.getFullYear();
        const month = String(date.getMonth() + 1).padStart(2, '0');
        const day = String(date.getDate()).padStart(2, '0');
        const hours = String(date.getHours()).padStart(2, '0');
        const minutes = String(date.getMinutes()).padStart(2, '0');
        const seconds = String(date.getSeconds()).padStart(2, '0');
        return `[${year}-${month}-${day} ${hours}:${minutes}:${seconds}]`;
    }
    const originalLog = console.log;
    console.log = function(...args) {
        const timestamp = formatCustom(new Date());
        originalLog.apply(console, [timestamp, ...args]);
        sendClientLog("log", timestamp, args);
    }
    const originalWarn = console.warn;
    console.warn = function(...args) {
        const timestamp = formatCustom(new Date());
        originalWarn.apply(console, [timestamp, ...args]);
        sendClientLog("warn", timestamp, args);
    }
    const originalError = console.error;
    console.error = function(...args) {
        const timestamp = formatCustom(new Date());
        originalError.apply(console, [timestamp, ...args]);
        sendClientLog("error", timestamp, args);
    }
    // Error handling
    window.onerror = function(msg, src, line, col, err) {
        const div = document.getElementById("errorlog");
        if (div) div.innerText += `ERROR: ${msg}\n  at ${src}:${line}:${col}\n`;
        const timestamp = formatCustom(new Date());
        sendClientLog("error", timestamp, [`ERROR: ${msg}\n  at ${src}:${line}:${col}\n`]);
        return false;
    };
    window.onunhandledrejection = function(e) {
        const div = document.getElementById("errorlog");
        if (div) div.innerText += `UNHANDLED PROMISE: ${e.reason}\n`;
        const timestamp = formatCustom(new Date());
        sendClientLog("error", timestamp, [`UNHANDLED PROMISE: ${e.reason}\n`]);
    };
}

function onModsReady() {
    console.log(`Client loading complete`);
    gameState.set(["core:initialized"],false,true);
    // -- Post-load hook ----------------------------------------------------------
    // Fires once, immediately after every mod's client script has been eval()ed
    // and registered, so mods can initialize their client-side state before the
    // socket handoff and the render loop start. Handlers are invoked inside their
    // own namespace. A failing handler is logged but doesn't break the handoff.
    try {
        wsRegistry.dispatch("core:on_mods_loaded", gameState);
    } catch (e) {
        console.error("  A mod's 'core:on_mods_loaded' handler failed; continuing client load");
    }
    // Hand off WebSocket message handling to gamestate
    socket.onmessage = (e) => {
        const msg = msgpack.decode(new Uint8Array(e.data));
        if (msg["op"]==="core:sync_with_client"){
            if (gameState.exists(["core:server_receive_buffer"])){
                let tmp=gameState.get(["core:server_receive_buffer"]);
                tmp.push(msg["data"]);
                gameState.set(["core:server_receive_buffer"],tmp);
            }else{
                gameState.set(["core:server_receive_buffer"],[],true);
                let tmp=gameState.get(["core:server_receive_buffer"]);
                tmp.push(msg["data"]);
                gameState.set(["core:server_receive_buffer"],tmp);
            }
            if (!gameState.get(["core:initialized"])){
                wsRegistry.dispatch("core:init", gameState);
                gameState.set(["core:initialized"],true);
            }
        }
    }
    socket.send(encode({"op": "client_init_done", "params": []}));
    loop();
}

function onSocketOpen() {
    WSConnectStartTime = performance.now();
    leavingGame = false;
    socket.send(encode({"op":"init","playerName":playerName,"psw":playerPassword}));
}

// Client-side disconnect handler. Mirrors the server's core:on_player_disconnect
// hook, but on the client. Fired whenever the game socket closes (server kick,
// network drop, tab close). Mods can register a "core:on_disconnect" handler to
// tear down UI, stop timers, or clean up state. Note that if the socket never
// fully opened (e.g. rejected before mods were streamed), wsRegistry may not
// have any handlers registered yet — dispatch() is a no-op then.
//
// After notifying mods, the player is put back on a screen rather than left
// staring at a frozen world: the connect screen (for multiplayer) with a notice
// explaining why, or the main menu. This is the "remote server died" path.

// Close codes that mean "the SERVER refused this session on purpose", as
// opposed to the connection simply ending or failing underneath us. Each pairs
// with a reason string the server sends (see connect_guard and server/core.py).
//
// 1000 is deliberately NOT here: it is the normal closure, and the server uses
// it both for a routine disconnect and for a liveness drop. Treating it as a
// refusal would tell a player whose session merely ended that their join was
// rejected -- a worse error than the one this map exists to fix.
const REFUSAL_CODES = new Map([
    // 1002 is what the connect guard uses for a name that is already in play.
    [1002, "The server refused this connection."],
    [1013, "The server is not hosting a game right now."],
]);

/**
 * Turn a close code into a human sentence, as a fallback for when the server
 * did not send a readable reason.
 *
 * Without this the player is shown a bare number ("code 1002"), which says
 * nothing they can act on. That mattered most for the rejection this client
 * actually produces: joining with a name that is already in play. The reason
 * string is always preferred; the code is only the last resort.
 *
 * @param {number|null} code  WebSocket close code
 * @returns {string}
 */
function describeCloseCode(code) {
    if (code === null || code === undefined) return "The connection closed unexpectedly.";
    const known = REFUSAL_CODES.get(code);
    if (known) return known;
    // 1006 is what a browser reports when a connection dies WITHOUT a close
    // frame, so the server said nothing we could read.
    if (code === 1006) return "The connection was lost before the server could answer.";
    if (code >= 1000 && code < 1004) return "The connection closed normally.";
    if (code >= 1011 && code < 2000) return "The server hit an internal error.";
    return `The server closed the connection (code ${code}).`;
}

function onSocketClose(e) {
    const code = e && e.code !== undefined ? e.code : null;
    const rawReason = e && e.reason ? String(e.reason).trim() : "";
    const wasClean = e ? !!e.wasClean : false;
    console.log(`[core] Socket closed (code ${code !== null ? code : "unknown"}, reason: ${rawReason})`);
    gameState.set(["core:initialized"], false, true);
    gameState.set(["core:disconnect"], { code, reason: rawReason, wasClean });
    // Notify mods that the client is disconnecting. wsRegistry.dispatch re-enters
    // each handler's namespace, and also re-enters uiRegistry so unqualified ui
    // names resolve inside them.
    wsRegistry.dispatch("core:on_disconnect", gameState);

    // Deliberate teardown (return to menu) already navigated; nothing to report.
    if (leavingGame) { leavingGame = false; return; }

    // Tell the player what happened, in words.
    //
    // The REASON is the actionable half: "Player already online" tells them to
    // pick a different name, while "code 1002" tells them nothing. So the
    // sentence leads and the code trails in parentheses rather than the other
    // way round, and a code with no reason is translated instead of shown raw.
    const refused = code !== null && REFUSAL_CODES.has(code);
    const heading = refused
        ? "Could not join the game"
        : (wasClean ? "Disconnected from the server" : "Lost connection to the server");
    const sentence = rawReason || describeCloseCode(code);
    const detail = code !== null ? `${sentence} (code ${code})` : sentence;

    // Where to go next depends on what was being joined. A LAN session that
    // drops should land back on the LAN screen with the SAME name still typed
    // in, so the only thing the player has to change is the name that was
    // refused -- not the whole address, and not a trip through the menu.
    const wasLan = lastConnectKind === "lan";
    let target;
    if (wasLan && typeof window.connectLanProvider === "function") {
        target = "lan";
    } else if (typeof window.connectMenuProvider === "function") {
        target = "menu";
    } else if (typeof window.connectScreenProvider === "function") {
        target = "connect";
    } else {
        target = "menu";
    }
    if (typeof window.returnToScreen === "function") {
        window.returnToScreen(target, `${heading}: ${detail}`);
    } else {
        showClientNotice(`${heading}: ${detail}`, "error", 0);
    }
}

// Init handler — only runs until mods_ready is received
function onSocketMessage(e) {
    const msg = msgpack.decode(new Uint8Array(e.data));
    if (msg["op"] === "init") {
        console.log("Initializing client...");
        initClient();
        return;
    }
    else if (msg["op"] === "load_mod_js") {
        // params: [modID, source, namespace] — namespace comes from the mod's
        // manifest.json and auto-prefixes unqualified names/keys the script
        // uses, mirroring the server-side mod loader.
        const [modID, src, namespace] = msg["params"];
        try {
            console.log(`Loading frontend mod script: ${modID}`);
            wsRegistry.pushNamespace(namespace);
            gameState.pushNamespace(namespace);
            uiRegistry.pushNamespace(namespace);
            try {
                eval(src);
            } finally {
                wsRegistry.popNamespace();
                gameState.popNamespace();
                uiRegistry.popNamespace();
            }
            console.log(`  ${modID} loaded OK`);
        } catch(err) {
            // Report on ALL channels, not just the on-screen #errorlog. The
            // screen div is transient (the renderer canvas covers it, and a
            // reload wipes it), so console.error is the durable record: the
            // console override above forwards it to the client log WebSocket,
            // which prints it in the terminal running the client asset server.
            // The notice banner makes it visible to the player as well.
            const detail = err && err.stack ? err.stack : (err && err.message ? err.message : String(err));
            console.error(`MOD LOAD ERROR (${modID}): ${detail}`);
            const div = document.getElementById("errorlog");
            if (div) div.innerText += `MOD LOAD ERROR (${modID}): ${err}\n`;
            showClientNotice(`Mod load error (${modID}): ${err && err.message ? err.message : err}`, "error", 0);
        }
        return;
    }
    else if (msg["op"] === "mods_ready") {
        onModsReady();
        return;
    }else{
        console.warn("Backend attempted to access frontend handler " + msg["op"]+" before mod initialization finished with params "+msg["params"]+".");
    }
}
