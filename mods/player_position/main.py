"""
Player position handler mod (backend).

Initialises player state on connect, processes movement input each tick,
and syncs the computed position back to the respective client.

Namespacing: this mod's manifest.json declares "namespace": "player_position".
Every unqualified op, handler name, and game-state key below is automatically
prefixed with it at load time — e.g. "movement_handler" becomes
"player_position:movement_handler". Core keys ("core:...") are always
explicitly qualified and pass through untouched.
"""

from __future__ import annotations

import math

# -- Editor-only typing for the modding API ------------------------------------
# Mod files are loaded by the mod loader with importlib (server/mod_loader.py)
# and never `import` the engine themselves, so the editor cannot tell what
# `gamestate` / `registry` are. These annotations enable Ctrl+click ("Go to
# Definition") on gamestate.get / .set / .add_to_client_sync and the docstring
# hover tooltips.
#
#   * `from __future__ import annotations` at the TOP of this file (required,
#     and it must be the first statement) stores annotations as strings, so
#     they are never evaluated at runtime.
#   * `if TYPE_CHECKING:` is False at runtime, so these imports never execute
#     -> zero runtime cost, no import cycle, mod stays engine-decoupled.
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine.server.game_state import GameState
    from engine.server.ws_registry import Registry


# Debug helper (not registered): standalone scratch-pads for debugging the
# send/receive buffer helpers. Kept as reference.
def testclient_server(gamestate: GameState, registry: Registry) -> None:
    for entry in gamestate.get_client_messages():
        print(entry)


def testserver_client(gamestate: GameState, registry: Registry) -> None:
    gamestate.add_to_broadcast("testsend", "Sent from Server")


# -- Connect handler --------------------------------------------------------------
# Runs on the core:on_player_connect hook: gives a newly connected player its
# default position/speed/look state, then delivers that state to the client as a
# one-time init message.
def onConnect(gamestate: GameState, registry: Registry) -> None:
    """Set up default position, speed, and yaw for a newly connected player."""
    newPlayerName = gamestate.get(["core:players", "newPlayerName"])
    gamestate.initialize(
        ["core:players", newPlayerName, "pos"],
        {"x": 0, "y": 0, "z": 0, "pitch": 0, "yaw": 0},
    )
    gamestate.initialize(["core:players", newPlayerName, "speed"], 8)
    gamestate.initialize(["core:players", newPlayerName, "yaw"], 0)
    gamestate.initialize(["core:players", newPlayerName, "pitch"], 0)
    # Deliver the initialized player state as a one-time init message.
    gamestate.add_to_client_sync(
        "pos", gamestate.get(["core:players", newPlayerName, "pos"])
    )


# -- Movement handler --------------------------------------------------------------
# Runs on the core:tick hook once per tick: reads each client's movement input
# from the receive buffer, integrates it into that player's world position, and
# stores the updated position back into game state.
def updatePlayerPosition(gamestate: GameState, registry: Registry) -> None:
    """Process movement input from clients and update their world positions."""
    # The client sends this mod's movement data under the namespaced key
    # ("movement_handler" -> "player_position:movement_handler").
    ns = registry.current_namespace()
    for data in gamestate.get_client_messages():
        moveState = data["data"].get(f"{ns}:movement_handler")
        if moveState is None:
            continue
        positionUpdateData = moveState
        yaw = positionUpdateData["yaw"]
        speed = positionUpdateData["speed"]

        # forward vector on the horizontal plane (-z is "away" from the camera)
        fx, fz = -math.sin(yaw), -math.cos(yaw)
        # right vector is forward rotated 90 deg around Y
        rx, rz = -fz, fx

        dist = speed * gamestate.get(["core:tickRate"])
        dx = dz = dy = 0.0

        if positionUpdateData["forward"]:
            dx += fx * dist
            dz += fz * dist
        if positionUpdateData["back"]:
            dx -= fx * dist
            dz -= fz * dist
        if positionUpdateData["left"]:
            dx -= rx * dist
            dz -= rz * dist
        if positionUpdateData["right"]:
            dx += rx * dist
            dz += rz * dist
        if positionUpdateData["up"]:
            dy += dist
        if positionUpdateData["down"]:
            dy -= dist

        # Save position & look direction so it persists in game state
        pos = gamestate.get(["core:players", data["playerName"], "pos"])
        pos["x"] += dx
        pos["y"] += dy
        pos["z"] += dz
        pos["yaw"] = yaw
        pos["pitch"] = positionUpdateData["pitch"]
        gamestate.set(["core:players", data["playerName"], "pos"], pos)


# -- Per-client display sync --------------------------------------------------------
# There is deliberately NO display handler here any more. The player's position
# reaches the client through relativeDisplayLib instead: this mod writes it to
# ["core:players", <name>, "pos"] on core:tick, and relDis reads that same key
# during core:calculate_client_display to compute relative object positions
# (carrying the absolute player position on each object as "player"). The old
# "grid_pos" message and its client-side consumer have been removed with the
# grid's move into a relDis addon.
#
# The speed readout is likewise client-side only, by design: the number it shows
# is the player's own setting, held in the client's local ["core:playerData",
# "speed"]. Round-tripping that through the server would add a tick of latency
# and let the readout disagree with the value the client is actually using.


def register(registry: Registry) -> None:
    registry.register_handler(
        "core:on_player_connect", onConnect, "initialize-player-state"
    )
    registry.register_handler("core:tick", updatePlayerPosition, "update-player-pos")
