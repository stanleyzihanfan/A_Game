"""
Core server module.

Sets up the Flask HTTP/WebSocket server, manages client connections,
runs the game tick loop, and coordinates mods via the WebSocket registry.

The game server and the client asset server are ONE process. This module owns
the Flask app and mounts the browser-facing routes (frontend page, static
files, browser console log socket) from ``client/launcher.py`` on top of the
game WebSocket. That removes the second app, the second port, and the
cross-origin dance the two used to need.

Two modes
---------
``start(mode=...)`` decides what this process is:

- ``"host"`` — authoritative game server *and* asset host. Owns the tick loop,
  accepts game WebSocket connections. Used for singleplayer and by
  ``launch_server.py`` (a dedicated machine with no UI).
- ``"client"`` — asset host only. Serves the browser page and the console log
  socket, but does NOT start the tick loop. A multiplayer player connects to a
  remote server, which streams its own mods over the game socket; this
  process's mods are never run. Their *preload* scripts still apply, because a
  preload script is local UI (the menu, the connect screen) and never comes
  over the wire.

The local mod backends are still imported in ``"client"`` mode, since mod
loading is shared, but with no tick thread and no game socket route nothing
they register can ever be dispatched.
"""
import socket, threading, msgpack, traceback, os, mimetypes, time, json, sys
from datetime import datetime
from flask import Flask, Response, request
from flask_cors import CORS
from flask_sock import Sock
from werkzeug.serving import make_server
from .ws_registry import Registry
from .game_state import GameState
from .mod_loader import load_mods, ModpackError
from . import discovery
# Logging helpers live in their own module so siblings (ws_registry, instances,
# mod_loader) can use them without importing this module and cycling.
from .logging_utils import log, warn, error
# The client asset server is a sibling top-level package (`client`), because the
# engine root is what goes on sys.path — not the engine's parent — so a
# package-relative "..client" import would climb above the top-level package.
from client import launcher as client_assets

# Resolve project root so file paths work regardless of launch location.
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# -- Flask & WebSocket setup ---------------------------------------------------
app = Flask(__name__)
CORS(app)
wSocket = Sock(app)

# -- Liveness (WebSocket ping/pong) --------------------------------------------
# Without a ping, the server blocks in ws.receive() until the TCP transport
# fails on its own, which never happens for a half-open socket (laptop lid
# closed, cable pulled, process killed without a close frame). The player's
# `online` flag and their slot in active_connections would then be held by a
# connection nobody is on the other end of, and reconnecting with the same name
# is rejected as "already online".
#
# With a ping interval, simple-websocket's reader thread sends a ping and, if
# no pong arrives before the next interval, closes the connection itself. That
# makes ws.receive() raise ConnectionClosed, so the socket handler's `finally`
# block runs and the normal cleanup path marks the player offline.
#
# flask_sock reads these options from the app config, so this applies to every
# WebSocket route it serves (/server and /clientlog).
#
# PING_INTERVAL is how often a ping is sent. A dead peer is therefore detected
# after roughly one interval (the thread closes on the first missed pong), so
# keep it well below a player's patience for reconnecting.
PING_INTERVAL = float(os.environ.get("PROTEAN_PING_INTERVAL") or 15)
# How long a connection may go COMPLETELY quiet (no input, no keepalive, pong
# included) before it is dropped. This bounds how long a silent-but-not-yet
# failed socket can hold a name.
#
# It is measured only during a *watch*: a continuous stretch in which the
# connection has sent nothing at all. Input from a playing client starts and
# restarts a watch (see _is_connection_stale), because a client that is sending
# game data cannot be gone, however long it has been since the browser last
# let it send a keepalive.
#
# Why this is minutes and not seconds: a background tab has no animation
# frames, so this client stops producing input the moment the window loses
# focus (see the note on the keepalive in _is_connection_stale). A background
# tab's timers are also throttled to about one wake-up per second. The only
# traffic left is the keepalive and the ping/pong, and both need a whole wake-up
# to answer, so they can take >1s each. 45s was the old value and it dropped
# live players whose window merely lost focus; ~10s of silence is already the
# practical worst case for an idle but visible tab, and a truly dead socket is
# caught sooner and more truthfully by the ping/pong reader thread.
SOCKET_LIVENESS_TIMEOUT = float(os.environ.get("PROTEAN_SOCKET_TIMEOUT") or 300)
# A connection may spend this long in the handshake itself, receiving nothing,
# before it is treated as stuck. It is its own budget, never a reuse of
# SOCKET_LIVENESS_TIMEOUT, because handshake silence is *expected*: the client
# says nothing between `init` and `client_init_done` while it downloads and
# evaluates every mod script, builds its scene and fetches textures. Judging a
# loading client by the steady-state rule cut slow loads off mid-way -- the
# server logged "Dropping timed out connection" while the page was still
# loading, and the browser reported the resulting drop as code 1006.
#
# It is at least as generous as the steady-state budget: a client part-way
# through a cold load is further from ready than one that is merely idle.
HANDSHAKE_TIMEOUT = float(os.environ.get("PROTEAN_HANDSHAKE_TIMEOUT")
                          or max(300, SOCKET_LIVENESS_TIMEOUT))

app.config["SOCK_SERVER_OPTIONS"] = {"ping_interval": PING_INTERVAL}

# -- Global state ------------------------------------------------------------
tick_thread = None                    # main game tick thread (started in start())
registry = Registry()                 # mod op handler registry
game_state = GameState()              # central world/player state store
loaded_mods = []                      # loaded manifests -> which client.js to stream
active_connections = {}               # {playerName: {"socket": ws, "status": ...}}
active_connections_lock = threading.Lock()
flask_server = None                   # Flask/Werkzeug server (set in start())
server_mode = "client"                # "host" or "client", set by start()
local_port = None                     # port this process listens on (set by start())
DEFAULT_TICK_RATE = 0.05              # seconds per game tick

