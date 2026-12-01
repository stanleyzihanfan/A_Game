"""
Launcher control plane.

The interactive launcher (``launch_client.py``) serves this small Flask app on
the one port players connect to. It does three things:

1. **Landing page** (``GET /``) — lets a player start a fresh game, lists the
   sessions they started, and shows which live sessions exist on this host.
2. **JSON API** (``/api/...``) — allocates instances, reports capacity, and
   answers whether a session is alive.
3. **Routing** (``/lane/<token>/...``) — forwards a player's page, scripts and
   game WebSocket to *their* instance (see ``server/proxy.py``).

Almost every request here is HTTP; the interesting one is the game itself, which
is a WebSocket upgrade tunnelled to the instance.

Routing is done in ``wsgi_app`` rather than in a Flask route because the game
socket is a connection-level upgrade that must be tunnelled after the WSGI layer
has declined it. WSGI cannot serve WebSocket, so the ``/lane/`` prefix is
handled directly on the socket first, and Flask only ever sees the control
plane's own routes.
"""
import json, os, socket, secrets, threading, time, traceback
from collections import OrderedDict

from flask import Flask, Response, request

from . import proxy
from .instances import CapacityError, wait_for_port

# -- Per-browser ownership -----------------------------------------------------
# The landing page lists "your sessions", which needs a notion of who you are
# without accounts. A browser keeps a random secret in localStorage and sends it
# with every request; the control plane remembers which sessions it created.
#
# This is NOT a security boundary -- anyone with the token can join, which is the
# point of a shareable game link. It only decides whose sessions to list.
OWNER_HEADER = "X-Protean-Owner"
MAX_SESSIONS_PER_OWNER = 8
# Sessions are remembered after death so "your session ended" can be shown
# rather than a bare 404, but only for a while.
REMEMBER_LIMIT = 200


class Session:
    """What the control plane remembers about one session for one browser."""

    __slots__ = ("token", "owner", "started", "ended")

    def __init__(self, token, owner):
        self.token = token
        self.owner = owner
        self.started = time.time()
        self.ended = None


