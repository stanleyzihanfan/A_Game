"""
Launcher control plane.

The interactive launcher (``launch_client.py``) serves this small Flask app on
the one port players connect to. There is **no launcher page**: the URL *is* the
game. Opening it starts a game and sends the player into it, so the only menu a
player ever sees is the in-game one (Singleplayer / LAN / Multiplayer, owned by
the ``connect_menu`` mod).

Three jobs:

1. **Start a game** (``GET /``) — allocate a forked game instance, wait until it
   is accepting connections, then redirect to it under ``/lane/<token>/``.
2. **Status** (``/api/...``) — health, whether a lane is live, and the join
   links for a lane (the menu's LAN button; also join-link validation).
3. **Routing** (``/lane/<token>/...``) — forwards a player's page, scripts and
   game WebSocket to *their* instance (see ``server/proxy.py``).

Almost every request here is HTTP; the interesting one is the game itself, which
is a WebSocket upgrade tunnelled to the instance.

Routing is done in ``wsgi_app`` rather than in a Flask route because the game
socket is a connection-level upgrade that must be tunnelled after the WSGI layer
has declined it. WSGI cannot serve WebSocket, so the ``/lane/`` prefix is
handled directly on the socket first, and Flask only ever sees the control
plane's own routes plus one catch-all that forwards an instance's pages.

Two kinds of server can run this app, and they differ in one way that matters:
``werkzeug.serving`` (what ``launch_client.py`` uses) runs the app *inside* the
request it is serving, while Gunicorn, waitress and similar run it as the whole
application. Re-entering Flask in the first case would write a response into a
request Werkzeug has already serialised, so there Flask is consulted only to
validate the route and the forwarding happens beside it. In the second case
Flask handles the request end to end.

Nothing here remembers anything about a browser. There are no accounts, no
owner cookies and no list of "your sessions": a session exists exactly as long
as its instance is live, and the instance manager logs every start and death to
the console.
"""
import html, json, re, socket, sys, threading

from flask import Flask, Response, request

# The engine's own assets are shared by every page, so this check lives with
# them. `client` is a sibling top-level package (the engine root is on sys.path),
# the same way server/core.py reaches it.
from client.launcher import serves_engine_asset

from . import proxy
from .instances import CapacityError


# Bind addresses that mean "this machine only". ``localhost`` is included
# because --host accepts it and it resolves to one of the loopback addresses.
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


