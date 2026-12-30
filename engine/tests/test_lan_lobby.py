"""
Tests for LAN joining through the lobby (server/control_plane.py) — run with:

    .venv/bin/python engine/tests/test_lan_lobby.py

A guest reaches the multiplayer lobby, which starts one game instance for them
and serves that game under ``/lane/<token>/``. The page then talks to its own
game over the origin socket and asks for its own files at the origin root.
Every test here is about that path staying connected to the *guest's* instance
rather than to the lobby (which has no game of its own) or to somebody else's
game.

No game instance is forked: a fake Instance + InstanceManager stands in, so
these run in about a second and assert on what the lobby does with the URL, not
on what a game server would answer.
"""
import io
import os
import sys
import unittest

ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ENGINE_ROOT not in sys.path:
    sys.path.insert(0, ENGINE_ROOT)

from server import control_plane, proxy  # noqa: E402


class FakeInstance:
    """Stand-in for server.instances.Instance -- just enough for routing."""

    def __init__(self, token, port=9000):
        self.token = token
        self.port = port
        self.upstream_requests = []

    def touch(self):
        pass

    def share_links(self, lobby_port, scheme="ws"):
        return [{"label": "127.0.0.1",
                 "url": f"{scheme}://127.0.0.1:{lobby_port}/lane/{self.token}/server"}]


class FakeManager:
    """Instance table + a fake upstream socket that records request heads."""

    def __init__(self, instances):
        self.host = "127.0.0.1"
        self._instances = {i.token: i for i in instances}

    def peek(self, token):
        return self._instances.get(token)

    def get(self, token):
        return self._instances.get(token)

    def count(self):
        return len(self._instances)


def _environ(path, query="", headers=None):
    """Build a minimal WSGI environ for one GET."""
    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "SCRIPT_NAME": "",
        "SERVER_NAME": "127.0.0.1",
        "SERVER_PORT": "8000",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(b""),
        "wsgi.errors": sys.stderr,
        "CONTENT_LENGTH": "",
    }
    for name, value in (headers or {}).items():
        environ["HTTP_" + name.upper().replace("-", "_")] = value
    return environ


class LaneRoutingTests(unittest.TestCase):
    """The lobby's entry point: which process answers a root-absolute URL."""

    def setUp(self):
        self.host = FakeInstance("host-lane")
        self.guest = FakeInstance("guest-lane")
        self.manager = FakeManager([self.host, self.guest])
        # Bound to 0.0.0.0 = launched with --lan, which is the only case where
        # a join link exists at all.
        self.plane = control_plane.ControlPlane(self.manager, host="0.0.0.0", port=8000)
        self.flask_app = control_plane.build_app(self.plane)
        self.tunnelled = []
        # The lane forwarder is the far end of every "adopted" request; record
        # where it was sent instead of opening a socket.
        self.plane._connect_upstream = self._fake_upstream
        # A WebSocket upgrade under werkzeug.serving is served by taking the
        # raw connection over; it is not WSGI-served, and in this harness there
        # is no socket to take.
        self.plane._tunnel_websocket = self._fake_tunnel
        self.wsgi = self.plane.wsgi_app(self.flask_app)

    def _fake_upstream(self, inst):
        return FakeUpstream(inst)

    def _fake_tunnel(self, environ, start_response, inst, head, target):
        """Stand in for the WebSocket tunnel: record instead of opening a socket."""
        self.tunnelled.append((inst and inst.token, target))
        return []

    def call(self, path, headers=None, query=""):
        environ = _environ(path, query, headers)
        seen = {}

        def start_response(status, response_headers, exc_info=None):
            seen["status"] = status
            seen["headers"] = response_headers
            return lambda data: None

        body = b"".join(self.wsgi(environ, start_response))
        return seen.get("status", ""), body, environ

    # -- The lobby's own routes stay its own ---------------------------------
    def test_lobby_api_is_answered_by_the_lobby(self):
        status, body, _ = self.call("/api/health")
        self.assertTrue(status.startswith("200"), status)
        self.assertIn(b'"ok": true', body)

    def test_lane_links_work_from_a_guest_page(self):
        status, body, _ = self.call(
            "/api/lane/guest-lane/links",
            {"Referer": "http://127.0.0.1:8000/lane/guest-lane/"},
        )
        self.assertTrue(status.startswith("200"), status)
        self.assertIn(b"/lane/guest-lane/server", body)

    def test_lane_links_report_a_dead_game_as_json(self):
        status, body, _ = self.call("/api/lane/nobody/links")
        self.assertTrue(status.startswith("404"), status)
        self.assertIn(b'"ok": false', body)

    def test_a_request_with_no_lane_stays_with_the_lobby(self):
        # Only a URL nobody owns ("/") can show this, because every path a page
        # asks for is either the lobby's own or re-derived. What matters is
        # that the URL the lobby routes on is the one it was given.
        status, _body, environ = self.call("/", {"Referer": "http://x/"})
        self.assertEqual(environ["PATH_INFO"], "/")
        self.assertEqual(environ["SCRIPT_NAME"], "")

    # -- Engine assets are shared --------------------------------------------
    def test_engine_scripts_are_not_sent_to_a_game(self):
        self.plane._connect_upstream = lambda inst: self.fail("engine script went to a game")
        for path in ("/client/scripts/main.js", "/client/styles.css", "/favicon.ico"):
            self.call(path, {"Referer": "http://127.0.0.1:8000/lane/guest-lane/"})

    def test_mod_asset_under_a_client_named_folder_is_not_mistaken_for_the_engine(self):
        # "client_screens" is a mod, not the engine's client/ directory.
        self.assertFalse(_serves_engine_asset("client_screens/main.js"))

    # -- Everything else belongs to the page's lane --------------------------
    def test_mod_asset_goes_to_the_page_lane(self):
        self.plane._connect_upstream = self._fake_upstream
        status, _body, _ = self.call(
            "/connect_pack/connect_menu/client_preload.js",
            {"Referer": "http://127.0.0.1:8000/lane/guest-lane/"},
        )
        # The fake upstream answers 200 for anything: what matters is that the
        # guest's game -- not the host's, and not the lobby -- was asked.
        self.assertTrue(status.startswith("200"), status)
        self.assertTrue(self.guest.upstream_requests, "guest instance was not asked")
        self.assertFalse(self.host.upstream_requests, "host instance was asked by mistake")
        self.assertEqual(self.guest.upstream_requests[0][0],
                         "/connect_pack/connect_menu/client_preload.js")

    def test_request_without_a_referer_stays_with_the_lobby(self):
        self.plane._connect_upstream = lambda inst: self.fail("reached a game")
        status, _body, environ = self.call("/mod_status")
        self.assertFalse(environ["PATH_INFO"].startswith("/lane/"))

    def test_referer_naming_a_dead_lane_is_ignored(self):
        self.plane._connect_upstream = lambda inst: self.fail("reached a game")
        status, _body, environ = self.call(
            "/mod_status", {"Referer": "http://127.0.0.1:8000/lane/reaped-1a2b/"})
        self.assertFalse(environ["PATH_INFO"].startswith("/lane/"))


