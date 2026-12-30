# Wire Protocol

This describes the messages sent over the game WebSocket (`/server`). All
messages are [msgpack](https://msgpack.org) encoded as objects of the form:

```js
{ "op": "...", "params": [...] }
```

- `op` is the operation name (always explicitly qualified, e.g. `"core:..."`).
- `params` is the payload — typically an array. For sync messages the payload is
  a single object: `{"op": "core:sync_with_client", "data": {...}}`.

The server helpers `encode`/`decode` wrap the msgpack library
(`server/core.py`). The client uses `msgpack-lite` (`encode`/`msgpack.decode`).

## Endpoints

The game server and the client asset server are **one process on one port**, so
everything below is same-origin. A single process exposes:

| Path | Kind | Purpose |
|---|---|---|
| `/` | HTTP | The browser page, with mod preload scripts injected |
| `/<path:filename>` | HTTP | Engine files, then the mods directory (binary-safe: PNGs, GLBs, audio are served byte-for-byte) |
| `/mods/bundles` | HTTP | JSON `modID -> mod folder` map, used by `pAssetURL()` to build mod asset URLs |
| `/server` | WebSocket | The game protocol (this document). **Host mode only** |
| `/clientlog` | WebSocket | Browser console relay to the launching terminal |
| `/mod_status` | HTTP | JSON mod load report (`errors`, `warnings`, `loaded`, `mode`) so the browser can display startup failures |

There is no `/launch_token` or `/local_host`: Singleplayer used to promote the
shared launcher process into a host, which would have put every player's page
into one world. Each player now gets their own forked instance instead, so
Singleplayer is simply a connection to that instance's own `/server`.

Because `/server` lives on the same origin as the page, the client derives the
game URL from `location.host` — there is no second port to discover and no
cross-origin WebSocket.

### The same endpoints behind the player launcher

`launch_client.py` does not hand a player a game process of their own. It starts
one **per player** and serves it through a lobby under a lane prefix, so every
path above is reachable as `/lane/<token>/<path>` on the lobby's single port:

| Behind the lobby | Reaches |
|---|---|
| `ws://<host>:<port>/lane/<token>/server` | that player's game socket |
| `http://<host>:<port>/lane/<token>/` | that player's page |
| `http://<host>:<port>/lane/<token>/<file>` | that player's game (`/mod_status`, `/<modpack>/<mod>/x.js`, …) |
| `http://<host>:<port>/client/...` | the **lobby's** copy of the engine scripts |
| `http://<host>:<port>/api/...` | the lobby (health, lane status, join links) |

Two consequences worth knowing when writing client code:

- A path built from `__PROTEAN_BASE` (`/lane/<token>/client/...`) works, because
  the lobby strips the prefix before forwarding.
- A **root-absolute** path (`/mod_status`) reaches the game of the page that
  asked, provided the request carries its `Referer`. Without one, the lobby
  answers. See [CLI](cli.md#what-a-lanes-page-asks-for-at-the-origin-root).

### Mod assets travel over HTTP, not over this socket

Textures, models and other art are **not** part of the wire protocol below. A
mod's files are served as ordinary HTTP from the mods directory, and the client
resolves them with `pAssetURL(modID, path)`. Sync messages carry *which* type an
object is and *where* it is — never its pixels. See
[Mod Assets](mod_assets.md) for the full explanation, including the caching and
`?v=` versioning rules.

## Handshake sequence

A new connection goes through a fixed order. A mod's `client.js` is streamed
during this handshake, before the game loop starts.

| Step | From | Message | Notes |
|---|---|---|---|
| 1 | server → client | `{"op": "init"}` | Request client init. |
| 2 | client → server | `{"op": "init", "playerName": "...", "psw": "..."}` | Player data. |
| 3 | server | dispatches `core:on_player_connect_request` | Connect-guard decision; may reject. |
| 4 | server → client | `{"op": "load_mod_js", "params": [modID, src, namespace]}` (one per mod) | Stream each mod's client.js. |
| 5 | server → client | `{"op": "mods_ready", "params": []}` | All mod scripts sent. |
| 6 | server → client | `{"op": "core:sync_with_client", "data": {...}}` | One-time init payload for the connecting client (filled by `core:on_player_connect` handlers). |
| 7 | client → server | `{"op": "client_init_done", "params": []}` | Client finished loading. |

### Ports

The game socket shares the assets port, so there is only ever one port to
forward or tunnel. `core.start(mode, port=None, port_start=5000)`:

- `port_start` — the search begins here and walks upward past ports already in
  use. `launch_client.py` passes 8000, `launch_server.py` uses the default 5000,
  so the two launchers do not collide on one machine.
- `port` — an exact port, used as given. If it is taken the process exits
  rather than relocating.

### Connection liveness

WebSocket pings are enabled on every route (`SOCK_SERVER_OPTIONS`), every
`PROTEAN_PING_INTERVAL` seconds (default 15). If a peer misses a pong, the
server's reader closes the connection itself, so the socket handler's cleanup
runs and the player is marked offline. Browsers answer pings automatically, so
this needs nothing from a client mod.

This exists because a connection can die without a close frame — laptop
suspended, cable pulled, process killed. Without pings the server sits blocked
in `receive()` indefinitely, holding the player's name, and their next retry is
refused because that name is still in play.

As a second line of defence the tick loop reaps connections that look abandoned:
a connection in steady state (`ready`) that has been silent for
`PROTEAN_SOCKET_TIMEOUT` seconds (default 45), or one whose socket has gone.
Reaping marks the player offline. If a connection arrives for a name held by an
abandoned record, it **takes over** that name instead of being refused; a name
held by a genuinely live session is still rejected.

A connection still in its **handshake** is measured differently, and on purpose.
Between `init` (step 2) and `client_init_done` (step 7) the client is loading mod
scripts, building its scene and fetching assets, and sends nothing at all — so
silence there means "still loading", not "gone". It is reaped only when its
socket has gone, or when nothing has arrived for `PROTEAN_HANDSHAKE_TIMEOUT`
(default 120). Applying the steady-state timeout to the handshake is what made a
slow join look like a dropped connection: the server logged
`Dropping timed out connection for <player>` and the browser reported code
`1006`.

All three values are read from the environment at import:

| Variable | Default | Meaning |
|---|---|---|
| `PROTEAN_PING_INTERVAL` | `15` | Seconds between pings (dead peer detected after roughly one interval) |
| `PROTEAN_SOCKET_TIMEOUT` | `45` | Silence after which a `ready` connection is reaped |
| `PROTEAN_HANDSHAKE_TIMEOUT` | `120` | Silence after which a connection still loading is given up on |

## Messages

### `core:sync_with_server` (client → server)

The client sends its accumulated send buffer once per tick.

```js
{ "op": "sync_with_server", "params": { "<namespacedKey>": value, ... } }
```

- `params` is the send-buffer object. Keys are namespaced (`addToSendBuffer`
  prefixes them with the mod namespace).
- The server appends `{"playerName": name, "data": params}` to
  `["core:client_receive_buffer"]`. Mods read it with
  `gameState.get_client_messages()`.

### `core:sync_with_client` (server → client)

The server sends display / sync data to a client. Used both for the one-time
init and for per-tick per-client display data.

```js
{ "op": "core:sync_with_client", "data": { "<namespacedKey>": value, ... } }
```

- On the client it is pushed into `["core:server_receive_buffer"]` as a list of
  these `data` objects. Mods read them with `gameState.readServerMessages()`.
- The 6th handshake message of the same op carries the one-time init payload and
  also triggers `core:init`.

### Server → client (handshake control)

| op | Purpose |
|---|---|
| `init` | Kick off the handshake (step 1). |
| `load_mod_js` (`params: [modID, src, namespace]`) | Stream a mod's client.js to the client and set the namespace while it `eval()`s. |
| `mods_ready` (`params: []`) | All mod scripts have been sent. |

### Client → server (handshake control)

| op | Purpose |
|---|---|
| `init` | Send player name + password (step 2). |
| `client_init_done` (`params: []`) | Client finished loading (step 7). |

## Notes for mods

- You usually don't speak the raw protocol. On the **server**, use
  [`add_to_broadcast`](server_game_state.md#add_to_broadcast) /
  [`add_to_client_sync`](server_game_state.md#add_to_client_sync) to
  produce `core:sync_with_client` messages, and
  [`get_client_messages`](server_game_state.md#get_client_messages)
  to consume `core:sync_with_server`.
- On the **client**, use
  [`addToSendBuffer`](client_game_state.md#addtosendbuffer) to produce
  `sync_with_server`, and
  [`readServerMessages`](client_game_state.md#readservermessages) to
  consume `sync_with_client`.
- A raw message whose op is neither a known core op nor a registered mod hook is
  ignored (or logged) by whichever side receives it.

## Client lifecycle notes

Three behaviors in the client bootstrap affect mods:

- **Preload scripts come from the local process, never the wire.** `client_preload_js`
  is injected by whichever server served the page. A player connecting to a
  remote server still runs their *own* menu and connect screen; only the mods
  streamed in step 4 come from that server.
- **The socket can be replaced mid-session.** After a disconnect the client
  returns to a screen and opens a new socket to whichever server is chosen next.
  Mod scripts are re-streamed for the new connection, so don't assume a mod is
  loaded only once per page lifetime.
- **Sends are guarded.** The client sends `core:sync_with_server` only while the
  socket is `OPEN`; the buffer is discarded otherwise. A mod that needs a
  guaranteed delivery (e.g. "unpause before leaving") should flush before
  tearing the session down.