class ControlPlane:
    """The launcher's front door: start a game, report status, and route."""

    def __init__(self, manager, host="127.0.0.1", port=8000):
        """
        :param manager: InstanceManager that owns the game instances
        :param host: Public address the launcher binds
        :param port: Public port the launcher binds
        """
        self.manager = manager
        self.host = host
        self.port = port
        self.http_server = None

    def local_only(self):
        """Return True when the lobby listens on this machine alone.

        Whether a join link can work is a property of this socket, not of the
        game behind it: bound to loopback, no other machine can reach the lobby,
        so any LAN address handed out would be a promise the launcher cannot
        keep. The in-game LAN panel asks this before offering one.

        :return: True if the bind address is loopback-only
        """
        return self.host in _LOOPBACK_HOSTS

    # -- Status page -----------------------------------------------------------
    def status_page(self, title, detail, link_label, link_href):
        """Return a small self-contained page for a non-game outcome.

        Used for the capacity, start-timeout and dead-lane answers. They are
        ordinary pages (not the launcher) so they are safe to reload and carry
        no session state.

        :param title: Headline
        :param detail: One sentence explaining what happened
        :param link_label: Text of the single action link
        :param link_href: Where that link goes
        :return: Flask response
        """
        body = (
            f"<!doctype html><meta charset=utf-8><title>{html.escape(title)}</title>"
            "<style>body{background:#0b0e13;color:#e8ecf4;font:15px monospace;"
            "display:flex;align-items:center;justify-content:center;height:100vh;margin:0}"
            "div{max-width:520px;padding:28px;border:1px solid #39404f;border-radius:10px;"
            "background:#10131a}h1{font-size:20px;margin:0 0 12px}p{color:#9fb4d4;line-height:1.6}"
            "a{color:#6cf}</style>"
            f"<div><h1>{html.escape(title)}</h1>"
            f"<p>{html.escape(detail)}</p>"
            f"<p><a href=\"{html.escape(link_href)}\">{html.escape(link_label)}</a></p></div>"
        )
        return Response(body, mimetype="text/html")

    # -- WSGI entry point ------------------------------------------------------
    def wsgi_app(self, flask_app):
        """Wrap a Flask app so ``/lane/`` requests are served from the right game.

        Served as a real application (Gunicorn, gevent, waitress), a lane's
        ordinary requests can be handled by Flask and forwarded to the instance;
        only the WebSocket upgrade is tunnelled. Under ``werkzeug.serving`` the
        app runs as a sub-application of the request it is already serving, so
        re-entering Flask would write a response into a request Werkzeug has
        already serialised. There Flask is asked first, purely to validate the
        route, and the forwarding happens without going through it.

        Three kinds of request reach this wrapper:

        - the lobby's own routes (``/``, ``/api/...``), answered by Flask;
        - the engine's scripts and styles (``/client/...``), which are the same
          files for every page and are served here directly;
        - everything else a lane's page asks for at the origin root
          (``/mod_status``, a mod's own files), which belongs to the lane that
          created it and is routed to that lane's game, recognised by the
          ``Referer`` the browser sends with it.

        :param flask_app: The control plane's Flask app
        :return: A WSGI callable
        """
        self.flask_app = flask_app
        is_werkzeug_runner = _running_under_werkzeug()

        def app(environ, start_response):
            path = environ.get("PATH_INFO", "")
            if path.startswith(_LANE_PREFIX):
                return self._handle_lane(environ, start_response, is_werkzeug_runner)
            if path_names_lane(path):
                return flask_app(environ, start_response)
            if serves_engine_asset(path.lstrip("/")):
                # One copy of every engine script is enough for every page, so
                # this is a plain lobby request however it arrived. A request
                # the lobby's app cannot serve (that build may mount no static
                # files) is asked of the page's own game instead.
                return self._answer_locally(environ, start_response, flask_app)
            if self._LOBBY_PATHS.match(path):
                # The lobby's own API and the lane pages themselves. A laned
                # request would only ever be "no such lane" here: neither is
                # served by a game.
                return self._answer_locally(environ, start_response, flask_app)
            lane = self._lane_from_referer(environ)
            if lane is None:
                return flask_app(environ, start_response)
            return self._send_to_lane(environ, start_response, lane,
                                      is_werkzeug_runner, flask_app)
        return app

    _REFERER_LANE = re.compile(r"/lane/([A-Za-z0-9_.-]+)(?:/|$|[?#])")
    # Paths the lobby answers itself, from its own instance table: its API and
    # every lane's page. They are never forwarded to a game (see wsgi_app).
    _LOBBY_PATHS = re.compile(r"^/(?:api/|lane/)")

    def _lane_from_referer(self, environ):
        """Work out which lane a root-absolute request came from.

        A root-absolute URL (``/mod_status``, ``/<modpack>/<mod>/x.js``) names
        no page at all, so the only thing that says whose file it is, is the
        page that asked. That is the ``Referer``, and the browser sends it for
        every subresource of a document, including the fetch() calls a page
        makes.

        A request without one -- curl, a probe, a link followed from elsewhere --
        came from no page on this launcher, and is answered by the lobby itself.

        :param environ: WSGI environment
        :return: A live lane token, or None
        """
        match = self._REFERER_LANE.search(environ.get("HTTP_REFERER", ""))
        if match is None:
            return None
        token = match.group(1)
        return token if self.manager.peek(token) is not None else None

    def _answer_locally(self, environ, start_response, flask_app):
        """Answer a request from the lobby, falling back to the page's game.

        An engine script the lobby's app does not serve (a build that mounts no
        static files) is still a file the page needs, and the page's own game
        has it. So a 404 -- and only a 404, decided by the lobby itself -- is
        retried in the page's lane; everything else is the lobby's answer.
        Under ``werkzeug.serving`` this runs read-only and leaves the request
        alone, because the lane route cannot be entered from inside a request
        that Werkzeug is already serving (see wsgi_app).

        :param environ: WSGI environment
        :param start_response: WSGI start_response callable
        :param flask_app: The lobby's Flask app
        :return: WSGI response iterable
        """
        status_box = {}
        chunks = []

        def capture(status, headers, exc_info=None):
            status_box["status"], status_box["headers"] = status, headers
            return chunks.append

        body = b"".join(flask_app(environ, capture))
        status = status_box.get("status", "")
        if status.startswith("404") and not _running_under_werkzeug():
            lane = self._lane_from_referer(environ)
            if lane is not None:
                return self._send_to_lane(environ, start_response, lane, False, flask_app)
        start_response(status, status_box.get("headers", []))
        return [body]

    def _send_to_lane(self, environ, start_response, token, is_werkzeug_runner=False,
                      flask_app=None):
        """Run a root-absolute request through its lane, as if it had named one.

        :param environ: WSGI environment, modified in place
        :param start_response: WSGI start_response callable
        :param token: Lane the request came from
        :param is_werkzeug_runner: True when this is a werkzeug sub-application
        :param flask_app: The lobby's app, for a lane-less page on this origin
        :return: WSGI response iterable
        """
        _prefix_with_lane(environ, token)
        return self._handle_lane(environ, start_response, is_werkzeug_runner,
                                 flask_app)

    def _handle_lane(self, environ, start_response, is_werkzeug_runner=False,
                     flask_app=None):
        """Route one ``/lane/<token>/...`` request to its instance, or 404.

        A WebSocket upgrade takes the raw socket over and is tunnelled. Every
        other request goes through Flask so lane routing is validated in one
        place; how that reaches Flask depends on the server (see wsgi_app).

        Whether a lane exists is decided BEFORE routing, because the answer
        changes the path: a dead lane is a plain 404 wherever it was asked for,
        while a live one adopts the root-absolute URLs that belong to it (see
        below). An upgrade is never routed either way -- it is not a page, and
        it must not be rewritten just to find out what it is.

        :param environ: WSGI environment
        :param start_response: WSGI start_response callable
        :param is_werkzeug_runner: True when this is a werkzeug sub-application
        :return: WSGI response iterable
        """
        rest = environ.get("PATH_INFO", "")[len("/lane/"):]
        token, _, subpath = rest.partition("/")
        subpath = "/" + subpath if subpath else "/"

        query = environ.get("QUERY_STRING", "")
        target = subpath + (("?" + query) if query else "")
        head = _rebuild_head(environ, target)
        _, headers = proxy.parse_head(head)
        upgrading = proxy.is_websocket_upgrade(headers)

        inst = self.manager.get(token)
        if inst is None:
            if upgrading:
                return self._tunnel_websocket(environ, start_response, inst, head, target)
            # The common path now: a player bookmarked or reloaded a game that
            # has since been reaped or finished. Say where a new one comes from.
            # A root-absolute URL is not navigated to, though: its fetch() just
            # gets an answer, and an HTML page would only be parsed as JSON.
            if not path_names_lane(environ.get("PATH_INFO", "")):
                return _not_found(start_response, "no such lane")
            return _plain_error(
                start_response, 404,
                "That game has ended",
                "This link pointed at a game that is no longer running. Go to "
                "the launcher address to start a new one.",
            )
        inst.touch()

        if upgrading:
            # An upgrade request's *request line* must be sent fresh to the
            # instance: it is what the game server routes on. Werkzeug has
            # already digested this one (feeding the route matchers, and the
            # request line of a 101 is not even logged), so re-sending the
            # rebuilt head is right here.
            #
            # Validating it with Flask first is not: Werkzeug passes an upgrade
            # request through its routing machinery, and a lane URL its router
            # does not recognise (e.g. "/lane/<tok>/server/server", which a
            # player gets by pasting the LAN link *with* its /server suffix into
            # the connect screen) comes back with PATH_INFO emptied. A plain GET
            # on the same URL is unaffected, so this only ever broke the join.
            return self._tunnel_websocket(environ, start_response, inst, head, target)

        # The engine's own scripts and styles are shared by every page, so the
        # lobby answers them however the request arrived (see
        # control_plane.wsgi_app). Mod files are not shared and are not listed,
        # so they always travel to the game that owns them.
        if proxy.is_base_pathless(environ) and serves_engine_asset(
                environ.get("PATH_INFO", "").lstrip("/")):
            return self.flask_app(environ, start_response)

        # -- Root-absolute paths that belong to a lane --------------------------
        # The page is served under /lane/<token>/, but its own scripts ask for
        # URLs starting at the origin root: "/mod_status", and every mod file
        # pAssetURL() names ("/<modpack>/<mod>/x.js"). At the root those are the
        # LOBBY's URLs -- the lobby is what answers, and a lane page that reads
        # the lobby's mod report, or a client that loads the lobby's copy of a
        # script, is talking to the wrong process.
        #
        # A guest's page has a lane of its own, so those requests are answered
        # from it: install the prefix Werkzeug itself would have installed, and
        # let the existing lane routing run. Re-prefixing is idempotent, so a URL
        # that already names a lane is untouched -- that is how the client's few
        # correct root-absolute URLs keep working.
        if proxy.is_base_pathless(environ):
            _prefix_with_lane(environ, token)

        # Anything else is an ordinary request: let Flask route it, and only
        # forward it to this game if it really is a lane route. That is what
        # turns a mistyped URL into a 404 here instead of a 400 from the game.
        #
        # The token and subpath travel with the environ: Flask's catch-all route
        # sees the same URL under whichever server is running this app.
        app = flask_app or self.flask_app
        if is_werkzeug_runner:
            return _shuttle(app, environ, start_response, inst)
        return app(environ, start_response)

    def _connect_upstream(self, inst):
        """Open a connection to an instance, or None if it refuses.

        :param inst: Instance to connect to
        :return: Connected socket, or None
        """
        upstream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        upstream.settimeout(30)
        try:
            upstream.connect((self.manager.host, inst.port))
        except OSError:
            upstream.close()
            return None
        upstream.settimeout(None)
        return upstream

    def _lane_response(self, inst, environ):
        """Build the Flask response for an ordinary request to a lane's game.

        The request method and body go to the instance unchanged; only the
        request line is rebuilt, lane-relative.

        :param inst: Instance to forward to
        :param environ: WSGI environment of the request being served
        :return: Flask response, proxying the game's own status and headers
        """
        length = environ.get("CONTENT_LENGTH") or ""
        body = b""
        if length.isdigit() and int(length) > 0:
            try:
                body = environ["wsgi.input"].read(int(length))
            except (KeyError, OSError):
                body = b""

        target = "/" + environ.get("PATH_INFO", "/").split(f"/lane/{inst.token}/", 1)[-1]
        query = environ.get("QUERY_STRING", "")
        target = target + (("?" + query) if query else "")

        upstream = None
        try:
            upstream = self._connect_upstream(inst)
            if upstream is None:
                return Response("That game is running but is not accepting requests.",
                                status=502, mimetype="text/plain")
            upstream.sendall(proxy.rewrite_head(_rebuild_head(environ, target), target,
                                                f"{self.manager.host}:{inst.port}"))
            if body:
                upstream.sendall(body)
            status, headers, resp_body = proxy.read_full_response(upstream)
        except OSError:
            return Response("The game stopped responding while loading this page.",
                            status=502, mimetype="text/plain")
        finally:
            if upstream is not None:
                try:
                    upstream.close()
                except OSError:
                    pass

        # Header-by-header, so the game's own Content-Type and length survive.
        resp = Response(resp_body, status=int(status.split()[0]))
        for key, value in headers:
            if key.lower() in ("content-length", "transfer-encoding", "connection"):
                continue
            resp.headers[key] = value
        return resp

    def _tunnel_websocket(self, environ, start_response, inst, head, target):
        """Take over the socket and tunnel a WebSocket upgrade to the instance.

        The game socket cannot be proxied through WSGI: it is a connection-level
        protocol whose two directions stay live for the whole session. So the
        raw socket is used directly and both directions are pumped until the
        game ends. Because the reply is written to the socket here, the tunnel
        must never let a second response be written into the same request.

        :param environ: WSGI environment (for the raw connection)
        :param start_response: Unused; the reply goes to the wire directly
        :param inst: Instance to tunnel to
        :param head: Rebuilt request head bytes
        :param target: Request-target to send upstream
        :return: An empty iterable: the response is already on the wire
        """
        raw = environ.get("werkzeug.socket") or self._raw_from_filewrapper(environ)
        if raw is None:
            return self._plain_error_response(environ, start_response, 501,
                                              "Cannot open a game socket",
                                              "The launcher is not running on a server "
                                              "that exposes the raw connection, so game "
                                              "traffic cannot be tunnelled.")
        upstream = self._connect_upstream(inst)
        if upstream is None:
            return self._plain_error_response(environ, start_response, 502, "Game unreachable",
                                              "That game is running but is not accepting "
                                              "connections.")
        try:
            upstream.sendall(proxy.rewrite_head(head, target, f"{self.manager.host}:{inst.port}"))
            # Both directions, until either side hangs up.
            proxy.pump(raw, upstream)
        except OSError:
            pass
        finally:
            for sock in (upstream, raw):
                try:
                    sock.close()
                except OSError:
                    pass
        # The connection is spent and already used for the game bytes. Werkzeug
        # would still try to write one more piece of the response (its
        # ``write(b"")``) unless it is handed state first, so the status is
        # provided even though nothing is written for it. Its own exception
        # handling then closes the connection.
        start_response("101 Switching Protocols", [])
        return []

    @staticmethod
    def _raw_from_filewrapper(environ):
        """Best-effort access to the connection when it is not in the environ.

        ``werkzeug.socket`` is the normal route (``make_server`` provides it).
        This is the fallback for a server that only exposes ``wsgi.input``: the
        BufferedWriter holds the write part of the same ``_io.BufferedRWPair``
        as the read stream, which in turn holds the socket. None of that is
        guaranteed, hence the guard on every hop.

        :param environ: WSGI environment
        :return: A socket-like object, or None
        """
        try:
            getter = getattr(environ["wsgi.input"], "getbuffer", None)
            pair = getter() if getter is not None else None
            raw = pair.raw.socket if pair is not None else None
        except (AttributeError, KeyError, TypeError, ValueError):
            return None
        return raw if hasattr(raw, "recv") and hasattr(raw, "sendall") else None

    def _plain_error_response(self, environ, start_response, status, title, detail):
        """Write a plain error reply when no tunnel was established.

        An upgrade request cannot be answered through the WSGI machinery once
        the app declines it — Werkzeug serialises that state at its first call
        — so the reply is written to the connection and closed.

        :return: An empty iterable; the reply is already on the wire
        """
        body = _plain_error_body(title, detail)
        reply = "".join((
            f"HTTP/1.1 {status} {_status_reason(status)}\r\n",
            "Content-Type: text/html; charset=utf-8\r\n",
            f"Content-Length: {len(body)}\r\n",
            "Connection: close\r\n\r\n",
        )).encode("iso-8859-1") + body
        try:
            environ["werkzeug.socket"].sendall(reply)
        except (KeyError, OSError, AttributeError):
            pass
        return []


