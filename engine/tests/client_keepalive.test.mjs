/**
 * Tests for the client's idle keepalive (engine/client/scripts/main.js) — run:
 *
 *     node --test engine/tests/client_keepalive.test.mjs
 *
 * Why this exists: a hidden browser tab runs no animation frames, and this
 * client produced ALL of its messages from the frame loop. So a player who
 * alt-tabbed went completely silent, the server read that as a dead peer, and
 * both sessions were dropped (the bug this test guards). The keepalive is what
 * proves such a player is still there. Nothing else in the suite executes
 * client JavaScript, and the failure is silent — the game simply stops hearing
 * from a connected player — so it is worth pinning down.
 *
 * The script is a plain browser script (globals, no modules), so it is
 * evaluated in a `vm` context with a stubbed document, timers and WebSocket.
 */
import { test } from "node:test";
import assert from "node:assert";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const MAIN_JS = fs.readFileSync(
    path.join(HERE, "..", "client", "scripts", "main.js"), "utf8");

/** Evaluate main.js in a sandbox that stands in for a hidden browser tab. */
function loadMain() {
    const intervals = [];
    const listeners = new Map();
    const sandbox = {
        console,
        __now: 0,
        performance: { now: () => sandbox.__now },
        // Frames never run: that is exactly what a hidden tab does.
        requestAnimationFrame: () => 0,
        setInterval: (fn) => { intervals.push(fn); return intervals.length; },
        clearInterval: () => {},
        encode: (value) => value,     // identity: this test is about WHAT is sent
        gameState: { set() {}, get() {} },
        wsRegistry: { dispatch() {}, register() {} },
        WebSocket: { OPEN: 1 },
        document: {
            visibilityState: "hidden",
            addEventListener: (type, fn) => listeners.set(type, fn),
        },
    };
    sandbox.window = sandbox;
    sandbox.socket = { readyState: sandbox.WebSocket.OPEN, send() {} };

    vm.createContext(sandbox);
    vm.runInContext(MAIN_JS, sandbox, { filename: "main.js" });
    return { sandbox, intervals, listeners };
}

const keepaliveInterval = (intervals) => intervals[0];

test("a hidden tab keeps talking to the server", () => {
    const { sandbox, intervals } = loadMain();
    const sent = [];
    sandbox.socket.send = (payload) => sent.push(payload);

    // Thirty seconds with no frames. The throttle allows roughly one timer
    // wake-up per second, so the keepalive interval runs about that often.
    for (let second = 0; second < 30; second += 1) {
        sandbox.__now += 1000;
        keepaliveInterval(intervals)();
    }

    assert.ok(sent.length > 0, "a silent client must still send keepalives");
    for (const payload of sent) {
        assert.strictEqual(payload.op, "sync_with_server");
        // Empty: the server forwards params to mods, so anything here would
        // be a live input message rather than a liveness ping.
        assert.strictEqual(Object.keys(payload.params).length, 0, "a keepalive must carry no state");
    }
    // Far from the 20 ticks/second of a live client: only the idle keepalive.
    assert.ok(sent.length <= 30, `sent ${sent.length} messages over 30 seconds`);
});

test("an active client sends no keepalive", () => {
    const { sandbox, intervals } = loadMain();
    const sent = [];
    sandbox.socket.send = (payload) => sent.push(payload);
    // Pretend the frame loop has just sent input.
    vm.runInContext("lastSendAt = performance.now();", sandbox);

    sandbox.__now += 1000;      // still well inside IDLE_KEEPALIVE_MS
    keepaliveInterval(intervals)();

    assert.strictEqual(sent.length, 0);
});

test("coming back to the tab proves the session immediately", () => {
    const { sandbox, listeners } = loadMain();
    const sent = [];
    sandbox.socket.send = (payload) => sent.push(payload);

    sandbox.document.visibilityState = "visible";
    listeners.get("visibilitychange")();

    assert.strictEqual(sent.length, 1);
    assert.strictEqual(Object.keys(sent[0].params).length, 0);
});

test("going away to a hidden tab sends nothing", () => {
    const { sandbox, listeners } = loadMain();
    const sent = [];
    sandbox.socket.send = (payload) => sent.push(payload);

    sandbox.document.visibilityState = "hidden";
    listeners.get("visibilitychange")();

    assert.strictEqual(sent.length, 0);
});

test("nothing is sent on a socket that is not open", () => {
    const { sandbox, intervals, listeners } = loadMain();
    const sent = [];
    sandbox.socket.readyState = 3; // CLOSED
    sandbox.socket.send = (payload) => sent.push(payload);

    sandbox.document.visibilityState = "visible";
    listeners.get("visibilitychange")();
    keepaliveInterval(intervals)();

    assert.deepStrictEqual(sent, []);
});

test("no keepalive is raced ahead of the handshake", () => {
    // main.js is evaluated long before the socket exists. The first time the
    // keepalive sees an open socket it must start its clock, not fire: a
    // message arriving ahead of the server's `init` would be answered to the
    // wrong handshake step.
    const { sandbox, intervals } = loadMain();
    const sent = [];
    sandbox.socket.send = (payload) => sent.push(payload);

    keepaliveInterval(intervals)();     // first sight of the socket
    sandbox.__now += 100;
    keepaliveInterval(intervals)();     // still well inside the idle window

    assert.strictEqual(sent.length, 0);
});