class ControlPlane:
    """The launcher's front door: landing page, session API, and the router."""

    def __init__(self, manager, host="127.0.0.1", port=8000):
        """
        :param manager: InstanceManager that owns the game instances
        :param host: Public address the launcher binds
        :param port: Public port the launcher binds
        """
        self.manager = manager
        self.host = host
        self.port = port
        self.sessions = OrderedDict()   # token -> Session, oldest first
        self._sessions_lock = threading.Lock()
        self.http_server = None
        # Serialises "start a game for this owner" so a double-click cannot
        # allocate two instances.
        self._start_lock = threading.Lock()

    # -- Session bookkeeping ---------------------------------------------------
    def remember(self, token, owner):
        """Record that `owner` started session `token`, evicting old entries."""
        with self._sessions_lock:
            self.sessions[token] = Session(token, owner)
            while len(self.sessions) > REMEMBER_LIMIT:
                self.sessions.popitem(last=False)

    def mark_ended(self, token):
        """Record that `token` is no longer live."""
        with self._sessions_lock:
            s = self.sessions.get(token)
            if s is not None and s.ended is None:
                s.ended = time.time()

    def sessions_for(self, owner):
        """Return this owner's sessions, most recent first, with liveness."""
        with self._sessions_lock:
            mine = [s for s in self.sessions.values() if s.owner == owner]
        mine.sort(key=lambda s: s.started, reverse=True)
        out = []
        for s in mine[:MAX_SESSIONS_PER_OWNER]:
            inst = self.manager.peek(s.token)
            if inst is None and s.ended is None:
                self.mark_ended(s.token)
                s.ended = s.ended or time.time()
            out.append({
                "token": s.token,
                "live": inst is not None,
                "started": s.started,
                "ended": s.ended,
            })
        return out

    def owner_of_request(self):
        """Return the caller's owner id, creating nothing.

        :return: The header value, or "" when the browser did not send one
        """
        return (request.headers.get(OWNER_HEADER) or "").strip()[:64]

    # -- Landing page ----------------------------------------------------------
    def landing_page(self):
        """Serve the launcher landing page.

        Kept as one self-contained document: it is the first thing a player
        sees, it must work before any game instance exists, and it has no
        build step or external assets to fetch.
        """
        html = _LANDING_HTML.replace("{{MAX_INSTANCES}}", str(self.manager.max_instances))
        return Response(html, mimetype="text/html")

    # -- WSGI entry point ------------------------------------------------------
    def wsgi_app(self, flask_app):
        """Wrap a Flask app so ``/lane/`` requests are proxied instead of served.

        :param flask_app: The control plane's Flask app
        :return: A WSGI callable
        """
        def app(environ, start_response):
            path = environ.get("PATH_INFO", "")
            if path.startswith("/lane/"):
                return self._handle_lane(environ, start_response)
            return flask_app(environ, start_response)
        return app

    def _handle_lane(self, environ, start_response):
        """Route one ``/lane/<token>/...`` request to its instance.

        Plain HTTP is proxied and returned as an ordinary WSGI response, so
        Werkzeug writes it exactly as if Flask had produced it. A WebSocket
        upgrade cannot be expressed in WSGI at all, so for that case the raw
        socket is taken over and tunnelled byte-for-byte.

        :param environ: WSGI environment
        :param start_response: WSGI start_response callable
        :return: WSGI response iterable
        """
        rest = environ.get("PATH_INFO", "")[len("/lane/"):]
        token, _, subpath = rest.partition("/")
        subpath = "/" + subpath if subpath else "/"

        inst = self.manager.get(token)
        if inst is None:
            return _plain_error(
                start_response, 404,
                "That game has ended",
                "This link pointed at a game that is no longer running. "
                "Start a new one, or go back to the launcher.",
            )
        inst.touch()

        query = environ.get("QUERY_STRING", "")
        target = subpath + (("?" + query) if query else "")
        head = _rebuild_head(environ, target)
        _, headers = proxy.parse_head(head)

        if proxy.is_websocket_upgrade(headers):
            return self._tunnel_websocket(environ, start_response, inst, head, target)

        return self._proxy_http(inst, head, target, start_response)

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

    def _proxy_http(self, inst, head, target, start_response):
        """Proxy a plain HTTP request and return the response as WSGI state.

        :param inst: Instance to forward to
        :param head: Rebuilt request head bytes
        :param target: Request-target to send upstream
        :param start_response: WSGI start_response callable
        :return: WSGI response iterable
        """
        upstream = self._connect_upstream(inst)
        if upstream is None:
            return _plain_error(start_response, 502, "Game unreachable",
                                "That game is running but is not accepting requests.")
        try:
            upstream.sendall(proxy.rewrite_head(head, target, f"{self.manager.host}:{inst.port}"))
            status, resp_headers, body = proxy.read_full_response(upstream)
        except OSError:
            return _plain_error(start_response, 502, "Game unreachable",
                                "The game stopped responding while loading this page.")
        finally:
            try:
                upstream.close()
            except OSError:
                pass
        start_response(status, resp_headers)
        return [body]

    def _tunnel_websocket(self, environ, start_response, inst, head, target):
        """Take over the socket and tunnel a WebSocket upgrade to the instance.

        The game socket cannot be proxied through WSGI: it is a connection-level
        protocol whose two directions stay live for the whole session. So the
        raw socket is used directly and both directions are pumped until the
        game ends.

        :param environ: WSGI environment (for the raw socket)
        :param start_response: Unused; the proxy writes the reply itself
        :param inst: Instance to tunnel to
        :param head: Rebuilt request head bytes
        :param target: Request-target to send upstream
        :return: Empty WSGI iterable, after the tunnel has closed
        """
        raw = environ.get("werkzeug.socket")
        if raw is None:
            return _plain_error(
                start_response, 501,
                "Cannot open a game socket",
                "The launcher is not running on a server that exposes the raw "
                "connection, so game traffic cannot be tunnelled.",
            )
        upstream = self._connect_upstream(inst)
        if upstream is None:
            return _plain_error(start_response, 502, "Game unreachable",
                                "That game is running but is not accepting connections.")
        try:
            upstream.sendall(proxy.rewrite_head(head, target, f"{self.manager.host}:{inst.port}"))
            # Both directions, until either side hangs up.
            import sys as _s
            proxy.pump(raw, upstream)
        except OSError:
            pass
        finally:
            for sock in (upstream, raw):
                try:
                    sock.close()
                except OSError:
                    pass
        # The connection is spent. Signal WSGI that this response has no body;
        # Werkzeug will see the closed socket and drop the connection.
        raise _ConnectionTaken()


