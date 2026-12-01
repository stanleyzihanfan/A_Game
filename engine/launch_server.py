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
import argparse, subprocess, threading, traceback, shutil, os, sys, re

# Make sure the engine root is on sys.path so `import server` resolves whether
# this file is run from the engine repo root or from a game that embeds the
# engine under an `engine/` subfolder.
_ENGINE_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

from server import core
from server import netinfo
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

    Delegates to server.netinfo, which the interactive launcher also uses, so
    both launchers always agree about which interface is the LAN one.
    """
    return netinfo.find_lan_ip()


def _print_link(link):
    """Print the one link a dedicated server exists to hand out.

    Deliberately the only output besides the server's own log lines: this host
    serves no browser page, so the game-socket link IS the deliverable. Players
    paste it into their own client's Multiplayer screen.

    :param link: The ws:// or wss:// game-socket URL
    """
    print()
    print(f"  Game server: {link}")
    print()
    print("  Share that link. Players run launch_client.py, choose Multiplayer,")
    print("  and paste it. This host serves no browser page.")
    print()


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
        # demoted to a client-only asset host. serve_assets=False makes it
        # headless: the game socket is the whole product, so no browser page,
        # static files, mod preloads, console relay or /mod_status are mounted.
        port = core.start(mode="host", port=args.port, host=host, serve_assets=False)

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
            # cloudflared's quick-tunnel banner prints the public URL. Surface it
            # as the game socket link and keep the raw banner quiet, so the one
            # line a host has to copy is unambiguous.
            for line in tunnelProc.stdout:  # type: ignore
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                match = re.search(r"https://[-\w.]+\.trycloudflare\.com", text)
                if match:
                    _print_link(f"wss://{match.group(0)[len('https://'):]}/server")
                else:
                    print(text)
        else:
            # One link, and nothing about a browser UI: a dedicated server serves
            # the game socket only. Players run launch_client.py and paste this.
            #
            # 127.0.0.1 rather than localhost on the loopback case: a host whose
            # localhost resolves to ::1 first would hand out a link this
            # IPv4-only listener refuses.
            address = "127.0.0.1" if host == "127.0.0.1" else (find_lan_ip() or "127.0.0.1")
            _print_link(f"ws://{address}:{port}/server")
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
