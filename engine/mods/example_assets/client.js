/**
 * Example Assets — frontend (client side).
 *
 * The other half of the pattern: the server sent typed objects with positions
 * (see main.py); this file decides what a "crate" looks like and renders it.
 *
 * The whole art pipeline is three steps:
 *
 *   1. pAssetURL(modID, path)  -> a URL for a file in this mod's folder.
 *   2. THREE's TextureLoader   -> downloads and decodes it once, cached by URL.
 *   3. A material per TYPE      -> every crate mesh shares one texture/upload.
 *
 * Important: textures load ASYNCHRONOUSLY. A THREE.Mesh created before its
 * texture arrives renders untextured for a moment unless you preload. So this
 * mod builds its type -> material table at load time, when the meshes are
 * created, and the spam of hits to pAssetURL is one fetch per type.
 *
 * This script is eval()'d; top-level const/let are not visible to other scripts.
 * Everything shared is attached to window (window.exampleAssets).
 */

// -- Types this mod knows how to draw -------------------------------------------
// A type the server sends but this map lacks is simply skipped and warned
// about, rather than throwing: a client mod must never take the render loop
// down because a server mod added a new object kind.
const TYPE_TABLE = {
    crate: {
        texturePath: "textures/crate.png",
        size: 1.0,
        // A crate is a plain box; a player is a box too, but slimmer. Real mods
        // would point these at .glb files via THREE.GLTFLoader — the asset
        // pipeline below is identical either way.
    },
    player: {
        texturePath: "textures/crate.png",  // reuse: one download for two types
        size: 0.8,
    },
};

// -- Shared state ----------------------------------------------------------------
// Keyed by object type, so N crates share one material and one GPU upload. This
// is what keeps a hundred crates from meaning a hundred texture downloads.
const materialsByType = {};
const meshesByObjectId = {};
const pendingTypes = new Set();

// Expose for other mods / debugging.
window.exampleAssets = {
    materials: materialsByType,
    meshes: meshesByObjectId,
};

// -- Material table --------------------------------------------------------------
/**
 * Return (creating and starting a load if needed) the mesh material for a type.
 *
 * @param {string} type  Object type from the server's display payload
 * @returns {THREE.Material|null} Material, or null if the type is unknown
 */
function materialFor(type) {
    const spec = TYPE_TABLE[type];
    if (!spec) return null;
    if (materialsByType[type]) return materialsByType[type];

    // Placeholder material first: the object exists in the scene immediately and
    // gets its texture when (if) it arrives. This avoids the classic "object
    // pops in a second late" behaviour and any null-material risk.
    const material = new THREE.MeshLambertMaterial({ color: 0x888888 });
    materialsByType[type] = material;

    if (!pendingTypes.has(type)) {
        pendingTypes.add(type);
        // ONE request per (url), however many types point at it.
        pAssetURL("example_assets", spec.texturePath).then(url => {
            const texture = pLoadTexture(url);
            // A 16x16 crate texture must not be blurred into mush by smoothing.
            texture.magFilter = THREE.NearestFilter;
            texture.minFilter = THREE.NearestMipMapNearestFilter;
            material.map = texture;
            material.color.setHex(0xffffff);  // let the texture show its own colour
            material.needsUpdate = true;
            console.log(`[example_assets] texture ready for type '${type}': ${url}`);
        }).catch(err => {
            console.warn(`[example_assets] could not resolve texture for '${type}': ${err}`);
        });
    }
    return material;
}

// -- Scene sync ------------------------------------------------------------------
/**
 * Create, update or remove meshes to match one display payload.
 *
 * Two things this does that naive "add a mesh per message" code forgets:
 *   * Reuse by object id. The server sends the same crate every tick; rebuilding
 *     it would leak geometry and make it impossible to animate.
 *   * Remove ids that vanished, so a despawned object doesn't linger forever.
 *
 * @param {Array<object>} objects  Objects from the server's "display" message
 */
function syncObjects(objects) {
    const seen = new Set();
    for (const obj of objects) {
        const type = obj.type;
        if (!TYPE_TABLE[type]) {
            // Unknown type: nothing we can draw. Warn once per type.
            if (!pendingTypes.has(`unknown:${type}`)) {
                pendingTypes.add(`unknown:${type}`);
                console.warn(`[example_assets] no renderer for object type '${type}'`);
            }
            continue;
        }
        seen.add(obj.id);
        let mesh = meshesByObjectId[obj.id];
        if (!mesh) {
            const size = TYPE_TABLE[type].size;
            const geo = new THREE.BoxGeometry(size, size, size);
            mesh = new THREE.Mesh(geo, materialFor(type));
            mesh.name = `${type}:${obj.id}`;
            meshesByObjectId[obj.id] = mesh;
            if (window.scene) window.scene.add(mesh);
        }
        // The server sends WORLD coordinates. This is where a "relative display"
        // library's job ends: it forwarded the position it computed, and the
        // renderer places the mesh. If your server already subtracts the player,
        // add the camera/player position back here instead.
        mesh.position.set(obj.x, obj.y, obj.z);
        mesh.rotation.y = obj.yaw || 0;
        if (obj.scale) mesh.scale.setScalar(obj.scale);
    }
    for (const id of Object.keys(meshesByObjectId)) {
        if (seen.has(id)) continue;
        const mesh = meshesByObjectId[id];
        if (window.scene) window.scene.remove(mesh);
        mesh.geometry.dispose();
        delete meshesByObjectId[id];
    }
}

// -- Engine hooks ----------------------------------------------------------------
// core:init fires once for the one-time init payload (sent during the handshake).
// We have nothing to seed here, we just log so the example is easy to follow in
// the terminal.
/**
 * core:init — fires once for the one-time init payload (sent during the
 * handshake). We have nothing to seed here, we just log so the example is easy
 * to follow in the terminal.
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
wsRegistry.register_handler("core:init", function (gameState, wsRegistry) {
    console.log("[example_assets] client initialized");
}, "init");

/**
 * core:tick — reads this mod's display payload. readServerMessages() with no
 * key collects EVERY key under this mod's namespace, so we pick
 * "example_assets:display".
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
wsRegistry.register_handler("core:tick", function (gameState, wsRegistry) {
    if (!window.scene) return;
    for (const msg of gameState.readServerMessages()) {
        const payload = msg && msg["example_assets:display"];
        if (!payload || !Array.isArray(payload.objects)) continue;
        syncObjects(payload.objects);
    }
}, "render_object_3d");

/**
 * core:on_disconnect — cleans up: the socket is gone, the server data is dead,
 * and a reconnect will re-send everything.
 * @param {GameState} gameState
 * @param {Registry} wsRegistry
 */
wsRegistry.register_handler("core:on_disconnect", function (gameState, wsRegistry) {
    for (const id of Object.keys(meshesByObjectId)) {
        const mesh = meshesByObjectId[id];
        if (window.scene) window.scene.remove(mesh);
        mesh.geometry.dispose();
        delete meshesByObjectId[id];
    }
    console.log("[example_assets] cleaned up world objects");
}, "cleanup");

console.log("[example_assets] client loaded");
