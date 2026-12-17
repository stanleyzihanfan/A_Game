// -- First-person camera controls ---------------------------------------------
// Initializes the player's look/rotation state and the movement speed.
//
// These seeds are ENGINE defaults, not input tuning: they are read by
// player_position/client.js every tick (yaw/pitch -> camera, speed -> the
// movement message) and must exist even when no input mod is installed. The
// input-side tuning constants live in the owning input mod (inputLib), NOT here.
gameState.set(["core:playerData", "yaw"], 0, true);
gameState.set(["core:playerData", "pitch"], 0, true);
gameState.set(["core:playerData", "speed"], 8, true); // base speed (units/sec)

// -- Input extension point ------------------------------------------------------
// A client mod can become the SOLE owner of gameplay input by setting
// window.inputMod to an object exposing `ownsInput()` (return true to take over
// all gameplay input, e.g. on a touch device). This mirrors the connect-screen
// provider seam (window.connectScreenProvider): the engine exposes a pluggable
// point, a mod fills it. When a mod owns input, the built-in keyboard/mouse/wheel
// handlers below defer to it — that mod becomes the single source of truth for
// what "input" means on the current device, and can swap in a virtual joystick +
// buttons while STILL writing the same ["core:keys", code] and
// ["core:playerData", yaw/pitch] state the other mods read.
//
// Initialize window.inputMod = null here so a mod installs into it lazily at
// runtime (after it streams in), without a preload script. The handlers poll it
// each event, so there's no ordering dependency on when the mod arrives.
window.inputMod = null;

function inputModActive() {
    if (!window.inputMod) return false;
    if (typeof window.inputMod.ownsInput === "function")
        return !!window.inputMod.ownsInput();
    return !!window.inputMod.active;
}

// -- Input handling (engine fallback) --------------------------------------------
// The engine ships a STANDARD input path (keyboard + mouse-look + wheel) that
// serves as the fallback when NO input mod is active. If an input mod owns input
// (window.inputMod -> ownsInput() true), these handlers defer to it via
// inputModActive() and the mod becomes the single source of truth. This keeps
// keyboard input working even when the inputLib mod is absent/disabled.
//
// This fallback is deliberately SELF-CONTAINED: it keeps its own tuning
// constants rather than reaching into the input mod. The values intentionally
// match inputLib's defaults so swapping between the two feels identical, but
// they are duplicated on purpose — the fallback must still work (and stay
// tunable in isolation) with no input mod installed at all. Tune gameplay feel
// in your input mod; these only govern the no-mod case.
const FALLBACK_SENSITIVITY = 0.002;  // radians per pixel
const FALLBACK_SCROLL_DIALATION = 0.005;

// -- Keyboard (fallback) ---------------------------------------------------------
document.addEventListener("keydown", (e) => {
    // If an input mod owns gameplay input, let it handle the event instead.
    if (inputModActive()) return;
    // Pass the event through when the scene mod hasn't loaded yet
    // (window.isGameFocused undefined, e.g. login screen) OR the focused
    // element is not the game screen (e.g. a text input).
    if (!window.isGameFocused || !window.isGameFocused()) {
        return;
    }
    gameState.set(["core:keys", e.code], true, true);
    e.preventDefault();
    wsRegistry.dispatch("core:keydown", gameState);
});
document.addEventListener("keyup", (e) => {
    if (inputModActive()) return;
    if (!window.isGameFocused || !window.isGameFocused()) {
        return;
    }
    gameState.set(["core:keys", e.code], false, true);
    wsRegistry.dispatch("core:keyup", gameState);
});

// -- Input handling: mouse (pointer lock + look + scroll) ------------------------
// The renderer's canvas is created by the scene_setup mod, which loads over the
// WebSocket AFTER this bootstrap script. ensurePointerLock() is renderer-
// specific, so it lives in the scene_setup mod and is exposed on `window`; the
// render loop calls it lazily via window.ensurePointerLock (which only runs
// after the scene mod streams in, so the canvas exists by then).
document.addEventListener("mousemove", (e) => {
    if (inputModActive()) return;
    if (
        !window.renderer ||
        document.pointerLockElement !== window.renderer.domElement
    )
        return;
    let yaw = gameState.get(["core:playerData", "yaw"]);
    let pitch = gameState.get(["core:playerData", "pitch"]);
    yaw -= e.movementX * FALLBACK_SENSITIVITY;
    pitch -= e.movementY * FALLBACK_SENSITIVITY;
    pitch = Math.max(-Math.PI / 2 + 0.01, Math.min(Math.PI / 2 - 0.01, pitch));
    gameState.set(["core:playerData", "yaw"], yaw);
    gameState.set(["core:playerData", "pitch"], pitch);
});

