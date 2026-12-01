# Launcher CLI Reference

The engine has two entry points. `launch_client.py` serves the browser page,
mods and static assets; `launch_server.py` is a headless host that serves the
game socket only. They differ in who owns the game socket.

| Launcher | Default mode | Serves browser page | Default bind | Default port search |
|---|---|---|---|---|
| `launch_server.py` | Locked to **host** (authoritative server, headless) | **no** — game socket only | `127.0.0.1`; `--lan` to expose | upward from **5000** |
| `launch_client.py` | **menu** — one instance per player, chosen in the browser | yes | `0.0.0.0` (needed for LAN links) | upward from **8000** |

Run either with `-h`/`--help` to print the same information from the shell.

## `launch_server.py`

| Flag | Effect |
|---|---|
| `--port N` | Listen on exactly this port. Fails loudly if it is taken instead of silently choosing another. Default: search upward from 5000. |
| `--lan` | Bind `0.0.0.0` so other machines on the network can connect, and print this machine's LAN address. **Off by default** — the server is local-only unless you ask for it. |
| `--host ADDR` | Bind to a specific interface (e.g. `127.0.0.1` to keep the server local-only, or a specific NIC address). Mutually exclusive with `--lan`. |
| `--tunnel` | Expose the server publicly through a [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) quick tunnel. Requires `cloudflared` on the machine. |

```bash
python3 launch_server.py                  # local-only, port 5000+
python3 launch_server.py --lan            # reachable from the LAN
python3 launch_server.py --port 5000      # pin the port
python3 launch_server.py --tunnel         # public access via cloudflared
python3 launch_server.py --host 0.0.0.0   # same as --lan, spelled differently
```

### Headless: the game socket is the whole product

`launch_server.py` mounts **only** the game WebSocket. There is no frontend
page, no static files, no mod preloads, no `/clientlog` relay and no
`/mod_status` — all of those are local UI, and the launcher environment is not
the player's. `GET /` answers with a plain-text note saying this is a game
socket, so a mistyped URL is distinguishable from a dead server.

The launcher's only job is to print the link to share:

```
  Game server: ws://192.168.1.42:5000/server
```

Players **run their own `launch_client.py`**, choose Multiplayer, and paste that
link.

### Reaching the server from another machine (LAN)

The server binds **`127.0.0.1`** by default, so nothing outside this machine can
reach it. Starting a game server should not silently open a port to the whole
network, so listening on every interface is an explicit choice:

```bash
python3 launch_server.py --lan
```

That binds `0.0.0.0` and prints the address other players should use:

```
Game server: ws://192.168.1.42:5000/server
```

Other players enter that link on their own client's **Multiplayer** connect
screen. The page derives the game socket from the link they give it, so there is
no second port or URL to configure — see [the wire protocol](wire_protocol.md).
A dedicated server serves the game socket only; it does not serve the browser
page, so joiners run `launch_client.py` themselves.

If other machines cannot reach it while `localhost` works, the bind is fine and
something outside the process is blocking the traffic: the host firewall (macOS
will prompt to allow incoming connections for Python), a guest/VLAN network that
disallows peer traffic, or a container whose ports are not published.

## `launch_client.py`

The interactive launcher. It serves a **lobby**, and every player who opens it
gets **their own game**: a separate process with its own world, mods and
connections. Two people using the same link are never in each other's world
unless they deliberately join one.

| Flag | Effect |
|---|---|
| `--mode menu` (default) | Run the launcher: one game per player, chosen in the browser. |
| `--mode client` | Asset-only: serve the page, join remote servers, never host. |
| `--mode host` | A single headless game server — same as `launch_server.py`. |
| `--port N` | Listen on exactly this port. Fails loudly if it is taken. Default: search upward from 8000. |
| `--host ADDR` | Interface to bind. Default `0.0.0.0` — the launcher must be reachable on the network for its **LAN** option to produce working links. `127.0.0.1` makes it local-only, and LAN links will then not connect. |
| `--max-connections N` | Maximum concurrent games. Extra players get a clear "all slots are in use" message instead of waiting. Default `0` = unlimited. |
| `--idle-timeout SECONDS` | Reclaim a game nobody has touched for this long. Default `1800`; `0` disables. |
| `--tunnel` | Expose the launcher publicly via cloudflared. |

