# A-Game

A voxel/block game built on **Protean-Engine** — a reusable, moddable
client-server game engine. This repo is the game itself: it vendors the engine
as an `engine/` subtree and adds the game's own mods in `mods/`.

The engine runs as **one process** that is either a game server or an asset host
for a remote one:

- **Host mode** — an authoritative Flask server owning the game WebSocket, the
  fixed-timestep tick loop, mod loading, *and* the browser page and its assets.
- **Client mode** — the same process serving only the browser page and console
  relay, for a player who connects to a remote server. Local mods are not run;
  whichever server they join streams its own.

Both modes serve the frontend and static files. Mods live in `mods/` and are
auto-discovered from their `manifest.json` (see `engine/server/mod_loader.py`),
including from inside modpacks.

## Quick start

Install dependencies:

```bash
pip install flask flask-cors flask-sock msgpack
```

**To play** (singleplayer or joining someone else):

```bash
python3 launch_client.py
```

Open the URL it prints. **There is no launcher page: opening the link starts
your game immediately** — your own world, mods and process — and puts you in it.
Everyone who opens the same link gets *their own* game, so sharing the link never
drops anyone into someone else's world.

The only menu is the one inside the game:

- **Singleplayer** — play here, alone in your own game.
- **LAN** — the same game, plus a **join link** you can send to someone on your
  network. It opens a small LAN screen showing the address to hand out (with a
  copy button, and every candidate address if your machine has several) and
  asking for **your player name and password** before you enter. There is no
  server-link field: the page was served by the very game you are joining.
- **Multiplayer** — paste a server link (`ws://host:port/server`, or a game link
  someone shared) on the connect screen. If the connection drops, you are
  returned to the screen you came from with a notice explaining why.

So a friend on your network joins like this: you choose **LAN**, pick a name and
password, and send them the link; they open their own launcher URL (which starts
their own game), choose **Multiplayer**, and paste it — along with their OWN
name and password. Both of you are then in the same world.

**Use a different name from each other.** A name identifies a player's session,
so two people playing under one name cannot both be in it: the second to arrive
is refused, with a message telling them to choose another name. Names are
remembered per browser, so a host who has used the connect screen before sees
their old name pre-filled on the LAN screen — change it if your friend is typing
the same one.

The console running `launch_client.py` is the window into what is happening: it
logs each game starting and each one ending, together with how many games are
active:

```
[instances] started frozen-otter-a3f2 on 127.0.0.1:8001 (pid 41234) — 1 game active (max 4)
[instances] reclaimed frozen-otter-a3f2 (idle) — 0 games active (max 4)
```

`exited` (the game's process ended) and `idle` (nobody touched it for
`--idle-timeout`) are the two ways a game ends. Choosing **Multiplayer** from the
menu leaves the game whose page you were on unvisited, so it is logged as `idle`
later — the game you join is someone else's.

Your launcher is **local-only by default**: it listens on `127.0.0.1`, so only
this machine can open it, and it prints no network address. Games stay bound to
loopback and are only reached through the launcher, so `--lan` exposes the
launcher, not any individual game's port:

```bash
python3 launch_client.py --lan
```

That binds every interface and prints the addresses others can open. Without it,
the in-game **LAN** option explains that there is no link to share and plays the
game locally instead. Whether a port is open is decided at launch, not by the
menu — a running game cannot open one afterwards.

Cap how many games can run at once with `--max-connections N`. Opening the link
when every slot is taken shows an "all game slots are in use" page instead of
waiting. Games nobody touches are reclaimed after 30 minutes (`--idle-timeout`);
reloading a game link after that says the game has ended and points you back at
the launcher URL for a fresh one.

**To host for others** (a dedicated machine, no UI):

```bash
python3 launch_server.py --lan
```

This is locked to host mode and serves **only the game socket** — no browser
page, no assets. It prints one line:

```
  Game server: ws://192.168.1.42:5000/server
```

Players open their own launcher URL (which starts their own game), choose
**Multiplayer**, and paste that link. Press `Esc` in game for the pause menu
(when hosting locally) and return-to-menu.

### Options

`launch_client.py` accepts:

| Flag | Effect |
|---|---|
| `--mode menu` (default) | Run the launcher: opening the link starts your own game. |
| `--mode client` | Asset-only: connect to servers only, Singleplayer hidden. |
| `--mode host` | A single headless game server — same as `launch_server.py`. |
| `--port N` | Listen on exactly this port (fails loudly if taken). |
| `--lan` | Bind all interfaces so others on your network can join, and print the LAN addresses. Off by default — launching is local-only. |
| `--host ADDR` | Bind a specific interface. Default `127.0.0.1` (local-only). Mutually exclusive with `--lan`. |
| `--max-connections N` | Max concurrent games; extra players are refused with a message. Default 0 = unlimited. |
| `--idle-timeout SECONDS` | Reclaim a game nobody touched for this long. Default 1800; 0 disables. |
| `--tunnel` | Expose the page publicly via cloudflared. Requires `--lan` too. |

`launch_server.py` accepts:

| Flag | Effect |
|---|---|
| `--port N` | Listen on exactly this port (fails loudly if taken). |
| `--lan` | Bind all interfaces (the default is loopback-only) and print the LAN address to share. |
| `--host ADDR` | Bind a specific interface (`127.0.0.1` keeps it local-only). |
| `--tunnel` | Expose the server publicly via cloudflared. |

