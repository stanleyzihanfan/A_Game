/**
 * Player position handler mod (frontend).
 *
 * Applies the camera rotation from player yaw/pitch, packages movement key
 * states each tick for the server, and updates the camera position when the
 * server sync arrives.
 *
 * Namespacing: this mod's manifest.json declares "namespace": "player_position".
 * The client applies it while this script is eval()ed, so every unqualified op,
 * handler name, and message key below is automatically prefixed — e.g.
 * "movement_handler" becomes "player_position:movement_handler". Core hooks
 * ("core:...") are always explicitly qualified and pass through untouched.
 */

/**
 * Apply yaw and pitch to the Three.js camera
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function update_camera_rotation(gameState, wsRegistry) {
    camera.rotation.order = "YXZ";
    camera.rotation.y = gameState.get(["core:playerData", "yaw"]);
    camera.rotation.x = gameState.get(["core:playerData", "pitch"]);
}

/**
 * Collect held-movement keys and current yaw/speed into the send buffer
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function update_player_move_data(gameState, wsRegistry) {
    const moveState = {};
    moveState.yaw = gameState.get(["core:playerData", "yaw"]);
    moveState.pitch = gameState.get(["core:playerData", "pitch"]);
    moveState.forward = gameState.isKeyDown("KeyW");
    moveState.back = gameState.isKeyDown("KeyS");
    moveState.left = gameState.isKeyDown("KeyA");
    moveState.right = gameState.isKeyDown("KeyD");
    moveState.up = gameState.isKeyDown("Space");
    moveState.down = gameState.isKeyDown("ShiftLeft");
    moveState.speed = gameState.get(["core:playerData", "speed"]);
    gameState.addToSendBuffer("movement_handler", moveState);
}

/**
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function initialize_player_position(gameState, wsRegistry) {
    for (const playerPosData of gameState.readServerMessages("pos")) {
        // The camera stays pinned at the origin for the whole session. Movement
        // is shown by translating the world instead: relativeDisplayLib sends
        // objects relative to the player ("relDis:displayObj" addons such as
        // the grid move by minus this position). Only the look direction is
        // applied here.
        camera.position.x = 0;
        camera.position.y = 0;
        camera.position.z = 0;
        // Persist the look direction into player data so the first-person
        // control state matches where the server thinks the player is facing.
        if (typeof playerPosData["yaw"] === "number") {
            gameState.set(["core:playerData", "yaw"], playerPosData["yaw"]);
            camera.rotation.y = playerPosData["yaw"];
        }
        if (typeof playerPosData["pitch"] === "number") {
            gameState.set(["core:playerData", "pitch"], playerPosData["pitch"]);
            camera.rotation.x = playerPosData["pitch"];
        }
        camera.rotation.order = "YXZ";
    }
}

// -- Speed readout ------------------------------------------------------------------
// Owns the on-screen speed readout that used to be hardcoded in the engine.
//
// BEFORE: engine/client/frontend.html shipped a literal
//     <div id="debug">Speed: 8</div>
// styled by a #debug rule in engine/client/styles.css, and THREE separate places
// hand-wrote into it: main.js's fallback scroll handler and inputLib's
// changeSpeed() and stepSpeedAction(). That was wrong in three ways — the
// default "8" was a magic number duplicating player_position's own default, the
// speed feature's UI lived in the engine rather than in the mod that owns speed,
// and every mod that changed speed had to know an engine DOM id to keep the
// readout right (inputLib even guards getElementById because #debug may not
// exist off the engine page).
//
// NOW: this view is the single owner. The engine has no speed markup, no #debug
// style, and no DOM writes; anything that calls gameState.set(["core:playerData",
// "speed"], ...) is reflected automatically on the next tick, because this
// readout POLLS the state instead of depending on writers to notify it.
//
// What it shows is the player's speed SETTING (["core:playerData", "speed"]),
// which is the same number the wheel and the +/- buttons manipulate. Note this
// is deliberately NOT the server's speed_readout shown earlier: that is measured
// travel (and would read 0 while standing still). If you want both, the server
// payload is still there and can be added as a second row.

const speedStyleId = uiRegistry.register_style(`
    .pp-speed {
        position: fixed;
        top: 10px;
        right: 10px;
        color: #fff;
        font: 14px monospace;
        text-shadow: 1px 1px 2px black;
        pointer-events: none;
        user-select: none;
        white-space: nowrap;
    }
    .pp-speed[hidden] { display: none; }
    @media (pointer: coarse) {
        .pp-speed {
            font-size: 13px;
            top: calc(10px + env(safe-area-inset-top));
            right: calc(10px + env(safe-area-inset-right));
        }
    }
`);

/**
 * @param {UIRegistry} ui
 * @param {*} args
 * @param {HTMLElement} container
 * @returns {string}
 */
function build_speed_readout(ui, args, container) {
    return `<div class="pp-speed" data-pp-speed-readout>Speed: 0</div>`;
}

const speedReadout = uiRegistry.createView("speed_readout", build_speed_readout);
speedReadout.mount();

/**
 * Format a speed setting for display. The setting is a plain number the player
 * nudges with the wheel/buttons, so it is shown trimmed of float noise rather
 * than with a fixed decimal count (8 stays "8", not "8.0").
 * @param {number} value
 * @returns {string}
 */
function format_speed(value) {
    if (typeof value !== "number" || !Number.isFinite(value)) return "--";
    return String(Number(value.toFixed(2)));
}

// Last value painted, so the DOM is only touched when the number really changed.
let paintedSpeed = null;

/**
 * Paint the current speed setting into the readout.
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function update_speed_readout(gameState, wsRegistry) {
    if (!speedReadout.el) return;
    const speed = gameState.get(["core:playerData", "speed"], 0);
    if (speed === paintedSpeed) return;
    paintedSpeed = speed;
    speedReadout.set("[data-pp-speed-readout]", `Speed: ${format_speed(speed)}`);
}

wsRegistry.register_handler(
    "core:update_camera",
    update_camera_rotation,
    "updateCameraRotation",
);
wsRegistry.register_handler(
    "core:tick",
    update_player_move_data,
    "updatePlayerMoveData",
);
// Polls the speed setting every tick, so ANY writer is picked up — the engine's
// fallback wheel handler, inputLib's wheel and speed buttons, or a future mod —
// without those call sites knowing this readout exists.
wsRegistry.register_handler(
    "core:tick",
    update_speed_readout,
    "updateSpeedReadout",
);
wsRegistry.register_handler(
    "core:init",
    initialize_player_position,
    "initPlayerPos",
);
wsRegistry.register_handler(
    "core:on_disconnect",
    function (gameState, wsRegistry) {
        speedReadout.unmount();
        // Remove only THIS mod's style element. clearStyles() would also drop
        // every other mod's injected styles, which is not ours to clean up.
        const styleEl = document.getElementById(speedStyleId);
        if (styleEl) styleEl.remove();
        paintedSpeed = null;
    },
    "cleanupSpeedReadout",
);
