"""
Example Assets — server side.

This mod demonstrates the pattern a display library (like relativeDisplayLib)
should copy for mod-supplied art:

    server decides WHAT exists and WHERE it is
    client decides HOW it looks, drawing on textures it loads itself

The payload below is deliberately shaped like that split. It is a list of typed
objects carrying position/rotation **and nothing image-like** — no pixel data,
no base64, no file contents. The only thing that crosses the wire about art is
the *type* string. The renderer mod's client half maps "crate" to a texture it
loads from its own mod folder, so:

  * the texture is downloaded once and cached by the browser, not re-sent every
    tick (a 60 KB PNG at 20 ticks/s would be ~1.2 MB/s per player, forever);
  * a mod can restyle an object type locally without the server knowing;
  * joining players who run the same mods already have the art.

The textures are NOT declared here. A mod's files are served from its own folder
by the asset server (client/launcher.py), and the client resolves them with
pAssetURL(modID, path). Nothing in this file needs to know a file exists.
"""

# -- The objects this mod puts in the world -------------------------------------- 
# "type" is the contract with the client: the renderer looks it up in a table of
# (geometry, texture). Everything else is per-instance data.
#
# Kept as plain data at module scope so the tick handler stays trivial to read.
OBJECTS = [
    {"id": "crate-0", "type": "crate",   "x": 2.0, "y": 0.5, "z": -3.0, "yaw": 0.0,  "scale": 1.0},
    {"id": "crate-1", "type": "crate",   "x": 4.0, "y": 0.5, "z": -4.0, "yaw": 0.6,  "scale": 1.0},
    {"id": "crate-2", "type": "crate",   "x": 3.0, "y": 1.5, "z": -3.5, "yaw": 1.2,  "scale": 1.0},
    {"id": "friend-0", "type": "player", "x": -3.0, "y": 1.0, "z": 2.0, "yaw": 2.0, "scale": 1.0},
]

# Seconds for one full turn of every object — makes it obvious the data is live
# rather than a one-off initial frame.
SPIN_PERIOD = 12.0


def initialize(gamestate, registry):
    """Seed the state keys this mod owns.

    Unqualified keys are auto-namespaced to "example_assets:", so another mod
    can never collide with them.
    """
    gamestate.initialize(["objects"], OBJECTS)
    gamestate.initialize(["elapsed"], 0.0)


def on_tick(gamestate, registry):
    """Advance the animation clock.

    The objects themselves are static; only their yaw changes. In a real mod this
    is where you would move them by velocity or read them from a player store.
    """
    elapsed = gamestate.get(["elapsed"], 0.0) or 0.0
    tick_rate = gamestate.get(["core:tickRate"], 0.05)
    try:
        tick_rate = float(tick_rate)
    except (TypeError, ValueError):
        tick_rate = 0.05
    gamestate.set(["elapsed"], elapsed + max(tick_rate, 0.0), True)


def send_display(gamestate, registry):
    """Build this player's display payload.

    Runs once per client per tick, inside "core:calculate_client_display". The
    player name is available so a mod can apply per-player filtering (fog of war,
    visibility, LOD) before anything is sent.
    """
    player = gamestate.get(["core:per_client_sync", "player"])
    objects = gamestate.get(["objects"], []) or []
    elapsed = gamestate.get(["elapsed"], 0.0) or 0.0
    spin = (elapsed / SPIN_PERIOD) * 6.283185307179586

    # Copy each object and add the animated yaw. Never mutate the stored list:
    # get() returns a deep copy, but mutating in place is still the habit that
    # causes aliasing bugs the moment a mod keeps a reference.
    display = []
    for i, obj in enumerate(objects):
        frame = dict(obj)
        frame["yaw"] = obj.get("yaw", 0.0) + spin * (1.0 + 0.15 * i)
        display.append(frame)

    # Also tell the client which player this payload is for, so a consumer can
    # skip drawing "its own" model if it wants to.
    gamestate.add_to_client_sync("display", {
        "player": player,
        "objects": display,
    })


def report_assets(gamestate, registry):
    """Log the art this mod expects, once at startup.

    This is the "validate your own paths" half of the pattern. Because a mod's
    files live next to its code, the server CAN check them: a missing texture is
    reported in the terminal at startup instead of appearing as a black square in
    the browser later.

    Do not hardcode the mods directory in a real mod — resolve it from the mod's
    own file location, which is where the loader executed this file from.
    """
    import os
    mod_dir = os.path.dirname(os.path.abspath(__file__))
    for rel in ("textures/crate.png", "ui/example_icon.png"):
        path = os.path.join(mod_dir, *rel.split("/"))
        if os.path.isfile(path):
            print(f"  [example_assets] asset present: {rel} ({os.path.getsize(path)} bytes)")
        else:
            print(f"  \x1b[33m[example_assets] asset MISSING: {rel} — the client will show a placeholder\x1b[0m")


def register(registry):
    registry.register_handler("core:on_mods_loaded", initialize, "init")
    registry.register_handler("core:on_mods_loaded", report_assets, "report_assets")
    registry.register_handler("core:tick", on_tick, "tick_clock")
    registry.register_handler("core:calculate_client_display", send_display, "send_display")