# -- Mod load status -----------------------------------------------------------
# Discovery and loading happen before any browser connects, so the browser
# never sees those failures on the page the way it sees a client-side error.
# We record what went wrong and hand it to the page through a small endpoint
# that the menu / connect-screen preloads read and display. Without this, a mod
# that fails to load is only visible in the terminal that launched the process.
load_report = {"errors": [], "warnings": [], "loaded": [], "packs": [], "mode": server_mode}


# -- Terminal logging ----------------------------------------------------------
# Bare print() stays the server's logging primitive (see logging_utils for why),
# and the log/warn/error helpers imported above add the timestamp and severity
# colour a bare print cannot express.
def _record(message, kind="error"):
    """Record a startup problem, echo it to the terminal, and keep it for the UI.

    The echo goes through the logging helpers so startup lines carry a timestamp;
    the record is what the menu reads back over the load-report endpoint, so a mod
    that failed to load is visible in the browser and not only in the terminal.

    :param message: Human-readable description
    :param kind: "error" (something did not load) or "warning" (loaded, degraded)
    """
    if kind == "error":
        error(message)
        load_report["errors"].append(message)
    else:
        warn(message)
        load_report["warnings"].append(message)


# -- Binary packaging functions ------------------------------------------------
# The game protocol speaks msgpack over WebSocket. encode/decode wrap the
# library calls so every module uses these helpers rather than msgpack directly.
def encode(data):
    return msgpack.packb(data, use_bin_type=True)

def decode(data):
    return msgpack.unpackb(data, raw=False)

# -- Client asset routes ------------------------------------------------------
# The browser-facing page, static files, and console log socket live on the
# same app as the game socket, so one process serves both. A dedicated server
# opts out (see start(serve_assets=...)) and gets only a pointer route.
#
# Factored into functions because there is more than one app now: the engine's
# own module-level app, plus one app per game session created by the launcher
# (see server/instances.py). Every app mounts the same routes through these.
#
# Mounting happens in start(), NOT here at import. Flask refuses new routes once
# an app has served a request, and start() runs long before that -- so deferring
# is safe, and it is what lets a headless host choose to mount nothing at all.
_routes_mounted = False


def _attach_asset_routes(app, sock):
    """Mount the browser-facing routes on `app`.

    :param app: Flask app to attach to
    :param sock: flask_sock Sock bound to `app`, used for the console relay
    """
    client_assets.attach(app, sock)


def _attach_game_only_routes(app):
    """Mount only the game-socket pointer on `app` (dedicated-server mode)."""
    client_assets.attach_game_only(app)


def make_mod_status_route(app, mode_getter):
    """Attach the mod-load-report endpoint to `app`.

    The menu and connect-screen preloads read this on load and render any
    errors on screen, so a broken mod is visible to the player instead of only
    in the terminal. It also reports the mode this process runs in, so the menu
    can offer or hide options accordingly.

    :param app: Flask app to attach to
    :param mode_getter: Zero-arg callable returning the current mode string
    """
    @app.route("/mod_status")
    def mod_status():
        report = dict(load_report)
        report["mode"] = mode_getter()
        return Response(json.dumps(report), mimetype="application/json")


def mount_page(app, sock, mode_getter):
    """Mount the full browser experience: assets, console relay, mod status.

    This is what the interactive launcher serves. A headless host calls
    :func:`mount_headless` instead.

    :param app: Flask app to attach to
    :param sock: flask_sock Sock bound to `app`
    :param mode_getter: Zero-arg callable returning the current mode string
    """
    _attach_asset_routes(app, sock)
    make_mod_status_route(app, mode_getter)


def mount_headless(app):
    """Mount only the game-socket pointer: no page, no assets, no mod status.

    :param app: Flask app to attach the pointer route to
    """
    _attach_game_only_routes(app)


# -- WebSocket -----------------------------------------------------------------
# The single game WebSocket endpoint. A new connection goes through a fixed
# handshake sequence (init -> player data -> connect-guard decision -> mod script
# stream -> client_init_done) before entering the steady-state message loop.
def _send_mod_scripts(ws):
    """Send each loaded mod's client.js source over the websocket, then signal ready.

    The mod's manifest namespace travels with the script so the client can
    apply the same auto-namespacing while eval()ing it.
    """
    for manifest in loaded_mods:
        client_js = manifest.get("client_js")
        if not client_js:
            # No client_js means server-side only; nothing to stream, no warning.
            continue
        js_path = os.path.join(manifest["_mod_path"], client_js)
        if not os.path.isfile(js_path):
            warn("  client.js '{}' not found for mod '{}'", client_js, manifest["modID"])
            continue
        with open(js_path, "r") as f:
            src = f.read()
        ws.send(encode({"op": "load_mod_js", "params": [manifest["modID"], src, manifest.get("_namespace", manifest["modID"])]}))
    # Signal that all mod scripts have been sent
    ws.send(encode({"op": "mods_ready", "params": []}))

