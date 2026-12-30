/**
 * Tests for the LAN screen (mods/connect_pack/connect_lan/client_preload.js)
 * and the message the client shows when a join is refused — run:
 *
 *     node --test engine/tests/client_lan_screen.test.mjs
 *
 * Why this exists: the LAN path used to connect without asking anything. The
 * name came silently from localStorage (inherited from whatever was typed into
 * the Multiplayer connect screen) and the password was hardcoded to "". Two
 * players on one machine therefore ended up with the SAME name, which the server
 * refuses as a name collision — reported to the player as "player already
 * online", indistinguishable from being kicked.
 *
 * The screen fixes the naming half, and these tests pin the two facts that make
 * that true: it ASKS before connecting, and the address it connects to is
 * derived from the page (so there is no server-link field to get wrong).
 *
 * A preload is a classic browser script (globals, no modules), so it is
 * evaluated in a `vm` context with a small DOM stand-in. The DOM stub is
 * deliberately keyed by id, so `overlay.querySelector("#id")` returns a stable
 * element per id and a test can click exactly the control it means.
 */
import { test } from "node:test";
import assert from "node:assert";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const GAME_ROOT = path.resolve(HERE, "..", "..");
const LAN_JS = fs.readFileSync(
    path.join(GAME_ROOT, "mods", "connect_pack", "connect_lan", "client_preload.js"), "utf8");

