/**
 * Relative Display Library (frontend).
 *
 * Turns a list of world-space objects into positions relative to the player,
 * and drives a registered display function once per object each tick.
 *
 * The library is deliberately dumb about *what* it displays: it holds no
 * THREE objects and knows no object names. An addon registers its own display
 * function by listening on the "relDis:displayObj" hook, reads the object it
 * was handed from ["relDis:curObj"], and positions its own THREE node.
 *
 * Namespacing: this mod's manifest.json declares "namespace": "relDis", applied
 * while this script is eval()ed. Unqualified names below resolve to "relDis:*";
 * core hooks ("core:...") pass through untouched.
 */

/**
 * Per-tick scratch slot holding the object currently being displayed.
 */
function initialize(gameState, wsRegistry) {
    gameState.initialize(["curObj"], {});
}

/**
 * Display the object currently being rendered, relative to the player.
 *
 * Addon mods register a handler on "relDis:displayObj" to define their display
 * function. It is dispatched once per object per tick, after that object has
 * been written to ["relDis:curObj"], and receives:
 *
 *   gameState.get(["relDis:curObj"]) -> {
 *       id:  stable identifier assigned by the server (int) — use it to match
 *            the object to your own THREE node
 *       x, y, z:        position relative to the player (world position minus
 *                       player position); the player is therefore at (0,0,0)
 *       pitch, yaw:     the player's look direction, copied onto every object
 *       player:         { x, y, z } absolute player position, for anything that
 *                       needs the world position (e.g. re-centring a tiling grid)
 *   }
 *
 * The hook is dispatched UNQUALIFIED, so it resolves to "relDis:displayObj" and
 * addons must subscribe to that fully-qualified name; the string is already
 * qualified here, so it passes through untouched.
 *
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function updateRelObj(gameState, wsRegistry) {
    const relObj = gameState.readServerMessages("displayObj");
    if (relObj.length === 0) return;
    for (const obj of relObj[0]) {
        gameState.set(["curObj"], obj);
        wsRegistry.dispatch("relDis:displayObj", gameState);
    }
}

wsRegistry.register_handler("core:init", initialize, "initRelDisLib");
wsRegistry.register_handler("core:tick", updateRelObj, "updateRelObj");
