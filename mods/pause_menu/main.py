"""
Pause menu mod (backend).

Pausing is a SERVER-side concern: the world freezes because the server stops
dispatching `core:tick`, not because the client stops rendering. So the pause
operation lives here, where it can write the one piece of server state the tick
loop reads:

    ["core:tickRate"] = 0    ->  the tick loop skips the tick step (paused)
    ["core:tickRate"] = 0.05 ->  normal speed

`core.py` reads `core:tickRate` every iteration, so this takes effect on the
next tick with no restart. While paused the engine still computes and sends
per-client display data, so the paused client keeps a live camera instead of a
frozen frame.

Singleplayer only
-----------------
A client connected to a remote server must not be able to pause someone else's
world. The engine publishes whether this process is authoritative as
`["core:isHost"]` (written by `server/core.py` at start-up and on promotion).
Both directions are gated on it: a non-host ignores incoming pause requests and
never broadcasts pause state, so a remote client's Escape menu shows no pause
control at all.

Wire shape
----------
The client sends the request through its normal per-tick send buffer:

    { "pause_menu:setPaused": true | false }

which arrives here as an entry from `get_client_messages()`. Keeping it on the
existing buffer (rather than inventing a new socket op) means no protocol change
and no new handshake state.
"""
from __future__ import annotations

DEFAULT_TICK_RATE = 0.05


# -- Editor-only typing for the modding API ------------------------------------
# Mod files are loaded by the mod loader with importlib (server/mod_loader.py)
# and never `import` the engine themselves, so the editor cannot tell what
# `gamestate` / `registry` are. These annotations enable Ctrl+click ("Go to
# Definition") on gamestate.get / .set and the docstring hover tooltips.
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


def _is_host(gamestate: GameState) -> bool:
    """Return True if this process is the authoritative game server."""
    return bool(gamestate.get(["core:isHost"], False))


def _apply_pause(gamestate: GameState, paused: bool) -> None:
    """Set the world to paused or resumed by writing the server tick rate.

    :param gamestate: Server game state
    :param paused: True to pause (tickRate 0), False to resume
    """
    if paused:
        # Remember the rate to restore, but never store 0 as the resume target.
        current = gamestate.get(["core:tickRate"], DEFAULT_TICK_RATE)
        try:
            current = float(current)
        except (TypeError, ValueError):
            current = DEFAULT_TICK_RATE
        if current > 0:
            gamestate.set(["core:pause_menu", "resumeRate"], current)
        gamestate.set(["core:tickRate"], 0)
    else:
        rate = gamestate.get(["core:pause_menu", "resumeRate"], DEFAULT_TICK_RATE)
        try:
            rate = float(rate)
        except (TypeError, ValueError):
            rate = DEFAULT_TICK_RATE
        # A stored 0 would mean "still paused" — never restore to that.
        if rate <= 0:
            rate = DEFAULT_TICK_RATE
        gamestate.set(["core:tickRate"], rate)


def handle_tick(gamestate: GameState, registry: Registry) -> None:
    """Read pause requests this tick, then publish the current pause state.

    Runs as a single `core:tick` handler so request handling and state
    broadcasting stay in one deterministic order per tick.
    """
    if not _is_host(gamestate):
        # Not authoritative: ignore requests and publish nothing, so a remote
        # client's menu never offers a pause control.
        return

    for entry in gamestate.get_client_messages():
        params = entry.get("data") or {}
        if "pause_menu:setPaused" in params:
            _apply_pause(gamestate, bool(params["pause_menu:setPaused"]))

    rate = gamestate.get(["core:tickRate"], DEFAULT_TICK_RATE)
    try:
        paused = float(rate) <= 0
    except (TypeError, ValueError):
        paused = False
    gamestate.add_to_broadcast("isPaused", paused)


def register(registry: Registry) -> None:
    registry.register_handler("core:tick", handle_tick, "pause-tick")