/** A minimal element whose `querySelector("#id")` returns one stable element per id. */
function makeElement(tag = "div") {
    const el = {
        tagName: tag,
        style: {},
        dataset: {},
        hidden: false,
        value: "",
        textContent: "",
        disabled: false,
        title: "",
        children: [],
        _listeners: {},
        _classes: new Set(),
        classList: {
            add: (c) => el._classes.add(c),
            remove: (c) => el._classes.delete(c),
            contains: (c) => el._classes.has(c),
            toggle: (c) => (el._classes.has(c) ? el._classes.delete(c) : el._classes.add(c)),
        },
        appendChild(child) { el.children.push(child); return child; },
        addEventListener(type, fn) { el._listeners[type] = fn; },
        removeEventListener(type) { delete el._listeners[type]; },
        setAttribute() {},
        select() {},
        focus() {},
        click() { if (el._listeners.click) el._listeners.click({}); },
        key(key) { if (el._listeners.keydown) el._listeners.keydown({ key, preventDefault() {} }); },
        set innerHTML(value) {
            // Only the wiring matters here: ids are resolved from the shared map.
            el._html = value;
        },
        get innerHTML() { return el._html || ""; },
        querySelector(selector) { return byId(selector.replace(/^#/, "")); },
        querySelectorAll() { return []; },
    };
    return el;
}

let _elements = new Map();
function byId(id) {
    if (!_elements.has(id)) _elements.set(id, makeElement("input"));
    return _elements.get(id);
}

/**
 * The overlay stand-in.
 *
 * querySelector is key-aware on purpose: `overlay.querySelector("#lan-play")`
 * and `overlay.querySelector("#lan-name-input")` must not both hand back one
 * shared element, or a test that clicks "Start playing" would in fact be
 * typing into the name box.
 */
function makeOverlay() {
    const overlay = makeElement("div");
    overlay.querySelector = (selector) => byId(selector.replace(/^#/, ""));
    return overlay;
}

/**
 * Evaluate the LAN preload in a stand-in browser.
 *
 * @param {object} options
 * @param {string} [options.urlBase]        window.__PROTEAN_BASE
 * @param {string} [options.storedName]     localStorage "playerName"
 * @param {object} [options.linksResponse]  answered by /api/lane/<tok>/links
 */
function loadLanScreen({ urlBase = "/lane/calm-otter-a3f2", storedName, linksResponse } = {}) {
    _elements = new Map();
    const store = new Map();
    if (storedName !== undefined) store.set("playerName", storedName);

    const fetched = [];
    const hiderQueue = [];

    const sandbox = {
        console,
        localStorage: {
            getItem: (k) => (store.has(k) ? store.get(k) : null),
            setItem: (k, v) => store.set(k, String(v)),
        },
        location: { protocol: "http:", host: "192.168.1.5:8000" },
        navigator: {},
        document: {
            head: { appendChild() {} },
            body: { appendChild() {} },
            createElement: (t) => (t === "div" ? makeOverlay() : makeElement(t)),
            getElementById: (id) => byId(id),
            querySelector: () => makeElement(),
            execCommand() {},
        },
        window: null,
        __PROTEAN_BASE: urlBase,
        // The engine seam does not exist yet when a preload runs, so the mod
        // queues its hider. Capture that queue to prove the seam is used.
        __screenHiderQueue: hiderQueue,
        fetch: async (url) => {
            fetched.push(url);
            const body = linksResponse || { ok: true, links: [] };
            return { ok: true, status: 200, json: async () => body };
        },
    };
    sandbox.window = sandbox;

    vm.createContext(sandbox);
    vm.runInContext(LAN_JS, sandbox, { filename: "connect_lan/client_preload.js" });
    return { sandbox, fetched, hiderQueue, store };
}

/* ---------------------------------------------------------------------------
 * The screen exists and is wired into the engine's seams
 * ------------------------------------------------------------------------- */

test("the LAN screen installs its provider and its screen hider", () => {
    const { sandbox, hiderQueue } = loadLanScreen();
    assert.strictEqual(typeof sandbox.connectLanProvider, "function",
        "the bootstrap looks for window.connectLanProvider");
    // Preloads run before pre_initialization.js, so the hider is queued.
    const names = hiderQueue.map(([name]) => name);
    assert.ok(names.includes("lan"), `expected a queued "lan" hider, got ${JSON.stringify(names)}`);
});

test("there is no server-link field: the address is derived from the page", async () => {
    const { sandbox, _ } = loadLanScreen({ urlBase: "/lane/calm-otter-a3f2" });
    const promise = sandbox.connectLanProvider();
    byId("lan-name-input").value = "p3";
    byId("lan-password-input").value = "pw";
    byId("lan-play").click();
    const info = await promise;

    // Same origin, own lane, game socket. Nothing typed by the player.
    assert.strictEqual(info.url, "ws://192.168.1.5:8000/lane/calm-otter-a3f2/server");
    // The screen can have no server-link input, by construction.
    assert.ok(!_elements.has("server-url-input"),
        "the LAN screen must not reuse the connect screen's server-link field");
});

test("a page served without a lane still derives its address", async () => {
    // --mode host serves the page at the root: no /lane/<token> prefix.
    const { sandbox } = loadLanScreen({ urlBase: "" });
    const promise = sandbox.connectLanProvider();
    byId("lan-name-input").value = "solo";
    byId("lan-play").click();
    const info = await promise;
    assert.strictEqual(info.url, "ws://192.168.1.5:8000/server");
});

/* ---------------------------------------------------------------------------
 * The screen ASKS: name and password come from the player
 * ------------------------------------------------------------------------- */

test("the name the player types is the name on the wire", async () => {
    const { sandbox } = loadLanScreen({ storedName: "p2" });
    const promise = sandbox.connectLanProvider();
    // The remembered name is SEEDED (visible, correctable) ...
    assert.strictEqual(byId("lan-name-input").value, "p2");
    // ... and what the player actually types wins.
    byId("lan-name-input").value = "guest";
    byId("lan-password-input").value = "hunter2";
    byId("lan-play").click();
    const info = await promise;

    assert.strictEqual(info.playerName, "guest");
    assert.strictEqual(info.password, "hunter2");
    assert.strictEqual(info.lan, true, "marks the session so a drop returns here");
});

test("the password is required to come from the player, never hardcoded", async () => {
    // The old LAN path sent password: "". Prove the screen forwards what was
    // typed instead, even when the name was inherited from storage.
    const { sandbox } = loadLanScreen({ storedName: "p2" });
    const promise = sandbox.connectLanProvider();
    byId("lan-password-input").value = "host-secret";
    byId("lan-play").click();
    const info = await promise;
    assert.strictEqual(info.password, "host-secret");
});

test("the password is never remembered between visits", async () => {
    const { sandbox } = loadLanScreen({ storedName: "p2" });
    const first = sandbox.connectLanProvider();
    byId("lan-password-input").value = "one-time";
    byId("lan-play").click();
    assert.strictEqual((await first).password, "one-time");

    // Re-open the screen. Opening clears the field, so a leftover from the
    // previous visit cannot be carried in and re-sent by accident.
    byId("lan-password-input").value = "leftover";
    const second = sandbox.connectLanProvider();
    assert.strictEqual(byId("lan-password-input").value, "",
        "a stale password must not be pre-filled on the next attempt");
    // The name, unlike the password, IS remembered (it is safe to show).
    assert.strictEqual(byId("lan-name-input").value, "p2");
    byId("lan-play").click();
    assert.strictEqual((await second).password, "");
});

test("a blank name is refused on the screen, before any socket opens", async () => {
    const { sandbox } = loadLanScreen({ storedName: "" });
    let settled = false;
    const promise = sandbox.connectLanProvider().then((v) => { settled = true; return v; });
    byId("lan-name-input").value = "   ";   // whitespace only
    byId("lan-play").click();
    await new Promise((r) => setTimeout(r, 0));

    assert.strictEqual(settled, false, "an empty name must not resolve a connection");
    assert.match(byId("lan-error").textContent, /name/i);
    // Now supply one: the screen continues from where it was.
    byId("lan-name-input").value = "p3";
    byId("lan-play").click();
    assert.strictEqual((await promise).playerName, "p3");
});

test("the chosen name is remembered for next time", async () => {
    const { sandbox, store } = loadLanScreen();
    const promise = sandbox.connectLanProvider();
    byId("lan-name-input").value = "guest";
    byId("lan-play").click();
    await promise;
    assert.strictEqual(store.get("playerName"), "guest");
});

/* ---------------------------------------------------------------------------
 * Leaving the screen, and the notice that explains why it reopened
 * ------------------------------------------------------------------------- */

test("Back resolves null so the bootstrap returns to the menu", async () => {
    const { sandbox } = loadLanScreen();
    const promise = sandbox.connectLanProvider();
    byId("lan-back").click();
    assert.strictEqual(await promise, null);
});

test("Escape backs out, Enter submits", async () => {
    const { sandbox } = loadLanScreen();
    const escaped = sandbox.connectLanProvider();
    byId("lan-name-input").key("Escape");
    assert.strictEqual(await escaped, null);

    const submitted = sandbox.connectLanProvider();
    byId("lan-name-input").value = "p3";
    byId("lan-password-input").value = "pw";
    byId("lan-password-input").key("Enter");
    assert.strictEqual((await submitted).playerName, "p3");
});

test("a refusal notice is shown on the screen, in words", async () => {
    const { sandbox } = loadLanScreen();
    const reason = "That name is already in play ('p2'). Someone else is using it "
        + "right now - choose a different name.";
    const promise = sandbox.connectLanProvider(
        `Could not join the game: ${reason} (code 1002)`);

    // The whole sentence is readable while the player edits their name.
    assert.match(byId("lan-error").textContent, /already in play/);
    assert.match(byId("lan-error").textContent, /choose a different name/);

    byId("lan-back").click();
    await promise;
});

test("the screen is re-openable after a refusal, and rewires its buttons", async () => {
    const { sandbox } = loadLanScreen();
    const first = sandbox.connectLanProvider("refused");
    byId("lan-back").click();
    await first;

    // A second visit must work: listeners were detached, not left double-bound.
    const second = sandbox.connectLanProvider();
    byId("lan-name-input").value = "p3";
    byId("lan-play").click();
    assert.strictEqual((await second).playerName, "p3");
});

/* ---------------------------------------------------------------------------
 * The share link: the other direction (how guests reach THIS game)
 * ------------------------------------------------------------------------- */

test("the share link is fetched from the lobby for this lane", async () => {
    const { sandbox, fetched } = loadLanScreen({
        urlBase: "/lane/calm-otter-a3f2",
        linksResponse: {
            ok: true,
            links: [{ label: "192.168.1.5",
                      url: "ws://192.168.1.5:8000/lane/calm-otter-a3f2/server" }],
        },
    });
    const promise = sandbox.connectLanProvider();
    await new Promise((r) => setTimeout(r, 0));

    assert.ok(fetched.some((u) => u.includes("/api/lane/calm-otter-a3f2/links")),
        `expected the lobby's links endpoint, got ${JSON.stringify(fetched)}`);
    assert.strictEqual(byId("lan-url-input").value,
        "ws://192.168.1.5:8000/lane/calm-otter-a3f2/server");
    byId("lan-back").click();
    await promise;
});

test("a local-only lobby explains itself instead of showing a dead link", async () => {
    const { sandbox } = loadLanScreen({
        linksResponse: {
            ok: true,
            local_only: true,
            links: [],
            hint: "This launcher is local-only, so no one else can reach it.",
        },
    });
    const promise = sandbox.connectLanProvider();
    await new Promise((r) => setTimeout(r, 0));

    assert.strictEqual(byId("lan-url-input").value, "",
        "no address may be offered when the lobby cannot hand one out");
    assert.match(byId("lan-share-hint").textContent, /local-only/);
    // The host can still play: LAN is Singleplayer with a share step.
    byId("lan-name-input").value = "host";
    byId("lan-play").click();
    assert.strictEqual((await promise).playerName, "host");
});

test("a page with no lane token says so rather than fetching nothing", async () => {
    const { sandbox, fetched } = loadLanScreen({ urlBase: "" });
    const promise = sandbox.connectLanProvider();
    await new Promise((r) => setTimeout(r, 0));

    assert.ok(!fetched.some((u) => u.includes("/api/lane/")),
        "no lane means there is no lane links endpoint to ask");
    assert.match(byId("lan-share-hint").textContent, /cannot produce a join link/);
    byId("lan-back").click();
    await promise;
});
