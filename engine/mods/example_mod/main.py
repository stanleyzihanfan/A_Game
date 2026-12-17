"""
Example Mod — backend (server side).

This is a self-contained, heavily-commented walkthrough of the server-side
modding API. It is deliberately *defensive* (it never assumes game content is
present) so it runs against a bare engine with zero mods — ideal for learning
the API or for any game that embeds the engine.

It demonstrates, in one mod:

  * The `register(registry)` entry point and auto-namespacing.
  * The server `Registry` (register_handler / dispatch / get_handler).
  * The server `GameState` (get / set / initialize / exists).
  * Reading client input (get_client_messages) and syncing back out
    (add_to_broadcast / add_to_client_sync).
  * The server event hooks (core:on_mods_loaded, core:on_player_connect,
    core:tick, core:calculate_client_display, core:on_player_disconnect).
  * Creating and dispatching a mod's OWN custom event hook.
  * PER-PLAYER DIVERGENCE — clients of the same server deliberately seeing
    different things. See the "hallucination" section below.

-- The hallucination demo ------------------------------------------------------
"core:calculate_client_display" runs once per client per tick, with that
client's name already in ["core:per_client_sync", "player"]. That is the whole
trick: the server can send each client a different payload, so two players
looking at the same world can be shown different things. Nothing about this is
client-side lying — the server is the one telling different stories.

One player is chosen, flagged in their per-player state
(["core:players", <name>, "example_data", "hallucinating"]) and receives
distorted display data. Everyone else receives the undistorted version. The
flag lives in game state, so any other mod can read it and react.
"""

from __future__ import annotations

# The engine calls `register(registry)` once, after the mod loader has pushed
# this mod's namespace onto both the Registry and the GameState namespace
# stacks. While `register()` runs (and later, while any of this mod's handlers
# run), EVERY unqualified op/handler name AND state key is automatically
# prefixed with the namespace declared in manifest.json ("example_mod").
#
# So you write `"core:tick"` (contains ":", passes through) for engine hooks,
# and you write `"my_counter"` (no ":") for your own handler/state names —
# the engine turns it into "example_mod:my_counter" for you. You never write
# the prefix yourself.

import math
import time

# -- Logging -------------------------------------------------------------------
# Import the engine's terminal logging helpers and use them instead of a bare
# print(). They add a timestamp and a severity colour matching the client's
# console.log/warn/error, so a mod's output looks the same as the engine's in the
# terminal the server was launched from.
#
#   log(...)    plain, timestamped
#   warn(...)   yellow  — something is off but the server keeps running
#   error(...)  red     — something failed
#
# `level` is keyword-only, so a format argument can never be mistaken for a
# level. Colour a message that needs no interpolation with the keyword form —
# no placeholder args required — or just use warn()/error():
#
#   log("starting")                       # plain
#   log("starting", level="warn")         # yellow
#   log("port {} busy", port, level="error")   # red, interpolated
#
# These imports DO run at runtime (unlike the typing imports below), which makes
# this mod depend on `server.logging_utils`. That is a deliberate trade: the mod
# loader puts the engine root on sys.path before loading any mod, so the import
# always resolves, and terminal output is basic enough that the helper is not
# expected to move or change. If you would rather keep a mod fully decoupled,
# a bare print() still works and is still tagged per instance.
from server.logging_utils import log, warn, error

# -- Editor-only typing for the modding API ------------------------------------
# THIS IS THE PATTERN EVERY MOD SHOULD COPY for annotating the API objects.
#
# Mod files are executed by the mod loader with importlib (see
# server/mod_loader.py), so a plain runtime `import` of the engine just for
# annotations would be wasted work and would risk a cycle. The two pieces below
# give the editor full type information at zero runtime cost:
#
#   1. `from __future__ import annotations` makes Python store every
#      annotation as a STRING and never evaluate it. Without this line the
#      annotations below would be evaluated at runtime and raise NameError,
#      because GameState/Registry are only imported for the type checker.
#   2. `if TYPE_CHECKING:` is False at runtime, so the imports inside it never
#      execute — they exist only for Ctrl+click and hover tooltips.
#
# Together they let you write real types in the signatures:
#
#     def on_tick(gamestate: GameState, registry: Registry) -> None:
#
# ...which gives Ctrl+click ("Go to Definition") on gamestate.get / .set /
# .initialize / .exists / .add_to_client_sync, plus the docstring hover
# tooltips written in :param:/:return: style.
#
# (The logging import above is the exception: it is used at runtime on purpose,
# so it is a normal top-level import rather than a TYPE_CHECKING-only one.)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine.server.game_state import GameState
    from engine.server.ws_registry import Registry


