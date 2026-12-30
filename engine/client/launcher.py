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

Since the asset server and the game server were merged into one process
(server/core.py mounts these routes on the same Flask app), this module is now
a set of attachable helpers rather than a standalone Flask application. The
standalone entry point is still ``engine/launch_client.py``, which runs the
merged server in *client* mode: it serves these assets and does not accept game
connections of its own.
"""
import socket, os, re, threading, mimetypes, json
from flask import Response, send_file

# The mod discovery walk is owned by the server package (it is the same walk
# the server loader uses, so preloads inside modpacks are found identically).
# Imported as a sibling top-level package: the engine root is on sys.path.
from server import discovery
# Span lines relayed from the browser with the same colours the server uses.
from server import logging_utils as LOGGING
from server.logging_utils import warn

# -- Paths & global state --------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # engine root
import socket, os, re, threading, mimetypes, json
from flask import Response, send_file

# The mod discovery walk is owned by the server package (it is the same walk
# the server loader uses, so preloads inside modpacks are found identically).
# Imported as a sibling top-level package: the engine root is on sys.path.
from server import discovery
# Span lines relayed from the browser with the same colours the server uses.
from server import logging_utils as LOGGING
from server.logging_utils import warn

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
    import msgpack
    return msgpack.unpackb(data, raw=False)

# -- Routes: frontend page & static assets ---------------------------------------
# Serves the HTML page at "/" and every other file under the engine root
# Serves the HTML page at "/" and every other file under the engine root
# (e.g. client/scripts/*.js, client/styles.css) via the catch-all route.
#
# To keep mod-served frontend files (like a connect screen) reachable, the
# catch-all route also resolves paths under MODS_DIR. If a requested path is
# not an engine file, we look for <MODS_DIR>/<path> so mods can refer to their
# own assets by a normal relative URL.

def _find_mod_preload_scripts():
    """Return the list of preload script files to inject into the page.
    """Return the list of preload script files to inject into the page.

    Uses the shared recursive mod/modpack discovery (server/discovery.py) so a
    preload script living inside a modpack is found exactly like a loose one.
    Modpack manifests themselves are containers and never contribute scripts.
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
        warn("  {}", warning)
    for manifest, mod_path in discovered:
    discovered, _packs, warnings = discovery.discover_entries(MODS_DIR)
    for warning in warnings:
        warn("  {}", warning)
    for manifest, mod_path in discovered:
        # Respect the same disabled flag the server mod loader uses.
        if not manifest.get("enabled", True):
            continue
        preload = manifest.get("client_preload_js")
        if not preload:
            continue
        preload_path = os.path.join(mod_path, preload)
        if not os.path.isfile(preload_path):
            warn("  client_preload_js '{}' not found for mod '{}'", preload, manifest.get("modID"))
            warn("  client_preload_js '{}' not found for mod '{}'", preload, manifest.get("modID"))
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
    # Preloads are page-relative, which is only correct where the page's own
    # folder IS the asset root. Under the launcher the page is served at
    # /lane/<token>/, so "connect_screen/preload.js" would be requested from the
    # router as /lane/<token>/connect_screen/preload.js and die. Resolving
    # against the base makes the URL absolute against the instance instead.
    prefix = _url_base().rstrip("/")
    # Preloads are page-relative, which is only correct where the page's own
    # folder IS the asset root. Under the launcher the page is served at
    # /lane/<token>/, so "connect_screen/preload.js" would be requested from the
    # router as /lane/<token>/connect_screen/preload.js and die. Resolving
    # against the base makes the URL absolute against the instance instead.
    prefix = _url_base().rstrip("/")
    tags = []
    for path in scripts:
        # Path relative to MODS_DIR, e.g. "connect_screen/client_preload.js".
        # A preload inside a modpack resolves to "pack/nested_mod/preload.js"
        # and the catch-all route serves that relative path from MODS_DIR.
        rel = os.path.relpath(path, MODS_DIR).replace(os.sep, "/")
        src = f"{prefix}/{rel}" if prefix else rel
        tags.append(f'<script src="{src}"></script>')
        # A preload inside a modpack resolves to "pack/nested_mod/preload.js"
        # and the catch-all route serves that relative path from MODS_DIR.
        rel = os.path.relpath(path, MODS_DIR).replace(os.sep, "/")
        src = f"{prefix}/{rel}" if prefix else rel
        tags.append(f'<script src="{src}"></script>')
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
    """Serve an engine file, falling back to the mods directory.

    Every path is handed to :func:`_serve_file`, which knows how to send
    **arbitrary bytes**. That matters now that mods ship their own art: a mod
    texture is a PNG, and a PNG cannot be decoded as text. Before this route
    grew mod assets it was fine to open files with ``open(path, "r")`` — every
    served file was ASCII JavaScript or CSS — but doing so for an image either
    raised ``UnicodeDecodeError`` (a 500) or silently re-encoded the bytes and
    produced an image the browser could not decode.
    """
    """Serve an engine file, falling back to the mods directory.

    Every path is handed to :func:`_serve_file`, which knows how to send
    **arbitrary bytes**. That matters now that mods ship their own art: a mod
    texture is a PNG, and a PNG cannot be decoded as text. Before this route
    grew mod assets it was fine to open files with ``open(path, "r")`` — every
    served file was ASCII JavaScript or CSS — but doing so for an image either
    raised ``UnicodeDecodeError`` (a 500) or silently re-encoded the bytes and
    produced an image the browser could not decode.
    """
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
    return _serve_file(filepath)


# Engine-served URL prefixes that every instance shares. Listed as whole
# segments so a mod whose folder happens to be called "client" is not swept up:
# a mod asset must never be answered from the lobby's own copy, because two
# instances can be running different mod sets.
_ENGINE_ASSET_PREFIXES = ("/client/", "/favicon.ico")


def serves_engine_asset(filename):
    """Return True if `filename` is one of the engine's own, mod-independent files.

    A page asks for the engine scripts at the origin root
    (``/client/scripts/main.js``, ``/client/styles.css``), and the mod preloads
    are injected next to them. The lobby answers those from its own install, so
    what a page loads never depends on which lane the launcher decided to adopt
    a request into -- and an adopted request does not have to be re-pointed at
    an instance to find a file the lobby already has.

    Mod files are deliberately excluded: they live in a mods directory that
    belongs to whoever started *that* process.

    :param filename: Request path without its leading slash
    :return: bool
    """
    path = "/" + str(filename or "").lstrip("/")
    return any(path.startswith(prefix) for prefix in _ENGINE_ASSET_PREFIXES)


def _serve_file(filepath):
    """Send one file to the browser, byte-for-byte.

    :param filepath: Absolute path to an existing regular file
    :return: Flask response
    """
    mimetype, _ = mimetypes.guess_type(filepath)
    if not mimetype:
        # A mod may ship an extension Python does not know (a mesh format, a
        # custom container). Guessing "text/plain" here would make the browser
        # try to render binary bytes as text; octet-stream is the honest answer.
        mimetype = "application/octet-stream"
    # send_file streams the actual bytes and never decodes them. Passing
    # mimetype explicitly keeps it from re-guessing differently than us, and
    # conditional=True gives the client ETag/Last-Modified handling for free:
    # the browser can ask "changed since <etag>?" and we answer 304 with no
    # body. That is what makes a multi-megabyte texture cheap to reload.
    response = send_file(filepath, mimetype=mimetype, conditional=True)
    _apply_mod_asset_headers(filepath, response)
    return response


# -- Asset caching ---------------------------------------------------------------
# Two different caching rules, chosen by WHERE the file came from:
#
#   - Engine files (client/scripts/*.js, styles.css) may be edited while the
#     engine is running. They keep Flask's default (no long-lived cache), so a
#     reload always picks up the new script.
#
#   - Mod files are assets: a texture or model is immutable for a given URL, and
#     re-serving a 4 MB PNG on every reload (and on every reconnect) is exactly
#     the cost that makes modded asset loading feel slow. They get a long,
#     immutable max-age, with ETag revalidation still available.
#
# "immutable" is a promise, so the URL has to keep it: a mod that ships an
# updated texture under the SAME name must change its URL (a ?v=... query, or
# just a new filename). engine docs/mod_assets.md spells this contract out.
MOD_ASSET_MAX_AGE = int(os.environ.get("PROTEAN_ASSET_MAX_AGE") or 604800)  # 7 days


def _is_mod_asset(filepath):
    """Return True if `filepath` resolves inside MODS_DIR."""
    if not os.path.isdir(MODS_DIR):
        return False
    real_mods = os.path.realpath(MODS_DIR)
    real_path = os.path.realpath(filepath)
    return real_path.startswith(real_mods + os.sep)


def _apply_mod_asset_headers(filepath, response):
    """Give a mod asset a long, immutable cache lifetime.

    :param filepath: Path being served
    :param response: Flask response to add headers to
    :return: True if the file is a mod asset (and the headers were applied)
    """
    if not _is_mod_asset(filepath):
        return False
    response.headers["Cache-Control"] = (
        f"public, max-age={MOD_ASSET_MAX_AGE}, immutable"
    )
    return True


# -- Mod asset URL resolution ----------------------------------------------------
# This is the piece that makes a texture reference portable. A mod says
# "textures/brick.png" and the engine turns that into a URL that works from ANY
# page that will ever request it:
#
#   - served normally (no launcher)        -> "mymod/textures/brick.png"
#   - served through a lane /lane/<tok>/   -> "/lane/<tok>/mymod/textures/brick.png"
#
# On a lane page the mod asset is NOT on that page's host: the page came from
# the launcher's router, which owns /lane/<token>/ but never served this mod's
# files. A page-relative URL would ask the router for "mymod/textures/brick.png"
# and get nothing. Resolving against __PROTEAN_BASE sends the request to the
# game instance that does serve it.
#
# `bundles` maps modID -> that mod's folder, so a mod that lives inside a modpack
# (mods/pack/nested/path) still has a short, stable URL: from its modID, not its
# disk layout. This is why the client never has to know where a mod is installed.
def build_bundle_index():
    """Map every installed mod's ID to its folder, relative to the mods root.

    Built from the same discovery walk the loaders use, so a nested modpack mod
    resolves exactly like a loose one. Disabled mods are included: their files
    are still served by the catch-all route, so their assets resolve too (useful
    for a game that ships mods switched off but wants their art preloaded).

    :return: dict of modID -> "/"-separated relative path from MODS_DIR
    """
    index = {}
    if not os.path.isdir(MODS_DIR):
        return index
    discovered, _packs, _warnings = discovery.discover_entries(MODS_DIR)
    for manifest, mod_path in discovered:
        mod_id = manifest.get("modID")
        if not mod_id:
            continue
        rel = os.path.relpath(mod_path, MODS_DIR).replace(os.sep, "/")
        index[mod_id] = rel
    return index


def bundle_asset_url(mod_id, rel_path, base_path=None):
    """Build the URL a browser should request for one file inside a mod.

    :param mod_id: The modID declared in the mod's manifest.json
    :param rel_path: Path to the file, relative to the mod's own folder
        (e.g. "textures/brick.png")
    :param base_path: URL prefix of the page, defaults to PROTEAN_URL_BASE
    :return: URL string, e.g. "/lane/tok-a1/mymod/textures/brick.png"
    """
    if base_path is None:
        base_path = _url_base()
    clean = rel_path.replace(os.sep, "/").lstrip("/")
    folder = build_bundle_index().get(mod_id)
    if folder is None:
        # Unknown mod: still name a sensible path so the request 404s with a URL
        # that shows what was asked for, rather than failing at build time.
        folder = mod_id
    prefix = base_path.rstrip("/")
    path = f"{folder}/{clean}"
    return f"{prefix}/{path}" if prefix else path


# -- Route: client log WebSocket -------------------------------------------------
        # A mod may ship an extension Python does not know (a mesh format, a
        # custom container). Guessing "text/plain" here would make the browser
        # try to render binary bytes as text; octet-stream is the honest answer.
        mimetype = "application/octet-stream"
    # send_file streams the actual bytes and never decodes them. Passing
    # mimetype explicitly keeps it from re-guessing differently than us, and
    # conditional=True gives the client ETag/Last-Modified handling for free:
    # the browser can ask "changed since <etag>?" and we answer 304 with no
    # body. That is what makes a multi-megabyte texture cheap to reload.
    response = send_file(filepath, mimetype=mimetype, conditional=True)
    _apply_mod_asset_headers(filepath, response)
    return response


# -- Asset caching ---------------------------------------------------------------
# Two different caching rules, chosen by WHERE the file came from:
#
#   - Engine files (client/scripts/*.js, styles.css) may be edited while the
#     engine is running. They keep Flask's default (no long-lived cache), so a
#     reload always picks up the new script.
#
#   - Mod files are assets: a texture or model is immutable for a given URL, and
#     re-serving a 4 MB PNG on every reload (and on every reconnect) is exactly
#     the cost that makes modded asset loading feel slow. They get a long,
#     immutable max-age, with ETag revalidation still available.
#
# "immutable" is a promise, so the URL has to keep it: a mod that ships an
# updated texture under the SAME name must change its URL (a ?v=... query, or
# just a new filename). engine docs/mod_assets.md spells this contract out.
MOD_ASSET_MAX_AGE = int(os.environ.get("PROTEAN_ASSET_MAX_AGE") or 604800)  # 7 days


def _is_mod_asset(filepath):
    """Return True if `filepath` resolves inside MODS_DIR."""
    if not os.path.isdir(MODS_DIR):
        return False
    real_mods = os.path.realpath(MODS_DIR)
    real_path = os.path.realpath(filepath)
    return real_path.startswith(real_mods + os.sep)


def _apply_mod_asset_headers(filepath, response):
    """Give a mod asset a long, immutable cache lifetime.

    :param filepath: Path being served
    :param response: Flask response to add headers to
    :return: True if the file is a mod asset (and the headers were applied)
    """
    if not _is_mod_asset(filepath):
        return False
    response.headers["Cache-Control"] = (
        f"public, max-age={MOD_ASSET_MAX_AGE}, immutable"
    )
    return True


# -- Mod asset URL resolution ----------------------------------------------------
# This is the piece that makes a texture reference portable. A mod says
# "textures/brick.png" and the engine turns that into a URL that works from ANY
# page that will ever request it:
#
#   - served normally (no launcher)        -> "mymod/textures/brick.png"
#   - served through a lane /lane/<tok>/   -> "/lane/<tok>/mymod/textures/brick.png"
#
# On a lane page the mod asset is NOT on that page's host: the page came from
# the launcher's router, which owns /lane/<token>/ but never served this mod's
# files. A page-relative URL would ask the router for "mymod/textures/brick.png"
# and get nothing. Resolving against __PROTEAN_BASE sends the request to the
# game instance that does serve it.
#
# `bundles` maps modID -> that mod's folder, so a mod that lives inside a modpack
# (mods/pack/nested/path) still has a short, stable URL: from its modID, not its
# disk layout. This is why the client never has to know where a mod is installed.
def build_bundle_index():
    """Map every installed mod's ID to its folder, relative to the mods root.

    Built from the same discovery walk the loaders use, so a nested modpack mod
    resolves exactly like a loose one. Disabled mods are included: their files
    are still served by the catch-all route, so their assets resolve too (useful
    for a game that ships mods switched off but wants their art preloaded).

    :return: dict of modID -> "/"-separated relative path from MODS_DIR
    """
    index = {}
    if not os.path.isdir(MODS_DIR):
        return index
    discovered, _packs, _warnings = discovery.discover_entries(MODS_DIR)
    for manifest, mod_path in discovered:
        mod_id = manifest.get("modID")
        if not mod_id:
            continue
        rel = os.path.relpath(mod_path, MODS_DIR).replace(os.sep, "/")
        index[mod_id] = rel
    return index


def bundle_asset_url(mod_id, rel_path, base_path=None):
    """Build the URL a browser should request for one file inside a mod.

    :param mod_id: The modID declared in the mod's manifest.json
    :param rel_path: Path to the file, relative to the mod's own folder
        (e.g. "textures/brick.png")
    :param base_path: URL prefix of the page, defaults to PROTEAN_URL_BASE
    :return: URL string, e.g. "/lane/tok-a1/mymod/textures/brick.png"
    """
    if base_path is None:
        base_path = _url_base()
    clean = rel_path.replace(os.sep, "/").lstrip("/")
    folder = build_bundle_index().get(mod_id)
    if folder is None:
        # Unknown mod: still name a sensible path so the request 404s with a URL
        # that shows what was asked for, rather than failing at build time.
        folder = mod_id
    prefix = base_path.rstrip("/")
    path = f"{folder}/{clean}"
    return f"{prefix}/{path}" if prefix else path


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

            # Relay only. The line already carries the browser's own timestamp
            # (formatCustom in scripts/initialization.js), so it is printed
            # directly rather than through server.logging_utils.log(), which
            # would prepend a second one. Colours come from the shared constants
            # so a browser error and a server error look identical here.
            # Relay only. The line already carries the browser's own timestamp
            # (formatCustom in scripts/initialization.js), so it is printed
            # directly rather than through server.logging_utils.log(), which
            # would prepend a second one. Colours come from the shared constants
            # so a browser error and a server error look identical here.
            if level == "warn":
                print(f"{LOGGING.COLOR_WARN}{timestamp} {tag} {line}{LOGGING.RESET}")
                print(f"{LOGGING.COLOR_WARN}{timestamp} {tag} {line}{LOGGING.RESET}")
            elif level == "error":
                print(f"{LOGGING.COLOR_ERROR}{timestamp} {tag} {line}{LOGGING.RESET}")
                print(f"{LOGGING.COLOR_ERROR}{timestamp} {tag} {line}{LOGGING.RESET}")
            else:
                print(f"{timestamp} {tag} {line}")
    finally:
        with active_log_connections_lock:
            active_log_connections.discard(ws)


def attach(app, wSocket):
    """Mount the asset-server routes onto a Flask app and its Sock instance.

    Used by the merged server (`server/core.py`) so one process serves both the
    browser assets and the game WebSocket. The routes registered here are:

      - ``GET /``                    -> the frontend page, preloads injected
      - ``GET /<path:filename>``     -> engine files, then mods directory
      - ``GET /mods/bundles``        -> modID -> mod folder map (asset URLs)
      - ``WS  /clientlog``           -> browser console relay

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
    app.add_url_rule("/mods/bundles", "client_mod_bundles", mod_bundles)
    app.add_url_rule("/<path:filename>", "client_static", static_file)
    wSocket.route("/clientlog")(clientlog)