def _drop_connection(playerName, reason="stale", close_code=1001):
    """Forcibly discard a connection record and mark the player offline.

    Used by the takeover path and by the reaper. Closing is best-effort: the
    socket may already be half-dead, so failures are ignored and the in-memory
    bookkeeping is what actually matters.

    This must clear `["core:players", <name>, "online"]` itself. The reaper
    drops records for connections whose handler thread may never resume — so
    relying on that thread's `finally` block to clear it would leave the name
    permanently unusable. Clearing it here (one of the two places core owns the
    flag, the other being the `finally` cleanup) keeps the published flag
    truthful for every reader: the connect-guard and any mod that asks "is this
    player connected?".

    Callers should already hold active_connections_lock.

    :param playerName: Player whose connection is being dropped
    :param reason: Short label for the log line
    :param close_code: WebSocket close code the client will see. 1001 (going
        away) for a takeover; 1000 for a liveness drop, which is a deliberate,
        recoverable disconnect the client should retry rather than give up on.
    """
    entry = active_connections.pop(playerName, None)
    if entry is None:
        return
    warn("Dropping {} connection for {}", reason, playerName)
    try:
        entry["socket"].close(close_code, f"Superseded ({reason})")
    except Exception:
        pass
    # Mark offline: the open socket (if any) is gone, so a retry must be
    # accepted rather than refused as "already online".
    with game_state._lock:
        game_state.set(["core:players", playerName, "online"], False, True)


def _is_connection_stale(entry):
    """Return True if a connection record looks abandoned.

    A connection is considered stale when:
      - its socket is already closed/disconnected, or
      - it is in steady state (handshake complete) and has been silent -- no
        game input and no keepalive, a pong included -- for longer than
        SOCKET_LIVENESS_TIMEOUT, measured from the start of that silence.

    The second condition is what makes takeover possible even before the ping
    machinery has noticed: `last_seen` is updated whenever the client sends
    anything.

    What a quiet connection is allowed to look like
    -----------------------------------------------
    Silence is NOT proof of death, and treating it as such is what dropped
    players whose two windows had merely lost focus. This client produces its
    input from animation frames, and a hidden browser tab stops running them
    entirely, so a backgrounded player goes from 20 messages a second to none.
    It is still there: the browser answers ping/pong from its network stack,
    and this client sends a keepalive of its own (see IDLE_KEEPALIVE_MS in
    engine/client/scripts/main.js). Both need a timer wake-up
    though, and a background tab's timers are throttled to roughly once a
    second, so a few seconds of perfect silence is the normal resting state of
    a player who tabbed away, not the signature of a dead socket.

    Two things therefore changed:
      * the budget is minutes rather than seconds (SOCKET_LIVENESS_TIMEOUT);
      * the budget is applied to a continuous silent stretch. Any input STARTS
        A NEW WATCH, so a player who was active a moment ago is never dropped
        on a single slow keepalive -- only one that has been silent all along.

    A genuinely dead peer is caught sooner and more precisely by the ping/pong
    reader thread (one missed pong closes the socket, and ws.receive() then
    raises, running the handler's cleanup).

    During the handshake that reasoning does not hold either way. The client is
    loading mod scripts and its renderer and sends nothing at all until the load
    finishes (see the `client_init_done` step in server()), so a slow load --
    a cold browser, a large mod set, a busy machine -- is indistinguishable
    from a dead peer by silence alone. A handshake-phase connection therefore
    counts as stale only when its socket has actually gone; how long a
    handshake may take is bounded separately, in _reap_stale_connections().

    :param entry: A value from active_connections
    :return: bool
    """
    sock = entry.get("socket")
    if sock is None or not getattr(sock, "connected", True):
        return True
    if entry.get("status") != "ready":
        return False
    return _silent_for(entry) > SOCKET_LIVENESS_TIMEOUT


def _close_quietly(ws, code, reason):
    """Close a WebSocket with a code and reason, ignoring an already-dead peer.

    Every path that ends a session goes through here instead of calling
    ws.close() inline, so a connection receives exactly ONE close frame and the
    client's onclose always has the code and reason worth reporting.

    :param ws: The connection's WebSocket
    :param code: WebSocket close code
    :param reason: Message for the client's `event.reason`
    """
    try:
        ws.close(code, reason)
    except Exception:
        pass


def _note_activity(entry):
    """Record a message from the client, restarting the silent-stretch watch.

    :param entry: A connection record from active_connections
    """
    if entry is not None:
        entry["last_seen"] = time.time()
        entry["quiet_since"] = None


def _silent_for(entry):
    """Return how many seconds this connection has been continuously silent.

    A watch starts at the first moment nothing has arrived for a while: the
    later of the start of the current silence and of `last_seen`. With input
    still arriving every tick that is zero, which is what makes a blink of
    quiet harmless, while a connection that has been silent since long before
    its last message keeps the full stretch and is dropped.

    :param entry: A connection record from active_connections
    :return: Seconds, as a float
    """
    now = time.time()
    quiet_since = entry.get("quiet_since")
    if quiet_since is None:
        quiet_since = max(entry.get("last_seen") or 0, entry.get("created_at") or 0)
    return max(0.0, now - quiet_since)


def _reap_stale_connections():
    """Drop every abandoned connection. Called from the tick loop.

    A dead connection is dropped as soon as its socket is gone, and a steady
    one as soon as it has been silent (no input, no keepalive) for
    SOCKET_LIVENESS_TIMEOUT.

    Connections still in the handshake are dropped only by the second rule
    below: nothing at all has arrived for HANDSHAKE_TIMEOUT. Silence in the
    handshake is normal (the client is loading), so the ordinary timeout would
    cut a slow load off mid-way -- and the ping machinery cannot catch that
    case either, because a client busy loading is still answering pings.
    """
    now = time.time()
    with active_connections_lock:
        # One message is enough to end a silent stretch, so the stretch is
        # closed here -- before the budget is applied -- and reopened only for
        # a connection that is quiet as of this tick.
        for entry in active_connections.values():
            if entry.get("status") != "ready":
                continue
            if (entry.get("last_seen") or 0) > (entry.get("quiet_since") or 0):
                entry["quiet_since"] = None
            if entry.get("quiet_since") is None:
                entry["quiet_since"] = now
        stale = [
            name for name, entry in active_connections.items()
            if _is_connection_stale(entry)
        ]
        for name in stale:
            # 1000, not 1001: this is a recoverable disconnect the client is
            # expected to retry (see client_ws_registry.js), not the server
            # going away.
            _drop_connection(name, reason="timed out", close_code=1000)
        # A handshake that never finishes holds the player's name just as
        # surely as a dead one, so it is still bounded -- generously.
        for name, entry in list(active_connections.items()):
            if entry.get("status") != "ready":
                started = entry.get("created_at") or now
                last_seen = entry.get("last_seen") or started
                if (now - last_seen) > HANDSHAKE_TIMEOUT:
                    _drop_connection(name, reason="handshake never finished")


