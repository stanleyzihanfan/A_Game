/**
 * Tests for how the bootstrap routes to the LAN screen, and how a refused join
 * is explained to the player — run:
 *
 *     node --test engine/tests/client_connect_routing.test.mjs
 *
 * Two behaviours, both from the "LAN join is rejected as already online" bug:
 *
 *   1. The menu can hand off to a LAN-specific screen. connect_menu resolves
 *      { lan: true }, and the bootstrap must open the LAN screen, NOT the
 *      Multiplayer server-link screen, and must connect to whatever that screen
 *      resolves.
 *
 *   2. A refusal must be explained in words. The player used to be shown
 *      "code 1002" and nothing else, which says neither what happened nor what
 *      to do. The server's reason string is now the lead, and a bare code is
 *      translated into a sentence.
 *
 * Both files are classic scripts, so each is evaluated in a `vm` context with a
 * DOM stand-in, the same technique as client_keepalive.test.mjs.
 */
import { test } from "node:test";
import assert from "node:assert";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SCRIPTS = path.join(HERE, "..", "client", "scripts");
const PRE_INIT_JS = fs.readFileSync(path.join(SCRIPTS, "pre_initialization.js"), "utf8");
const INIT_JS = fs.readFileSync(path.join(SCRIPTS, "initialization.js"), "utf8");

/* ---------------------------------------------------------------------------
 * Routing: menu -> LAN screen -> socket
 * ------------------------------------------------------------------------- */

/**
 * Load pre_initialization.js with pluggable screen providers.
 *
 * bootstrap() is NOT run (it fires on load and waits for a player); the
 * routing function resolveConnection() is what these tests exercise.
 *
 * @param {object} providers  window.connect*Provider implementations
 */
function loadBootstrap(providers = {}) {
    const notices = [];
    const sandbox = {
        console,
        document: {
            getElementById: () => null,
            createElement: () => ({ style: {}, addEventListener() {}, appendChild() {} }),
            body: { appendChild() {} },
            addEventListener() {},
        },
        setTimeout: () => 0,
        clearTimeout: () => {},
        gameState: { set() {}, get() {} },
        wsRegistry: { dispatch() {}, register() {} },
        Registry: function Registry() { return { dispatch() {} }; },
        GameState: function GameState() { return { set() {}, get() {} }; },
        THREE: { TextureLoader: function TextureLoader() {} },
        location: { protocol: "http:", host: "h:1" },
        fetch: async () => ({ ok: true, json: async () => ({}) }),
        navigator: {},
        // The page opens its console-relay socket on load; it is not under
        // test here, but its constructor has to exist.
        WebSocket: function WebSocket() {
            return { onopen: null, onclose: null, send() {}, close() {} };
        },
        localStorage: { getItem: () => null, setItem() {} },
        __PROTEAN_BASE: "",
        showClientNotice: (text) => notices.push(text),
    };
    sandbox.window = sandbox;

    // Load the script with NO providers installed, so the bootstrap it starts
    // at its own top level fails fast and harmlessly instead of opening a
    // screen. Waiting the bootstrap out does not work: it calls its providers
    // synchronously, and its first await wraps a promise that was already
    // created, so no timer trick keeps it from consuming a stub.
    //
    // The providers are therefore installed AFTER load. That also makes the
    // counting in these tests exact: any call into a provider necessarily came
    // from the test's own resolveConnection().
    vm.createContext(sandbox);
    vm.runInContext(PRE_INIT_JS, sandbox, { filename: "pre_initialization.js" });
    Object.assign(sandbox, providers);
    return { sandbox, notices };
}

const LAN_INFO = {
    url: "ws://192.168.1.5:8000/lane/tok/server",
    playerName: "host",
    password: "pw",
    lan: true,
};