class LanePageTests(unittest.TestCase):
    """The lane's own URLs."""

    def setUp(self):
        self.host = FakeInstance("host-lane")
        self.manager = FakeManager([self.host])
        self.plane = control_plane.ControlPlane(self.manager, host="127.0.0.1", port=8000)
        self.flask_app = control_plane.build_app(self.plane)
        self.plane._connect_upstream = lambda inst: FakeUpstream(inst)
        # No socket to hand over in a unit test (see LaneRoutingTests).
        self.plane._tunnel_websocket = lambda *args: []
        self.wsgi = self.plane.wsgi_app(self.flask_app)

    def call(self, path, query=""):
        seen = {}

        def start_response(status, headers, exc_info=None):
            seen["status"], seen["headers"] = status, headers
            return lambda data: None

        body = b"".join(self.wsgi(_environ(path, query), start_response))
        return seen.get("status", ""), seen.get("headers", {}), body

    def test_lane_without_a_trailing_slash_redirects_to_the_page(self):
        # Relative URLs ("client/styles.css") must resolve inside the lane.
        status, headers, _ = self.call("/lane/host-lane", "x=1")
        self.assertTrue(status.startswith("302"), status)
        self.assertEqual(dict(headers).get("Location"), "/lane/host-lane/?x=1")

    def test_lane_page_is_forwarded_with_its_prefix_removed(self):
        status, _headers, _ = self.call("/lane/host-lane/")
        self.assertTrue(status.startswith("200"), status)
        self.assertEqual(self.host.upstream_requests[0][0], "/")

    def test_dead_lane_page_explains_itself(self):
        status, _headers, body = self.call("/lane/gone-1a2b/")
        self.assertTrue(status.startswith("404"), status)
        self.assertIn(b"no longer running", body)

    def test_unknown_lane_without_a_slash_is_not_redirected(self):
        status, _headers, _ = self.call("/lane/gone-1a2b")
        self.assertTrue(status.startswith("404"), status)


