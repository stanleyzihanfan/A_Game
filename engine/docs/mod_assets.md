# Mod Assets (textures, models, images, audio)

A mod can ship any file it likes inside its own folder and use it on the client:
PNG textures for 3D models, UI images, sprite sheets, GLB models, sounds. This
page explains how that works, why it is done this way, and what a mod author has
to write.

The complete, runnable reference is `mods/example_assets/` in the engine repo.

## The one-sentence version

**Objects and their positions travel over the WebSocket; the art travels over
plain HTTP from the player's own mods folder.** The server never sends pixels.

## Why it is split in two

The obvious design — put the texture bytes in the sync message — is wrong, and
it's worth knowing why because it's a natural mistake:

| | Pixels in the sync payload | Pixels over HTTP (this design) |
|---|---|---|
| Sent | every object, every tick | **once**, then cached |
| 30 crates, 20 ticks/s, 60 KB PNG | ~1.2 MB/s, forever | 60 KB total |
| Message size | huge, latency spikes | small, stays constant |
| Browser caching | impossible | free (`immutable`, ETag) |
| Renderer de-duplication | must decode N copies | one texture, N meshes |

A sync payload is *per-tick state*, and a texture is *static content*. Sending
static content in a per-tick channel is what turns a smooth game into a stuttery
one.

## The three pieces

```
  MOD FOLDER                            BROWSER
  ┌────────────────────────┐
  │ mymod/                 │           1. page loads, mod's client.js streams
  │   manifest.json        │              in over the WebSocket (load_mod_js)
  │   client.js            │           2. client.js asks: pAssetURL("mymod",
  │   main.py              │              "textures/brick.png")
  │   textures/            │◀───────────3. browser GETs that URL from the
  │     brick.png   ───────┼── HTTP ─────▶  asset server (client/launcher.py)
  │   ui/                  │             4. THREE decodes it, caches it by URL
  │     icon.png           │
  └────────────────────────┘
```

1. **The asset server** (`client/launcher.py`) serves every file under the mods
   directory at its real relative path. `mods/mymod/textures/brick.png` is
   reachable at `/mymod/textures/brick.png`. This already existed.
2. **`/mods/bundles`** returns a `modID -> folder` map, so a mod can be referred
   to by its *name* instead of its disk layout. This matters for modpack mods,
   whose folder is `mypack/inner_mod` and not `inner_mod`.
3. **`pAssetURL(modID, relPath)`** (in `pre_initialization.js`) combines them
   into a URL that is correct whether the page is served directly or through the
   launcher under `/lane/<token>/`.

## Using a texture in a mod

### Server side: describe *what* and *where*, never *how it looks*

```python
# mymod/main.py
def send_display(gamestate, registry):
    gamestate.add_to_client_sync("display", {
        "objects": [
            {"id": "crate-0", "type": "crate", "x": 2.0, "y": 0.5, "z": -3.0, "yaw": 0.4},
            {"id": "friend-0", "type": "player", "x": -3.0, "y": 1.0, "z": 2.0, "yaw": 2.0},
        ]
    })

def register(registry):
    registry.register_handler("core:calculate_client_display", send_display, "send")
```

Note there is no `"texture": "brick.png"` and definitely no image data. The
`type` string is the contract; the client decides what a type looks like.

### Client side: turn a type into a texture

```javascript
// mymod/client.js   (streamed over the WebSocket, eval()'d)
const TYPE_TABLE = {
    crate:  { path: "textures/crate.png", size: 1.0 },
    player: { path: "textures/crate.png", size: 0.8 },  // reuse, one download
};

// One material per TYPE, not per object: 30 crates share one GPU upload.
const materials = {};

function materialFor(type) {
    if (materials[type]) return materials[type];
    const spec = TYPE_TABLE[type];
    if (!spec) return null;                       // unknown type: skip, don't throw

    const mat = new THREE.MeshLambertMaterial({ color: 0x888888 });  // placeholder
    materials[type] = mat;

    // pAssetURL resolves to the right URL for this page. Texture loads async.
    pAssetURL("mymod", spec.path).then(url => {
        mat.map = pLoadTexture(url);              // cached by URL by THREE
        mat.color.setHex(0xffffff);
        mat.needsUpdate = true;
    });
    return mat;
}

wsRegistry.register_handler("core:tick", function (gameState) {
    for (const msg of gameState.readServerMessages()) {
        const payload = msg && msg["mymod:display"];
        for (const obj of payload ? payload.objects : []) {
            let mesh = meshes[obj.id];
            if (!mesh) {
                const mat = materialFor(obj.type);
                if (!mat) continue;
                mesh = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), mat);
                meshes[obj.id] = mesh;
                window.scene.add(mesh);
            }
            mesh.position.set(obj.x, obj.y, obj.z);
            mesh.rotation.y = obj.yaw || 0;
        }
    }
}, "render");
```

Four details that matter and are easy to get wrong:

- **Create meshes by object `id` and reuse them.** The server sends the same
  crate every tick. Rebuilding it each tick leaks geometry and stops animation.
- **Materials are per type, never per object.** That is what makes one texture
  download serve every crate.
