"""
Tests for connection liveness (server/core.py) — run with:

    .venv/bin/python engine/tests/test_connection_liveness.py

Two timeouts with different jobs:

  - a connection that has FINISHED its handshake and then goes silent is
    abandoned, and its name must be freed quickly (SOCKET_LIVENESS_TIMEOUT);
  - a connection still in its handshake is silent by design while the browser
    loads mod scripts and builds its scene, and must not be cut off by that same
    measurement. Getting this wrong is what made a slow join look like a
    dropped connection: the server logged "Dropping timed out connection" and
    the browser reported code 1006.

Importing server.core is safe without side effects: routes are mounted but no
server is started, appraisingly no tick thread exists until start() runs.
"""
import os
import sys
import time
import unittest

ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ENGINE_ROOT not in sys.path:
    sys.path.insert(0, ENGINE_ROOT)

os.environ.setdefault("PROTEAN_MODS_DIR", os.path.join(ENGINE_ROOT, "mods"))

from server import core  # noqa: E402


class FakeSocket:
    """A WebSocket stub: connected until it is closed."""

    def __init__(self, connected=True):
        self.connected = connected
        self.closed_with = None

    def close(self, *args):
        self.closed_with = args
        self.connected = False


def entry(status, quiet_for=0.0, connected=True, watch_started=None):
    """Build an active_connections record that went quiet `quiet_for` seconds ago.

    `watch_started` overrides when the current silent stretch began; by default
    it is when the last message arrived, which is what
    _reap_stale_connections() records on the first quiet tick.
    """
    now = time.time()
    return {
        "socket": FakeSocket(connected),
        "status": status,
        "created_at": now - quiet_for,
        "last_seen": now - quiet_for,
        "quiet_since": now - quiet_for if watch_started is None else watch_started,
    }


class StalenessTests(unittest.TestCase):
    def test_ready_and_silent_past_the_timeout_is_stale(self):
        self.assertTrue(core._is_connection_stale(
            entry("ready", quiet_for=core.SOCKET_LIVENESS_TIMEOUT + 1)))

    def test_ready_and_active_is_not_stale(self):
        self.assertFalse(core._is_connection_stale(entry("ready", quiet_for=1)))

    def test_a_tabbed_away_player_is_not_stale(self):
        """A hidden tab sends nothing but the keepalive; that must be enough.

        The client produces its input from animation frames, and a hidden tab
        runs none, so "no input for a while" stopped being evidence of a dead
        peer. This is the bug report: two players, the window loses focus, both
        sessions dropped.
        """
        for quiet in (60, 120, 240):
            self.assertFalse(
                core._is_connection_stale(entry("ready", quiet_for=quiet)),
                f"a backgrounded player was dropped after {quiet}s of silence")

    def test_a_recent_message_restarts_the_watch(self):
        # Silent for a very long time, but a message just arrived: not stale.
        long_ago = time.time() - core.SOCKET_LIVENESS_TIMEOUT * 10
        record = entry("ready", quiet_for=core.SOCKET_LIVENESS_TIMEOUT * 10,
                       watch_started=long_ago)
        core._note_activity(record)
        self.assertFalse(core._is_connection_stale(record))

    def test_silent_handshake_is_not_stale(self):
        # This is the join in progress: mod scripts streaming, client loading.
        for status in ("pre-connect", "streaming", "modLoad_client"):
            self.assertFalse(
                core._is_connection_stale(
                    entry(status, quiet_for=core.SOCKET_LIVENESS_TIMEOUT + 1)),
                f"{status} was treated as abandoned while the client was loading")

    def test_closed_socket_is_stale_whatever_the_status(self):
        for status in ("pre-connect", "streaming", "modLoad_client", "ready"):
            self.assertTrue(core._is_connection_stale(entry(status, connected=False)),
                            f"{status} with a dead socket was not noticed")

    def test_a_slow_handshake_gets_a_longer_budget_than_a_quiet_session(self):
        """Loading is silent by design, so the reaper may not judge it at all.

        A handshake is bounded by HANDSHAKE_TIMEOUT alone, and that budget must
        be at least as generous as the steady-state one, since a client that is
        downloading and evaluating mod scripts is further from ready than one
        that is merely idle.
        """
        self.assertGreaterEqual(core.HANDSHAKE_TIMEOUT, 120)
        self.assertGreaterEqual(core.HANDSHAKE_TIMEOUT, core.SOCKET_LIVENESS_TIMEOUT)

    def test_the_budget_is_minutes(self):
        # Guards the regression itself: a seconds-long budget dropped players
        # whose windows had merely lost focus.
        self.assertGreaterEqual(core.SOCKET_LIVENESS_TIMEOUT, 120)


