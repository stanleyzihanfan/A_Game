/**
 * Relative Grid Floor (frontend).
 *
 * A relativeDisplayLib addon. It owns the THREE nodes for the floor grid and
 * the scattered test cubes, and handles the "relDis:displayObj" hook,
 * positioning each one from the relative coordinates the library hands it.
 *
 * This mod replaces the grid and the static test voxel that used to live in
 * scene_setup. The camera is parked at the origin and never moves (see
 * player_position/client.js), so the world is what scrolls: every node is
 * translated by minus the player's position. Because the grid is a FINITE
 * 40x40 GridHelper, it is additionally re-centred in 40-unit steps so its edge
 * is never within view. The cubes need no such treatment.
 *
 * Namespacing: this mod's manifest.json declares "namespace": "grid".
 */

// Object ids are the wire contract with main.py — keep the two in sync.
const GRID_ID = 0; // must match GRID_ID in this mod's main.py
const FIRST_CUBE_ID = 1; // must match FIRST_CUBE_ID in this mod's main.py

const GRID_SIZE = 40;
const GRID_DIVISIONS = 40;

/**
 * The grid node, created lazily on first display.
 *
 * Created here rather than in scene_setup because this mod is what displays it;
 * scene_setup is only a dependency so window.scene / voxelGeo exist first.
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
 * Cube nodes, keyed by object id.
 *
 * Created lazily on the first display of each id, so the client follows whatever
 * cubes the server actually reports rather than a hard-coded count. A cube's
 * geometry is shared with the rest of the game (window.voxelGeo / voxelMat from
 * scene_setup, the same pair testmod uses) and an edge overlay matches the look
 * the static test voxel had.
 * @type {Map<number, THREE.Mesh>}
 */
const cubeNodes = new Map();
function getCubeNode(id) {
    let node = cubeNodes.get(id);
    if (node === undefined) {
        node = new THREE.Mesh(window.voxelGeo, window.voxelMat);
        node.name = `relCube${id}`;
        node.castShadow = true;
        node.receiveShadow = true;
        window.scene.add(node);

        // Wireframe outline, parented to the mesh so it moves with it for free.
        const edges = new THREE.LineSegments(new THREE.EdgesGeometry(window.voxelGeo), window.edgeMat);
        node.add(edges);

        cubeNodes.set(id, node);
    }
    return node;
}

/**
 * Position the grid from a relative-display object.
 *
 * The object comes from ["relDis:curObj"], written by the library once per
 * object per tick before it dispatches this hook:
 *   x, y, z  - the object's world position minus the player's position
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
 * Position a scattered test cube from a relative-display object.
 *
 * Cubes are small and genuinely finite, so they get no re-centring: the library
 * has already done the subtraction, and the node is placed exactly relative to
 * the stationary camera. The only adjustment is the half-voxel offset that puts
 * the cube's CENTRE on its grid cell instead of its corner — the same +0.5
 * convention testmod uses when it places blocks.
 *
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
function displayCube(gameState, wsRegistry) {
    const obj = gameState.get(["relDis:curObj"]);
    if (!obj) return;
    const id = obj["id"];
    if (!Number.isInteger(id) || id < FIRST_CUBE_ID) return;
    getCubeNode(id).position.set(obj["x"] + 0.5, obj["y"], obj["z"] + 0.5);
}

/**
 * Pre-create the nodes that never change shape, so the first tick is not
 * building geometry while the scene is already rendering.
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
wsRegistry.register_handler("relDis:displayObj", displayCube, "displayCube");