class _ConnectionTaken(Exception):
    """Sentinel: the proxy wrote the response and closed the socket itself.

    Werkzeug catches exceptions from the app and would try to render a 500 onto
    a connection the tunnel already used, so this is caught by the server's
    error hook (see ``serve_control_plane``), where it is a no-op.
    """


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


def _plain_error(start_response, status, title, detail):
    """Return a minimal HTML error page through WSGI.

    Used only on the routing path, where Flask is deliberately not involved.

    :return: WSGI response iterable
    """
    body = (
        f"<!doctype html><meta charset=utf-8><title>{title}</title>"
        "<style>body{background:#0b0e13;color:#e8ecf4;font:15px monospace;"
        "display:flex;align-items:center;justify-content:center;height:100vh;margin:0}"
        "div{max-width:520px;padding:28px;border:1px solid #39404f;border-radius:10px;"
        "background:#10131a}h1{font-size:20px;margin:0 0 12px}p{color:#9fb4d4;line-height:1.6}"
        "a{color:#6cf}</style>"
        f"<div><h1>{title}</h1><p>{detail}</p><p><a href=\"/\">Back to the launcher</a></p></div>"
    ).encode("utf-8")
    reason = {404: "Not Found", 501: "Not Implemented", 429: "Too Many Requests"}.get(status, "Error")
    start_response(
        f"{status} {reason}",
        [("Content-Type", "text/html; charset=utf-8"),
         ("Content-Length", str(len(body))),
         ("Connection", "close")],
    )
    return [body]