class ReapTests(unittest.TestCase):
    """_reap_stale_connections against the real active_connections table."""

    def setUp(self):
        self._saved = dict(core.active_connections)
        core.active_connections.clear()
        self._saved_timeout = core.SOCKET_LIVENESS_TIMEOUT

    def tearDown(self):
        core.active_connections.clear()
        core.active_connections.update(self._saved)
        core.SOCKET_LIVENESS_TIMEOUT = self._saved_timeout

    def test_a_loading_client_keeps_its_name(self):
        # Silence during the handshake is the client loading, and only
        # HANDSHAKE_TIMEOUT bounds it -- never the steady-state silence budget.
        core.active_connections["Player"] = entry(
            "modLoad_client", quiet_for=core.HANDSHAKE_TIMEOUT - 5)
        core._reap_stale_connections()
        self.assertIn("Player", core.active_connections)

    def test_a_stalled_handshake_is_eventually_reaped(self):
        core.active_connections["Player"] = entry(
            "streaming", quiet_for=core.HANDSHAKE_TIMEOUT + 5)
        core._reap_stale_connections()
        self.assertNotIn("Player", core.active_connections)

    def test_a_silent_ready_connection_is_reaped(self):
        core.active_connections["Player"] = entry(
            "ready", quiet_for=core.SOCKET_LIVENESS_TIMEOUT + 5)
        core._reap_stale_connections()
        self.assertNotIn("Player", core.active_connections)

    def test_a_dead_socket_is_reaped_immediately(self):
        core.active_connections["Player"] = entry("modLoad_client", connected=False)
        core._reap_stale_connections()
        self.assertNotIn("Player", core.active_connections)

    def test_reaping_uses_each_connections_own_silent_stretch(self):
        """Two connections, told apart by silence alone.

        The active one keeps being fed messages by its handler thread; the
        abandoned one has been silent since it last spoke. Only the abandoned
        one may be dropped.
        """
        quiet = entry("ready", quiet_for=core.SOCKET_LIVENESS_TIMEOUT + 5)
        active = entry("ready", quiet_for=core.SOCKET_LIVENESS_TIMEOUT + 5)
        core.active_connections["Quiet"] = quiet
        core.active_connections["Active"] = active
        # The live client keeps sending (the handler thread updates the record).
        core._note_activity(active)
        core._reap_stale_connections()
        self.assertNotIn("Quiet", core.active_connections)
        self.assertIn("Active", core.active_connections)

    def test_a_keepalive_keeps_a_backgrounded_player(self):
        """Silence only counts as continuous; a keepalive breaks it."""
        record = entry("ready", quiet_for=core.SOCKET_LIVENESS_TIMEOUT - 10)
        core.active_connections["Player"] = record
        # A tick passes with nothing from the client: the watch opens.
        core._reap_stale_connections()
        self.assertIn("Player", core.active_connections)
        self.assertIsNotNone(record["quiet_since"])
        # The keepalive arrives; the watch closes on the next tick.
        core._note_activity(record)
        self.assertIsNone(record["quiet_since"])
        core._reap_stale_connections()
        self.assertIn("Player", core.active_connections)

    def test_a_liveness_drop_uses_a_retryable_close_code(self):
        record = entry("ready", quiet_for=core.SOCKET_LIVENESS_TIMEOUT + 5)
        core.active_connections["Player"] = record
        core._reap_stale_connections()
        # 1000 (normal closure), not 1001 (going away): the client retries.
        self.assertEqual(record["socket"].closed_with[0], 1000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
