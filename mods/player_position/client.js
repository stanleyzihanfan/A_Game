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
    moveState.pitch = gameState.get(["core:playerData","pitch"]);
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
 * Apply authoritative position data sent back from the server
 * @param {GameState} gameState 
 * @param {Registry} wsRegistry 
 */
function update_player_position(gameState, wsRegistry) {
    for (const playerposdata of gameState.readServerMessages("grid_pos")) {
        const grid=window.scene.getObjectByName("gridFloor");
        grid.position.x=-playerposdata["x"];
        grid.position.y=-playerposdata["y"];
        grid.position.z=-playerposdata["z"];
    }
}

/**
 * @param {GameState} gameState 
 * @param {Registry} wsRegistry 
 */
function initialize_player_position(gameState, wsRegistry){
    for (const playerPosData of gameState.readServerMessages("pos")) {
        camera.position.x = 0;
        camera.position.y = 0;
        camera.position.z = 0;
        // Persist the look direction into player data so the first-person
        // control state matches where the server thinks the player is facing.
        if (typeof playerPosData["yaw"] === "number") {
            gameState.set(["core:playerData","yaw"],playerPosData["yaw"]);
            camera.rotation.y = playerPosData["yaw"];
        }
        if (typeof playerPosData["pitch"] === "number") {
            gameState.set(["core:playerData","pitch"],playerPosData["pitch"]);
            camera.rotation.x = playerPosData["pitch"];
        }
        camera.rotation.order = "YXZ";
    }
}

wsRegistry.register_handler("core:update_camera", update_camera_rotation, "updateCameraRotation");
wsRegistry.register_handler("core:tick", update_player_move_data, "updatePlayerMoveData");
wsRegistry.register_handler("core:tick", update_player_position, "updatePlayerPos");
wsRegistry.register_handler("core:init", initialize_player_position, "initPlayerPos");