# The game socket handler. The route is mounted at import time (see the
# wSocket.route call below) and NOT inside start()/switch_to_host(), because
# Flask forbids registering routes after the app has handled its first request
# -- and promotion to host happens inside a request handler.
#
# Authority is therefore decided per connection: in client mode this handler
# closes the socket immediately with 1013 ("Try Again Later"). A client-mode
# process is an asset host for a remote server; it must not run a game.
def server(ws):
    if server_mode != "host":
        # Not authoritative: refuse rather than silently half-accept a
        # connection, which would leave the client waiting on a handshake that
        # will never complete.
        try:
            ws.close(1013, "This process is not hosting a game")
        except Exception:
            pass
        return

    # playerName is referenced by the cleanup in `finally`; initialize up front
    # so a connection that aborts during the handshake doesn't raise a NameError.
    playerName = None
    registered = False     # True once this socket owns its entry in active_connections
    _rejection = None      # set when the connect-guard refused: (code, reason)
    try:
        # -- Handshake step 1: request client init --------------------------
        ws.send(encode({"op": "init"}))
        # Wait for client to respond with player data.
        #
        # A client still sending its previous session's traffic answers the
        # wrong step: one of our `init` requests is outstanding, so the loop
        # keeps reading until the client's OWN `init` (the answer to this
        # request) arrives. Before it did that, a stale `sync_with_server`
        # arriving first ended the connection, which made a reconnecting player
        # look like a protocol error for no reason of theirs.
        data = ws.receive()
        if data is None:
            return
        data = decode(data)
        while isinstance(data, dict) and data.get("op") != "init":
            data = ws.receive()
            if data is None:
                return
            data = decode(data)
        if not isinstance(data, dict) or data.get("op") != "init":
            warn("A client attempted to connect but failed to send player data. Connection terminated.")
            return
        if "playerName" not in data or "psw" not in data:
            warn("A client attempted to connect but sent invalid player data. Connection terminated.")
            return

        # -- Handshake step 2: register connection, run connect-guard --------
        playerName = data["playerName"]
        with active_connections_lock:
            # -- Takeover of a dead connection ---------------------------------
            # A name can already have a record: the previous session's socket
            # may be gone without the server having noticed yet (no close frame
            # ever arrived). Refusing outright would lock the player out of
            # their own name right when they retry after a drop, so an
            # abandoned record is discarded and the new connection takes over.
            # A record that still looks alive is left for the connect-guard to
            # judge, so genuinely simultaneous logins are still rejected.
            existing = active_connections.get(playerName)
            if existing is not None and _is_connection_stale(existing):
                # _drop_connection also marks the player offline, which is what
                # lets connect_guard accept this retry instead of reporting
                # "already online".
                _drop_connection(playerName, reason="stale")
            active_connections[playerName] = {
                "socket": ws,
                "status": "pre-connect",
                "created_at": time.time(),
                "last_seen": time.time(),
                # Start of the current stretch with nothing from the client.
                # Opening on creation, rather than on the first message, is
                # what bounds a connection that finishes its handshake and then
                # says nothing at all.
                "quiet_since": time.time(),
            }
            # From here on the entry belongs to this socket, so the cleanup in
            # `finally` is responsible for removing it and closing the socket
            # exactly once -- including for a connection this method rejects.
            registered = True
        print(f"Client {playerName} connected.")
        # Connection-acceptance logic lives in the connect_guard mod. Core owns
        # the socket lifecycle: it sets up a request context, dispatches
        # "core:on_player_connect_request", then enforces the mod's decision
        # (performing the actual ws.close() on rejection). If no guard mod is
        # loaded the decision stays None and the connection is accepted.
        with game_state._lock:
            game_state.set(["core:connect_request"], {
                "playerName": playerName,
                "psw": data["psw"],
                "approved": None,
                "reason": None,
                "code": None,
            })
            registry.dispatch("core:on_player_connect_request", game_state)
            connect_decision = game_state.get(["core:connect_request"])
            game_state.set(["core:connect_request"], None)
        if connect_decision["approved"] is False:
            warn("Player {} connection rejected: {}", playerName,
                 connect_decision.get("reason", "Unknown reason"))
            # No close here: the `finally` below closes this socket once, with
            # these exact details, and removes the entry. Doing both was two
            # close frames on one connection, which is a protocol error at the
            # client -- it saw a bare 1006 instead of the reason for the
            # rejection.
            _rejection = {
                "code": connect_decision.get("code") or 1002,
                "reason": connect_decision.get("reason") or "Connection rejected",
            }
            return
        # -- Handshake step 3: stream mod client scripts ----------------------
        with active_connections_lock:
            active_connections[playerName]["status"] = "streaming"
        _send_mod_scripts(ws)
        with active_connections_lock:
            active_connections[playerName]["status"] = "modLoad_client"

        # -- Handshake step 4: wait for client to finish loading --------------
        data = decode(ws.receive())
        if data is None:
            raise ConnectionResetError(f"Connection {playerName} closed before initialization finished")
        if data.get("op") != "client_init_done":
            print(f"Client {playerName} failed to finalize initialization")
            raise ValueError(f"Client {playerName} failed to finalize initialization")

        # -- Handshake step 5: run connect handlers, deliver one-time init -----
        with game_state._lock:
            game_state.set(["core:players", "newPlayerName"], playerName)
            # Set up the per-client sync payload so mods can call
            # add_to_client_sync() in their core:on_player_connect handler and
            # have the data delivered to this client as a one-time init message.
            game_state.set(["core:per_client_sync"], {"player": playerName, "data": {}})
            registry.dispatch("core:on_player_connect", game_state)
            # Flush any data the connect handlers added into the payload, then
            # clear it (never reused across clients).
            init_payload = game_state.get(["core:per_client_sync", "data"])
            if init_payload:
                ws.send(encode({"op": "core:sync_with_client", "data": init_payload}))
            game_state.set(["core:per_client_sync"], {"player": playerName, "data": {}})
            game_state.set(["core:players", "newPlayerName"], "")
        with active_connections_lock:
            active_connections[playerName]["status"] = "ready"
        # -- Mark the player online ---------------------------------------------
        # Set by CORE, not by a mod, and only now that the handshake has fully
        # completed: the request was accepted, the mod scripts were streamed, the
        # client finished loading and its one-time init was delivered. Setting it
        # any earlier would advertise a session that can still fail and be torn
        # down before it ever became ready.
        #
        # Written outside game_state._lock (released by the `with` above) but
        # under active_connections_lock, so it stays in step with the
        # `status = "ready"` transition it is paired with. set() acquires the
        # state lock itself, so this cannot deadlock against the block above.
        #
        # This flag is the authoritative, mod-visible answer to "is this player
        # connected?". It is cleared by _drop_connection() and by the socket
        # handler's cleanup below. It used to have only its False half in core,
        # with the True half living in the connect_guard mod — which meant it
        # silently never became True in a bare engine. See the flag's
        # documentation in docs/server_game_state.md.
        game_state.set(["core:players", playerName, "online"], True, True)

        # -- Steady-state: forward client messages into the receive buffer -----
        # The tick loop consumes this buffer once per tick, letting mods read
        # each client's input (and for per-player broadcast) via game_state.
        while True:
            data = ws.receive()
            if data is None:
                break
            data = decode(data)
            # Liveness: anything from the client -- game input or the idle
            # keepalive -- ends its silent stretch, so this is what lets
            # _is_connection_stale() tell a tabbed-away player from a dead one.
            with active_connections_lock:
                _note_activity(active_connections.get(playerName))
            with game_state._lock:
                game_state.get(["core:client_receive_buffer"], False, False).append({"playerName": playerName, "data": data["params"]})
    finally:
        # -- Disconnect cleanup --------------------------------------------------
        # Notify mods first (they may need their own cleanup), then remove the
        # socket from active_connections and mark the player offline.
        #
        # This is the ONE place a connection this handler owned is closed and
        # released. flask_sock closes the socket after every handler anyway,
        # so closing here only ever sets the code and reason the client reads
        # in its onclose. Closing on an earlier path as well sent a second close
        # frame on the same connection, which is a protocol error: a client
        # (and the lobby's tunnel, following it) then reports a bare 1006 and
        # loses the reason entirely.
        if playerName is not None:
            with game_state._lock:
                game_state.set(["core:players", "disconnectPlayerName"], playerName)
                registry.dispatch("core:on_player_disconnect", game_state)
                game_state.set(["core:players", "disconnectPlayerName"], "")
        # If playerName is None the socket closed before it was added to
        # active_connections, so there is nothing to remove or mark offline.
        still_ours = False
        if registered:
            with active_connections_lock:
                # Only remove the record if it is still OURS. If this connection
                # was already superseded by a takeover, the name now belongs to
                # a newer socket, and popping it here would drop the live
                # session's registration.
                entry = active_connections.get(playerName)
                still_ours = entry is not None and entry.get("socket") is ws
                if still_ours:
                    active_connections.pop(playerName, None)
            if still_ours:
                with game_state._lock:
                    game_state.set(["core:players", playerName, "online"], False, True)
            print(f"Client {playerName} disconnected.")
            if _rejection is not None:
                _close_quietly(ws, _rejection["code"], _rejection["reason"])
            elif still_ours:
                # A normal end of session. 1000 tells the client this was a
                # deliberate disconnect, which is what decides whether it shows
                # the reason or prompts to reconnect.
                _close_quietly(ws, 1000, "Disconnected")

