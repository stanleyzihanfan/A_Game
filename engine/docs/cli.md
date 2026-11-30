# Launcher CLI Reference

The engine has two entry points. Both serve the browser page, mods and static
assets; they differ in who owns the game socket.

| Launcher | Default mode | Default port search |
|---|---|---|
| `launch_server.py` | Locked to **host** (authoritative server + asset host, no menu) | upward from **5000** |
| `launch_client.py` | **menu** — starts as an asset host, the browser menu can promote it to host | upward from **8000** |

Run either with `-h`/`--help` to print the same information from the shell.

## `launch_server.py`

| Flag | Effect |
|---|---|
| `--port N` | Listen on exactly this port. Fails loudly if it is taken instead of silently choosing another. Default: search upward from 5000. |
| `--lan` | Bind all interfaces and print the machine's LAN address. This is already the default bind, so `--lan` mainly serves as an explicit reminder / a self-documenting startup line. |
| `--host ADDR` | Bind to a specific interface (e.g. `127.0.0.1` to keep the server local-only, or a specific NIC address). Mutually exclusive with `--lan`. |
| `--tunnel` | Expose the server publicly through a [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) quick tunnel. Requires `cloudflared` on the machine. |

```bash
python3 launch_server.py                  # LAN-reachable, port 5000+
python3 launch_server.py --port 5000      # pin the port
python3 launch_server.py --tunnel         # public access via cloudflared
python3 launch_server.py --host 127.0.0.1 # local-only
```

### Reaching the server from another machine (LAN)

The server binds **`0.0.0.0`** by default, so it already listens on every
interface. When it starts, the launcher prints the address other players should
use:

```
Server running at http://localhost:5000
  Browser UI:  http://localhost:5000/
  Game socket: ws://localhost:5000/server
  LAN (others connect here): http://192.168.1.42:5000/
```

Other players open the **LAN** URL in their browser, or enter
`http://192.168.1.42:5000` on the client's Multiplayer connect screen. The page
derives the game socket from `location.host`, so there is no second port or URL
to configure — see [the wire protocol](wire_protocol.md).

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
    port_start=5000,    # first port to try when port is None
    host="0.0.0.0",     # bind interface; "127.0.0.1" for local-only
)
```

`core.start(...)` loads the mods, starts the HTTP/WebSocket server, and (in
host mode) starts the tick thread. It blocks only in the sense that the server
runs on background threads — call `core.shutdown()` to stop it.
