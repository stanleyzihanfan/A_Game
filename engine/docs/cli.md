# Launcher CLI Reference

The engine has two entry points. `launch_client.py` serves the browser page,
mods and static assets; `launch_server.py` is a headless host that serves the
game socket only. They differ in who owns the game socket.

| Launcher | Default mode | Serves browser page | Default bind | Default port search |
|---|---|---|---|---|
| `launch_server.py` | Locked to **host** (authoritative server, headless) | **no** — game socket only | `127.0.0.1`; `--lan` to expose | upward from **5000** |
| `launch_client.py` | **menu** — opening the link starts one game instance per player | yes | `127.0.0.1`; `--lan` to expose | upward from **8000** |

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

Players open **their own launcher URL** (which starts their own game), choose
Multiplayer, and paste that link.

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

The interactive launcher. **There is no launcher page:** opening the URL starts
a game immediately — a separate process with its own world, mods and
connections — and redirects the browser into it. Two people using the same URL
are never in each other's world unless they deliberately join one.

The only menu is the one inside the game, owned by the `connect_menu` mod.

| Flag | Effect |
|---|---|
| `--mode menu` (default) | Run the launcher: opening the URL starts your own game. |
| `--mode client` | Asset-only: serve the page, join remote servers, never host. |
| `--mode host` | A single headless game server — same as `launch_server.py`. |
| `--port N` | Listen on exactly this port. Fails loudly if it is taken. Default: search upward from 8000. |
| `--lan` | Bind `0.0.0.0` so other machines on the network can connect, and print this machine's LAN addresses. **Off by default** — launching is local-only unless you ask for it. |
| `--host ADDR` | Bind to a specific interface (e.g. `127.0.0.1` to keep it local-only, or a specific NIC address). Default `127.0.0.1`. Mutually exclusive with `--lan`. |
| `--max-connections N` | Maximum concurrent games. Extra players get a clear "all slots are in use" message instead of waiting. Default `0` = unlimited. |
| `--idle-timeout SECONDS` | Reclaim a game nobody has touched for this long. Default `1800`; `0` disables. |
| `--tunnel` | Expose the launcher publicly via cloudflared. Requires `--lan` as well, since a tunnel publishes the lobby to the internet. |

```bash
python3 launch_client.py                 # local-only, port 8000+
python3 launch_client.py --lan           # others on your network can join
python3 launch_client.py --port 8000     # pin the port
python3 launch_client.py --lan --tunnel  # public access via cloudflared
```

### Local-only by default

Launching exposes nothing to the network. The lobby binds **`127.0.0.1`**, so
only this machine can open the link, and the console prints no "reachable on the
network" address — just a hint:

```
Game available at http://127.0.0.1:8000
  Local only (this machine). Other people cannot reach this game.
  Restart with --lan to let them join from the network.
```

With `--lan` the lobby binds `0.0.0.0` and the addresses are printed for you:

```
Game available at http://127.0.0.1:8000
  Reachable on the network at http://192.168.1.42:8000
```

Opening a start-up should never silently open a port, so listening on every
interface is an explicit choice. This is a launch-time decision rather than
something the in-game **LAN** button can toggle, because whether a port is
reachable is a property of the socket, fixed before the first request.

`--lan` also gates the join links the **LAN** button offers: a local-only
launcher has none to give, so the panel says so and falls back to playing
locally (see below).

![What each menu button does, with and without --lan](lan_flag_matrix.svg)

### The three menu options

The in-game menu is the only menu, and it is where a player decides who else is
in their world (opening the launcher URL has already started the game whose page
shows it):

| Option | Starts | Link |
|---|---|---|
| **Singleplayer** | Nothing new — you play the game you are already in, alone | none |
| **LAN** | Nothing new — the *same* game, plus a join link to share | `ws://<lan-ip>:<port>/lane/<token>/server` — only with `--lan` |
| **Multiplayer** | Nothing — you join someone else's server | you paste theirs |