# The game socket route is registered exactly once, here, at import time.
# It is mounted regardless of mode -- `server()` itself refuses connections
# unless this process is authoritative -- because Flask cannot accept new routes
# after the first request, and promotion to host happens during a request.
wSocket.route("/server")(server)


def find_port(start=5000, host="127.0.0.1"):
    """Find the first open port at or after `start` for the given bind address.

    The probe binds the SAME address the server will bind. Probing the wildcard
    ("") would report a port as free even when another process already holds it
    on loopback only, and the real bind would then fail after the search had
    happily skipped past it.

    :param start: First port to try
    :param host: Interface the port must be free on (default loopback)
    """
    port = start
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
                return port
            except OSError:
                print(f"Port {port} already in use, trying {port+1} next")
                port += 1

# -- Game tick loop ------------------------------------------------------------
# Fixed-timestep loop: (1) dispatch tick handlers, (2) broadcast global data,
# (3) compute per-client display data, then (4) clear the receive buffer.
#
# The step size is read from ["core:tickRate"] every tick rather than being
# fixed at start-up, so a mod can change the tick rate at runtime. A rate of
# 0 (or negative) means PAUSED: the tick handler step is skipped entirely.
#
# Two details make pause safe rather than a hang:
#   - the "while deltaTick >= interval" condition must never be evaluated with
#     interval <= 0, because "deltaTick -= 0" would never terminate. The loop
#     breaks out to the paused branch instead.
#   - deltaTick is zeroed while paused, otherwise time keeps accumulating and
#     unpausing would fire one enormous catch-up burst of ticks.
#
# Display data (step 3) still runs while paused, so a paused client keeps
# receiving frames and its camera stays live. Only world evolution stops.
PAUSED = False  # last observed pause state, for the one-time log message