# --------------------------------------------------------------------------
# A custom event hook owned by this mod.
#
# A mod can create its own hook and dispatch it later. Because it is declared
# unqualified ("my_event") it becomes fully-qualified ("example_mod:my_event")
# automatically. You can add handlers to it, then dispatch it from any handler
# at runtime. Handlers created here are stored in Registry._handlers under the
# resolved name and are invoked inside this mod's namespace, exactly like a
# core hook.
# --------------------------------------------------------------------------
def on_my_event(gamestate: GameState, registry: Registry) -> None:
    """A handler on this mod's own event hook `my_event`.

    Demonstrates that a mod can dispatch its own hook with its own payload,
    and that the handler runs inside this mod's namespace (so unqualified
    keys/names still resolve to "example_mod:<name>" at runtime).
    """
    # gamestate.get with an unqualified key auto-namespaces to
    # ["example_mod:event_count"].
    count = gamestate.get(["event_count"], 0)
    gamestate.set(["event_count"], count + 1)
    log("  [example_mod] my_event fired; event_count -> {}", count + 1)


# --------------------------------------------------------------------------
# core:on_mods_loaded
#
# Fires ONCE, after every mod's register() has run, before the server accepts
# any connection. This is where you do cross-mod setup or initialize state that
# needs all mods registered first. Handlers run in mod load order, so a mod
# that depends on another runs after its dependency.
# --------------------------------------------------------------------------
def on_mods_loaded(gamestate: GameState, registry: Registry) -> None:
    """Initialize server-side state that should exist from the very start."""
    # `initialize` only sets the value if the key does not already exist — a
    # safe way to seed defaults without clobbering anything.
    gamestate.initialize(["server_started_at"], time.time())
    gamestate.initialize(["event_count"], 0)
    # Create this mod's own event hook (no handler) so it can be dispatched
    # later. Declared unqualified -> "example_mod:my_event".
    registry.register_handler("my_event", None)
    log("  [example_mod] initialized state and created hook 'my_event'")


# --------------------------------------------------------------------------
# core:on_player_connect
#
# Fires after a client finishes loading, before the one-time init is sent.
# This is where you give a newly connected player its starting state and push
# one-time data down to that client (delivered as the client's core:init).
# The current player's name is in ["core:players", "newPlayerName"].
# --------------------------------------------------------------------------
def on_player_connect(gamestate: GameState, registry: Registry) -> None:
    """Seed a new player's per-player state and push a one-time init payload."""
    player = gamestate.get(["core:players", "newPlayerName"])
    if not player:
        return

    # `set` writes (creates intermediate dicts), `initialize` only writes if
    # absent, `exists` checks presence.
    gamestate.initialize(["core:players", player, "example_data"], {"joined_at": time.time(), "score": 0})
    gamestate.initialize(["core:players", player, "username"], player)

    # `add_to_client_sync` contributes to the per-client init payload. The key
    # is auto-namespaced ("example_data" -> "example_mod:example_data"). This
    # arrives on the client inside the one-time core:init payload.
    gamestate.add_to_client_sync("example_data", gamestate.get(["core:players", player, "example_data"]))
    log("  [example_mod] initialized per-player state for '{}'", player)


# --------------------------------------------------------------------------
# core:tick
#
# Fires every game tick (default 0.05s ≈ 20 ticks/s). This is the main server
# work loop. Here we read whatever the client sent us this tick, fold it into
# server-authoritative state, and broadcast a value to all clients.
# --------------------------------------------------------------------------
def on_tick(gamestate: GameState, registry: Registry) -> None:
    """Read client input this tick and broadcast this mod's rolling counter."""

    # The client send buffer is read without hits to raw core keys. Each entry
    # is a {"playerName": str, "data": dict}. The send-buffer keys the client
    # used are namespaced on its side, e.g. "example_mod:hello_key".
    messages = gamestate.get_client_messages()

    for msg in messages:
        data = msg.get("data", {})
        # The key is fully qualified on the wire (the client namespaced it).
        value = data.get("example_mod:hello_key")
        if value is not None:
            log("  [example_mod] received '{}' from {}", value, msg["playerName"])

        # The hallucination toggle on the client HUD. The click is just a normal
        # send-buffer message; the SERVER decides who hallucinates, and the
        # requester need not be (and usually will not be) the chosen player.
        # That asymmetry is the point: you can't tell whether pressing it is
        # about to affect you until it does.
        if data.get("example_mod:hallucinate_toggle"):
            toggle_hallucination(gamestate, registry)

    # Keep and broadcast a rolling counter so every client sees the same value.
    count = gamestate.get(["world_count"], 0) + 1
    gamestate.set(["world_count"], count, override=True)

    # `add_to_broadcast` flushes this key/value to every connected client each
    # tick. The key is auto-namespaced ("world_count" -> "example_mod:world_count").
    gamestate.add_to_broadcast("world_count", count)

    # Fire this mod's own hook each tick too, to show custom hooks in action.
    registry.dispatch("my_event", gamestate)


