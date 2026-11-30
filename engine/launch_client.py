"""
Client launcher script.

Starts the merged server process in either *host* or *client* mode and opens
the browser at it. Optionally creates a public tunnel via cloudflared so remote
players can reach this machine.

Mode resolution
---------------
``launch_client.py`` is the interactive entry point, so it does not decide the
mode itself — the player does, in the browser menu. The process therefore
starts in client mode (asset host) and the bootstrapped ``connect_menu`` mod
asks it to become authoritative when the player picks Singleplayer:

  1. process starts in client mode and serves the menu at http://host:port/
  2. player picks Singleplayer -> the menu PUTs /local_host with a token
     printed at startup
  3. core switches to host mode: mounts the game socket and starts ticking
  4. the browser then connects to ws://<page host>:<same port>/server

Because the game socket lives on the SAME port and app as the assets, there is
no second server to start, no second port to discover, and no cross-origin
WebSocket — this is the payoff of merging the two servers.

The token exists so that a random page open in the player's browser cannot
escalate a client-mode process into an authoritative host (a CSRF-style nudge).
It is printed to the terminal and served to the page at /launch_token for the
menu to use. A dedicated server started by ``launch_server.py`` is unaffected:
it is born in host mode and exposes no escalation endpoint at all.

The engine's ``server``/``client`` packages are resolved from the engine root
(the folder containing this script), so this launcher works both from the
engine repo root and from a game that embeds the engine under an ``engine/``
subfolder.
"""
import argparse, subprocess, threading, traceback, shutil, os, sys, secrets, json

# Make sure the engine root is on sys.path so `import server` resolves whether
# this file is run from the engine repo root or from a game that embeds the
# engine under an `engine/` subfolder.
_ENGINE_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

from server import core
from server.discovery import ModpackError

# The client searches from 8000 by default so it does not collide with a
# dedicated server, which starts at 5000 (core.find_port's default). The port
# search would resolve a clash anyway; starting apart just keeps the two from
# stepping on each other's first choice in the common case.
DEFAULT_PORT_START = 8000

# High-entropy token guarding the Singleplayer escalation endpoint. Generated
# per process; a dedicated server never uses it.
_LAUNCH_TOKEN = secrets.token_urlsafe(16)


# -- Cloudflared discovery -------------------------------------------------------
def find_cloudflared():
    candidates = [
        "/usr/local/bin/cloudflared",
        "/usr/bin/cloudflared",
        "/tools/node/lib/node_modules/cloudflared/bin/cloudflared",
        shutil.which("cloudflared"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _install_escalation_routes():
    """Add the Singleplayer escalation endpoints to the merged Flask app.

    Only the interactive menu launcher installs these. A dedicated server never
    does, and a forced-client launcher never does, so in both cases the menu
    simply has no way to promote this process — Singleplayer stays unavailable,
    which is the correct behaviour.

    Flask raises on a duplicate endpoint name, so the presence check makes the
    call idempotent under notebook re-runs.
    """
    from flask import request, Response
    app = core.app
    if "local_host" in app.view_functions:
        return

    @app.route("/local_host", methods=["PUT", "POST"])
    def local_host():
        supplied = request.headers.get("X-Protean-Launch-Token", "")
        if not supplied or not secrets.compare_digest(supplied, _LAUNCH_TOKEN):
            return Response(json.dumps({"ok": False, "error": "bad launch token"}),
                            403, mimetype="application/json")
        if core.server_mode == "host":
            return Response(json.dumps({"ok": True, "already": True}), mimetype="application/json")
        core.switch_to_host()
        print(f"Singleplayer requested -> this process is now authoritative on port {core.local_port}")
        return Response(json.dumps({"ok": True, "already": False, "port": core.local_port}),
                        mimetype="application/json")

    @app.route("/launch_token")
    def launch_token():
        # Not a secret from the local player — it only stops *foreign* pages
        # from asking this process to become a game server.
        return Response(json.dumps({"token": _LAUNCH_TOKEN}), mimetype="application/json")


def main(argv=None):
    """Entry point. Returns an exit code."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--tunnel", action="store_true", help="Expose the page via a cloudflared tunnel")
    parser.add_argument("--mode", choices=("menu", "client", "host"), default="menu",
                        help="'menu' (default) starts as an asset host and lets the browser menu choose "
                             "singleplayer vs multiplayer; 'client' forces asset-only (multiplayer only, "
                             "no Singleplayer option); 'host' is equivalent to launch_server.py")
    parser.add_argument("--port", type=int, default=None,
                        help="Listen on exactly this port (fails if taken). Default: search upward from 8000.")
    args = parser.parse_args(argv)

    tunnelProc = None
    try:
        if args.mode == "host":
            # Equivalent to launch_server.py: born authoritative, no menu needed.
            port = core.start(mode="host", port=args.port, port_start=DEFAULT_PORT_START)
        else:
            # Born as an asset host; the menu may escalate to host on request.
            port = core.start(mode="client", port=args.port, port_start=DEFAULT_PORT_START)
            core.local_port = port
            if args.mode == "menu":
                _install_escalation_routes()
                print(f"\nLaunch token (for the in-page menu): {_LAUNCH_TOKEN}")
                print("  Singleplayer available: the menu can promote this process to host.")
            else:
                print("  Forced client mode: Singleplayer is unavailable.")

        if args.tunnel:
            CLOUDFLARED = find_cloudflared()
            if CLOUDFLARED is None:
                raise FileNotFoundError("Cloudflared Installation not found on machine.\nDid you forget to install cloudflared?")
            tunnelProc = subprocess.Popen(
                [CLOUDFLARED, "tunnel", "--url", f"http://localhost:{port}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            print("Starting tunnel, waiting for URL...")
            for line in tunnelProc.stdout:  # type: ignore
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    print(text)
        else:
            print(f"Game available at http://localhost:{port}")
            threading.Event().wait()

    except KeyboardInterrupt:
        print("\nCtrl+C received, shutting down...")
        return 130
    except ModpackError as e:
        # In host mode an unusable mods tree is fatal, and it is a config
        # mistake rather than a crash — show the actionable message plainly.
        # (In client mode core.start() already degrades to serving assets and
        # reports the problem through /mod_status, so this only fires for host.)
        print(f"\n\033[31mMod tree error:\033[0m\n{e}", file=sys.stderr)
        return 2
    except BaseException:
        traceback.print_exc()
        return 1
    finally:
        print("Gracefully shutting down...")
        core.shutdown()
        if tunnelProc:
            tunnelProc.terminate()
            tunnelProc.wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