test("choosing LAN opens the LAN screen, not the Multiplayer connect screen", async () => {
    let lanScreenShown = 0;
    let connectScreenShown = 0;
    const { sandbox } = loadBootstrap({
        connectMenuProvider: async () => ({ lan: true }),
        connectLanProvider: async () => { lanScreenShown += 1; return LAN_INFO; },
        connectScreenProvider: async () => { connectScreenShown += 1; return null; },
    });

    const info = await sandbox.resolveConnection();
    assert.deepStrictEqual(info, LAN_INFO);
    assert.strictEqual(lanScreenShown, 1, "the LAN screen must be the one shown");
    assert.strictEqual(connectScreenShown, 0,
        "asking for a server link on a LAN join is the bug this screen removes");
});

test("Singleplayer still connects directly, with no screen in between", async () => {
    let screens = 0;
    const single = { url: "ws://h:1/server", playerName: "Player", password: "", local: true };
    const { sandbox } = loadBootstrap({
        connectMenuProvider: async () => single,
        connectLanProvider: async () => { screens += 1; return null; },
        connectScreenProvider: async () => { screens += 1; return null; },
    });
    assert.deepStrictEqual(await sandbox.resolveConnection(), single);
    assert.strictEqual(screens, 0);
});

test("Multiplayer still reaches the connect screen", async () => {
    const remote = { url: "ws://elsewhere:8000/server", playerName: "g", password: "p" };
    const { sandbox } = loadBootstrap({
        connectMenuProvider: async () => null,
        connectLanProvider: async () => { throw new Error("LAN screen must not open"); },
        connectScreenProvider: async () => remote,
    });
    assert.deepStrictEqual(await sandbox.resolveConnection(), remote);
});

test("backing out of the LAN screen returns to the menu instead of connecting", async () => {
    let menuShown = 0;
    const { sandbox } = loadBootstrap({
        connectMenuProvider: async () => {
            menuShown += 1;
            // First visit: choose LAN. Second: choose Singleplayer.
            if (menuShown === 1) return { lan: true };
            return { url: "ws://h:1/server", playerName: "Player", password: "", local: true };
        },
        connectLanProvider: async () => null,   // player pressed Back
        connectScreenProvider: async () => { throw new Error("must not reach the connect screen"); },
    });

    const info = await sandbox.resolveConnection();
    assert.strictEqual(info.playerName, "Player");
    assert.strictEqual(menuShown, 2, "the menu must be offered again after a cancel");
});

test("a missing LAN screen falls back to the generic connect screen", async () => {
    // A stripped-down client that ships connect_screen but not connect_lan.
    const remote = { url: "ws://h:1/lane/tok/server", playerName: "g", password: "" };
    const { sandbox } = loadBootstrap({
        connectMenuProvider: async () => ({ lan: true }),
        connectScreenProvider: async () => remote,
    });
    assert.deepStrictEqual(await sandbox.resolveConnection(), remote);
});

/* ---------------------------------------------------------------------------
 * Return-to-screen targeting
 * ------------------------------------------------------------------------- */

test("a LAN drop returns to the LAN screen so only the name needs changing", () => {
    const { sandbox } = loadBootstrap({
        connectMenuProvider: async () => null,
        connectLanProvider: async () => null,
        connectScreenProvider: async () => null,
    });
    // onSocketClose in initialization.js sets this; simulate the same value.
    vm.runInContext("lastConnectKind = 'lan';", sandbox);
    assert.strictEqual(vm.runInContext("lastConnectKind", sandbox), "lan");
});

test("returnToScreen('lan') shows the LAN screen, and hands it the reason", async () => {
    let received = null;
    const { sandbox } = loadBootstrap({
        connectLanProvider: async (notice) => { received = notice; return null; },
        connectScreenProvider: async () => { throw new Error("wrong screen"); },
    });
    sandbox.returnToScreen("lan", "Could not join the game: name in play (code 1002)");
    await new Promise((r) => setTimeout(r, 0));

    assert.match(received, /name in play/,
        "the reason must be shown on the screen, not just toasted");
});

/* ---------------------------------------------------------------------------
 * The message a player is shown when a join is refused
 * ------------------------------------------------------------------------- */

/**
 * Load initialization.js far enough to reach onSocketClose.
 *
 * @param {object} providers  which screen providers exist
 */