# -- Flask app -----------------------------------------------------------------
def build_app(plane):
    """Create the control plane's Flask app.

    :param plane: ControlPlane instance
    :return: Flask app (not yet wrapped by plane.wsgi_app)
    """
    app = Flask(__name__)

    @app.after_request
    def _no_store(resp):
        # Every response here is per-player and time-sensitive: a cached "all
        # slots free" or a stale session list would mislead.
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/")
    def landing():
        return plane.landing_page()

    @app.route("/api/session", methods=["POST"])
    def api_start_session():
        """Allocate a game instance for this browser and hand back its URL."""
        owner = plane.owner_of_request()
        # Serialised: a double-click must not allocate two instances.
        with plane._start_lock:
            try:
                inst = plane.manager.allocate()
            except CapacityError as e:
                return _json_response(
                    429,
                    {
                        "ok": False,
                        "error": "capacity",
                        "message": f"All {e.limit} game slots are in use. Try again once a session ends.",
                        "max_instances": e.limit,
                    },
                )
            except RuntimeError as e:
                return _json_response(500, {"ok": False, "error": "spawn_failed", "message": str(e)})
        plane.remember(inst.token, owner)
        # Wait for the child to bind before answering, so the player's immediate
        # navigation does not race the instance's mod loading.
        ready = wait_for_port(plane.manager.host, inst.port, timeout=25.0)
        return _json_response(200, {
            "ok": True,
            "token": inst.token,
            "url": f"/lane/{inst.token}/",
            "ready": ready,
        })

    @app.route("/api/sessions")
    def api_sessions():
        """List this browser's sessions and the host's live capacity."""
        owner = plane.owner_of_request()
        return _json_response(200, {
            "ok": True,
            "mine": plane.sessions_for(owner) if owner else [],
            "live": plane.manager.count(),
            "max_instances": plane.manager.max_instances,
            "at_capacity": plane.manager.at_capacity(),
        })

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

        :return: JSON {"ok", "token", "links": [{"label", "url"}], "hint"}
        """
        inst = plane.manager.peek(token)
        if inst is None:
            return _json_response(404, {
                "ok": False,
                "error": "gone",
                "message": "That game is no longer running.",
            })
        # TLS matters to the scheme: a guest behind an https lobby needs wss.
        scheme = "wss" if request.is_secure else "ws"
        links = inst.share_links(plane.port, scheme=scheme)
        return _json_response(200, {
            "ok": True,
            "token": token,
            "links": links,
            "hint": "Send one of these to the other player. They open their own "
                    "launcher, choose Multiplayer, and paste it as the server link.",
        })

    @app.route("/api/lane/<token>")
    def api_lane(token):
        """Report whether a session token is live, for a shareable link."""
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


def _json_response(status, payload):
    """Return a JSON response with no-store caching.

    :param status: HTTP status code
    :param payload: JSON-serialisable body
    """
    body = json.dumps(payload)
    return Response(body, status=status, mimetype="application/json",
                    headers={"Cache-Control": "no-store"})


_LANDING_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<title>A_GAME — Launcher</title>
<style>
  :root { color-scheme: dark; }
  body {
    margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
    background: radial-gradient(circle at 50% 25%, #182030 0%, #07090d 70%);
    font: 14px ui-monospace, SFMono-Regular, Menlo, monospace; color: #e8ecf4;
    padding: 24px; box-sizing: border-box;
  }
  .card {
    width: min(94vw, 560px); background: #10131a; border: 1px solid #39404f;
    border-radius: 12px; padding: 30px 28px; box-shadow: 0 24px 70px rgba(0,0,0,.7);
    display: flex; flex-direction: column; gap: 16px;
  }
  h1 { margin: 0; font-size: 26px; letter-spacing: 3px; text-align: center; }
  .sub { margin: -10px 0 4px; text-align: center; color: #7d8798; font-size: 12px; }
  .btn {
    padding: 15px; font: 15px ui-monospace, monospace; cursor: pointer;
    background: #1d2532; color: #e8ecf4; border: 1px solid #39404f; border-radius: 8px;
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    transition: background .12s, border-color .12s;
  }
  .btn:hover:not(:disabled) { background: #27313f; border-color: #5b6b86; }
  .btn:disabled { opacity: .45; cursor: not-allowed; }
  .btn .hint { color: #7d8798; font-size: 11px; display: block; margin-top: 4px; }
  .btn.primary { background: #1b3a5c; border-color: #2f6ea8; }
  .btn.primary:hover:not(:disabled) { background: #234a73; }
  .status { min-height: 18px; text-align: center; color: #9fb4d4; font-size: 12px; }
  .error { min-height: 18px; text-align: center; color: #ff6b6b; font-size: 12px; }
  .section-label { color: #7d8798; font-size: 11px; text-transform: uppercase; letter-spacing: 1.5px; }
  .list { display: flex; flex-direction: column; gap: 8px; }
  .list:empty::after { content: "None yet."; color: #5d6675; font-size: 12px; }
  .row {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 11px 13px; background: #161b24; border: 1px solid #2b3341; border-radius: 7px;
    font-size: 13px;
  }
  .row .name { color: #cfd8e6; }
  .row .meta { color: #6f7a8c; font-size: 11px; }
  .row button {
    font: 12px ui-monospace, monospace; padding: 7px 12px; cursor: pointer;
    background: #23303f; color: #e8ecf4; border: 1px solid #39404f; border-radius: 5px;
    white-space: nowrap;
  }
  .row button:hover { background: #2d3d50; }
  .cap { text-align: center; color: #6f7a8c; font-size: 11px; }
  a { color: #6cf; }
  @media (pointer: coarse) { .btn { padding: 18px 15px; font-size: 16px; min-height: 56px; } }
</style>
</head>
<body>
<div class="card">
  <h1>A_GAME</h1>
  <div class="sub">voxel sandbox — launcher</div>

  <button class="btn primary" id="new-game">
    <span>Singleplayer<span class="hint">Start a game on this machine and join it</span></span>
    <span aria-hidden="true">→</span>
  </button>

  <div class="section-label">Your sessions</div>
  <div class="list" id="mine"></div>

  <div class="section-label">Join a game</div>
  <button class="btn" id="join-link">
    <span>Multiplayer<span class="hint">Paste a game link a host shared with you</span></span>
    <span aria-hidden="true">→</span>
  </button>

  <div class="status" id="status"></div>
  <div class="error" id="error"></div>
  <div class="cap" id="cap"></div>
</div>

<script>
(() => {
  const OWNER_KEY = "protean-owner";
  function owner() {
    let id = localStorage.getItem(OWNER_KEY);
    if (!id) {
      id = (crypto.randomUUID ? crypto.randomUUID()
            : String(Math.random()).slice(2) + Date.now().toString(36));
      localStorage.setItem(OWNER_KEY, id);
    }
    return id;
  }
  const H = () => ({ "X-Protean-Owner": owner() });

  const statusEl = document.getElementById("status");
  const errorEl  = document.getElementById("error");
  const capEl    = document.getElementById("cap");
  const mineEl   = document.getElementById("mine");
  const newBtn   = document.getElementById("new-game");
  const joinBtn  = document.getElementById("join-link");

  const setStatus = t => statusEl.textContent = t || "";
  const setError  = t => errorEl.textContent  = t || "";

  // -- Enter a lane: fetch the page from the instance under /lane/<token>/ ----
  // Navigation (not fetch) so the browser's origin-relative URLs and the
  // WebSocket both resolve against the instance's path.
  function enterLane(token) {
    location.href = `/lane/${encodeURIComponent(token)}/`;
  }

  function relativeTime(seconds) {
    const s = Math.max(0, Math.round(seconds));
    if (s < 60) return `${s}s ago`;
    if (s < 3600) return `${Math.round(s / 60)}m ago`;
    return `${Math.round(s / 3600)}h ago`;
  }

  // -- Session list ----------------------------------------------------------
  async function refresh() {
    let data;
    try {
      const res = await fetch("/api/sessions", { headers: H(), cache: "no-store" });
      data = await res.json();
    } catch (e) {
      capEl.textContent = "Launcher unreachable.";
      return;
    }
    mineEl.innerHTML = "";
    for (const s of data.mine) {
      const row = document.createElement("div");
      row.className = "row";
      const left = document.createElement("div");
      const name = document.createElement("div");
      name.className = "name";
      name.textContent = s.token;
      const meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = s.live
        ? `live · started ${relativeTime((Date.now() / 1000) - s.started)}`
        : "ended";
      left.appendChild(name); left.appendChild(meta);

      const btn = document.createElement("button");
      if (s.live) {
        btn.textContent = "Rejoin";
        btn.addEventListener("click", () => enterLane(s.token));
      } else {
        btn.textContent = "Ended";
        btn.disabled = true;
      }
      row.appendChild(left); row.appendChild(btn);
      mineEl.appendChild(row);
    }

    // Capacity readout, and disable New Game when the host is full.
    const max = data.max_instances;
    if (max > 0) {
      capEl.textContent = `${data.live} / ${max} game slots in use`;
      if (data.at_capacity) {
        newBtn.disabled = true;
        if (!errorEl.textContent) {
          setError(`All ${max} game slots are in use. Try again once a session ends.`);
        }
      } else {
        newBtn.disabled = false;
      }
    } else {
      capEl.textContent = data.live === 1 ? "1 game running" : `${data.live} games running`;
      newBtn.disabled = false;
    }
  }

  // -- Start a game ----------------------------------------------------------
  newBtn.addEventListener("click", async () => {
    newBtn.disabled = true;
    setError("");
    setStatus("Starting your game…");
    try {
      const res = await fetch("/api/session", { method: "POST", headers: H(), cache: "no-store" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        // Rejection is explicit: the player is told why, not left on a spinner.
        setStatus("");
        setError(data.message || `Could not start a game (HTTP ${res.status}).`);
        newBtn.disabled = false;
        refresh();
        return;
      }
      setStatus("Joining…");
      enterLane(data.token);
    } catch (e) {
      setStatus("");
      setError(`Could not reach the launcher: ${e.message || e}`);
      newBtn.disabled = false;
    }
  });

  // -- Join by pasted link ---------------------------------------------------
  // Accepts a full launcher URL, a /lane/<token>/ path, or a bare token, so
  // whatever a host copies from their address bar works.
  joinBtn.addEventListener("click", () => {
    setError("");
    const raw = prompt("Paste the game link you were given:");
    if (!raw) return;
    const text = raw.trim();
    let token = null;
    const laneMatch = text.match(/\\/lane\\/([A-Za-z0-9_.-]+)/);
    if (laneMatch) token = laneMatch[1];
    else if (/^[A-Za-z0-9_.-]+$/.test(text)) token = text;
    if (!token) {
      setError("That does not look like a game link. Ask the host to copy the full address.");
      return;
    }
    setStatus("Checking that game…");
    fetch(`/api/lane/${encodeURIComponent(token)}`, { cache: "no-store" })
      .then(r => r.json().then(d => ({ ok: r.ok, d })))
      .then(({ ok, d }) => {
        if (!ok || !d.live) {
          setStatus("");
          setError("That game is not running. It may have ended or the link may be wrong.");
          return;
        }
        setStatus("");
        enterLane(token);
      })
      .catch(() => { setStatus(""); setError("Could not check that link."); });
  });

  // A link shared with #lane=<token> enters that game directly.
  const frag = new URLSearchParams(location.hash.slice(1));
  const shared = frag.get("lane");
  if (shared) {
    setStatus("Opening shared game…");
    enterLane(shared);
  } else {
    refresh();
    setInterval(refresh, 5000);
  }
})();
</script>
</body>
</html>
"""