- **Textures load asynchronously.** Start with a flat-colour placeholder so the
  object exists immediately; fill in `map` when it arrives. Do not await it in a
  tick handler.
- **Never throw on an unknown type.** A client mod must degrade to "skip that
  object, warn once", never take the render loop down.

### UI images (not 3D textures)

Anything that is just a URL — `<img>`, CSS `background-image`, `<link>` — uses
the same resolver. Because the connect screen exists *before* a connection, this
belongs in a `client_preload_js` script:

```javascript
// mymod/client_preload.js
(function () {
    const NS = "mymod";
    function ready(fn, tries) {
        if (typeof window.pAssetURL === "function") return fn();
        if (tries > 0) return setTimeout(() => ready(fn, tries - 1), 20);
    }
    ready(function () {
        pAssetURL(NS, "ui/icon.png").then(url => {
            const img = document.createElement("img");
            img.src = url;                    // exact same file, same cache entry
            img.style.cssText = "position:fixed;right:12px;top:12px;width:48px";
            document.body.appendChild(img);
        });
    }, 50);
})();
```

`pAssetURL` is defined by `pre_initialization.js`, which runs *after* preload
scripts, so a preload must wait for it (hence `ready`). If the URL is identical
to the one a `client.js` later uses for a texture, the browser serves it from
cache — one download for the 3D texture and the UI icon.

## The URL contract

| Page served as | `pAssetURL("mymod", "textures/brick.png")` returns |
|---|---|
| `http://127.0.0.1:8001/` (singleplayer / host) | `mymod/textures/brick.png` |
| `http://host:8000/lane/calm-otter-a3f2/` (launcher) | `/lane/calm-otter-a3f2/mymod/textures/brick.png` |

On a launcher page the mod's file is **not on the page's host** — the router owns
`/lane/<token>/` but never served your mod. A hardcoded `"/mymod/brick.png"` would
go to the router and 404. That is the entire reason `pAssetURL` exists instead of
writers just stringing paths together.

Absolute URLs (`https://…`, `//cdn…`, `data:…`) are returned untouched, so a mod
that genuinely wants an external CDN can.

### Where the files must live

Files go inside the mod's own folder, at any depth:

```
mods/mymod/
  manifest.json
  textures/crate.png      ->  "<...>/mymod/textures/crate.png"
  ui/icon.png             ->  "<...>/mymod/ui/icon.png"
  models/thing.glb        ->  "<...>/mymod/models/thing.glb"
```

A mod inside a modpack keeps its own short URL: modID `inner_mod` in
`mods/mypack/inner_mod/` is `pAssetURL("inner_mod", "x.png")`, not
`pAssetURL("mypack/inner_mod", ...)`.

## Caching rules

| File | `Cache-Control` | Why |
|---|---|---|
| Mod assets | `public, max-age=604800, immutable` | textures are big and static |
| Engine files (`client/scripts/*.js`) | Flask default (revalidate) | edited during development |

`immutable` is a **promise that the URL's content will never change**, so honour
it: when a mod updates a texture and the name stays the same, bump the reference.

```javascript
// add a version to the URL so a new file gets a new cache entry
const VERSION = "2"; // or a mod version / build hash
pAssetURL("mymod", `textures/brick.png?v=${VERSION}`);
```

Without that, a player who reloads can keep seeing the *old cached* texture while
the file on disk is new. ETag/`304` revalidation also works, so a normal reload
of an unchanged asset costs no bandwidth.

Set `PROTEAN_ASSET_MAX_AGE` (seconds) in the environment to change the lifetime.

## Multiplayer: who has the textures?

The player's page is served by **their own** machine; the game runs on the
**host's**. So:

- A joining player must have the mods that define the art they are looking at.
  That is why `client.js` is streamed to them but textures are **not** — mods are
  treated as something both ends install, like any game with client-side mods.
- If the client mod renders a type it has no texture for, it warns and skips it.
  Objects from a server-only mod you do not have simply do not draw.
- A dedicated ("headless") host serves no assets at all — it has no player
  environment. Only the client-side process serves files, which is exactly right
  because only the client draws them.

If you later want a *host* to push art to clients that lack the mod, that is a
deliberate extra step: fetch from the game socket's origin with a size cap and an
integrity hash. Do not put it in the sync payload.

## Checklist for a new asset

1. Put the file in your mod folder (any subfolder).
2. Reference it by a path relative to the mod folder — never an absolute URL.
3. Resolve with `pAssetURL("<modID>", "<path>")`.
4. For 3D: one material per type; placeholders first; `pLoadTexture` for the map.
5. For UI from a preload: wait for `pAssetURL` with a short poll.
6. Validate your own paths on the server at load (`os.path.isfile`) and print a
   warning, so a missing texture shows up in the terminal, not as a black square.
7. Bump `?v=` when an existing file's content changes.

## Security notes

- Files are served only from inside the mods directory. Any path that resolves
  outside it (including `../` and URL-encoded `%2e%2e`) is rejected.
- Extensions Python cannot identify are served as `application/octet-stream`,
  never guessed as `text/plain`, so binary bytes are not re-interpreted as text.
- Serving is static and read-only; there is no upload path. A mod cannot write
  through the asset server.
