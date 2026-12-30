"""
Connection guard mod (backend).

Owns the connection-acceptance logic that used to live inline in server/core.py:
validating a client's player name and password on connect, creating the player's
state entry on first login, and rejecting the connection when the player is
already online or supplies the wrong password.

Design:
The engine (core.py) sets up a "connect_request" context in game state and
dispatches the "core:on_player_connect_request" hook BEFORE accepting the
websocket. This mod's handler reads that context, decides whether to accept,
and writes the outcome back. The mod only decides — core owns the socket
lifecycle and performs the actual ws.close() based on the recorded decision.
Keeping the socket in core (not in a mod) preserves a single owner for
connections and active_connections bookkeeping.

Namespacing: this mod's manifest.json declares "namespace": "connect_guard".
All keys below are explicitly qualified ("core:..."), so they pass through the
auto-namespacing machinery untouched.
"""


def handle_connect_request(gamestate, registry):
    """Validate a connect attempt and record accept/reject in the request.

    Reads the request context core set up under ["core:connect_request"] and
    writes back its outcome:
      approved: True to accept the connection, False to reject it
      reason:   Human-readable rejection reason. Core logs it AND the client
                shows it to the player, so it must be a sentence they can act
                on, never a bare code.
      code:     WebSocket close code to use on rejection

    Accepting creates the player's state entry on first login. It does NOT flip
    the online flag — core owns that (see the note at the bottom of the branch
    chain). Rejecting leaves the stored online flag alone.

    Order of checks
    ---------------
    Password first, THEN the online flag. A player who mistyped the password for
    a name that happens to be in play used to be told the session was "already
    online" — true, but useless, and indistinguishable from having been kicked
    out of a game they never entered. "Incorrect Password" is the answer they
    can act on, so it wins.

    Same-name collisions
    --------------------
    Two players picking one name is not an edge case: a LAN host and a guest
    both inheriting the same remembered name is exactly how the first bug
    report arrived ("player already online" that looked like both sides being
    kicked). The reason therefore names the real cause and the way out, because
    that is the only thing the player can do about it.

    Stale sessions
    --------------
    `online` is core-owned state: core sets it once a connection's handshake
    fully completes, and clears it when the socket handler's cleanup runs or the
    liveness reaper drops the record. A connection that died without a close
    frame (network drop, killed client) is therefore cleaned up before it can
    hold the flag, and core discards an abandoned record before dispatching this
    hook — so by the time we look, `online` reflects reality.

    This handler therefore stays a plain policy decision: it never inspects
    sockets. If `online` is somehow still set, the session is genuinely live
    from the server's point of view, and rejecting the duplicate login is
    correct.
    """
    request = gamestate.get(["core:connect_request"])
    playerName = request["playerName"]
    psw = request["psw"]

    # New player: create the state entry and accept.
    if not gamestate.exists(["core:players", playerName]):
        gamestate.set(["core:players", playerName, "password"], psw, True)
        request["approved"] = True
        request["reason"] = None
        request["code"] = None
    # Existing player: require the correct password (before the online check).
    elif gamestate.get(["core:players", playerName, "password"]) != psw:
        request["approved"] = False
        request["reason"] = (
            f"Incorrect password for '{playerName}'."
        )
        request["code"] = 1000
    # Correct password, but somebody is already playing under this name.
    elif gamestate.get(["core:players", playerName, "online"]):
        request["approved"] = False
        request["reason"] = (
            f"That name is already in play ('{playerName}'). "
            "Someone else is using it right now - choose a different name."
        )
        request["code"] = 1002
    # Correct password: accept.
    #
    # NOTE: the online flag is NOT set here any more. Core marks the player
    # online itself once the handshake fully completes (see server/core.py,
    # handshake step 5), and clears it on disconnect/reap. This mod was the only
    # writer of the True half, which meant a bare engine — with no connect_guard
    # — never had any player marked online, so mods asking "is this player
    # connected?" silently found nobody. Owning the flag in core means it works
    # whether or not this mod is loaded. The guard stays a pure READER of it.
    else:
        request["approved"] = True
        request["reason"] = None
        request["code"] = None

    gamestate.set(["core:connect_request"], request)


def register(registry):
    registry.register_handler(
        "core:on_player_connect_request",
        handle_connect_request,
        "validate-connect",
    )
