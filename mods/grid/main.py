"""
Relative Grid Floor (backend).

Nothing to do on the server beyond placing the grid object in relDis's object
store. The position written here is the grid's WORLD origin (0,0,0); the
library subtracts the player's position from it on every display pass, and the
client re-centres the finite grid so its edges never show.

Namespacing: this mod's manifest.json declares "namespace": "grid".
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine.server.game_state import GameState
    from engine.server.ws_registry import Registry

# Stable id, so the client can match the object it is handed to its own node.
GRID_ID = 0


def register_grid_object(gamestate: GameState, registry: Registry) -> None:
    """Add the grid to relDis's object list, exactly once.

    Runs on "core:on_mods_loaded", after every mod's register() — including
    relativeDisplayLib's, which creates ["relDis:objects"]. Handlers run in mod
    load order and dependency ordering puts the dependency first, so the store
    already exists by the time this runs.

    Unqualified key "objects" resolves to "grid:objects" — NOT relDis's. The
    qualified form is required for cross-mod access.
    """
    objects = gamestate.get(["relDis:objects"])
    if not isinstance(objects, list):
        objects = []
    if not any(isinstance(o, dict) and o.get("id") == GRID_ID for o in objects):
        objects.append({"id": GRID_ID, "x": 0, "y": 0, "z": 0})
        gamestate.set(["relDis:objects"], objects)


def register(registry: Registry) -> None:
    registry.register_handler("core:on_mods_loaded", register_grid_object, "registerGridObject")