def start_tick(interval=DEFAULT_TICK_RATE):
    global PAUSED
    print("Started game...")
    # Seed the runtime tick rate so mods can read it before writing it.
    game_state.set(["core:tickRate"], interval, True)
    lastTime = datetime.now()
    deltaTick = 0
    # Initialize core communication game-state fields
    game_state.set(["core:global_broadcast"], [])
    game_state.set(["core:client_receive_buffer"], [])
    game_state.set(["core:client_receive_buffer"], [], True)
    while True:
        delta = datetime.now() - lastTime
        # Cap delta to prevent a spiral of death on heavy frames
        deltaSec = min(delta.total_seconds(), 0.05)
        deltaTick += deltaSec
        lastTime = datetime.now()

        # Read the live tick rate. A mod pausing the game sets this to 0.
        rate = game_state.get(["core:tickRate"], interval)
        try:
            rate = float(rate)
        except (TypeError, ValueError):
            rate = interval
        isPaused = rate <= 0

        if isPaused != PAUSED:
            PAUSED = isPaused
            warn("Game paused (tickRate 0)" if isPaused else "Game resumed")

        if isPaused:
            # Drop accumulated time so resume doesn't burst, and keep serving
            # per-client display data so clients don't freeze on a stale frame.
            deltaTick = 0
            # -- Paused delivery step ------------------------------------------
            # The WORLD is frozen, but clients keep producing input every client
            # tick. If we never read it, there is no way to ask the server to
            # unpause (the request itself lives in that input), and the game
            # would be frozen forever. So while paused we still dispatch the
            # tick hook exactly once per loop iteration, which lets mods that
            # service input (e.g. pause_menu) run, then we drop the buffer as
            # usual. Mods that MUTATE the world should check the pause state
            # themselves; the engine's contract is only that no fixed-rate
            # simulation steps occur while paused.
            try:
                with game_state._lock:
                    registry.dispatch("core:tick", game_state)
                with game_state._lock:
                    toSync = game_state.get(["core:global_broadcast"])
                    for i in toSync:
                        _broadcast(encode({"op": "core:sync_with_client", "data": i}))
                    game_state.set(["core:global_broadcast"], [])
                game_state.set(["core:client_receive_buffer"], [])
            except Exception as e:
                if "Handled" not in getattr(e, "__notes__", []):
                    traceback.print_exc()
            _reap_stale_connections()
            _send_display_updates()
            time.sleep(0.05)
            continue

        while deltaTick >= rate:
            step = rate  # the step this iteration actually advances by
            try:
                # NOTE: do NOT re-write core:tickRate here. This is the catch-up
                # loop for a single outer iteration, and `rate` is the value read
                # BEFORE dispatch. Writing it back every iteration would stomp a
                # rate change made by a mod during dispatch (e.g. pause_menu
                # setting 0) back to the old value, so pause would never stick.
                # The live rate is read at the top of the outer loop instead.

                # -- Step 1: dispatch tick handlers (mod world/state logic) ----
                with game_state._lock:
                    registry.dispatch("core:tick", game_state)

                # A mod may have changed the tick rate (e.g. paused the game).
                # Re-read it so the loop condition and the paused branch use the
                # new value rather than the stale one.
                try:
                    rate = float(game_state.get(["core:tickRate"], rate))
                except (TypeError, ValueError):
                    pass
                pausedMidTick = rate <= 0

                # -- Step 2: send global broadcast data to every client -------
                # Still flushed when pausing: the broadcast may be what tells
                # clients the game just paused.
                with game_state._lock:
                    toSync = game_state.get(["core:global_broadcast"])
                    for i in toSync:
                        _broadcast(encode({"op": "core:sync_with_client", "data": i}))
                    game_state.set(["core:global_broadcast"], [])

                # -- Step 3: send client-specific data to each client ---------
                _send_display_updates()

                # -- Step 3b: drop connections nobody is on the other end of --
                _reap_stale_connections()

                # -- Step 4: clear the receive buffer for the next tick --------
                game_state.set(["core:client_receive_buffer"], [])

                if pausedMidTick:
                    # Leave the catch-up loop; the outer loop takes the paused
                    # branch on its next iteration. Accumulated time is dropped
                    # so resuming does not burst.
                    deltaTick = 0
                    break
            except Exception as e:
                if "Handled" not in getattr(e, "__notes__", []):
                    traceback.print_exc()
                input("Please press enter to continue execution:")
            deltaTick -= step


def _safe_send(connection, payload, playerName=None):
    """Send to one connection, tolerating an already-dead socket.

    A connection can die between the moment the tick loop picks it up and the
    moment it writes (a half-open socket, a peer that vanished). Letting that
    raise would abort the whole tick for every other player, so a failed write
    just drops the connection instead. Its own handler thread still runs its
    `finally` cleanup for the bookkeeping.

    :param connection: An active_connections entry
    :param payload: Already-encoded message bytes
    :return: True if the send succeeded
    """
    sock = connection.get("socket")
    if sock is None:
        return False
    try:
        sock.send(payload)
        return True
    except Exception as e:
        warn("Send to {} failed ({}); dropping connection", playerName or "?", e)
        try:
            sock.close()
        except Exception:
            pass
        return False