There is no `--lan` flag on `launch_client.py`: exposing a game to the network
is the menu's **LAN** option, not a launch-time switch. `launch_server.py` has
no menu, so it keeps `--lan`.

### The three menu options

The in-game menu is where a player decides who else is in their world:

| Option | Starts | Link |
|---|---|---|
| **Singleplayer** | Your own game, played alone | none |
| **LAN** | The *same* game Singleplayer would start, then shows a join link | `ws://<lan-ip>:<port>/lane/<token>/server` |
| **Multiplayer** | Nothing — you join someone else's server | you paste theirs |

**LAN** is Singleplayer plus a share panel: it starts you in your game exactly as
Singleplayer does, and displays the address another player can join with, plus a
copy button. On a machine with several network interfaces it offers every
candidate address, because only you know which one your friend can reach. It
resolves the link's host names against the lobby (see `GET
/api/lane/<token>/links`), so a changed DHCP lease never yields a stale link.

The guest opens **their own** `launch_client.py`, chooses **Multiplayer**, and
pastes the link as the server URL.

Games themselves stay bound to loopback: a guest never reaches a game port
directly, only the lobby's `/lane/` route, which proxies through. What becomes
reachable to the network is the lobby, not any single game.


### How a game is started and reached

```
http://<host>:<port>/                     the lobby: start, join, resume
http://<host>:<port>/lane/<token>/        one player's game (page + scripts)
ws://<host>:<port>/lane/<token>/server    that game's socket
```

The lobby ("New Game") forks a game process on a loopback port and hands the
browser its `#lane=<token>` link. The token travels in the URL fragment, which
browsers never send to a server, so it only ever reaches the launcher's own
lobby page.

A link is shareable: sending someone `http://<host>:<port>/#lane=<token>` lets
them join that specific game. Session tokens are memorable two-word names
(`frozen-otter-a3f2`).

### Limits and reclamation

`--max-connections` bounds how many games run at once; each is a real process
(~60 MiB), so this is the memory knob. When the limit is reached, the lobby
answers `HTTP 429` and shows *"All N game slots are in use"* rather than
leaving a player on a spinner, and a link to a game that has ended gets a
"that game has ended" page rather than a dead socket.

Idle games (no page, script or socket traffic for `--idle-timeout`) are killed
and their ports freed. Reopening the link starts a *fresh* world: the previous
world is not saved.


## Environment variables

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROTEAN_MODS_DIR` | `mods/` next to the launcher | both | Mods directory to discover. A game's root wrapper sets this to the game's own `mods/`. |
| `PROTEAN_URL_BASE` | *(unset)* | client | URL prefix the page is served under. The launcher sets this per game (`/lane/<token>`) so the page's own socket and asset URLs resolve against its game rather than the lobby. |
| `PROTEAN_PING_INTERVAL` | `15` | server | Seconds between WebSocket pings, for noticing a dead peer. |
| `PROTEAN_SOCKET_TIMEOUT` | `45` | server | Seconds of silence after which a connection is dropped. |

## Python API

The launchers are thin wrappers around one function in `server/core.py`:

```python
from server import core

port = core.start(
    mode="host",        # "host" or "client"
    port=None,          # exact port, or None to search upward from port_start
    port_start=5000,    # first port to try when port is None (probed on `host`)
    host="127.0.0.1",   # bind interface; "0.0.0.0" for the whole network
)
```

`core.start(...)` loads the mods, starts the HTTP/WebSocket server, and (in
host mode) starts the tick thread. It blocks only in the sense that the server
runs on background threads — call `core.shutdown()` to stop it.

`find_port(start, host)` probes the same address the server will bind, so a
port held on loopback only is detected rather than skipped.
