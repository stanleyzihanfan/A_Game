"""
Relative Display Library (backend).

Collects the world-space objects other mods place in ["relDis:objects"], and
each tick emits them to each client as positions RELATIVE to that client's
player. Addon mods write absolute world positions; this mod is the only place
that knows where the player currently is.

Namespacing: this mod's manifest.json declares "namespace": "relDis". Every
unqualified key below is prefixed with it at load time. Core keys ("core:...")
are explicitly qualified and pass through untouched.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from engine.server.logging_utils import warn

if TYPE_CHECKING:
    from engine.server.game_state import GameState
    from engine.server.ws_registry import Registry

# Busy-guard: set while sendToClient is running, so calculateRelative reports a
# missing player position once instead of once per client per tick.
_player_missing_reported = False


def initialize(gamestate: GameState, registry: Registry) -> None:
    """Create the object store. Addons append to this list directly."""
    gamestate.initialize(["relDis:objects"], [])
    gamestate.initialize(["relDis:relObjs"], [])


def calculateRelative(gamestate: GameState, registry: Registry) -> None:
    """Rebuild ["relDis:relObjs"] relative to the current client's player.

    Runs on "core:calculate_client_display", which core dispatches once per
    ready client per tick with that client's name in
    ["core:per_client_sync", "player"].
    """
    global _player_missing_reported

    player = gamestate.get(["core:per_client_sync", "player"])
    objects = gamestate.get(["relDis:objects"])
    playerPos = gamestate.get(["core:players", player, "pos"])

    # An empty object list is a valid state (nothing placed), so it is not an
    # error. A missing player position IS one: subtracting from it would raise
    # and, because dispatch() re-throws, abort the whole display pass.
    if not isinstance(objects, list):
        gamestate.set(["relDis:relObjs"], [])
        return
    if not isinstance(playerPos, dict):
        if not _player_missing_reported:
            warn(
                "[relDis] No position for player '{}'; relative objects not "
                "computed this tick",
                player,
            )
            _player_missing_reported = True
        gamestate.set(["relDis:relObjs"], [])
        return
    _player_missing_reported = False

    px, py, pz = playerPos.get("x", 0), playerPos.get("y", 0), playerPos.get("z", 0)
    relObj = []
    for i in objects:
        if not isinstance(i, dict):
            continue
        tmp = dict(i)
        tmp["x"] = i.get("x", 0) - px
        tmp["y"] = i.get("y", 0) - py
        tmp["z"] = i.get("z", 0) - pz
        # Carry the player's look direction and absolute position so the client
        # can do things a purely relative position cannot express (e.g. tiling
        # a finite grid so its edge never shows).
        tmp["pitch"] = playerPos.get("pitch", 0)
        tmp["yaw"] = playerPos.get("yaw", 0)
        tmp["player"] = {"x": px, "y": py, "z": pz}
        relObj.append(tmp)
    gamestate.set(["relDis:relObjs"], relObj)


def sendToClient(gamestate: GameState, registry: Registry) -> None:
    """Hand the relative objects to the client on "core:calculate_client_display"."""
    gamestate.add_to_client_sync("displayObj", gamestate.get(["relDis:relObjs"]))


def register(registry: Registry) -> None:
    registry.register_handler("core:on_mods_loaded", initialize, "init")
    registry.register_handler(
        "core:calculate_client_display", calculateRelative, "calculateRelativeDisplay"
    )
    registry.register_handler(
        "core:calculate_client_display", sendToClient, "sendToClient"
    )
