"""
Relative Grid Floor (backend).

Places the floor grid and a scattering of world-space test cubes into relDis's
object store. Everything written here is an ABSOLUTE world position; the
library subtracts the player's position from it on every display pass, so this
module never needs to know where the player is.

Namespacing: this mod's manifest.json declares "namespace": "grid".
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine.server.game_state import GameState
    from engine.server.ws_registry import Registry

# Stable ids, so the client can match each object it is handed to its own node.
# The client uses these to decide which geometry a given object should use, so
# they are part of the wire contract — keep them in sync with client.js.
GRID_ID = 0
FIRST_CUBE_ID = 1

# Scattered test cubes: (x, y, z) in world space.
#
# Chosen to exercise the relative display from different angles and distances —
# near/far, left/right, above and below the ground plane — and deliberately NOT
# in a regular pattern, so a mistake in the per-axis relative math shows up as a
# visible misalignment instead of hiding in the symmetry. y is the cube's centre;
# the grid lies on y=0, so y=0.5 sits one cubic on the floor.
CUBE_POSITIONS = [
    (2.0, 0.5, 0.0),
    (-6.0, 0.5, 4.0),
    (7.0, 0.5, -5.0),
    (-3.0, 0.5, -9.0),
    (0.0, 2.5, -14.0),
    (-11.0, 0.5, 10.0),
    (14.0, 1.5, 9.0),
]


def _upsert_object(objects: list, obj: dict) -> bool:
    """Insert `obj` unless an object with the same id already exists.

    Idempotent on purpose: "core:on_mods_loaded" runs once per server start, but
    this is written so a re-dispatch cannot duplicate the world.
    """
    if any(isinstance(o, dict) and o.get("id") == obj["id"] for o in objects):
        return False
    objects.append(obj)
    return True


def register_display_objects(gamestate: GameState, registry: Registry) -> None:
    """Add the grid and the scattered cubes to relDis's object list.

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

    changed = _upsert_object(objects, {"id": GRID_ID, "x": 0, "y": 0, "z": 0})
    for offset, (x, y, z) in enumerate(CUBE_POSITIONS):
        changed |= _upsert_object(
            objects,
            {"id": FIRST_CUBE_ID + offset, "x": x, "y": y, "z": z},
        )

    if changed:
        gamestate.set(["relDis:objects"], objects)


def register(registry: Registry) -> None:
    registry.register_handler(
        "core:on_mods_loaded", register_display_objects, "registerDisplayObjects"
    )
