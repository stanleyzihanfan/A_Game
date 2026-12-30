# Concepts

This page explains the model every mod follows: the mod lifecycle, how the
needed namespace machinery works, and where code runs. Understanding this makes
the rest of the reference much easier to read.

## 1. What a mod is

A mod is a folder under `mods/` containing a `manifest.json`. The loader
(`server/mod_loader.py`) scans the directory, reads each manifest, and loads
the mods in **topological order by `dependencies`** — mods with no dependencies
load alphabetically by `modID`, and every dependency loads before the mod that
depends on it. A dependency may also carry an optional **version spec** (e.g.
`"scene_setup>=0.2.0"`), and a mod may declare an **`incompatibilities`** list of
mods it refuses to run alongside; a detected incompatibility is fatal and stops
the server. Version specs are compared under the target mod's **version scheme**,
so a mod can opt into a different version convention (e.g. Minecraft snapshots)
via its `version_scheme` field — see
[Manifest](manifest.md#version_scheme-optional-defaults-to-pep440). Each mod
may contribute:

- **Backend logic** — a Python file (default `main.py`) that exposes
  `def register(registry)`. Runs on the **server**.
- **Client logic** — a JavaScript file (`client.js`) that is `eval()`ed inside
  the browser during the WebSocket handshake. Runs on the **client**.

Either half is optional. A mod with only `backend_py` is server-side only; a mod
with only `client_js` is client-side only.

## 2. The mod lifecycle

### Server side

1. The mod loader discovers the mod from its `manifest.json`.
2. It pushes the mod's namespace onto the **registry** (and the **game state**)
   namespace stacks.
3. It imports the mod's Python module and calls `module.register(registry)`.
4. Inside `register()`, every unqualified op, handler name, and state key is
   auto-prefixed with the mod's namespace.
5. After `register()` returns, the namespace is popped. The handlers it
   registered **remember** the namespace they were registered under, and
   `dispatch()` re-enters it when they later run — so their own unqualified
   names still resolve correctly at runtime.
6. If `register()` raises, the loader re-raises (it does not silently swallow a
   broken mod), but the namespace stack is always restored.

### Client side

1. During the handshake, the server sends each loaded mod's `client.js` as a
   `load_mod_js` message, together with the mod's `modID` and namespace.
2. The client pushes the namespace onto `wsRegistry`, `gameState`, and
   `uiRegistry`.
3. It `eval()`s the script.
4. After `eval()`, all three namespaces are popped.

**Preload scripts** (`client_preload_js` in the manifest) are different: the
client asset server injects them into the page **before** the bootstrap scripts
run, so they execute before any WebSocket connection is made. They are **not**
namespaced and **not** streamed over the socket — they are served by the client
asset server from the mods directory. This is how a mod owns a pre-connection
screen. Three provider seams exist:

| Global | Purpose |
|---|---|
| `window.connectMenuProvider` | The main menu (Singleplayer / LAN / Multiplayer). Resolves connection details to connect now, `{lan: true}` to hand off to the LAN screen, or nothing to continue to the connect screen. |
| `window.connectLanProvider` | The LAN screen: the share link plus a name/password prompt, for a game on this page's own origin (so it has no server-link field). Resolves `{url, playerName, password, lan: true}`, or `null` to go back. |
| `window.connectScreenProvider` | The server-link screen, for any server the player names. Resolves `{url, playerName, password}`, or `null` to go back. |

The bootstrap shows the menu if one exists, then routes to the screen the choice
named, then opens the socket. A menu mod typically delegates its Multiplayer
branch by resolving `null` and letting `connect_screen` take over.

A screen that resolves `null` (the player backed out) returns control to the
menu, so closing a screen is never a dead end.

### Returning to a screen

A disconnect or rejection returns the player to the screen they came from: a
LAN session lands back on the **LAN screen** with the name still filled in (so
only a refused name has to be changed), and anything else returns to the
**menu**, since the usual next move is to pick a different mode. The connect
screen remembers the last server address, so nothing is lost either way. Preloads may register a
hider via `window.registerScreenHider(name, fn)` (or queue one on
`window.__screenHiderQueue` when the seam does not exist yet, which is the normal
case because preloads run first) so the engine can hide a stale screen instead of
leaving two stacked.

`window.returnToScreen("menu" | "lan" | "connect", notice)` brings a provider back after
a session ends — used by the pause menu's "Return to Menu" and by the automatic
recovery when the connection drops. Preload providers must therefore be
**re-showable**: detach their listeners on submit and re-attach on re-entry
rather than resolving a closed promise.

Because client scripts are `eval()`ed (not `import`ed), **top-level `const` /
`let` are not visible to other scripts**. Anything another mod needs — the
Three.js scene, renderer, camera, geometry, materials — must be attached to
`window` (see `mods/scene_setup/client.js`).

## Server modes

The game server and the client asset server are **one process**. `start(mode=...)`
decides what that process is:

| Mode | Serves assets | `/server` accepts connections | Tick loop |
|---|---|---|---|
| `host` | yes | yes | yes |
| `client` | yes | **no** (closed with 1013) | **no** |

The `/server` route is registered **once at import**, in every mode, and the
handler decides authority per connection. It is deliberately not mounted on
demand, because Flask refuses to register routes once the application has
handled its first request — and any route added from inside a request (as the
old `PUT /local_host` promotion did) would raise
`AssertionError: The setup method 'route' can no longer be called`. If you add
a route to the engine, register it at import for the same reason.

- `launch_client.py` runs the **lobby**: one forked game instance per player,
  and no game of its own. Opening the lobby URL allocates an instance and
  redirects to it under `/lane/<token>/`, so the page is served by the very game
  it joins. **Singleplayer** then just connects to `ws://<same origin>/server`.
  There is no promotion and no launch token: `PUT /local_host` and
  `/launch_token` were removed with that model, because promoting one shared
  process would have put every player's page into a single world. Choosing
  **Multiplayer** connects to whatever server the player names instead.
- `launch_server.py` is **locked to `host`** — a dedicated machine with no menu.

In `client` mode the local mods are still imported, but with no tick thread
and a socket handler that refuses every connection, nothing they register can
ever run. A player connecting to a remote server runs that server's mods,
streamed over the socket as always; only *preload* mods (menu, connect screen)
are always local.

`["core:isHost"]` publishes the answer for mods that need it — e.g. the pause
menu only offers Pause when this process is authoritative.

## Tick rate and pausing

`["core:tickRate"]` (seconds per tick, default `0.05`) is read **every
iteration**, so a mod can change it at runtime. Setting it to `0` meaningfully
**pauses the world**: the simulation step is skipped, while per-client display
data keeps flowing so the client's camera stays live. Because the pause flag has
to be readable in client input, the tick hook still runs once per iteration
while paused; mods that mutate the world should check the pause state
themselves. Only a `host` should pause — a multiplayer client must not stop
someone else's world.


## 3. Namespacing

This is the single most important rule. Every object that accepts a name or a
key prefixes **unqualified** inputs with the currently active namespace.

An input is **unqualified** if it contains no `:`.

| Input | Active namespace | Result |
|---|---|---|
| `"syncBlocks"` | `testmod` | `"testmod:syncBlocks"` |
| `"movement_handler"` | `player_position` | `"player_position:movement_handler"` |
| `["pos"]` | `player_position` | `["player_position:pos"]` |
| `"core:tick"` | anything | `"core:tick"` (contains `:`, untouched) |
| `["core:players", "Alice", "pos"]` | anything | unchanged (contains `:`) |

Rules to remember:

- **You never write your own prefix.** Write `"syncBlocks"`, not
  `"mymod:syncBlocks"`. The machinery adds it.
- **Core hooks and core state keys are always explicitly qualified.** You write
  `"core:tick"` and it passes through untouched. This is how you subscribe
  to engine hooks.
- **If a name is unqualified and no namespace is active, it is an error.** This
  happens if you try to use an unqualified name at runtime (outside mod
  loading / outside a dispatched handler). For that reason, use the **bound
  handle** and **bound event** helpers in the UI registry when working at
  runtime (see [Client: uiRegistry](client_ui_registry.md#createview)).
- **Cross-namespace references are allowed but not policed.** You *may* write
  `"othermod:something"`; the registry does not stop you. Only unqualified
  names get auto-prefixed.

## 4. Where code runs

| Concern | Server (`server/`) | Client (`client/`) |
|---|---|---|
| API objects | `registry` (`Registry`), `game_state` (`GameState`) | `wsRegistry` (`Registry`), `gameState` (`GameState`), `uiRegistry` (`UIRegistry`) |
| Entry point | `def register(registry)` in the mod's `main.py` | top-level code in `client.js` |
| World state | authoritative, in `game_state` | soft copy, in `gameState` |
| Input | reads the client-receive buffer | reads keyboard/mouse, writes to the send buffer |
| Sync out | `add_to_broadcast`, `add_to_client_sync` | `addToSendBuffer` |
| Sync in | `get_client_messages` | `readServerMessages` |

The server is **authoritative**. A client mod can read shared state and send
input, but the server decides what is true and broadcasts it back.

### One truth, many views

Authoritative does not mean identical. The server is the only authority, but it
decides **per client** what to tell that client, so two players in the same
world can legitimately be shown different things.

This falls out of the sync design rather than being a special feature:

- `add_to_broadcast(key, value)` queues one value for **every** client — the
  shared, identical truth.
- `add_to_client_sync(key, value)` queues a value for **one** client, the one
  named in `["core:per_client_sync", "player"]` — a per-client view.

`core:calculate_client_display` is dispatched once per ready client per tick,
each time with a different current player, so a single handler naturally runs
once for Alice and once for Bob. Compute the value per player and each gets a
different picture; it is still the server that made that choice.

```
server state:  {grid at (0,0,0)}            <- one truth

            ┌─ calculate_client_display (player = Alice) → {x: -12} → Alice sees it at -12
            └─ calculate_client_display (player = Bob)   → {x:   0} → Bob   sees it at   0
```

Useful for, and abused for:

| Legitimate | Deliberate divergence |
|---|---|
| Fog of war, visibility, LOD | Hallucinations, illusions, madness effects |
| Player-relative coordinates | Two players "in the same room" but seeing different rooms |
| Spectator/overview views | Tests that prove rendering is not cosmetic |

Two rules keep this from turning into chaos:

- **Record divergence in game state, not just in the payload.** If a player is
  hallucinating, that belongs in their per-player state
  (`["core:players", <name>, ...]`) where other mods can read it and react,
  rather than being an anonymous offset inside one display message.
- **Only the display path should diverge.** Anything authoritative —
  collision, damage, inventory, survival — must use one shared truth, or the
  clients stop being views of the same world and become separate worlds that
  happen to share a socket.

`example_mod` demonstrates both halves with its "Hallucinate" toggle; see
[Example Mod](example_mod.md#per-client-divergence).

## 5. Ticks

The server runs a fixed-timestep tick loop (default `0.05`s ≈ 20 ticks/s, see
`server/core.py`). The client runs its own fixed-timestep loop (also `1/20`) and
a render loop via `requestAnimationFrame`. Each tick:

- Server: dispatch `core:tick`, flush the global broadcast buffer, then
  compute and send per-client display data, then clear the receive buffer.
- Client: dispatch `core:tick`, then send the accumulated send buffer, then
  clear the receive buffer.

A mod's per-tick work goes in a `core:tick` (server) or `core:tick`
(client) handler.