def _broadcast(payload):
    """Send an already-encoded message to every ready client.

    :param payload: Already-encoded message bytes
    """
    with active_connections_lock:
        targets = [(name, entry) for name, entry in active_connections.items()
                   if entry.get("status") == "ready"]
    for name, entry in targets:
        _safe_send(entry, payload, name)


def _send_display_updates():
    """Send each ready client its per-tick display payload (tick step 3).

    Factored out because it runs both in the normal tick and while the game is
    paused — display data is how the camera stays live.
    """
    with active_connections_lock:
        players = [name for name, entry in active_connections.items()
                   if entry.get("status") == "ready"]
    for player in players:
        with game_state._lock:
            game_state.set(["core:per_client_sync"], {"player": player, "data": {}})
            registry.dispatch("core:calculate_client_display", game_state)
            payload = encode({"op": "core:sync_with_client",
                              "data": game_state.get(["core:per_client_sync", "data"])})
        with active_connections_lock:
            entry = active_connections.get(player)
        if entry is not None:
            _safe_send(entry, payload, player)

# The tick thread is created inside start(), and only in host mode. In client
# mode this process is an asset host for a remote server: it must not tick, and
# a module-scope thread would start ticking the moment the module is imported.
tick_thread = None

def start(mode="host", port=None, port_start=5000, host="0.0.0.0", serve_assets=True):
    """Server startup: load mods, find a free port, launch Flask, and (host only)
    start the tick thread.

    :param mode: "host" to be the authoritative game server *and* asset host,
        or "client" to be an asset host for a remote server (no tick loop).
        A client-mode process refuses game connections (see server()), since it
        is not authoritative — the browser connects to the remote server.
    :param port: Exact port to listen on. Raises OSError if already in use.
        Takes precedence over `port_start`.
    :param port_start: First port to try when `port` is None; the search walks
        upward until it finds a free one (probed on `host`).
    :param host: Interface to bind. Defaults to "0.0.0.0" (all interfaces, i.e.
        reachable from the LAN). Pass "127.0.0.1" to bind loopback only.
    :param serve_assets: When False, this is a *headless* dedicated server: the
        browser page, static files, mod preloads, /clientlog and /mod_status are
        NOT mounted. Only the game socket (and a plain-text pointer at ``/``)
        is served. A headless host has no player environment to render.
    :return: The port the HTTP/WebSocket server is listening on
    """
    global flask_server, loaded_mods, server_mode, tick_thread, local_port
    if mode not in ("host", "client"):
        raise ValueError(f"Unknown server mode {mode!r}; expected 'host' or 'client'")
    server_mode = mode
    load_report["mode"] = mode

    # -- Mount the page routes -----------------------------------------------
    # Deferred to here rather than done at import so a headless host can skip
    # them entirely. Mounting is idempotent: start() may be called again after
    # a notebook re-run without hitting Flask's duplicate-endpoint error.
    if serve_assets:
        mount_page(app, wSocket, lambda: server_mode)
    elif "game_only_root" not in app.view_functions:
        mount_headless(app)

    # -- Discover mods -------------------------------------------------------
    # discovery is fatal on a malformed tree (duplicate modID etc). In host mode
    # that must stop start-up: running with a silently different mod set than
    # the author wrote is worse than not starting. In client mode this
    # process's mods are never run anyway, so the error is reported to the
    # browser and the asset server still comes up (preloads/menus still work).
    try:
        loaded_mods = load_mods(registry, game_state)
    except ModpackError as e:
        if mode == "host":
            raise
        _record(f"Mod tree error (client mode, mods not run): {e}")
        loaded_mods = []

    load_report["loaded"] = [
        f"{m.get('name', m['modID'])} v{m.get('version', '?')}" for m in loaded_mods
    ]

    # -- Post-load hook ----------------------------------------------------------
    # Fires once, immediately after every mod has been registered, so mods can
    # initialize their server-side gamestate before the server accepts
    # connections. Handlers are invoked inside their own namespace. A failing
    # handler is logged but doesn't stop the server from starting.
    if loaded_mods:
        try:
            with game_state._lock:
                registry.dispatch("core:on_mods_loaded", game_state)
        except Exception as e:
            if "Handled" not in getattr(e, "__notes__", []):
                traceback.print_exc()
            _record("A mod's 'core:on_mods_loaded' handler failed; continuing startup", "warning")

    # -- Only a host accepts game connections --------------------------------
    # The route itself is mounted once at import (see the module-level mount
    # below); authority is decided per connection by server_mode, because Flask
    # forbids adding routes after the first request.
    if mode == "host" and serve_assets:
        print("Host mode: serving game socket at /server and browser assets")
    elif mode == "host":
        print("Host mode (headless): serving game socket at /server, no browser UI")
    else:
        print("Client mode: serving browser assets only (connect to a remote server)")

    # An explicit port is used as-is (failing loudly if taken, rather than
    # silently listening somewhere the user did not ask for). Otherwise the
    # search starts at `port_start` and walks upward.
    if port is not None:
        print(f"Using requested port {port}")
    else:
        port = find_port(port_start, host)
    print(f"Port {port} open, launching server")
    # Publish the port here, not in the caller: everything that reports or acts
    # on "this process's port" should see it as soon as the server is up.
    # (launch_client used to assign this from outside, which left local_port
    # None for any other caller and in the /local_host log line.)
    local_port = port
    if host in ("0.0.0.0", "::", ""):
        where = f"Server running on {host}:{port} (all interfaces — reachable from the LAN)"
    else:
        where = f"Server running on {host}:{port} (local only)"
    # Headless hosts get their single link from the launcher instead, which is
    # where it can be labelled for a human to copy.
    print(where if serve_assets else f"Listening on {host}:{port}")
    flask_server = make_server(host, port, app, threaded=True)
    t = threading.Thread(target=flask_server.serve_forever, daemon=True)
    t.start()

    if mode == "host":
        tick_thread = threading.Thread(target=start_tick, args=(DEFAULT_TICK_RATE,), daemon=True)
        tick_thread.start()
        print("Started ticking thread")
    # Publish authority once, before any client can connect, so mods can gate
    # host-only behaviour (e.g. singleplayer pause) on ["core:isHost"].
    game_state.set(["core:isHost"], mode == "host", True)
    return port

