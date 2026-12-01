"""
Client asset server.

Serves the HTML frontend, static files (JS, CSS), and provides a separate
WebSocket endpoint (/clientlog) for catching browser console output.

Since the asset server and the game server were merged into one process
(server/core.py mounts these routes on the same Flask app), this module is now
a set of attachable helpers rather than a standalone Flask application. The
standalone entry point is still ``engine/launch_client.py``, which runs the
merged server in *client* mode: it serves these assets and does not accept game
connections of its own.
"""
import socket, os, re, threading, mimetypes, json
from flask import Response

# The mod discovery walk is owned by the server package (it is the same walk
# the server loader uses, so preloads inside modpacks are found identically).
# Imported as a sibling top-level package: the engine root is on sys.path.
from server import discovery

# -- Paths & global state --------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # engine root

# The mods directory the hosting game points at (PROTEAN_MODS_DIR). The client
# asset server reads mod manifests from here to discover any mod "preload"
# scripts (client_preload_js) that must be injected into the page BEFORE the
# bootstrap scripts run — e.g. a mod that owns the pre-connection screen.
MODS_DIR = os.environ.get("PROTEAN_MODS_DIR") or os.path.join(BASE_DIR, "mods")

# When the launcher's control plane serves this instance to a player, the page
# lives under /lane/<token>/ and needs to know it.
#
# Read at call time, NOT at import: a forked instance inherits this module
# already imported from the parent (where the variable was unset), so caching it
# here would leave every instance believing it is served from the root. The
# child sets PROTEAN_URL_BASE before it starts serving, and this picks it up.
def _url_base():
    """Return the URL prefix this page is served under ("" or "/lane/<token>")."""
    return os.environ.get("PROTEAN_URL_BASE", "")

# Track active log-socket connections for clean shutdown
active_log_connections = set()
active_log_connections_lock = threading.Lock()

def decode(data):
    import msgpack
    return msgpack.unpackb(data, raw=False)

# -- Routes: frontend page & static assets ---------------------------------------
# Serves the HTML page at "/" and every other file under the engine root
# (e.g. client/scripts/*.js, client/styles.css) via the catch-all route.
#
# To keep mod-served frontend files (like a connect screen) reachable, the
# catch-all route also resolves paths under MODS_DIR. If a requested path is
# not an engine file, we look for <MODS_DIR>/<path> so mods can refer to their
# own assets by a normal relative URL.

def _find_mod_preload_scripts():
    """Return the list of preload script files to inject into the page.

    Uses the shared recursive mod/modpack discovery (server/discovery.py) so a
    preload script living inside a modpack is found exactly like a loose one.
    Modpack manifests themselves are containers and never contribute scripts.

    :return: list of absolute file paths
    """
    scripts = []
    if not os.path.isdir(MODS_DIR):
        return scripts
    discovered, _packs, warnings = discovery.discover_entries(MODS_DIR)
    for warning in warnings:
        print(f"\x1b[33m  {warning}\033[0m")
    for manifest, mod_path in discovered:
        # Respect the same disabled flag the server mod loader uses.
        if not manifest.get("enabled", True):
            continue
        preload = manifest.get("client_preload_js")
        if not preload:
            continue
        preload_path = os.path.join(mod_path, preload)
        if not os.path.isfile(preload_path):
            print(f"\x1b[33m  client_preload_js '{preload}' not found for mod '{manifest.get('modID')}'\033[0m")
            continue
        scripts.append(preload_path)
    return scripts


def _inject_preload_scripts(html):
    """Inject <script> tags for mod preload scripts just after <body>.

    Preload scripts run BEFORE the bootstrap <script> tags (pre_initialization.js,
    main.js), so they can register a connect-screen provider (or any other early
    hook) that the bootstrap checks at load time. They are served from the mods
    directory via the catch-all route, so we reference them by their path
    relative to MODS_DIR (e.g. 'connect_screen/client_preload.js').

    :param html: The frontend HTML page source
    :return: The HTML page with preload <script> tags injected
    """
    scripts = _find_mod_preload_scripts()
    if not scripts:
        return html
    tags = []
    for path in scripts:
        # Path relative to MODS_DIR, e.g. "connect_screen/client_preload.js".
        # A preload inside a modpack resolves to "pack/nested_mod/preload.js"
        # and the catch-all route serves that relative path from MODS_DIR.
        rel = os.path.relpath(path, MODS_DIR).replace(os.sep, "/")
        tags.append(f'<script src="{rel}"></script>')
    block = "\n".join(tags)
    # Insert right after the <body> opening tag so preload scripts run before
    # the bootstrap scripts (which live at the end of <body>).
    m = re.search(r"<body[^>]*>", html, flags=re.IGNORECASE)
    if not m:
        return html
    marker = m.group(0)
    return html.replace(marker, marker + "\n" + block, 1)


def index(base_path=None):
    """Serve the frontend page with mod preload scripts injected.

    :param base_path: URL prefix this page is mounted under. Defaults to
        PROTEAN_URL_BASE: empty for the normal merged server, ``/lane/<token>``
        when the launcher's control plane serves the page to a player and the
        page's own URLs must resolve against its instance rather than the router.
    """
    if base_path is None:
        base_path = _url_base()
    with open(os.path.join(BASE_DIR, "client/frontend.html"), "r") as f:
        html = f.read()
    html = _inject_preload_scripts(html)
    if base_path:
        html = _inject_base_path(html, base_path)
    return Response(html, mimetype="text/html")


