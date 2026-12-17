/**
 * Example Mod — frontend (client side).
 *
 * This is the client half of the walkthrough mod. It showcases the client-side
 * modding API in one file:
 *
 *   * wsRegistry  — register handlers on engine hooks, and on this mod's own
 *                   custom hook.
 *   * gameState   — get / set / initialize / exists, input (isKeyDown),
 *                   addToSendBuffer (out), readServerMessages (in).
 *   * uiRegistry  — createView (bound handle), bindEvent, register_style.
 *   * PER-CLIENT DIVERGENCE — the "Hallucinate" toggle asks the server to make
 *                   one random player see a distorted world. Every client gets
 *                   the same message key with a DIFFERENT payload, so only the
 *                   chosen player's screen changes. See apply_hallucination().
 *
 * IMPORTANT — engine hooks vs. namespaced names:
 *   Engine hooks are always fully qualified ("core:tick", "core:init", ...).
 *   Everything THIS mod owns (handler names, state keys, UI names, message
 *   keys) is written UNQUALIFIED and the engine auto-prefixes it with the
 *   namespace from manifest.json ("example_mod"). So you write "my_counter"
 *   and it becomes "example_mod:my_counter" — you never write the prefix.
 *
 * This script is eval()'d during the WebSocket handshake (see the client
 * initialization flow). Because it is eval()'d, top-level `const`/`let` are
 * NOT visible to other scripts; attach shared objects to `window` if another
 * mod needs them. We keep everything local here, so no globals are needed.
 */

// --------------------------------------------------------------------------
// Inject this mod's styles. register_style returns an id we can clean up later.
// --------------------------------------------------------------------------
const styleId = uiRegistry.register_style(`
    .example-hud { position: fixed; bottom: 12px; left: 12px; max-width: 260px; }
    .example-hud .ui-row { margin-top: 6px; }
    .example-hud .ui-count { font-weight: bold; }
    .example-hud .example-toggle { margin-top: 6px; }
    .example-hud .example-toggle[data-active="true"] { background: #a33; }
    /* Body-level distortion, applied only on a hallucinating client. Kept
       subtle: a warp that makes the HUD unreadable is not a demo, it is a bug. */
    body.example-hallucinating #ui-root,
    body.example-hallucinating canvas {
        filter: hue-rotate(-25deg) saturate(1.6) contrast(1.15);
    }
    body.example-hallucinating canvas {
        animation: example-swim 7s ease-in-out infinite;
    }
    @keyframes example-swim {
        0%, 100% { transform: scale(1.00) skew(0deg, 0deg); }
        25%      { transform: scale(1.01) skew(0.6deg, -0.4deg); }
        50%      { transform: scale(1.02) skew(-0.5deg, 0.5deg); }
        75%      { transform: scale(1.01) skew(0.3deg, 0.6deg); }
    }
`);

// --------------------------------------------------------------------------
// Build a HUD panel.
// --------------------------------------------------------------------------
/**
 * Build a HUD panel. The builder returns an HTML string and runs lazily on
 * mount(), inside this mod's namespace (createView captured it), so unqualified
 * ui names and state keys are safe.
 * @param {UIRegistry} ui
 * @param {*} args
 * @param {HTMLElement} container
 * @returns {string}
 */
function build_hud(ui, args, container) {
    return `
        <div class="example-hud ui-panel">
            <div class="ui-panel-title">Example Mod</div>
            <div class="ui-row"><span>World count</span><span data-count>0</span></div>
            <div class="ui-row"><span>My score</span><span data-score>0</span></div>
            <div class="ui-row"><span>Facing</span><span data-facing>0</span></div>
            <button class="ui-btn example-hit" data-hit>Add to score</button>
            <button class="ui-btn example-toggle" data-hallucinate>Hallucinate: off</button>
        </div>
    `;
}