def _rebuild_head(environ, target):
    """Reconstruct a raw request head from the WSGI environment.

    :param environ: WSGI environment
    :param target: Request-target to put on the request line
    :return: Head bytes (without the trailing blank line)
    """
    method = environ.get("REQUEST_METHOD", "GET")
    lines = [f"{method} {target} HTTP/1.1"]
    for key, value in environ.items():
        if not key.startswith("HTTP_"):
            continue
        name = key[5:].replace("_", "-").title()
        lines.append(f"{name}: {value}")
    if "CONTENT_TYPE" in environ and environ["CONTENT_TYPE"]:
        lines.append(f"Content-Type: {environ['CONTENT_TYPE']}")
    if environ.get("CONTENT_LENGTH") not in (None, ""):
        lines.append(f"Content-Length: {environ['CONTENT_LENGTH']}")
    return "\r\n".join(lines).encode("iso-8859-1")


def _plain_error_body(title, detail):
    """Build the small self-contained error page used on the routing path.

    :return: HTML bytes
    """
    return (
        f"<!doctype html><meta charset=utf-8><title>{title}</title>"
        "<style>body{background:#0b0e13;color:#e8ecf4;font:15px monospace;"
        "display:flex;align-items:center;justify-content:center;height:100vh;margin:0}"
        "div{max-width:520px;padding:28px;border:1px solid #39404f;border-radius:10px;"
        "background:#10131a}h1{font-size:20px;margin:0 0 12px}p{color:#9fb4d4;line-height:1.6}"
        "a{color:#6cf}</style>"
        f"<div><h1>{title}</h1><p>{detail}</p><p><a href=\"/\">Start a new game</a></p></div>"
    ).encode("utf-8")


