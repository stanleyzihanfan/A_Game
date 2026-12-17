/**
 * Relative Grid Floor (frontend).
 *
 * A relativeDisplayLib addon. It owns the floor grid's THREE node and handles
 * the "relDis:displayObj" hook, positioning the grid from the relative
 * coordinates the library hands it.
 *
 * This mod replaces the grid that used to live in scene_setup. The camera is
 * parked at the origin and never moves (see player_position/client.js), so the
 * world is what scrolls: the grid is translated by minus the player's position,
 * and because the grid is a FINITE 40x40 GridHelper, it is also re-centred in
 * 40-unit steps so its edge is never within view.
 *
 * Namespacing: this mod's manifest.json declares "namespace": "grid".
 */

const GRID_ID = 0; // must match GRID_ID in this mod's main.py
const GRID_SIZE = 40;
const GRID_DIVISIONS = 40;

/**
 * The grid node, created lazily on first display.
 *
 * Created here rather than in scene_setup because this mod is what displays it;
 * scene_setup is only a hard dependency so window.scene exists first.
 * @returns {THREE.GridHelper}
 */
let gridFloor = null;
function getGridFloor() {
    if (gridFloor === null) {
        gridFloor = new THREE.GridHelper(GRID_SIZE, GRID_DIVISIONS, 0x444444, 0x222222);
        gridFloor.name = "gridFloor";
        window.scene.add(gridFloor);
    }
    return gridFloor;
}

/**
 * Position the grid from a relative-display object.
 *
 * The object comes from ["relDis:curObj"], written by the library once per
 * object per tick before it dispatches this hook:
 *   x, y, z  - the grid's world position minus the player's position
 *   player   - absolute player position, used to re-centre the finite grid
 *
 * The horizontal origin is snapped to a multiple of GRID_SIZE and the grid is
 * shifted by that same amount. Because the grid lies flat on the ground plane
 * at world origin, shifting it by an exact multiple of its own size is
 * invisible: the lattice still falls on the same world coordinates. That is
 * what keeps a finite 40x40 grid from ever running out.
 *
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function displayGrid(gameState, wsRegistry) {
    const obj = gameState.get(["relDis:curObj"]);
    if (!obj || obj["id"] !== GRID_ID) return;
    const grid = getGridFloor();
    const player = obj["player"] || { x: 0, z: 0 };
    // const snappedX = Math.round(player["x"] / GRID_SIZE) * GRID_SIZE;
    // const snappedZ = Math.round(player["z"] / GRID_SIZE) * GRID_SIZE;

    //The snapped versions tile the grid on client side with the server still believing it is at 0,0,0
    // Vertical offset is applied exactly: the player can leave the ground plane.
    // Horizontal adds the snap shift to the relative offset.
    // grid.position.x = obj["x"] + snappedX;
    // grid.position.y = obj["y"];
    // grid.position.z = obj["z"] + snappedZ;
    grid.position.x = obj["x"];
    grid.position.y = obj["y"];
    grid.position.z = obj["z"];
}

/**
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function gridInit(gameState, wsRegistry) {
    getGridFloor();
}

// Register on the hook relDis dispatches. It is already fully qualified, so it
// passes through namespace resolution untouched — this is the exact string the
// relativeDisplayLib JSDoc tells addons to use.
wsRegistry.register_handler("core:init", gridInit, "gridInit");
wsRegistry.register_handler("relDis:displayObj", displayGrid, "displayGrid");
