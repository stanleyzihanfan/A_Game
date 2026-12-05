"""
Client launcher script.

Serves **one game per player** behind one address. Opening the address starts a
game immediately: a separate forked process with its own world, mods, tick loop
and connections. Two players using the same address are never in the same game
unless they join each other's.

Why one game per player
-----------------------
The game server keeps its world, mods and connections in module-level state, so
a single authoritative process cannot hold two independent games. Rather than
thread that state through the engine, each game gets its own process: isolation
is total by construction and the engine stays as it is.

What runs
---------
    control plane   http://<host>:<port>/          starts a game, then redirects
    game instance   internal loopback port        one player's game
                    http://<host>:<port>/lane/<token>/...   routed to it

There is no launcher page. ``GET /`` allocates a game, waits for it to bind and
redirects to its lane, so the only menu is the in-game one (Singleplayer / LAN /
Multiplayer, from the ``connect_menu`` mod). Nothing is remembered per browser:
a game lives as long as its instance, and the console logs every start and
death with the number of active games. Idle games are reaped;
``--max-connections`` bounds how many can run at once and tells excess players
all slots are in use rather than hanging.

Modes
-----
``--mode menu`` (default) is the above. ``--mode host`` is a single headless
game instance and ``--mode client`` is a page-only asset server that never hosts
— both kept so existing notebooks and links keep working.

Privacy
-------
Launching exposes nothing to the network. The control plane binds loopback, so
only this machine can reach it, and no "reachable on the network" address is
printed. ``--lan`` is the opt-in: it binds every interface and prints the
addresses other machines can open.

This has to be a launch-time decision rather than something the in-game LAN
button can turn on: whether a port is reachable is a property of the socket, and
that is decided before the first request. The same flag gates the join links the
LAN button offers (see ``GET /api/lane/<token>/links``), so a local-only
launcher never hands out an address that cannot connect.

The engine launcher is executed IN-PROCESS (not via os.execv) so this wrapper is
also safe to run from a Jupyter/Colab notebook cell with `%run`. os.execv would
replace the whole interpreter -- i.e. the notebook kernel -- which makes the
launch cell show no output and leaves the session impossible to stop. The same
reasoning is why instances fork rather than exec.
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
from server.instances import InstanceManager
from server.control_plane import ControlPlane, build_app

# Games are allocated from here, above the control plane's port so the two
# ranges do not collide when a page is served at 8000.
DEFAULT_PORT_START = 8000
INSTANCE_PORT_START = 8001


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


def resolve_bind_host(args):
    """Return the interface the launcher should bind.

    Local-only unless explicitly asked otherwise. Loopback is the safe default:
    starting the launcher must never silently open a port to the whole network.
    ``--lan`` is the opt-in, ``--host`` the precise override.

    :param args: Parsed command line
    :return: An address to bind
    """
    if args.lan:
        return "0.0.0.0"
    return args.host or "127.0.0.1"


def _install_escalation_routes():
    """Deprecated shim retained for notebook compatibility.

    The Singleplayer escalation endpoint (``PUT /local_host``) no longer exists:
    a game is started by *allocating an instance*, not by promoting the shared
    launcher process, because promoting it would move every player's page into
    one world. Nothing installs those routes now.
    """
    return None


def serve_launcher(args):
    """Run the multi-player launcher: control plane plus per-player instances.

    :param args: Parsed command line
    :return: Exit code
    """
    manager = InstanceManager(
        host="127.0.0.1",
        port_start=INSTANCE_PORT_START,
        max_instances=args.max_connections,   # 0 means unlimited
        idle_timeout=args.idle_timeout,
    )
    manager.start_reaper()

    # The lobby only listens on the network when asked: local-only is the safe
    # default, so launching never silently opens a port. Game instances stay on
    # loopback and are only reachable through this lobby, so --lan does not
    # expose a game socket directly -- the exposure is one lobby that routes.
    bind_host = resolve_bind_host(args)

    # The control plane needs a concrete port before instances are allocated so
    # the two ranges never overlap.
    port = args.port or core.find_port(DEFAULT_PORT_START, bind_host)
    plane = ControlPlane(manager, host=bind_host, port=port)
    app = build_app(plane)

    from werkzeug.serving import make_server

    plane.http_server = make_server(bind_host, port, plane.wsgi_app(app), threaded=True)
    threading.Thread(target=plane.http_server.serve_forever, daemon=True).start()

    # 127.0.0.1 rather than localhost for the same reason the share links use a
    # literal address: on a host whose /etc/hosts maps localhost to ::1 first,
    # this IPv4-only listener refuses the connection.
    print(f"\nGame available at http://127.0.0.1:{port}")
    if plane.local_only():
        # No network address to advertise, because there is nothing listening on
        # one. Say what to do instead of printing a link that cannot connect.
        print("  Local only (this machine). Other people cannot reach this game.")
        print("  Restart with --lan to let them join from the network.")
    else:
        # The menu's LAN button hands these out, but printing them here saves the
        # host from opening the page just to see them.
        lan_ips = netinfo.candidate_lan_ips()
        if lan_ips:
            for address in lan_ips:
                print(f"  Reachable on the network at http://{address}:{port}")
        else:
            print("  (No network interface detected — LAN links will not work here.)")
    if args.max_connections:
        print(f"  Up to {args.max_connections} games at once; others are told all slots are in use.")
    else:
        print("  Unlimited concurrent games (pass --max-connections N to cap them).")
    print("  Opening the link starts your own game immediately — there is no")
    print("  launcher page. The menu (Singleplayer / LAN / Multiplayer) is inside")
    print("  the game. Games starting and ending are logged here.\n")

    tunnelProc = None
    try:
        if args.tunnel:
            CLOUDFLARED = find_cloudflared()
            if CLOUDFLARED is None:
                raise FileNotFoundError(
                    "Cloudflared Installation not found on machine.\nDid you forget to install cloudflared?")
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
            threading.Event().wait()
    except KeyboardInterrupt:
        print("\nCtrl+C received, shutting down...")
        return 130
    finally:
        print("Stopping all games...")
        manager.stop_all()
        if plane.http_server:
            plane.http_server.shutdown()
        if tunnelProc:
            tunnelProc.terminate()
            tunnelProc.wait()
    return 0


def main(argv=None):
    """Entry point. Returns an exit code."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--tunnel", action="store_true", help="Expose the page via a cloudflared tunnel")
    parser.add_argument("--mode", choices=("menu", "client", "host"), default="menu",
                        help="'menu' (default) runs the launcher: opening the link starts your own game. "
                             "'client' forces a page-only asset host (join others, never host); "
                             "'host' is a single headless game server.")
    parser.add_argument("--port", type=int, default=None,
                        help=f"Listen on exactly this port (fails if taken). Default: search upward "
                             f"from {DEFAULT_PORT_START}.")
    parser.add_argument("--lan", action="store_true",
                        help="Bind 0.0.0.0 so other machines on the network can connect, and print "
                             "this machine's LAN addresses. Off by default: launching is local-only "
                             "and nothing outside this machine can reach it.")
    parser.add_argument("--host", default=None,
                        help="Interface to bind (e.g. 127.0.0.1 to keep it local-only, or a specific "
                             "NIC address). Default 127.0.0.1; --lan binds every interface. "
                             "Mutually exclusive with --lan.")
    parser.add_argument("--max-connections", type=int, default=0, metavar="N",
                        help="Maximum number of games running at once. Extra players are told all "
                             "slots are full instead of waiting. Default 0 = unlimited.")
    parser.add_argument("--idle-timeout", type=int, default=1800, metavar="SECONDS",
                        help="Reclaim a game nobody has touched for this long. Default 1800 (30 min); "
                             "0 disables reclamation.")
    args = parser.parse_args(argv)

    if args.lan and args.host:
        parser.error("--lan and --host are mutually exclusive")
    # A tunnel publishes the lobby to the whole internet, which would quietly
    # undo the local-only default. Exposing a port has to be one deliberate
    # decision, so make --lan part of asking for it.
    if args.tunnel and not args.lan:
        parser.error("--tunnel exposes the launcher publicly; pass --lan too to make that explicit")
    if args.max_connections < 0:
        parser.error("--max-connections must be 0 (unlimited) or greater")
    if args.idle_timeout < 0:
        parser.error("--idle-timeout must be 0 (disabled) or greater")

    try:
        if args.mode == "menu":
            # serve_launcher owns its own teardown (it never touches core, since
            # the launcher process hosts no game of its own).
            return serve_launcher(args)

        # --mode host / --mode client: the original single-server behaviour.
        # Same local-only default as the menu launcher. core.start() defaults its
        # own `host` to 0.0.0.0, so passing this explicitly is what keeps these
        # modes private unless --lan was asked for.
        bind_host = resolve_bind_host(args)
        if args.mode == "host":
            port = core.start(mode="host", port=args.port, host=bind_host, serve_assets=False)
            # 127.0.0.1, not localhost: on hosts where localhost resolves to ::1
            # first, an IPv4-only listener refuses the connection.
            print(f"Game server: ws://127.0.0.1:{port}/server")
        else:
            port = core.start(mode="client", port=args.port, port_start=DEFAULT_PORT_START,
                              host=bind_host, serve_assets=True)
            print(f"Game available at http://localhost:{port}")

        if args.tunnel:
            CLOUDFLARED = find_cloudflared()
            if CLOUDFLARED is None:
                raise FileNotFoundError(
                    "Cloudflared Installation not found on machine.\nDid you forget to install cloudflared?")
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
            threading.Event().wait()

    except KeyboardInterrupt:
        print("\nCtrl+C received, shutting down...")
        return 130
    except ModpackError as e:
        print(f"\n\033[31mMod tree error:\033[0m\n{e}", file=sys.stderr)
        return 2
    except BaseException:
        traceback.print_exc()
        return 1
    finally:
        if args.mode != "menu":
            print("Gracefully shutting down...")
            core.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
