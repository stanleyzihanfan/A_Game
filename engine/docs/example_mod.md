# Example Mod

`mods/example_mod/` is a complete, self-contained walkthrough of the modding
API. It runs against a bare engine (no game content) because every handler is
**defensive** — it never assumes a scene, camera, or player exists. Copy the
folder, rename it, and edit the manifest to start a new mod.

## What it demonstrates

### Server — `main.py`

- **`register(registry)`** — the entry point the loader calls once, inside this
  mod's namespace.
- **`Registry`** — `register_handler`, `dispatch`, `get_handler`, and a mod-owned
  custom event hook.
- **`GameState`** — `get`, `set`, `initialize`, `exists`.
- **Client input / sync** — `get_client_messages` (read what clients sent this
  tick), `add_to_broadcast` (broadcast to every client), `add_to_client_sync`
  (send per-client data).
- **Server hooks** — `core:on_mods_loaded`, `core:on_player_connect`,
  `core:tick`, `core:calculate_client_display`, `core:on_player_disconnect`.

### Client — `client.js`

- **`wsRegistry`** — handlers on `core:init`, `core:tick`, `core:update_camera`,
  `core:on_disconnect`, and a custom hook.
- **`gameState`** — `get` / `set`, `isKeyDown`, `addToSendBuffer` (out),
  `readServerMessages` (in).
- **`uiRegistry`** — `createView` + bound handle, `bindEvent`, `register_style`.
- **Per-client divergence** — the "Hallucinate" toggle (see below).

## Per-client divergence

The example's most interesting trick: **the server tells different clients
different things**, so two players in the same world see different pictures.

Press the **Hallucinate** button and the server picks one random connected
player. From then on that player alone receives a distorted display payload —
their screen warps, tints, and the flagged scene object is drawn offset — while
everyone else continues to see a perfectly normal world. Press it again and the
victim recovers.

### The mechanism

Three pieces, none of which is special-cased in the engine:

1. **A toggle request is just input.** The button calls
   `gameState.addToSendBuffer("hallucinate_toggle", true)`; the server reads it
   like any other client message in `core:tick`. It is a *toggle*, not a
   one-shot: `toggle_hallucination` flips the demo on or off.

2. **The server chooses, not the presser.** `toggle_hallucination` picks a
   random player from the connected set and writes the flag into **their
   per-player state**:

   ```
   ["core:players", <name>, "example_data", "hallucinating"] = True
   ```

   Because that is ordinary game state, any other mod can read it — the player
   is *known* to be hallucinating, not merely *rendered* as if they were. The
   chosen player need not be the one who pressed the button, and is never told
   they were chosen.

3. **The display payload is computed per client.** `on_calculate_client_display`
   runs once per client per tick, so it computes the drift for the current
   player only and pushes it with `add_to_client_sync`. `example_mod:hallucination`
   is therefore sent to *everyone*, but with a different value per client:
   `active: true` plus a non-zero `drift` for the victim, `active: false` and a
   zeroed drift for everyone else.

On the client, `apply_hallucination` reads that per-client value and applies it:
a `body.example-hallucinating` class for the visual filter, a label change on
the button, and the drift written to `example_mod:drift` for anything else to
consume.

### Details worth copying

- **Send the "is off" case too.** Every client receives `hallucination` every
  tick, including `active: false`. A recovered player gets an explicit zero and
  snaps back, instead of keeping the last offset forever because the messages
  simply stopped arriving.
- **Ramp, don't snap.** The drift is scaled by `1 - exp(-t)` from the moment the
  player was chosen, so the world creeps into the effect rather than jumping
  sideways on the first tick.
- **Clean up on disconnect.** If the hallucinating player leaves,
  `core:on_player_disconnect` turns the demo off; a stale target can never leave
  it stuck on. `_clear_hallucination` is a no-op for a player who is already
  gone, so toggling off is always safe.
- **Ask core who is online — don't guess.** `_online_players` reads
  `["core:players", <name>, "online"]`, which **core owns on both halves**: it
  sets it to `True` once a player's handshake fully completes (after the client
  sends `client_init_done`), and clears it to `False` on disconnect or when the
  liveness reaper drops an abandoned connection. That makes it an exact answer
  that works in a bare engine too.

  This used to be a trap: core only ever wrote `False`, while the `True` came
  from the **`connect_guard`** mod. A bare engine has no connect_guard, so no
  player was ever marked online and a mod asking "is anyone connected?" would
  find nobody — in the very environment this example is meant to run in. If you
  write a mod that needs the connected-player set, depend on this flag rather
  than reconstructing the answer from something else.
- **Guard the scene.** A bare engine has no camera or scene at all, so the
  drift is applied to a scene object only if `window.scene` and the named object
  exist. The demo works fully on the HUD and CSS alone.

### Testing it

Divergence needs **two clients** — one server, two browser windows with
different player names (or a second machine via `launch_client.py --lan`). With
a single player you are always the victim, which looks like a plain visual
effect and hides the point.

## Namespacing reminder

Throughout the example, notice the difference between:

- **Engine hooks and core state** — always written fully qualified
  (`"core:tick"`, `["core:playerData", ...]`), so they pass through untouched.
- **This mod's own names** — always written *unqualified* (`"my_event"`,
  `"hud"`, `"world_count"`), and the engine auto-prefixes them with the
  namespace from `manifest.json` (`"example_mod"`).

You never write the prefix yourself. See
[Concepts](concepts.md#3-namespacing) for the full rule.