def _inject_base_path(html, base_path):
    """Inject ``window.__PROTEAN_BASE`` so relative URLs resolve per instance.

    A player's page is served from ``/lane/<token>/`` on the control plane, so
    any root-relative URL the client builds (``/clientlog``, most importantly)
    would be sent to the *router* instead of to this instance. The client reads
    this value instead of hardcoding a root.

    Injected as the first thing in <head> so it is defined before any script,
    including mod preloads, runs.

    :param html: Page source
    :param base_path: Prefix such as "/lane/frozen-otter-a3f2"
    :return: Page with the global injected
    """
    prefix = base_path.rstrip("/")
    script = f"<script>window.__PROTEAN_BASE = {json.dumps(prefix)};</script>"
    m = re.search(r"<head[^>]*>", html, flags=re.IGNORECASE)
    if not m:
        return script + "\n" + html
    marker = m.group(0)
    return html.replace(marker, marker + "\n" + script, 1)


def static_file(filename):
    """Serve an engine file, falling back to the mods directory."""
    # First check the engine's own files, then fall back to the mods directory.
    filepath = os.path.join(BASE_DIR, filename)
    if not os.path.isfile(filepath):
        # Only fall back to mods if the resolved path stays within MODS_DIR
        # (guards against ../ path traversal).
        if os.path.isdir(MODS_DIR):
            candidate = os.path.join(MODS_DIR, filename)
            real_candidate = os.path.realpath(candidate)
            real_mods = os.path.realpath(MODS_DIR)
            if os.path.isfile(candidate) and real_candidate.startswith(real_mods + os.sep):
                filepath = candidate
            else:
                return "Not found", 404
        else:
            return "Not found", 404
    mimetype, _ = mimetypes.guess_type(filepath)
    if not mimetype:
        mimetype = "text/plain"
    with open(filepath, "r") as f:
        return Response(f.read(), mimetype=mimetype)


# -- Route: client log WebSocket -------------------------------------------------
# Separate endpoint from the game server's WebSocket; the browser posts its
# console logs here so they appear in the terminal that launched this server.
def clientlog(ws):
    """Receive browser console/warn/error + onerror/onunhandledrejection and print
    them to the terminal that launched this client asset server. Independent of the
    game server's WebSocket."""
    with active_log_connections_lock:
        active_log_connections.add(ws)
    try:
        while True:
            data = ws.receive()
            if data is None:
                break
            msg = decode(data)
            level = msg.get("level", "log")
            timestamp = msg.get("timestamp", "")
            playerName = msg.get("playerName")
            args = msg.get("args", [])

            tag = f"[Client #{playerName}]" if playerName is not None else "[Client]"
            line = " ".join(str(a) for a in args)

            if level == "warn":
                print(f"\033[33m{timestamp} {tag} {line}\033[0m")
            elif level == "error":
                print(f"\x1b[38;2;255;0;0m{timestamp} {tag} {line}\033[0m")
            else:
                print(f"{timestamp} {tag} {line}")
    finally:
        with active_log_connections_lock:
            active_log_connections.discard(ws)


def attach(app, wSocket):
    """Mount the asset-server routes onto a Flask app and its Sock instance.

    Used by the merged server (`server/core.py`) so one process serves both the
    browser assets and the game WebSocket. The routes registered here are:

      - ``GET /``                -> the frontend page, preloads injected
      - ``GET /<path:filename>`` -> engine files, then mods directory
      - ``WS  /clientlog``       -> browser console relay

    The catch-all HTTP rule is registered last on purpose. Flask's URL map sorts
    by specificity, so the game server's own WebSocket routes (``/server``) and
    any explicit rules still win over ``/<path:filename>`` regardless, but
    registering it last keeps that intent readable in the boot order.

    A dedicated server (``launch_server.py``) mounts only the game socket and
    calls :func:`attach_game_only` instead, so no page is served.

    :param app: The Flask application to add HTTP routes to
    :param wSocket: The flask_sock Sock instance bound to `app`
    """
    # Idempotent: the merged server mounts from start(), which a notebook may
    # call more than once. Flask raises on a duplicate endpoint name, so guard.
    if "client_index" in app.view_functions:
        return
    app.add_url_rule("/", "client_index", index)
    app.add_url_rule("/<path:filename>", "client_static", static_file)
    wSocket.route("/clientlog")(clientlog)


def attach_game_only(app):
    """Mount only the game-socket pointer page on a headless host app.

    A dedicated server (``launch_server.py``) serves the game WebSocket and
    nothing else: no frontend page, no static files, no mod preloads, no console
    relay. Every one of those is local UI, and the launcher environment is not
    the player's. Players run their own ``launch_client.py``.

    ``GET /`` still answers, with the one fact a person needs if they land here
    by pasting the server URL into a browser by mistake: this is a game socket,
    not a page. Returning a 404 instead would be indistinguishable from a
    broken/mistyped address.

    :param app: The Flask application to add the pointer route to
    """

    @app.route("/")
    def game_only_root():
        from flask import request
        ws_hint = f"ws://{request.host}/server"
        body = (
            "This is a dedicated game server.\n"
            "\n"
            "It serves the game WebSocket only -- no browser page.\n"
            f"Game socket: {ws_hint}\n"
            "\n"
            "To play, run launch_client.py on your own machine, choose\n"
            "Multiplayer, and paste the game-socket link above.\n"
        )
        return Response(body, mimetype="text/plain")


# -- Port finder -----------------------------------------------------------------
# Shared helper: find a free TCP port, incrementing until one is open.
def find_port(start=8000):
    """Find the first open port at or after `start`."""
    port = start
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("", port))
                return port
            except OSError:
                print(f"Port {port} already in use, trying {port+1} next")
                port += 1


def shutdown():
    """Close any open browser log sockets."""
    with active_log_connections_lock:
        for ws in active_log_connections:
            try:
                ws.close()
            except Exception:
                pass
