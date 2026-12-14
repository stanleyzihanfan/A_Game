# Test base game backend mod (deprecated — kept for reference)
# Placeholder voxel world — a few cubes at fixed positions, each [x, y, z] in
# world space (1 unit per voxel).
from __future__ import annotations

voxelAdd = [
    [0, 0, 0], [1, 0, 0], [2, 0, 0],   # a row along X
    [1, 1, 0], [1, 2, 0],               # a column up
    [0, 0, 1], [2, 0, 2],               # scattered
]
voxelRemove = []

# -- Editor-only typing for the modding API ------------------------------------
# Mod files are loaded by the mod loader with importlib (server/mod_loader.py)
# and never `import` the engine themselves, so the editor cannot tell what
# `registry` is. These annotations enable Ctrl+click ("Go to Definition") on
# registry.register_handler and the docstring hovers.
#
#   * `from __future__ import annotations` at the TOP of this file (required,
#     and it must be the first statement) stores annotations as strings, so
#     they are never evaluated at runtime. Without it, the annotation below
#     would raise NameError at import time.
#   * `if TYPE_CHECKING:` is False at runtime, so these imports never execute
#     -> zero runtime cost, no import cycle, mod stays engine-decoupled.
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine.server.ws_registry import Registry

def syncBlocks(params):
    return [{"op": "block_add", "params": [voxelAdd]},
            {"op": "block_remove", "params": [voxelRemove]}]

def register(registry: Registry) -> None:
    # Deprecated op registration — uncomment to bring testmod back.
    # Under auto-namespacing this registers under "testmod:syncBlocks", so the
    # caller must use that fully-qualified form.
    # registry.register_handler("syncBlocks", syncBlocks)
    pass