class UpgradeRoutingTests(unittest.TestCase):
    """A game socket is never rewritten just to find out what it is."""

    def setUp(self):
        self.host = FakeInstance("host-lane")
        self.manager = FakeManager([self.host])
        self.plane = control_plane.ControlPlane(self.manager, host="127.0.0.1", port=8000)
        self.wsgi = self.plane.wsgi_app(control_plane.build_app(self.plane))
        self.tunnelled = []
        self.plane._tunnel_websocket = (
            lambda environ, start_response, inst, head, target:
            self.tunnelled.append((inst and inst.token, target)) or [])

    def call(self, path):
        environ = _environ(path, headers={"Upgrade": "websocket",
                                          "Connection": "Upgrade",
                                          "Sec-Websocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="})
        environ["werkzeug.socket"] = None
        self.wsgi(environ, lambda *a, **k: (lambda d: None))
        return environ

    def test_link_with_its_server_suffix_still_reaches_the_game(self):
        # The connect screen used to append "/server" to a link that already had
        # one. A 404 here is the "LAN joining does not work" report; the tunnel
        # has always forwarded it, so keep it that way.
        self.call("/lane/host-lane/server/server")
        self.assertEqual(self.tunnelled, [("host-lane", "/server/server")])

    def test_normal_game_socket_reaches_the_game(self):
        self.call("/lane/host-lane/server")
        self.assertEqual(self.tunnelled, [("host-lane", "/server")])

    def test_upgrade_for_a_dead_lane_is_still_answered(self):
        self.call("/lane/gone-1a2b/server")
        self.assertEqual(self.tunnelled, [(None, "/server")])

    def test_root_game_socket_is_routed_to_its_lane(self):
        environ = _environ("/server", headers={"Upgrade": "websocket",
                                               "Referer": "http://127.0.0.1:8000/lane/host-lane/"})
        self.plane._tunnel_websocket = (
            lambda e, sr, inst, head, target: self.tunnelled.append((inst and inst.token, target, e)) or [])
        self.wsgi(environ, lambda *a, **k: (lambda d: None))
        token, target, seen = self.tunnelled[0]
        self.assertEqual((token, target), ("host-lane", "/server"))
        self.assertEqual(seen["PATH_INFO"], "/lane/host-lane/server")


class EngineAssetFallbackTests(unittest.TestCase):
    """A build whose lobby mounts no static files still serves the page's needs."""

    def setUp(self):
        self.guest = FakeInstance("guest-lane")
        self.plane = control_plane.ControlPlane(FakeManager([self.guest]),
                                                host="127.0.0.1", port=8000)
        self.plane._connect_upstream = lambda inst: FakeUpstream(inst)
        self.wsgi = self.plane.wsgi_app(control_plane.build_app(self.plane))

    def test_engine_script_missing_from_the_lobby_comes_from_the_game(self):
        status_box = {}

        def start_response(status, headers, exc_info=None):
            status_box["status"] = status
            return lambda data: None

        body = b"".join(self.wsgi(
            _environ("/client/styles.css",
                     headers={"Referer": "http://127.0.0.1:8000/lane/guest-lane/"}),
            start_response))
        self.assertTrue(status_box["status"].startswith("200"), status_box["status"])
        self.assertEqual(self.guest.upstream_requests[0][0], "/client/styles.css")


class BasePathTests(unittest.TestCase):
    """proxy.is_base_pathless: does a request name the page it came from?"""

    def test_lane_relative_request_has_no_base(self):
        self.assertTrue(proxy.is_base_pathless(_environ("/mod_status")))
        self.assertTrue(proxy.is_base_pathless(_environ("/server")))

    def test_lane_url_has_a_base(self):
        self.assertFalse(proxy.is_base_pathless(_environ("/lane/abc-123/mod_status")))

    def test_adopted_request_has_a_base(self):
        environ = _environ("/mod_status")
        control_plane._prefix_with_lane(environ, "abc-123")
        self.assertFalse(proxy.is_base_pathless(environ))
        self.assertEqual(environ["PATH_INFO"], "/lane/abc-123/mod_status")
        self.assertEqual(environ["SCRIPT_NAME"], "/lane/abc-123")


class FakeUpstream:
    """A socket-shaped object answering every forwarded request with 200 OK."""

    def __init__(self, inst):
        self.inst = inst
        self.sent = b""
        self.closed = False

    def sendall(self, data):
        self.sent += data
        # The first thing written to an upstream is always its request head.
        if not self.inst.upstream_requests and b"HTTP/1.1\r\n" in data:
            request_line = data.split(b"\r\n", 1)[0].decode("iso-8859-1")
            method, target, _version = request_line.split(" ", 2)
            self.inst.upstream_requests.append((target.split("?", 1)[0], method))

    def recv(self, size):
        if getattr(self, "_answered", False):
            return b""
        self._answered = True
        body = b"ok"
        return (b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)

    def close(self):
        self.closed = True


def _serves_engine_asset(path):
    from client.launcher import serves_engine_asset
    return serves_engine_asset(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