def _status_reason(status):
    """Return the HTTP reason phrase for the statuses this module writes."""
    return {
        404: "Not Found",
        415: "Unsupported Media Type",
        501: "Not Implemented",
        502: "Bad Gateway",
    }.get(status, "Error")


def _not_found(start_response, detail):
    """Answer a root-absolute request that belongs to no lane.

    These are ``fetch()``/``<script src>``/``<link href>`` requests, not
    navigations: the client reads the status and gives up. A short plain-text
    body keeps the failure from also reading as an HTML parse error in the
    browser console.

    :param start_response: WSGI start_response callable
    :param detail: One line explaining what was not found
    :return: WSGI response iterable
    """
    body = f"Not found: {detail}".encode("utf-8")
    start_response("404 Not Found", [
        ("Content-Type", "text/plain; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
    ])
    return [body]


# -- Lane paths ----------------------------------------------------------------
# Every lane URL starts with this. It is checked whole against the request path,
# so an engine asset (/client/...) is never mistaken for a lane named "client".
_LANE_PREFIX = "/lane/"


def path_names_lane(path):
    """Return True when `path` already names a lane (``/lane/<token>/...``).

    A URL that names a lane is left exactly as it is; anything else is a
    root-absolute request that the lane being served has adopted.

    :param path: PATH_INFO (percent-decoded)
    :return: bool
    """
    rest = path[len(_LANE_PREFIX):]
    return path.startswith(_LANE_PREFIX) and bool(rest.partition("/")[0])


def _prefix_with_lane(environ, token):
    """Move a request under ``/lane/<token>`` exactly as Werkzeug would.

    Werkzeug does this itself for the URLs it routes through an app wrapped in
    ``DispatcherMiddleware``: PATH_INFO becomes the lane-relative path and
    SCRIPT_NAME the prefix. Doing the same here means a root-absolute request
    runs through the identical lane path as a real one -- the same routing, the
    same instance rewriting, the same WebSocket handling -- instead of growing
    a second, parallel implementation.

    Only PATH_INFO and SCRIPT_NAME move. In particular the browser's ``Origin``
    and ``Host`` headers are deliberately untouched: the game instance
    validates the first, and rewriting either would be a lie the page's own
    scripts could not compensate for.

    :param environ: WSGI environment, modified in place
    :param token: Lane token to prefix with
    """
    prefix = f"{_LANE_PREFIX}{token}"
    environ["SCRIPT_NAME"] = prefix
    environ["PATH_INFO"] = prefix + environ.get("PATH_INFO", "")


def _plain_error(start_response, status, title, detail):
    """Return a minimal HTML error page through WSGI.

    Used only on the routing path, where Flask is deliberately not involved.

    :return: WSGI response iterable
    """
    body = _plain_error_body(title, detail)
    start_response(
        f"{status} {_status_reason(status)}",
        [("Content-Type", "text/html; charset=utf-8"),
         ("Content-Length", str(len(body))),
         ("Connection", "close")],
    )
    return [body]


def _running_under_werkzeug():
    """Return True when this app is a sub-application of werkzeug.serving.

    werkzeug.serving hands its own handler the WSGI app and calls it *inside*
    the request it is already serving, which is the only case where entering
    Flask from here would double-serialise the request.

    :return: True under ``werkzeug.serving``, False under a real WSGI server
    """
    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_globals.get("__name__") == "werkzeug.serving":
            return True
        frame = frame.f_back
    return False


# Real HTTP methods a lane page needs. WebSocket upgrades never come this way;
# they are tunnelled before Flask is involved.
_LANE_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


# -- Lane forwarding -----------------------------------------------------------
# Werkzeug can call the app again *during* a request (for an error page, or for
# the "caught error" it renders on 200) and those requests never pass through
# wsgi_app. Without a latch that second app call could allocate a game or
# answer with another lane's content, so the lane being served is pinned here
# for the duration and every nested call reuses it.
_lane_lock = threading.local()


def _current_lane():
    """Return the instance whose lane is being served on this thread.

    :return: The lane's Instance, or None outside a lane request
    """
    return getattr(_lane_lock, "inst", None)


def _shuttle(flask_app, environ, start_response, inst):
    """Let Flask route a lane request, then send it to that game if it says so.

    Flask is asked first because it owns route knowledge: its catch-all for
    ``/lane/<token>/...`` either names a page to forward to an instance or
    answers 404. Control never passes through Werkzeug again — this runs as a
    sub-application of the request Werkzeug is serving, and so does anything
    Flask has to render — only the response state is handed back.

    :param flask_app: The control plane's Flask app
    :param environ: WSGI environment
    :param start_response: WSGI start_response callable
    :param inst: The lane's instance
    :return: WSGI response iterable
    """
    previous = getattr(_lane_lock, "inst", None)
    _lane_lock.inst = inst
    try:
        status_box = {}

        def capture(status, headers, exc_info=None):
            status_box["status"], status_box["headers"] = status, headers
            return lambda data: None

        body = b"".join(flask_app(environ, capture))
        start_response(status_box["status"], status_box["headers"])
        return [body]
    finally:
        _lane_lock.inst = previous


# -- Flask app -----------------------------------------------------------------
def build_app(plane):
    """Create the control plane's Flask app.

    :param plane: ControlPlane instance
    :return: Flask app (not yet wrapped by plane.wsgi_app)
    """
    app = Flask(__name__)

    @app.after_request
    def _no_store(resp):
        # Every response here is time-sensitive; a cached redirect would send a
        # second browser tab into the first tab's game.
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/")
    def start():
        """Start a game and send the player into it.

        This is the whole launcher: opening the URL allocates an instance. The
        redirect waits for the instance to bind (see
        InstanceManager.wait_until_ready), because redirecting before the
        child's listener exists would show the player a 502 instead of a game.
        """
        if _current_lane() is not None:
            # A nested call while another request is being served (Werkzeug
            # rendering an error page, say) must never fork a game.
            return plane.status_page("Cannot start a game here",
                                     "Finish or close the current page first.",
                                     "Try again", "/"), 409
        try:
            inst = plane.manager.allocate()
        except CapacityError as e:
            return plane.status_page(
                "All game slots are in use",
                f"This machine is already running its limit of {e.limit} "
                "singleplayer games. Try again once one of them ends.",
                "Try again", "/",
            ), 429
        except RuntimeError as e:
            return plane.status_page(
                "The game could not start",
                str(e),
                "Try again", "/",
            ), 500

        if not plane.manager.wait_until_ready(inst):
            return plane.status_page(
                "Game is still starting",
                "Your game was started but is not accepting connections yet. "
                "Reload this page in a few seconds.",
                "Reload", "/",
            ), 503

        # 302 rather than the page itself: the browser must end up on the
        # lane URL so that the game's own relative paths and its WebSocket
        # resolve against the instance, and a reload does not fork again.
        return _redirect(f"/lane/{inst.token}/")

    @app.route("/lane/<token>", methods=_LANE_METHODS)
    def lane_bare(token):
        """Send ``/lane/<token>`` to the lane's page, where the prefix is real.

        Every relative URL in the lane's own page resolves against a path with
        a trailing slash. Served without one, ``client/styles.css`` would be
        asked for as ``/lane/client/styles.css`` and sent back to a different
        lane -- or to none.
        """
        query = request.environ.get("QUERY_STRING", "")
        location = f"/lane/{token}/" + (f"?{query}" if query else "")
        return _redirect(location)

    @app.route("/lane/<token>/", defaults={"subpath": ""}, methods=_LANE_METHODS)
    @app.route("/lane/<token>/<path:subpath>", methods=_LANE_METHODS)
    def lane(token, subpath=""):
        """Forward an ordinary request to a lane's game, or 404 if it is not one.

        Only the page, scripts and styles take this path; WebSocket upgrades
        never reach Flask (see ControlPlane._handle_lane). Routing it here is
        why a lane URL Flask does not recognise — such as
        ``/lane/<token>/server/server``, the LAN link pasted with its ``/server``
        suffix still on — answers 404 rather than a stray 400 from a game.

        The URL decides which game answers. When this app serves the whole
        request that is the end of it; under ``werkzeug.serving`` the lane latch
        says which instance the request in progress belongs to, because Flask
        only sees a copy of it.
        """
        inst = _current_lane()
        if inst is None or inst.token != token:
            inst = plane.manager.peek(token)
        if inst is None:
            return plane.status_page(
                "No such page",
                "That address does not belong to a game on this launcher.",
                "Start a new game", "/",
            ), 404
        if inst.token != token:
            return plane.status_page(
                "That game has ended",
                "This link pointed at a game that is no longer in progress. Go to "
                "the launcher address to start a new one.",
                "Start a new game", "/",
            ), 404
        inst.touch()
        return plane._lane_response(inst, request.environ)

    @app.route("/api/lane/<token>/links")
    def api_lane_links(token):
        """Return the addresses another player can use to join this game.

        This is what the menu's LAN option displays. The instance itself only
        listens on loopback, so every usable address goes through the lobby's
        lane route; this endpoint is where that translation lives, because the
        lobby is the only part that knows its own public port.

        More than one candidate is returned on a multi-homed machine, plus a
        loopback entry, so the host can pick one that the guest can actually
        reach. The list is computed per request rather than once at start-up,
        so a DHCP lease change does not produce a stale link.

        A local-only lobby answers with no links and ``local_only`` set: it
        listens on loopback, so every address it could name is unreachable from
        another machine. Naming one anyway is what made a default launch hand
        out links that silently failed to connect.

        The menu asks this from the lane's own page, whose root-absolute fetch
        the lobby adopts for it and runs in this process (see _handle_lane):
        the endpoint reads the lobby's own instance table directly, so a link
        request does not have to be forwarded to a game -- which, under
        ``werkzeug.serving``, could not be done from inside a request anyway.

        :return: JSON {"ok", "token", "links": [{"label", "url"}], "hint"}
        """
        inst = plane.manager.peek(token)
        if inst is None:
            return _json_response(404, {
                "ok": False,
                "error": "gone",
                "message": "That game is no longer running.",
            })
        if plane.local_only():
            return _json_response(200, {
                "ok": True,
                "token": token,
                "links": [],
                "local_only": True,
                "hint": "This launcher is local-only, so no one else can reach it. "
                        "Restart it with --lan to hand out a join link.",
            })
        # TLS matters to the scheme: a guest behind an https lobby needs wss.
        scheme = "wss" if request.is_secure else "ws"
        links = inst.share_links(plane.port, scheme=scheme)
        return _json_response(200, {
            "ok": True,
            "token": token,
            "links": links,
            "local_only": False,
            "hint": "Send one of these to the other player. They open the "
                    "launcher link they were given, choose Multiplayer, and "
                    "paste it as the server link.",
        })

    @app.route("/api/lane/<token>")
    def api_lane(token):
        """Report whether a lane token is live, for a shareable link."""
        # peek, not get: checking whether a link is live must not count as
        # activity, or a shared link polled by a chat client would keep an
        # abandoned game running.
        inst = plane.manager.peek(token)
        if inst is None:
            return _json_response(404, {"ok": False, "live": False})
        return _json_response(200, {"ok": True, "live": True, "token": token})

    @app.route("/api/health")
    def api_health():
        """Liveness probe for the launcher itself (not any instance)."""
        return _json_response(200, {"ok": True, "live": plane.manager.count()})

    return app


def _redirect(location, status=302):
    """Redirect without caching, so two tabs never share one game.

    :param location: Where to send the browser
    :param status: HTTP status (302 by default)
    :return: Flask response
    """
    return Response("", status=status,
                    headers={"Location": location, "Cache-Control": "no-store"})


def _json_response(status, payload):
    """Return a JSON response with no-store caching.

    :param status: HTTP status code
    :param payload: JSON-serialisable body
    """
    body = json.dumps(payload)
    return Response(body, status=status, mimetype="application/json",
                    headers={"Cache-Control": "no-store"})