# --------------------------------------------------------------------------
# core:calculate_client_display — per-player divergence
#
# Fires once per client per tick. Only the "current" client is being computed;
# its name is in ["core:per_client_sync", "player"]. Push data with
# add_to_client_sync; it is sent to THAT client and no other.
#
# This is where per-player divergence happens: every value below is computed
# fresh for the one client being served, so the same world can produce a
# different picture for each player.
# --------------------------------------------------------------------------

# Distortion applied to a hallucinating player's "drift". The display drifts by
# this many units on each axis, phase-shifted so the motion is a slow wander
# rather than a straight slide.
HALLUCINATION_AMPLITUDE = 1.5


def _online_players(gamestate: GameState) -> list:
    """Return the names of players that currently have a ready connection.

    Choosing a victim needs the whole player set, which core:calculate_client_display
    does not provide (it only tells us about the one client being served).

    CORE DOES NOT TRACK THIS FOR US. ["core:players", <name>, "online"] is
    written by the `connect_guard` mod, not by core, and core only ever sets it
    to False (on disconnect). In a bare engine there is no connect_guard, so
    that flag never becomes True and cannot be relied on here. Instead we treat
    a player entry as present when it has a "pos" — a bare engine has no
    player_position mod either, so fall back to any per-player dict that is not
    core's own bookkeeping.

    Being approximate is fine for a demo: the display pass simply skips a
    player that turns out not to be connected (on_calculate_client_display is
    only ever called for real clients), so the worst case is picking someone
    who left and having the toggle clear itself.
    """
    players = gamestate.get(["core:players"], {}) or {}
    online = []
    if not isinstance(players, dict):
        return online
    for name, entry in players.items():
        # Core stores bookkeeping entries here too ("newPlayerName",
        # "disconnectPlayerName"), which are strings, not dicts. Skip them.
        if not isinstance(entry, dict):
            continue
        # Explicitly offline wins over everything else.
        if entry.get("online") is False:
            continue
        online.append(name)
    return sorted(online)


def toggle_hallucination(gamestate: GameState, registry: Registry) -> None:
    """Toggle the hallucination demo on or off.

    ON  — chooses one connected player at random and flags them as
          hallucinating. Any previously flagged player is cleared, so exactly
          one player hallucinates at a time.
    OFF — clears whoever is currently flagged.

    The flag is ordinary per-player game state, so it is visible to every other
    mod — this is the difference between "the client drew something odd" and
    "the server says this player is hallucinating", and only the latter is
    something other systems can reason about.
    """
    import random

    previous = gamestate.get(["hallucination", "target"])
    active = gamestate.get(["hallucination", "active"], False)
    if active:
        # -- Toggle OFF ------------------------------------------------------
        # Clears whoever is flagged. If they already left, _clear_hallucination
        # is a no-op and the toggle still turns off, so a disconnected victim
        # can never leave the demo stuck ON.
        _clear_hallucination(gamestate, previous)
        gamestate.set(["hallucination", "active"], False, True)
        gamestate.set(["hallucination", "target"], "", True)
        log("  [example_mod] hallucination OFF — '{}' recovered", previous)
        return

    # -- Toggle ON -----------------------------------------------------------
    online = _online_players(gamestate)
    if not online:
        log("  [example_mod] hallucination requested but nobody is connected", level="warn")
        return

    # Clear any stale victim (e.g. from a previous session) before choosing.
    if previous:
        _clear_hallucination(gamestate, previous)

    victim = random.choice(online)
    gamestate.initialize(["core:players", victim, "example_data"], {"joined_at": time.time(), "score": 0})
    gamestate.set(["core:players", victim, "example_data", "hallucinating"], True, True)
    gamestate.set(["hallucination", "active"], True, True)
    gamestate.set(["hallucination", "target"], victim, True)
    gamestate.set(["hallucination", "since"], time.time(), True)

    # Logged to the SERVER console only. The victim is deliberately not told
    # they have been chosen — that is the point of the demo.
    log("  [example_mod] hallucination ON — '{}' is now hallucinating", victim)