// Register once + get a BOUND handle. This runs while "example_mod" is the
// active namespace, so "hud" resolves to "example_mod:hud" and the handle
// captures "example_mod" for all its later calls (at runtime the namespace
// stack is empty, but the handle re-enters it internally).
const hud = uiRegistry.createView("hud", build_hud);
hud.mount();

// --------------------------------------------------------------------------
// UI event handlers (registered on the mod's own event via uiRegistry.on).
// --------------------------------------------------------------------------
/**
 * @param {*} payload
 * @param {UIRegistry} ui
 */
function score_pressed(payload, ui) {
    // The view is already mounted; bump the in-game score through gameState.
    const score = gameState.get(["score"], 0) + 1;
    gameState.set(["score"], score, true);
    hud.set("[data-score]", String(score));
    console.log(`[example_mod] score -> ${score}`);
}

// Register the handler on a namespaced UI event, then wire the DOM click to a
// bound dispatcher. bindEvent captures the namespace NOW and returns a closure
// that re-enters it when fired by the click.
uiRegistry.on("score_pressed", score_pressed);
hud.on("[data-hit]", "click", uiRegistry.bindEvent("score_pressed"));

// --------------------------------------------------------------------------
// Hallucination toggle.
//
// The button does NOT decide anything. It only asks the server to toggle the
// demo; the server picks which player hallucinates. So a click may affect
// somebody else entirely, or nobody if you are the only player. The button's
// label reflects whether the demo is globally ON (learned from the server's
// per-player "hallucination" message), not whether *you* are the victim.
// --------------------------------------------------------------------------
/**
 * Ask the server to flip the hallucination demo on/off.
 * @param {*} payload
 * @param {UIRegistry} ui
 */
function hallucinate_pressed(payload, ui) {
    gameState.addToSendBuffer("hallucinate_toggle", true);
}

uiRegistry.on("hallucinate_pressed", hallucinate_pressed);
hud.on("[data-hallucinate]", "click", uiRegistry.bindEvent("hallucinate_pressed"));

/**
 * Apply this client's own hallucination state.
 *
 * The server sends "hallucination" every tick to every client, but each client
 * is sent a DIFFERENT payload: only the chosen player's has active === true and
 * a non-zero drift. So this function is where two players looking at the same
 * world end up seeing different things.
 *
 * @param {GameState} gameState
 * @param {boolean} active  Whether THIS client is the hallucinating one
 * @param {{x:number,y:number,z:number}} drift  Offset to add to displayed objects
 */
function apply_hallucination(gameState, active, drift) {
    document.body.classList.toggle("example-hallucinating", active);

    const btn = hud.el && hud.el.querySelector("[data-hallucinate]");
    if (btn) {
        btn.textContent = active ? "Hallucinating!" : "Hallucinate: off";
        btn.setAttribute("data-active", active ? "true" : "false");
    }

    if (!active) {
        // Recovered: hand back a zeroed offset so anything reading it resets.
        gameState.set(["drift"], { x: 0, y: 0, z: 0 }, true);
        return;
    }

    gameState.set(["drift"], drift, true);

    // Displace the scene object that is flagged for relative display, if a
    // scene mod provided one. This is the "server tells different clients
    // different stories" half of the demo: the same object, drawn somewhere
    // else, for one player only. Guarded because a bare engine has no scene.
    if (window.scene) {
        const subject = window.scene.getObjectByName("exampleSubject");
        if (subject) {
            subject.position.x += drift.x;
            subject.position.y += drift.y;
            subject.position.z += drift.z;
        }
    }
}

