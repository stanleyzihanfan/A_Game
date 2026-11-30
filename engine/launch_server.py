"""
Server launcher script.

Starts the game as a *dedicated host*: authoritative game server and asset host
in one process, with no browser UI of its own. This is the entry point for a
machine that runs the game for other players — a server box, a container, a
Colab session — and it is locked into host mode by design.

It also serves the browser page, because the servers are merged: a player who
opens http://<this-machine>:<port>/ can pick Multiplayer and connect straight
back to this same host. That page's menu hides Singleplayer, since the process
is already the server.

Optionally creates a public tunnel via cloudflared so remote clients can
connect.

The engine's ``server`` package is resolved from the engine root (the folder
containing this script), so this launcher works both from the engine repo root
and from a game that embeds the engine under an ``engine/`` subfolder.
"""
import argparse, socket, subprocess, threading, traceback, shutil, os, sys

# Make sure the engine root is on sys.path so `import server` resolves whether
# this file is run from the engine repo root or from a game that embeds the
# engine under an `engine/` subfolder.
_ENGINE_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

from server import core
from server.discovery import ModpackError

# -- Cloudflared discovery -------------------------------------------------------
def find_cloudflared():
    """Search for cloudflared in common locations; returns its path or None."""
    candidates = [
        "/usr/local/bin/cloudflared",           # Local Linux install
        "/usr/bin/cloudflared",                 # System-wide Linux install
        "/tools/node/lib/node_modules/cloudflared/bin/cloudflared",  # Colab
        shutil.which("cloudflared"),            # In PATH
    ]

    for path in candidates:
        if path and os.path.isfile(path):
            return path

    return None


def find_lan_ip():
    """Best-effort guess at this machine's LAN address; returns None if unknown.

    Opens a UDP socket toward a non-routable address: no packet is sent, but the
    OS picks the interface it *would* use, which exposes the LAN IP.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def main(argv=None):
    """Entry point. Returns an exit code."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--tunnel", action="store_true", help="Expose via cloudflared tunnel")
    parser.add_argument("--port", type=int, default=None,
                        help="Listen on exactly this port (fails if taken). Default: search upward from 5000.")
    parser.add_argument("--host", default=None,
                        help="Interface to bind. Default: 127.0.0.1 (loopback only, reachable from "
                             "this machine alone). Use --lan to expose it to the network.")
    parser.add_argument("--lan", action="store_true",
                        help="Bind 0.0.0.0 so other machines on the network can connect, and print "
                             "this machine's LAN address. Off by default: the server is local-only "
                             "unless you ask for it.")
    args = parser.parse_args(argv)

    if args.lan and args.host:
        parser.error("--lan and --host are mutually exclusive")
    # Local-only unless explicitly asked otherwise. Loopback is the safe
    # default: starting a game server should never silently open a port to the
    # whole network. --lan is the opt-in, --host is the precise override.
    host = "0.0.0.0" if args.lan else (args.host or "127.0.0.1")

    tunnelProc = None
    try:
        # Locked to host mode: a dedicated server has no menu and must never be
        # demoted to a client-only asset host.
        port = core.start(mode="host", port=args.port, host=host)

        # -- Tunnel (optional) -----------------------------------------------------
        # Only started when --tunnel is passed (e.g. for public multiplayer).
        if args.tunnel:
            CLOUDFLARED = find_cloudflared()
            if CLOUDFLARED is None:
                raise FileNotFoundError("Cloudflared Installation not found on machine.\nDid you forget to install cloudflared?")
            tunnelProc = subprocess.Popen(
                [CLOUDFLARED, "tunnel", "--url", f"http://localhost:{port}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,  # merge stderr into stdout so one loop sees everything
            )
            print("Starting tunnel, waiting for URL...")
            for line in tunnelProc.stdout:  # type: ignore
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    print(text)
        else:
            public_host = "localhost" if host == "127.0.0.1" else find_lan_ip()
            print(f"Server running at http://localhost:{port}")
            print(f"  Browser UI:  http://localhost:{port}/")
            print(f"  Game socket: ws://localhost:{port}/server")
            if public_host and public_host != "localhost":
                print(f"  LAN (others connect here): http://{public_host}:{port}/")
            # Block forever so the server stays alive
            threading.Event().wait()

    # Cleanly catch KeyboardInterrupt (user stopping server)
    except KeyboardInterrupt:
        print("\nCtrl+C received, shutting down...")
        return 130
    except ModpackError as e:
        # A malformed mods tree (e.g. duplicate modID) is a configuration
        # mistake, not a crash. Print the actionable message rather than a
        # traceback that buries it.
        print(f"\n\033[31mMod tree error:\033[0m\n{e}", file=sys.stderr)
        return 2
    except BaseException:
        traceback.print_exc()
        return 1
    finally:
        print("Gracefully shutting down backend server...")
        core.shutdown()
        if tunnelProc:
            tunnelProc.terminate()
            tunnelProc.wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