// Scroll wheel to control movement speed
document.addEventListener("wheel", (e) => {
    if (inputModActive()) return;
    let speed = gameState.get(["core:playerData", "speed"]);
    speed -= e.deltaY * FALLBACK_SCROLL_DIALATION;
    speed = Math.max(speed, 0);
    gameState.set(["core:playerData", "speed"], speed);
    // No DOM write here: the speed readout is owned by the player_position mod,
    // which polls this state value. Writing an engine element here would make
    // the engine depend on that feature's UI.
});

// -- Resize handler ------------------------------------------------------------
// Owned by the scene_setup mod now (it owns the renderer and camera).

// -- Render loop ---------------------------------------------------------------
let last = performance.now();
let tickDelta = 0; // accumulator for fixed game ticks
let tickrate = 1 / 20; // 20 ticks per second
gameState.set(["core:client_send_buffer"], {}, true);

/**
 * Dispatch a hook from the render/tick loop, swallowing a handler failure.
 *
 * wsRegistry.dispatch() re-throws after logging, which is the right contract
 * for callers that control the flow. In the render loop it is not: a single
 * failing mod handler used to abort the whole frame, so the code AFTER the
 * dispatch — crucially the socket send — never ran. One broken mod could
 * therefore silently stop a client from ever sending input, with the only
 * symptom being "nothing happens". Each hook dispatch is isolated here so a
 * bad mod degrades to "that mod stops working", not "the client goes mute".
 *
 * @param {string} op  Hook to dispatch
 */
function dispatchSafely(op) {
    try {
        wsRegistry.dispatch(op, gameState);
    } catch (e) {
        // Already logged with the handler name by dispatch(); nothing to add.
    }
}

function loop() {
    requestAnimationFrame(loop);

    const now = performance.now();
    // Cap delta time to prevent a spiral of death if the tab is backgrounded
    const dt = Math.min((now - last) / 1000, 0.05);
    last = now;

    tickDelta += dt;
    // Fixed timestep update — runs as many ticks as needed to catch up
    while (tickDelta >= tickrate) {
        gameState.set(["core:deltaTime"], tickrate, true);
        if (gameState.get(["core:initialized"]))
            dispatchSafely("core:tick");
        // Only send while the socket is actually open. After a disconnect the
        // socket is CLOSING/CLOSED, and send() would throw InvalidStateError on
        // every frame for as long as the page is up — flooding the log socket
        // and burying the real error. The send buffer is discarded instead;
        // it is meaningless without a live session.
        if (socket && socket.readyState === WebSocket.OPEN) {
            try {
                socket.send(
                    encode({
                        op: "sync_with_server",
                        params: gameState.get(["core:client_send_buffer"]),
                    }),
                );
            } catch (e) {
                // A send can still fail if the socket closes between the check
                // and the call. Drop the frame rather than throwing every frame.
                console.warn(`[core] send failed: ${e && e.message ? e.message : e}`);
            }
        }
        gameState.set(["core:client_send_buffer"], {}, true);
        tickDelta -= tickrate;
        gameState.set(["core:server_receive_buffer"], []);
    }
    // Make sure the pointer-lock listener is attached once the scene mod's
    // canvas exists (the scene mod loads right before mods_ready).
    if (window.ensurePointerLock) window.ensurePointerLock();
    // Update camera and render frame.
    // Only dispatch core:update_camera once the scene exists. Mods that handle
    // this hook (e.g. player_position) touch the camera directly, and mods load
    // in dependency/alphabetical order — a camera-using mod can be evaluated
    // before scene_setup defines window.camera. Dispatching early would throw
    // a "camera is not defined" ReferenceError on every frame until the scene
    // arrived. The renderer check is the natural gate for "the scene is up".
    if (window.renderer && window.scene && window.camera) {
        dispatchSafely("core:update_camera");
        window.renderer.render(window.scene, window.camera);
    }
}