def _clear_hallucination(gamestate: GameState, player: str) -> None:
    """Clear a player's hallucination flag, if their per-player state exists."""
    if player and gamestate.exists(["core:players", player, "example_data"]):
        gamestate.set(["core:players", player, "example_data", "hallucinating"], False, True)



def on_calculate_client_display(gamestate: GameState, registry: Registry) -> None:
    """Send the current client its own copy of this mod's per-player data.

    Every client gets "score". Only the flagged client gets a non-zero
    "hallucinating" value plus a distorted "drift" — so the same mod, on the
    same tick, tells two players different things.
    """
    player = gamestate.get(["core:per_client_sync", "player"])
    if not player:
        return
    score = gamestate.get(["core:players", player, "example_data", "score"], 0)
    gamestate.add_to_client_sync("score", score)

    hallucinating = bool(
        gamestate.get(["core:players", player, "example_data", "hallucinating"], False)
    )

    # Compute the drift for THIS client only.
    drift = {"x": 0.0, "y": 0.0, "z": 0.0}
    if hallucinating:
        # Time since this player was chosen, so the effect ramps in from zero
        # rather than snapping the world sideways on the first tick.
        since = gamestate.get(["hallucination", "since"], 0.0) or 0.0
        t = max(time.time() - since, 0.0)
        # Slower-than-real wobble on each axis, out of phase, so the world
        # creeps and swims instead of sliding rigidly.
        drift["x"] = HALLUCINATION_AMPLITUDE * math.sin(t * 1.1) * (1.0 - math.exp(-t))
        drift["y"] = HALLUCINATION_AMPLITUDE * 0.4 * math.sin(t * 1.7 + 1.0) * (1.0 - math.exp(-t))
        drift["z"] = HALLUCINATION_AMPLITUDE * math.cos(t * 0.9) * (1.0 - math.exp(-t))

    # Always sent, so the client can rely on the key existing: a recovered
    # player receives an explicit zero and snaps back, rather than keeping the
    # last offset forever because the message simply stopped arriving.
    gamestate.add_to_client_sync("hallucination", {
        "active": hallucinating,
        "drift": drift,
    })



# --------------------------------------------------------------------------
# core:on_player_disconnect
#
# Fires when a connection closes. The leaving player's name is in
# ["core:players", "disconnectPlayerName"] (cleared after the hook returns).
# --------------------------------------------------------------------------
def on_player_disconnect(gamestate: GameState, registry: Registry) -> None:
    """Clean up a leaving player's per-player state."""
    player = gamestate.get(["core:players", "disconnectPlayerName"])
    if not player:
        return
    # Demonstrate `exists` before doing cleanup.
    if gamestate.exists(["core:players", player, "example_data"]):
        log("  [example_mod] cleaning up per-player state for '{}'", player)

    # If the hallucinating player leaves, turn the demo off rather than leaving
    # it flagging a player who is no longer here to see anything.
    if gamestate.get(["hallucination", "target"], "") == player:
        gamestate.set(["hallucination", "active"], False, True)
        gamestate.set(["hallucination", "target"], "", True)
        log("  [example_mod] hallucinating player left — hallucination OFF")

    # (No need to delete anything here on the server; per-player state is
    #  replaced on next connect. Show that the registry can be queried too.)
    hook = registry.get_handler("my_event")
    if hook:
        log("  [example_mod] 'my_event' hook has registered handlers: {}", list(hook.keys()))


# --------------------------------------------------------------------------
# register(registry) — the entry point
# --------------------------------------------------------------------------
def register(registry: Registry) -> None:
    """Subscribe this mod's handlers to the engine's hooks.

    Called once by the loader, with this mod's namespace active. Unqualified
    op/handler names are auto-prefixed with "example_mod:"; "core:..." names
    pass through untouched.
    """
    registry.register_handler("core:on_mods_loaded", on_mods_loaded, "setup-state")
    registry.register_handler("core:on_player_connect", on_player_connect, "seed-player")
    registry.register_handler("core:tick", on_tick, "tick-work")
    registry.register_handler("core:calculate_client_display", on_calculate_client_display, "sync-score")
    registry.register_handler("core:on_player_disconnect", on_player_disconnect, "cleanup-player")
    # This mod's OWN hook. Handlers can be registered on it; the engine also
    # lets you dispatch it later (see register_handler with func=None to only
    # create the hook, and dispatch(name, gamestate) to fire it).
    registry.register_handler("my_event", on_my_event, "handle-my-event")
