# Launcher CLI Reference

The engine has two entry points. `launch_client.py` serves the browser page,
mods and static assets; `launch_server.py` is a headless host that serves the
game socket only. They differ in who owns the game socket.

| Launcher | Default mode | Serves browser page | Default port search |
|---|---|---|---|
| `launch_server.py` | Locked to **host** (authoritative server, headless) | **no** — game socket only | upward from **5000** |
| `launch_client.py` | **menu** — one instance per player, chosen in the browser | yes | upward from **8000** |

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

| Flag | Effect |
|---|---|
| `--mode menu` (default) | Start as an asset host. The browser menu offers Singleplayer (promotes this process to host) or Multiplayer. |
| `--mode client` | Asset-only: connect to remote servers only; Singleplayer is hidden. |
| `--mode host` | Equivalent to `launch_server.py` — authoritative from the start. |
| `--port N` | Listen on exactly this port. Fails loudly if it is taken. Default: search upward from 8000. |
| `--tunnel` | Expose the page publicly via cloudflared. |

Note that `launch_client.py` has **no** `--host`/`--lan` flag: it exists for the
player who runs it on their own machine and connects out. Use
`launch_server.py` when you want a box that others join.

## Environment variables

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROTEAN_MODS_DIR` | `mods/` next to the launcher | both | Mods directory to discover. A game's root wrapper sets this to the game's own `mods/`. |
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