def mod_bundles():
    """Return ``{"bundles": {modID: "relative/folder"}}`` as JSON.

    A mod's client script is eval()'d and never learns where its own folder is
    on disk (that is deliberate: it is not the client's business, and in a
    modpack the path is nothing like the mod's name). This endpoint is how
    ``pAssetURL(modID, relPath)`` turns a declared reference into a URL without
    hardcoding a layout.

    The map is rebuilt per request rather than cached, for the same reason the
    mod list is: it is a handful of small JSON reads compared to a texture
    download, and a stale map after adding a mod is a far nastier bug than the
    cost.

    :return: JSON response
    """
    return Response(
        json.dumps({"bundles": build_bundle_index()}),
        mimetype="application/json",
    )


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



def attach(app, wSocket):
    """Mount the asset-server routes onto a Flask app and its Sock instance.

    Used by the merged server (`server/core.py`) so one process serves both the
    browser assets and the game WebSocket. The routes registered here are:

      - ``GET /``                    -> the frontend page, preloads injected
      - ``GET /<path:filename>``     -> engine files, then mods directory
      - ``GET /mods/bundles``        -> modID -> mod folder map (asset URLs)
      - ``WS  /clientlog``           -> browser console relay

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
    app.add_url_rule("/mods/bundles", "client_mod_bundles", mod_bundles)
    app.add_url_rule("/<path:filename>", "client_static", static_file)
    wSocket.route("/clientlog")(clientlog)


def mod_bundles():
    """Return ``{"bundles": {modID: "relative/folder"}}`` as JSON.

    A mod's client script is eval()'d and never learns where its own folder is
    on disk (that is deliberate: it is not the client's business, and in a
    modpack the path is nothing like the mod's name). This endpoint is how
    ``pAssetURL(modID, relPath)`` turns a declared reference into a URL without
    hardcoding a layout.

    The map is rebuilt per request rather than cached, for the same reason the
    mod list is: it is a handful of small JSON reads compared to a texture
    download, and a stale map after adding a mod is a far nastier bug than the
    cost.

    :return: JSON response
    """
    return Response(
        json.dumps({"bundles": build_bundle_index()}),
        mimetype="application/json",
    )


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
    """Close any open browser log sockets."""
    with active_log_connections_lock:
        for ws in active_log_connections:
            try:
                ws.close()
            except Exception:
                pass