These tables are summarised here for convenience; the canonical reference for
every flag and environment variable is
[engine/docs/cli.md](engine/docs/cli.md).

### Playing over the LAN

The server binds **`127.0.0.1`** by default, so nothing outside this machine can
reach it. Exposing a game server should be a deliberate choice, so listening on
every interface is opt-in:

```bash
python3 launch_server.py --lan
```

That binds `0.0.0.0` and prints the socket address to hand out:

```
Game server: ws://192.168.1.42:5000/server
```

Other players open their own launcher URL, choose **Multiplayer**, and paste
that link — a dedicated server serves the game socket but not the browser page.
If `localhost` works but another machine can't connect, the process is fine —
look at the host's firewall (macOS asks whether to allow incoming connections
for Python) rather than the launcher.

Ports are chosen so the two launchers do not collide by default:

| Launcher | Default |
|---|---|
| `launch_client.py` | Search upward from **8000** |
| `launch_server.py` | Search upward from **5000** |

The search skips a port that is already in use, so both can run on one machine.
Pass `--port` to pin an exact port — that one is used as-is and the process
exits if it is taken, rather than quietly listening somewhere else.

### Disconnects and reconnecting

If a connection dies — or the server rejects it — the player is returned to the
**Single/Multiplayer menu** with a notice showing the close code and reason,
rather than straight to the connect screen. Choosing Multiplayer again reopens
the connect screen with the last server address still filled in (it is saved in
`localStorage` under `serverURL`), so returning through the menu does not lose
where you were. Reconnecting is immediate: a session that
died without a close frame (sleep, network drop, killed tab) does not lock the
player out of their own name.

The server sends WebSocket pings and reaps silent connections, so a dead
connection is detected rather than held forever. Two environment variables tune
it:

| Variable | Default | Meaning |
|---|---|---|
| `PROTEAN_PING_INTERVAL` | `15` | Seconds between pings, for noticing a dead peer |
| `PROTEAN_SOCKET_TIMEOUT` | `45` | Silence after which a connection is dropped |

A name held by a genuinely live session is still refused — the player is told
that name is already in play and to choose another — while only an abandoned
session is taken over.

### Public multiplayer (tunnel)

Both launchers accept a `--tunnel` flag that exposes the server publicly via
cloudflared so remote clients can connect:

```bash
python3 launch_server.py --tunnel
python3 launch_client.py --lan --tunnel
```

`launch_client.py` requires `--lan` alongside `--tunnel`: a tunnel publishes the
lobby to the whole internet, which would otherwise quietly undo the local-only
default. `launch_server.py` binds loopback but its socket is not reachable
without the tunnel, so it takes `--tunnel` on its own.

## Layout

```
engine/           Vendored Protean-Engine (git subtree; reusable, sandbox-free)
  server/         Engine backend: game server, tick loop, mod loader, discovery
    instances.py    Launcher: one game process per player (fork + reap)
    control_plane.py  Launcher: starts a game on GET /, status API, routing
    proxy.py        Launcher: forwards HTTP and the game WebSocket per lane
  client/         Browser page, static assets, console relay
  docs/           Modding API reference (built with MkDocs)
  launch_server.py  Engine host entry point (locked to host, headless)
  launch_client.py  Engine launcher entry point (start a game per player)
mods/             This game's mods, each a folder with manifest.json + code
  connect_pack/     Modpack: in-game menu, LAN screen, connect screen, connect guard
  pause_menu/       In-game Escape menu (singleplayer pause, return to menu)
launch_server.py  Game root host launcher (sets PROTEAN_MODS_DIR=mods)
launch_client.py  Game root launcher (sets PROTEAN_MODS_DIR=mods)
```

## Running a connect-only client

To play entirely on servers without installing gameplay mods locally, disable
the gameplay entries in `mods/` and keep `connect_pack`. See
[modpacks](engine/docs/manifest.md#modpacks) — a modpack's `enabled: false`
switches off everything beneath it in one line.

The `engine/` folder is a subtree of the
[`Protean-Engine`](https://github.com/stanleyzihanfan/Protean-Engine) repo. To
update the engine, `git subtree pull` it from that repo; keeping the game's
mods in `mods/` (outside the engine subtree) means engine updates never touch
them.

## Mods

Each mod is a folder under `mods/` containing a `manifest.json` that declares a
`modID`, an optional `namespace` (defaults to `modID`), a backend `main.py`
(exposes a `register(registry)` function), and an optional `client.js` (eval()ed
on the client). See `engine/server/mod_loader.py` for details.

## Documentation

The modding API reference (`engine/docs/`) is a standalone MkDocs site built
from `engine/mkdocs.yml`. It has its own virtualenv at `.venv-docs/` so its
dependencies don't clash with the game's runtime.

Start the local docs server:

```bash
./.venv-docs/bin/mkdocs serve --config-file engine/mkdocs.yml --docs-dir engine/docs
```

If already in venv:

```bash
mkdocs serve --config-file engine/mkdocs.yml
'''


To build the site once as static files (output to `site/`), run:

```bash
./.venv-docs/bin/mkdocs build --config-file engine/mkdocs.yml --docs-dir engine/docs
```