// --------------------------------------------------------------------------
// core:init
// --------------------------------------------------------------------------
/**
 * core:init — one-time init payload from the server (e.g. server-computed
 * per-player data delivered via add_to_client_sync during on_player_connect).
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function on_init(gameState, wsRegistry) {
    for (const data of gameState.readServerMessages("example_data")) {
        console.log("[example_mod] init payload:", data);
        // Seed our client-side copy from the server's authoritative state.
        if (data && typeof data === "object" && "score" in data) {
            gameState.set(["score"], data.score, true);
        }
    }
}
wsRegistry.register_handler("core:init", on_init, "init-state");

// --------------------------------------------------------------------------
// core:tick
// --------------------------------------------------------------------------
/**
 * core:tick — per-tick client logic. Read server messages, collect input,
 * push it to the send buffer. Runs only after the client is initialized.
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function on_tick(gameState, wsRegistry) {
    // Read this mod's messages from the server receive buffer. These were
    // pushed server-side via add_to_broadcast ("world_count") and
    // add_to_client_sync ("score"). readServerMessages auto-scopes to this
    // mod's namespace, so we pass the UNQUALIFIED key.
    const counts = gameState.readServerMessages("world_count");
    if (counts.length) {
        hud.set("[data-count]", String(counts[counts.length - 1]));
    }
    const scores = gameState.readServerMessages("score");
    if (scores.length) {
        gameState.set(["score"], scores[scores.length - 1], true);
        hud.set("[data-score]", String(scores[scores.length - 1]));
    }

    // Per-client hallucination state. Each client receives its OWN copy, so
    // this read is where players diverge: the chosen player's payload has
    // active === true, everyone else's has active === false.
    const hallucinations = gameState.readServerMessages("hallucination");
    if (hallucinations.length) {
        const h = hallucinations[hallucinations.length - 1];
        if (h && typeof h === "object") {
            apply_hallucination(gameState, h.active === true, h.drift || { x: 0, y: 0, z: 0 });
        }
    }

    // Collect input and push it to the send buffer. The key is auto-namespaced
    // ("hello_key" -> "example_mod:hello_key"); the server reads it back under
    // that qualified name.
    const facing = gameState.get(["core:playerData", "yaw"], 0);
    hud.set("[data-facing]", String(facing));
    gameState.addToSendBuffer("hello_key", {
        facing,
        tick: Date.now(),
        keyW: gameState.isKeyDown("KeyW"),
    });
}
wsRegistry.register_handler("core:tick", on_tick, "tick-work");

// --------------------------------------------------------------------------
// core:update_camera
// --------------------------------------------------------------------------
/**
 * core:update_camera — every render frame (requestAnimationFrame). Guarded:
 * a bare engine may have no camera; if it does, we drive it from game state.
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function on_update_camera(gameState, wsRegistry) {
    // Defensive: only touch window.camera if a scene/camera mod provided it.
    if (!window.camera) return;
    const yaw = gameState.get(["core:playerData", "yaw"], 0);
    const pitch = gameState.get(["core:playerData", "pitch"], 0);
    window.camera.rotation.order = "YXZ";
    window.camera.rotation.y = yaw;
    window.camera.rotation.x = pitch;
}
wsRegistry.register_handler("core:update_camera", on_update_camera, "update-camera");

// --------------------------------------------------------------------------
// A custom event hook owned by this mod (client side).
// --------------------------------------------------------------------------
/**
 * A custom event hook owned by this mod (client side). The engine lets a mod
 * create/dispatch its own hooks too. This is declared unqualified, so it
 * resolves to "example_mod:my_event".
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function on_my_event(gameState, wsRegistry) {
    console.log("[example_mod] custom client hook 'my_event' dispatched.");
}
wsRegistry.register_handler("my_event", on_my_event, "handle-my-event");

// --------------------------------------------------------------------------
// core:on_disconnect
// --------------------------------------------------------------------------
/**
 * core:on_disconnect — client-side cleanup when the game socket closes.
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function on_disconnect(gameState, wsRegistry) {
    document.body.classList.remove("example-hallucinating");
    hud.unmount();
    uiRegistry.clearStyles();
    console.log("[example_mod] cleaned up client UI on disconnect.");
}
wsRegistry.register_handler("core:on_disconnect", on_disconnect, "cleanup");

console.log("[example_mod] client loaded.");