def switch_to_host():
    """Promote an already-running client-mode process into host mode.

    This is what the Singleplayer menu option asks for. It is only wired up by
    the interactive launcher (``engine/launch_client.py``), behind a launch
    token, because it turns a passive asset server into an authoritative game
    server.

    The Flask/Werkzeug server is already running and serving ``/``, the static
    catch-all and ``/clientlog``. Promoting means adding exactly two things:
    the game socket route and the tick thread. Everything else — the port, the
    mod registry, the already-loaded mods — is reused, so the browser simply
    connects to ``/server`` on the host it is already talking to.

    Safe to call twice: the second call is a no-op.

    :return: True if this call performed the switch, False if already a host
    """
    global server_mode, tick_thread
    if server_mode == "host":
        return False

    server_mode = "host"
    load_report["mode"] = "host"
    # Publish authority so host-only mod behaviour (singleplayer pause) engages
    # immediately on promotion.
    game_state.set(["core:isHost"], True, True)

    # Mount the game socket. No route registration happens here: Flask refuses
    # to add routes once the app has handled a request, and switch_to_host()
    # runs inside one (the browser's PUT /local_host). The /server route is
    # mounted at import time and decides authority per connection, so promotion
    # is just flipping the mode and starting the tick thread.
    print("Host mode: game socket now accepting connections at /server")

    # Start ticking. The tick thread is created here, not at import, so a
    # process that never becomes a host never ticks.
    if tick_thread is None or not tick_thread.is_alive():
        tick_thread = threading.Thread(target=start_tick, args=(DEFAULT_TICK_RATE,), daemon=True)
        tick_thread.start()
        print("Started ticking thread")
    return True


def serve(port, host="127.0.0.1", chunk_prefix=None):
    """Run one complete interactive server on this module's app, and block.

    This is the entry point for a *game instance*: the launcher forks a child
    per player, and each child calls this to run exactly one server. Because
    the child is a separate process, every module-level global in this file
    (app, registry, game_state, active_connections, loaded_mods, ...) is that
    instance's alone — no isolation machinery is needed or possible to get wrong.

    The process is born authoritative (host mode) with the full browser page:
    a player who opens their instance's link gets the menu, and Singleplayer in
    that menu is just "connect to the socket I am already serving".

    Log beautification
    ------------------
    With ``chunk_prefix`` set, lines printed here are tagged with this
    instance's short name, so N concurrent instances in one terminal stay
    attributable. Every print goes through :func:`_instance_print`, which is
    swapped in for the builtin for the lifetime of the call — mod output
    included, since mods print while loading and may print while ticking.

    :param port: Exact port to bind. The launcher has already verified it is
        free, so a taken port here is a fatal race, not something to search
        around.
    :param host: Interface to bind; loopback by default.
    :param chunk_prefix: Short tag prefixed to every printed line, or None
    :raises ModpackError: if the mods tree is malformed
    """
    if chunk_prefix:
        _install_prefixed_print(chunk_prefix)
    try:
        start(mode="host", port=port, host=host, serve_assets=True)
        log("Game instance ready at http://{}:{}/", host, port)
    except ModpackError as e:
        # A malformed mods tree is a config mistake, not a crash. Say so plainly;
        # the supervisor sees the child exit and reports the game as gone.
        error("Mod tree error:\n{}", e, file=sys.stderr)
        raise
    # Block forever. The supervisor kills this process to shut the instance
    # down; there is no in-process teardown race to manage.
    threading.Event().wait()


def _install_prefixed_print(prefix):
    """Replace builtins.print so every line is tagged with `prefix`.

    This deliberately does *nothing but* tag and flush. Timestamps and colour
    belong to the :func:`log` / :func:`warn` / :func:`error` helpers, because
    they are expressible at the call site; tagging is not, since a mod's own
    print() calls and the mod loader's output all have to stay attributable
    across concurrent instances. Keeping the two concerns apart also means a
    relayed client line is never double-stamped or mis-coloured.

    Only the first line of each call is tagged; continuation lines and in-place
    writes are passed through so formatted output (the \r-style status lines some
    tools use) is not mangled. Keyword arguments are forwarded unchanged so
    ``file=sys.stderr`` behaves normally. This is process-global, which is
    correct here: the whole process is one instance.

    :param prefix: Short tag, e.g. "lane-3"
    """
    import builtins
    original = builtins.print
    tag = f"\x1b[36m[{prefix}]\x1b[0m "

    def prefixed_print(*args, **kwargs):
        kwargs.setdefault("flush", True)
        return original(tag, *args, **kwargs)

    builtins.print = prefixed_print


# -- Graceful shutdown ---------------------------------------------------------
def shutdown():
    """Gracefully shut down all systems: close client sockets, then stop Flask."""
    with active_connections_lock:
        for k, ws in active_connections.items():
            try:
                ws["socket"].close()
            except Exception:
                pass
    client_assets.shutdown()
    if flask_server:
        flask_server.shutdown()