**LAN** is Singleplayer plus a share panel: it plays your game exactly as
Singleplayer does, and displays the address another player can join with, plus a
copy button. On a machine with several network interfaces it offers every
candidate address, because only you know which one your friend can reach. It
resolves the link's host names against the launcher (see `GET
/api/lane/<token>/links`), so a changed DHCP lease never yields a stale link.

On a **local-only** launcher (the default, no `--lan`) that endpoint answers with
`"links": []` and `local_only: true`, and the panel explains the situation
instead of showing a link nobody could open:

> This launcher is local-only, so no one else can reach it. Restart it with
> `--lan` to hand out a join link.

LAN then behaves as Singleplayer, with **Play** as its only button. It does not
repurpose `--lan` as a second switch for the button: the port is already closed
when the game is running, so no click can open it.

The guest opens **their own** launcher URL, chooses **Multiplayer**, and pastes
the link as the server URL.

Games themselves stay bound to loopback: a guest never reaches a game port
directly, only the lobby's `/lane/` route, which proxies through. With `--lan`
what becomes reachable to the network is the lobby, not any single game.


### How a game is started and reached

```
http://<host>:<port>/                     starts a game, then redirects into it
GET /api/health                           the launcher's own liveness
GET /api/lane/<token>                     is that game still running?
GET /api/lane/<token>/links               addresses to share for that game (LAN; empty when local-only)
http://<host>:<port>/lane/<token>/        one player's game (page + scripts)
ws://<host>:<port>/lane/<token>/server    that game's socket
```

`GET /` is the whole launcher: it forks a game process on a loopback port, waits
until that port accepts connections, and then answers `302` to
`/lane/<token>/`. Waiting matters — forking returns before the child has loaded
its mods and bound its server, so an immediate redirect would show the player a
connection error for a game that is seconds away from working. If the game is
still not up after 15 seconds, the player gets a "game is still starting, reload"
page (`503`) instead of a broken redirect.

Nothing is remembered per browser: there is no session list, no `New Game`
button and no owner cookie, so the same URL in two tabs is two separate worlds.
A reload of `/` therefore forks a fresh game, while a reload of
`/lane/<token>/` returns to the same one. Game tokens are memorable two-word
names (`frozen-otter-a3f2`). A link to a game that has since ended answers
`404 "That game has ended"` and tells the player to go back to the launcher URL
for a fresh one.

### What a lane's page asks for at the origin root

A lane's page is served at `/lane/<token>/`, but the browser asks for whatever
URL the page's own scripts build. Some of those start at the origin root, and
the lobby is what sees them:

| Request | Answered by |
|---|---|
| `/client/...` (engine scripts, styles, preloads) | the lobby, from its own install — identical for every page |
| `/api/...`, `/lane/...` | the lobby: its API and every lane's page |
| anything else (`/mod_status`, `/<modpack>/<mod>/texture.png`) | the game the request came from — the lane named in its `Referer` |
| anything else with no `Referer` (a probe, curl) | the lobby itself |

The third row is what makes a guest's page load **its own** game rather than the
lobby's copy of everything: the mod report on screen, and every mod script and
texture, come from the process the player actually connected to. A request
without a `Referer` has no page behind it, so it is answered as the lobby's root.

Because the page lives under a prefix, the URLs it builds from that prefix work
as written: `/lane/<token>/client/...`, `/lane/<token>/mod_status`. The lobby
strips the prefix before forwarding, exactly as Werkzeug would.

### What the console shows

Because there is no page listing games, the launcher's console is the view of
what is running. It logs every game starting and every one ending, with the
number of games active:

```
[instances] started frozen-otter-a3f2 on 127.0.0.1:8001 (pid 41234) — 1 game active (max 4)
[instances] reclaimed frozen-otter-a3f2 (exited) — 0 games active (max 4)
[instances] reclaimed quiet-cedar-b71c (idle) — 1 game active (max 4)
```

`exited` means the game's process ended; `idle` means nobody touched it for
`--idle-timeout`. Note that choosing **Multiplayer** from the menu leaves the
game whose page you were on unvisited, so it is reclaimed as `idle` later — the
game you join is someone else's.

### Limits and reclamation

`--max-connections` bounds how many games run at once; each is a real process
(~60 MiB), so this is the memory knob. When the limit is reached, opening the
launcher URL answers `HTTP 429` with an *"All game slots are in use"* page rather
than leaving a player waiting, and a link to a game that has ended gets a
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
