"""
Tests for the connect guard's rejection messages (mods/connect_pack/connect_guard) — run:

    .venv/bin/python engine/tests/test_connect_guard_messages.py

The guard is the last thing between a player and a confusing failure, and its
messages are the ONLY thing the player sees when a join is refused: core closes
the socket with whatever `reason` the guard recorded, and the client shows it in
a notice. So the messages are behaviour, not cosmetics, and are tested as such.

Two regressions are pinned here, both from the same bug report ("joining a LAN
lobby is rejected with 'player already online', which also looks like it kicked
the host"):

  - a name that is already in play must be refused with a message that names
    the real cause and the way out, not a bare "Player already online";
  - a wrong password for a name that happens to be online must be reported as a
    wrong password. Checking the online flag first got the password check never
    reached, so a typo was reported as a session collision.
"""
import importlib.util
import os
import sys
import unittest

ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAME_ROOT = os.path.dirname(ENGINE_ROOT)
for path in (ENGINE_ROOT,):
    if path not in sys.path:
        sys.path.insert(0, path)

from server.game_state import GameState  # noqa: E402


def _load_guard():
    """Import the connect_guard mod's backend by path (it is not a package)."""
    path = os.path.join(GAME_ROOT, "mods", "connect_pack", "connect_guard", "main.py")
    spec = importlib.util.spec_from_file_location("connect_guard_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load_guard()


def attempt(gamestate, name, psw):
    """Run one connect attempt through the guard and return its decision.

    Mirrors exactly what server/core.py does: write the request context,
    dispatch, then read the outcome back.
    """
    gamestate.set(["core:connect_request"], {
        "playerName": name, "psw": psw,
        "approved": None, "reason": None, "code": None,
    })
    guard.handle_connect_request(gamestate, None)
    decision = gamestate.get(["core:connect_request"])
    gamestate.set(["core:connect_request"], None)
    return decision


class GuardMessageTests(unittest.TestCase):
    def setUp(self):
        self.gs = GameState()

    def _first_login(self, name="p2", psw=""):
        """Register a player the way a first successful join does."""
        decision = attempt(self.gs, name, psw)
        self.assertTrue(decision["approved"], "first login should be accepted")
        return decision

    def _set_online(self, name, online=True):
        """Publish the flag core would set once the handshake completes."""
        self.gs.set(["core:players", name, "online"], online, True)

    # -- The collision this screen exists to prevent ---------------------------
    def test_a_name_in_play_is_refused_with_an_actionable_message(self):
        self._first_login("p2", "")
        self._set_online("p2")
        decision = attempt(self.gs, "p2", "")

        self.assertFalse(decision["approved"])
        self.assertEqual(decision["code"], 1002)
        reason = decision["reason"]
        # Names the real cause ...
        self.assertIn("already in play", reason)
        self.assertIn("p2", reason)
        # ... and tells the player what to actually do about it.
        self.assertIn("different name", reason)
        # The old message blamed the player's connection rather than the name,
        # which is what made a join refusal look like being kicked.
        self.assertNotIn("Player already online", reason)

    def test_a_different_name_is_accepted_alongside_a_live_session(self):
        """The fix must not be "refuse everyone while anyone is online"."""
        self._first_login("p2", "")
        self._set_online("p2")
        decision = attempt(self.gs, "p3", "")
        self.assertTrue(decision["approved"], "a second, distinct player must be able to join")

    def test_two_names_can_be_online_at_once(self):
        self._first_login("p2", "hostpw")
        self._set_online("p2")
        self._first_login("p3", "guestpw")
        self._set_online("p3")
        self.assertFalse(attempt(self.gs, "p4", "")["approved"] is False)

    # -- Password before the online flag --------------------------------------
    def test_a_wrong_password_is_reported_as_a_wrong_password(self):
        """Not "already online": the player needs to know WHICH thing was wrong."""
        self._first_login("p2", "correct-horse")
        self._set_online("p2")
        decision = attempt(self.gs, "p2", "typo")

        self.assertFalse(decision["approved"])
        self.assertEqual(decision["code"], 1000)
        self.assertIn("password", decision["reason"].lower())
        self.assertNotIn("already in play", decision["reason"])

    def test_the_right_password_on_a_live_name_reports_the_collision(self):
        """The same name is still refused, but for the honest reason."""
        self._first_login("p2", "pw")
        self._set_online("p2")
        decision = attempt(self.gs, "p2", "pw")
        self.assertFalse(decision["approved"])
        self.assertEqual(decision["code"], 1002)
        self.assertIn("already in play", decision["reason"])

    def test_a_wrong_password_offline_is_a_password_error(self):
        self._first_login("p2", "pw")
        self._set_online("p2", False)
        decision = attempt(self.gs, "p2", "nope")
        self.assertFalse(decision["approved"])
        self.assertEqual(decision["code"], 1000)

    # -- The ordinary paths, which must keep working ---------------------------
    def test_a_returning_player_with_the_right_password_is_accepted(self):
        self._first_login("p2", "pw")
        self._set_online("p2", False)
        self.assertTrue(attempt(self.gs, "p2", "pw")["approved"])

    def test_a_blank_password_is_accepted_for_a_brand_new_name(self):
        """Singleplayer's path: no password prompt, so a first login is blank."""
        decision = attempt(self.gs, "Player", "")
        self.assertTrue(decision["approved"])
        self.assertIsNone(decision["reason"])

    def test_the_stored_password_is_created_on_first_login(self):
        self._first_login("p2", "s3cret")
        self.assertEqual(self.gs.get(["core:players", "p2", "password"]), "s3cret")

    # -- What the player actually sees ---------------------------------------
    def test_every_refusal_carries_a_reason_the_client_can_show(self):
        """A refusal without a reason reaches the player as a bare number.

        initialization.js explains a close code with a generic sentence when the
        server sent no reason; it can never say which name collided. So every
        rejection must carry prose.
        """
        self._first_login("p2", "pw")
        self._set_online("p2")
        for name, psw in (("p2", "pw"), ("p2", "wrong")):
            decision = attempt(self.gs, name, psw)
            self.assertFalse(decision["approved"])
            reason = decision["reason"]
            self.assertIsInstance(reason, str)
            self.assertTrue(reason.strip(), f"refusal for {psw!r} carried no reason")
            # Prose, not something the player has to decode.
            self.assertGreater(len(reason), 20, f"reason too terse to act on: {reason!r}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