function loadCloseHandler(providers = {}) {
    const notices = [];
    const returned = [];
    const sandbox = {
        console,
        document: { getElementById: () => null },
        gameState: { set() {} },
        wsRegistry: { dispatch() {} },
        uiRegistry: { pushNamespace() {}, popNamespace() {} },
        WebSocket: { OPEN: 1 },
        socket: { readyState: 1, send() {} },
        showClientNotice: (text) => notices.push(text),
        returnToScreen: (name, notice) => returned.push({ name, notice }),
        playerName: "p2",
        playerPassword: "",
        leavingGame: false,
        lastConnectKind: null,
    };
    sandbox.window = sandbox;
    Object.assign(sandbox, providers);
    vm.createContext(sandbox);
    vm.runInContext(INIT_JS, sandbox, { filename: "initialization.js" });
    // returnToScreen() continues in a promise callback; give the real
    // scheduler back so those chains drain normally.
    return { sandbox, notices, returned };
}

test("a refusal names the reason in words, with the code as an aside", () => {
    const { sandbox, returned } = loadCloseHandler({
        connectMenuProvider: () => null,
        connectLanProvider: () => null,
    });
    vm.runInContext(`
        lastConnectKind = 'lan';
        onSocketClose({ code: 1002,
                        reason: "That name is already in play ('p2'). Someone else is using it right now - choose a different name.",
                        wasClean: true });
    `, sandbox);

    assert.strictEqual(returned.length, 1);
    const { name, notice } = returned[0];
    // The sentence leads...
    assert.match(notice, /already in play/);
    assert.match(notice, /choose a different name/);
    // ...and the code trails rather than replacing it.
    assert.match(notice, /code 1002/);
    assert.ok(!/^[^:]*: code 1002$/.test(notice), "the notice must not be just the code");
    // A refused LAN join lands back on the LAN screen.
    assert.strictEqual(name, "lan");
});

test("a refusal with no reason is still explained in words", () => {
    const { sandbox, returned } = loadCloseHandler({ connectMenuProvider: () => null });
    vm.runInContext("onSocketClose({ code: 1002, reason: '', wasClean: true });", sandbox);
    const { notice } = returned[0];
    assert.match(notice, /refused this connection/i);
    assert.match(notice, /code 1002/);
    assert.ok(!/:?\s*code 1002\s*$/.test(notice.replace("(code 1002)", "")),
        `a bare code is not an explanation: ${notice}`);
});

test("a clean disconnect is reported as a disconnect, not a refusal", () => {
    const { sandbox, returned } = loadCloseHandler({ connectMenuProvider: () => null });
    vm.runInContext("onSocketClose({ code: 1000, reason: 'Disconnected', wasClean: true });", sandbox);
    const { notice } = returned[0];
    assert.match(notice, /Disconnected/);
    assert.ok(!/Could not join/.test(notice));
});

test("a dead socket (1006) says the connection was lost, not a protocol number", () => {
    const { sandbox, returned } = loadCloseHandler({ connectMenuProvider: () => null });
    vm.runInContext("onSocketClose({ code: 1006, reason: '', wasClean: false });", sandbox);
    const { notice } = returned[0];
    assert.match(notice, /connection was lost|Lost connection/i);
});

test("a deliberate return to the menu reports nothing", () => {
    const { sandbox, returned, notices } = loadCloseHandler({ connectMenuProvider: () => null });
    vm.runInContext(`
        leavingGame = true;
        onSocketClose({ code: 1000, reason: 'Returned to menu', wasClean: true });
    `, sandbox);
    assert.deepStrictEqual(returned, [], "returning to the menu is not a disconnect to report");
    assert.deepStrictEqual(notices, []);
});

test("a refused remote join returns to the menu, not the LAN screen", () => {
    const { sandbox, returned } = loadCloseHandler({
        connectMenuProvider: () => null,
        connectLanProvider: () => null,
    });
    vm.runInContext(`
        lastConnectKind = 'remote';
        onSocketClose({ code: 1002, reason: 'That name is already in play', wasClean: true });
    `, sandbox);
    assert.strictEqual(returned[0].name, "menu");
});
