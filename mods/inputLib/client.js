// -- Input delegation seam ------------------------------------------------------
// Mirrors the engine's window.inputMod contract (see engine/client/scripts/
// main.js). The engine's fallback handlers defer to window.inputMod when it owns
// input. BUT this mod IS that owner, so its own handlers must NOT suppress
// themselves. We distinguish our own claim (id === SELF_ID) from a DIFFERENT
// owner (e.g. another touch input mod that reclaims window.inputMod), and only
// defer to a foreign owner.
const SELF_ID = "inputLib";
// Touch detection. Also lets you force the touch UI on a desktop browser
// by opening the page with ?touch=1 (e.g. http://localhost:8000/?touch=1).
const IS_TOUCH =
    window.matchMedia("(pointer: coarse)").matches ||
    navigator.maxTouchPoints > 0 ||
    location.search.includes("touch=1");

// The engine's fallback in main.js checks `window.inputMod` and defers whenever
// ANY mod owns input. We claim ownership here so the engine's fallback stands
// down (no double-handling). A later (e.g. touch) input mod can override
// window.inputMod to reclaim ownership.
window.inputMod = { ownsInput: () => true, id: SELF_ID };

/**
 * True only when a DIFFERENT mod owns gameplay input.
 *
 * Our own claim (id === SELF_ID) is treated as "we are active" and does NOT
 * suppress our handlers.
 * @returns {boolean} True if a foreign input mod owns gameplay input
 */
function otherInputOwner() {
    if (!window.inputMod) return false;
    if (window.inputMod.id === SELF_ID) return false; // our own claim — stay active
    if (typeof window.inputMod.ownsInput === "function")
        return !!window.inputMod.ownsInput();
    return !!window.inputMod.active;
}

const SCROLL_DIALATION = 0.005;
const SENSITIVITY = 0.002; // radians per pixel

// -- Touch tuning ---------------------------------------------------------------
// A finger drag covers far fewer "pixels" than a mouse around the pointer-lock
// origin, so the per-pixel factor is larger to keep the turn rate comfortable.
const TOUCH_LOOK_SENSITIVITY = 0.005; // radians per pixel dragged
// The look zone is the right half of the screen; a drag from its far edge to
// its near edge is this fraction of the screen width.
const TOUCH_LOOK_ZONE_FRACTION = 0.5;
// A joystick drag beyond its base (in px) pushes the knob out by at most this
// many px; past it the knob pins to the rim.
const JOY_MAX_DISTANCE = 50;
// Convert the joystick vector to the -1..1 range player_position reads.
const JOY_DEADZONE = 0.02;
// The +/- speed buttons are repeat-while-held: apply once per interval.
const SPEED_STEP_DELAY = 350; // ms before the first repeat
const SPEED_STEP_INTERVAL = 90; // ms between repeats while held
const SPEED_STEP_FACTOR = 1.2; // speed *= this per step
const SPEED_MIN = 0.5; // units/sec floor, so speed can never pin at 0

// Touch-only resources. Declared at module scope (not inside the touch branch)
// because the core:on_disconnect handlers below run long after this script has
// finished evaluating and must still be able to see/tear them down.
let touchView = null;
let touchLink = null;
let touchStyleId = null;
// Set once mountTouch() succeeds, so the resize handler knows whether it has
// (or had) an overlay to restore. Pointers are tracked ourselves rather than
// relying on the CSS :active pseudo-class, which mobile browsers do not keep
// applied while a finger rests on an element.
//   key:  pointerId -> the .touch-btn it went down on (drives the pressed look)
//   action: pointerId -> the data-action button it went down on (held repeat)
const touchPointers = new Map();
const actionPointers = new Map();
let touchMounted = false;

// Live gesture state. Touch is multi-touch: look, joystick and buttons can each
// be held by a DIFFERENT finger, so every gesture is keyed by its own pointerId
// and released independently. All of it is module scope (inner functions assign
// to these names) so teardownTouch() can reset them after a disconnect.
let lookPointerId = null;
let lookLastX = 0;
let lookLastY = 0;
let lookSpan = null; // look zone width in px, captured when the drag starts
let joyPointerId = null;
let joyCenterX = 0; // base centre, captured on grab (layout may settle later)
let joyCenterY = 0;
let joyEl = null;
const actionTimers = new Map(); // pointerId -> { delay, interval } handles

// ----------------------Helpers----------------------

/**
 * Fetch text file from server
 * @param {string} path - file path
 * @returns {Promise<string>} contents of text file
 */
async function loadText(path) {
    const res = await fetch(path, { cache: "no-store" });
    if (!res.ok) throw new Error(`Could not load ${path} (HTTP ${res.status})`);
    return res.text();
}

/**
 * Sets the status of a key
 * @param {string} code - String name of key
 * @param {boolean} down - If it is pressed
 */
function setKey(code, down) {
    gameState.set(["core:keys", code], down, true);
}

/**
 * Sets the look direction of the player in game state
 * @param {number} dx - delta horizontal distance
 * @param {number} dy - delta vertical distance
 * @param {number} sensitivity - sensitivity factor
 */
function applyLook(dx, dy, sensitivity) {
    let yaw = gameState.get(["core:playerData", "yaw"]);
    let pitch = gameState.get(["core:playerData", "pitch"]);
    yaw -= dx * sensitivity;
    pitch -= dy * sensitivity;
    pitch = Math.max(-Math.PI / 2 + 0.01, Math.min(Math.PI / 2 - 0.01, pitch));
    gameState.set(["core:playerData", "yaw"], yaw);
    gameState.set(["core:playerData", "pitch"], pitch);
}

/**
 * Set the speed
 * @param {number} delta - delta distance
 * @param {number} sensitivity - sensitivity factor
 */
function changeSpeed(delta, sensitivity) {
    let speed = gameState.get(["core:playerData", "speed"], 8);
    speed -= delta * sensitivity;
    speed = Math.max(speed, 0);
    gameState.set(["core:playerData", "speed"], speed);
    // #debug only exists in the engine frontend page; a bare getElementById()
    // would throw TypeError off that page and abort the calling handler.
    const debugEl = document.getElementById("debug");
    if (debugEl) debugEl.textContent = "Speed: " + speed;
    return speed;
}

/**
 * Per-pixel look sensitivity for the touch drag zone.
 *
 * A drag is measured against the zone's WIDTH, so the effective rate is scaled
 * by the device's aspect ratio: a full drag across the zone in landscape turns
 * faster than the same drag on a narrow portrait screen, instead of the turn
 * amount depending only on the raw pixel count.
 * @param {number} span - drag span in px (the look zone's width)
 * @returns {number} radians per pixel
 */
function dynamicLookSensitivity(span) {
    const aspect = window.innerWidth / Math.max(1, window.innerHeight);
    // A 1.6 landscape aspect (a phone held sideways) reproduces
    // TOUCH_LOOK_SENSITIVITY; portrait halves it, very wide screens gain up to
    // 2x. span guards the division when the zone has not been measured.
    const aspectScale = Math.min(2, Math.max(0.5, aspect / 1.6));
    return TOUCH_LOOK_SENSITIVITY * aspectScale * (360 / Math.max(1, span));
}

if (!IS_TOUCH) {
    // -- Keyboard handlers ----------------------------------------------------------
    // Keydown/keyup are only processed for gameplay when the game screen is focused.
    // isGameFocused() is renderer-specific, so it lives in the scene_setup mod and is
    // exposed on `window` (streams in AFTER this mod). We resolve it lazily at
    // runtime, so it is safe to reference here without it being defined yet.
    //
    // Every listener below goes through uiRegistry.register_listener() rather than
    // a raw document.addEventListener(). That is what makes this mod's input
    // REPLACEABLE and REMOVABLE by an addon mod: a raw listener is a closure with
    // no handle, so nobody — not even this mod — could ever uninstall it. The name
    // is the public contract; an addon addresses these as
    // "inputLib:desktop_keydown" etc. Renaming one is a breaking change and needs
    // a major version bump (see the modding docs on handler/listener names).
    uiRegistry.register_listener(document, "keydown", (e) => {
        // If a different (touch) input mod owns gameplay input, let it handle it.
        if (otherInputOwner()) return;
        // Pass the event through when the scene mod hasn't loaded yet
        // (window.isGameFocused undefined, e.g. login screen) OR the focused
        // element is not the game screen (e.g. a text input).
        if (!window.isGameFocused || !window.isGameFocused()) return;
        setKey(e.code, true);
        e.preventDefault();
        wsRegistry.dispatch("core:keydown", gameState);
    }, "desktop_keydown");

    uiRegistry.register_listener(document, "keyup", (e) => {
        if (otherInputOwner()) return;
        if (!window.isGameFocused || !window.isGameFocused()) return;
        setKey(e.code, false);
        wsRegistry.dispatch("core:keyup", gameState);
    }, "desktop_keyup");

    // -- Mouse look (pointer lock) ---------------------------------------------------
    // The renderer's canvas is created by the scene_setup mod, which loads AFTER this
    // mod. ensurePointerLock() is renderer-specific, so it lives in scene_setup and is
    // exposed on `window`; the render loop calls it lazily via window.ensurePointerLock
    // (which only runs after the scene mod streams in, so the canvas exists by then).
    uiRegistry.register_listener(document, "mousemove", (e) => {
        if (otherInputOwner()) return;
        if (
            !window.renderer ||
            document.pointerLockElement !== window.renderer.domElement
        )
            return;
        applyLook(e.movementX, e.movementY, SENSITIVITY);
    }, "desktop_mousemove");

    // -- Mouse wheel (movement speed) ------------------------------------------------
    uiRegistry.register_listener(document, "wheel", (e) => {
        if (otherInputOwner()) return;
        changeSpeed(e.deltaY, SCROLL_DIALATION);
    }, "desktop_wheel");
} else {
    // -- Touch Handlers --------------------------------------------------------------
    // Wrapped in an async IIFE: the engine eval()s mod scripts as CLASSIC
    // scripts, where a top-level `await` is a SyntaxError that would abort this
    // whole file (taking the keyboard/mouse handlers with it). The IIFE keeps
    // the await inside an async function.
    //
    // The namespace is active only during this eval, so everything that needs
    // the mod's namespace (createView / register_style) is done BEFORE the
    // first await. Mounting happens after it, via the bound handle (which
    // re-enters the namespace itself), so runtime mounts work too.

    // Touch HTML lives in touch.html; the builder caches the fetched markup so
    // a remount (see the resize handler) never refetches or reparses it.
    let touchHTML = null;

    /**
     * Idempotent teardown. Safe to call more than once: a disconnect can fire
     * without a prior mount, and the resize handler remounts independently.
     *
     * What is cleared vs kept matters:
     *  - touchView is intentionally NOT cleared: it is the bound handle
     *    mountTouch() calls to rebuild, and it is reusable after unmount().
     *  - touchLink / touchStyleId ARE cleared: they are replaced by
     *    ensureTouchStyles() the next time we mount, so both sides of a
     *    teardown->remount cycle agree on who owns them.
     *  - The TOUCH LISTENERS are removed here. They are registered through
     *    uiRegistry, so unlike raw addEventListener() calls they can actually be
     *    detached. Removing them on disconnect stops a stale handler from writing
     *    key state while we are offline; they are re-registered by
     *    ensureTouchListeners() on the next mount, so no duplicate stacking.
     *  - Every ACTIVE GESTURE is released here too. A disconnect can land with a
     *    finger still on a button or the joystick; without an explicit release
     *    the key would stay true in gameState and the player would keep walking
     *    once the overlay came back.
     */
    function teardownTouch() {
        releaseAllGestures();
        touchPointers.clear();
        actionPointers.clear();
        if (touchView) touchView.unmount(); // removes the DOM nodes we appended
        touchMounted = false;
        if (touchLink) touchLink.remove();
        touchLink = null;
        if (touchStyleId) document.getElementById(touchStyleId)?.remove();
        touchStyleId = null;
        for (const name of TOUCH_LISTENER_NAMES) {
            uiRegistry.unregister_listener(name);
        }
    }

    /**
     * (Re)create the stylesheet link + pressed-state rules the overlay needs to
     * render correctly.
     *
     * Called from mountTouch(), NOT once at load, so a remount after teardown
     * restores styling too — otherwise the controls come back unstyled (no fixed
     * positioning, no pressed colour). Idempotent: a no-op if both are already
     * in place.
     */
    function ensureTouchStyles() {
        if (!touchLink) {
            touchLink = document.createElement("link");
            touchLink.rel = "stylesheet";
            touchLink.href = "/inputLib/touch.css";
            document.head.appendChild(touchLink);
        }
        // Pressed-state rules. The #ui-root prefix outranks the base
        // `.touch-btn { background: ... }` rule in touch.css, and .is-pressed
        // (set by the pointer handlers) survives the browser dropping :active
        // while a finger is still down, as mobile browsers do.
        // register_style() replaces in place for a fixed id, so calling it
        // again on every mount is safe and never duplicates the element.
        touchStyleId = uiRegistry.register_style(
            `
#ui-root .touch-btn.is-pressed,
#ui-root .touch-btn:active {
    background: rgba(42, 170, 102, 0.7);
    border-color: rgba(150, 255, 190, 0.9);
    transform: scale(0.94);
}
/* The look zone sits above the buttons in DOM order; keep the buttons tappable. */
.touch-look { z-index: 0; }
.touch-buttons, .touch-joy { z-index: 1; }
`,
            "ui-style-inputLib-touch-press",
        );
    }

    /**
     * Mount the overlay into #ui-root.
     *
     * Idempotent: a no-op while already mounted, so repeated resize/orientation
     * events never stack copies. Owns EVERYTHING the overlay needs to render:
     * styles, then the DOM.
     */
    function mountTouch() {
        if (touchMounted) return;
        if (!touchHTML) {
            console.warn("[inputLib] touch UI not mounted yet: markup not loaded.");
            return;
        }
        if (!touchView) {
            console.error("[inputLib] touch UI handle missing; cannot mount.");
            return;
        }
        ensureTouchStyles();
        const el = touchView.mount();
        if (!el) {
            console.error("[inputLib] touch UI could not mount (no #ui-root).");
            return;
        }
        touchMounted = true;
        ensureTouchListeners();
        console.log("[inputLib] touch UI mounted.");
    }

    (async () => {
        //Register html while namespace is active & mount once html is received.
        // Styles are NOT set up here: mountTouch() owns them, so they come back
        // on every remount. createView() must stay here (before the await)
        // because it captures the namespace that is only active during eval().
        touchView = uiRegistry.createView("touch_ui", () => touchHTML);
        try {
            touchHTML = await loadText("/inputLib/touch.html");
            mountTouch();
        } catch (err) {
            console.error("[inputLib] touch UI failed to load:", err);
        }
    })();

    // Names of every listener this branch owns. Declared up front so teardown can
    // remove them without repeating string literals, and so the public contract
    // (an addon may overwrite any of these by name) is readable in one place.
    //
    // These are BOUND (bindName) while the namespace is still active, so they are
    // the fully-qualified forms ("inputLib:touch_pointerdown"). This is required,
    // not cosmetic: mountTouch()/teardownTouch() run AFTER the eval has finished
    // (the mount happens after an await, and teardown runs on disconnect), when
    // the namespace stack is empty. An unqualified name at that point throws
    // "Cannot use unqualified UI name ... outside of mod code".
    // Bound (fully-qualified) listener names, resolved once while the namespace is
    // active. The object keys are the short, human-readable contract; the values
    // are what the registry needs at runtime.
    const TOUCH_LISTENERS = {
        pointerdown: uiRegistry.bindName("touch_pointerdown"),
        pointerup: uiRegistry.bindName("touch_pointerup"),
        pointercancel: uiRegistry.bindName("touch_pointercancel"),
        lostpointercapture: uiRegistry.bindName("touch_lostpointercapture"),
        pointermove: uiRegistry.bindName("touch_pointermove"),
        lookDown: uiRegistry.bindName("touch_look_down"),
        gestureUp: uiRegistry.bindName("touch_gesture_up"),
        gestureCancel: uiRegistry.bindName("touch_gesture_cancel"),
        gestureLost: uiRegistry.bindName("touch_gesture_lost"),
        joystickDown: uiRegistry.bindName("touch_joystick_down"),
    };
    const TOUCH_LISTENER_NAMES = Object.values(TOUCH_LISTENERS);

    /**
     * Attach the touch listeners exactly once.
     *
     * Registration is idempotent: register_listener() replaces by name, so a
     * second call is harmless, but we skip the work when the names are already
     * live.
     */
    function ensureTouchListeners() {
        if (uiRegistry.get_listener(TOUCH_LISTENERS.pointerdown)) return;

        // -- Buttons (+ / - speed) ----------------------------------------------------
        // data-action buttons are repeat-while-held: apply once on press, then
        // again on a timer until released. The timer is tracked per pointerId so
        // two fingers on the two buttons never share one repeat handle.
        uiRegistry.register_listener(document, "pointerdown", (e) => {
            if (otherInputOwner()) return;
            const btn = e.target.closest?.(".touch-btn");
            if (!btn) return;
            touchPointers.set(e.pointerId, btn);
            btn.classList.add("is-pressed");
            const code = btn.dataset.key;
            if (code) {
                setKey(code, true);
                wsRegistry.dispatch("core:keydown", gameState);
            }
            // Directional speed buttons repeat while held; the press also fires
            // the first step immediately so a quick tap is never a no-op.
            const action = btn.dataset.action;
            if (action) {
                actionPointers.set(e.pointerId, btn);
                stepSpeedAction(action);
                startActionRepeat(e.pointerId, action);
            }
            // Keep receiving this finger's events even if it leaves the button.
            try {
                btn.setPointerCapture(e.pointerId);
            } catch (_) {
                /* capture is best-effort */
            }
            e.preventDefault();
        }, TOUCH_LISTENERS.pointerdown);

        // pointerup fires on the element even without capture; pointercancel covers
        // the OS stealing the touch (gesture, incoming call, app switch), and
        // lostpointercapture is the backstop. All three must FLUSH the key state:
        // pointercancel gives one event and no more moves, so a missed release
        // leaves the key stuck true and the player walking forever.
        uiRegistry.register_listener(document, "pointerup", releaseTouchPointer, TOUCH_LISTENERS.pointerup);
        uiRegistry.register_listener(document, "pointercancel", releaseTouchPointer, TOUCH_LISTENERS.pointercancel);
        uiRegistry.register_listener(document, "lostpointercapture", releaseTouchPointer, TOUCH_LISTENERS.lostpointercapture);

        // -- Look (drag on the right half) ---------------------------------------------
        uiRegistry.register_listener(document, "pointerdown", (e) => {
            if (otherInputOwner()) return;
            // Only the first finger on the look zone drives the camera; a second
            // finger landing there must not fight it for the same yaw/pitch.
            if (lookPointerId !== null) return;
            if (!e.target.closest?.("[data-look]")) return;
            lookPointerId = e.pointerId;
            lookLastX = e.clientX;
            lookLastY = e.clientY;
            // The zone is the right half of the screen, so the factor below makes
            // a drag across it turn an amount that depends on ASPECT, not on the
            // device's pixel width (a phone and a tablet then feel the same).
            lookSpan = Math.max(1, window.innerWidth * TOUCH_LOOK_ZONE_FRACTION);
            e.preventDefault();
        }, TOUCH_LISTENERS.lookDown);

        // Move/up/cancel are global, not per-button: every gesture ends through
        // this one handler, so a finger that slides off its control still gets
        // released.
        uiRegistry.register_listener(document, "pointermove", (e) => {
            if (otherInputOwner()) return;
            updateLook(e);
            updateJoystick(e);
        }, TOUCH_LISTENERS.pointermove);

        uiRegistry.register_listener(document, "pointerup", releaseGesture, TOUCH_LISTENERS.gestureUp);
        uiRegistry.register_listener(document, "pointercancel", releaseGesture, TOUCH_LISTENERS.gestureCancel);
        // Some browsers stop sending moves once a touch is cancelled mid-drag;
        // losing the capture is the last chance to snap the stick back.
        uiRegistry.register_listener(document, "lostpointercapture", releaseGesture, TOUCH_LISTENERS.gestureLost);

        // -- Joystick -----------------------------------------------------------------
        // Claims the stick and captures its centre. Movement is driven by the
        // shared pointermove handler above, so the drag itself is not wired here.
        uiRegistry.register_listener(document, "pointerdown", (e) => {
            if (otherInputOwner()) return;
            if (joyPointerId !== null) return;
            const base = e.target.closest?.("[data-joy]");
            if (!base) return;
            joyPointerId = e.pointerId;
            joyEl = base;
            // Capture the centre NOW: where the base is on screen is what the drag
            // is measured from, and it may not be settled when the HTML mounts.
            const rect = base.getBoundingClientRect();
            joyCenterX = rect.left + rect.width / 2;
            joyCenterY = rect.top + rect.height / 2;
            // Claim the finger so the knob keeps following it off the base.
            try {
                base.setPointerCapture(e.pointerId);
            } catch (_) {
                /* capture is best-effort */
            }
            applyJoystick(e.clientX, e.clientY, false);
            e.preventDefault();
        }, TOUCH_LISTENERS.joystickDown);
    }

    // -- Speed buttons ---------------------------------------------------------------
    /**
     * Apply one step of a data-action speed button.
     *
     * Both directions are MULTIPLICATIVE so they are exact inverses of each
     * other (+ then - returns to the original) and the feel is even across the
     * whole range. They are written directly rather than through changeSpeed()
     * because that helper is additive (wheel deltas), which would make a press
     * scale with the current speed.
     * @param {string} action - The button's data-action ("speed-up"/"speed-down")
     */
    function stepSpeedAction(action) {
        let speed = gameState.get(["core:playerData", "speed"], 8);
        if (action === "speed-up") {
            speed *= SPEED_STEP_FACTOR;
        } else if (action === "speed-down") {
            speed /= SPEED_STEP_FACTOR;
            // A multiplicative step never reaches 0, so this only guards against
            // an already-near-zero value (e.g. set by the wheel elsewhere).
            speed = Math.max(speed, SPEED_MIN);
        } else {
            return;
        }
        gameState.set(["core:playerData", "speed"], speed);
        const debugEl = document.getElementById("debug");
        if (debugEl) debugEl.textContent = "Speed: " + speed;
    }

    /**
     * Start (or restart) the hold-to-repeat timer for a speed button.
     * @param {number} pointerId - Pointer id owning the press
     * @param {string} action - The button's data-action ("speed-up"/"speed-down")
     */
    function startActionRepeat(pointerId, action) {
        stopActionRepeat(pointerId);
        const rec = { delay: null, interval: null };
        rec.delay = setTimeout(() => {
            rec.interval = setInterval(() => {
                if (otherInputOwner()) return stopActionRepeat(pointerId);
                stepSpeedAction(action);
            }, SPEED_STEP_INTERVAL);
        }, SPEED_STEP_DELAY);
        actionTimers.set(pointerId, rec);
    }

    /**
     * Stop the repeat timer for one pointer, if any. Idempotent.
     * @param {number} pointerId - Pointer id whose timer to stop
     */
    function stopActionRepeat(pointerId) {
        const rec = actionTimers.get(pointerId);
        if (!rec) return;
        if (rec.delay) clearTimeout(rec.delay);
        if (rec.interval) clearInterval(rec.interval);
        actionTimers.delete(pointerId);
    }

    // -- Look ------------------------------------------------------------------------
    /**
     * Apply a look drag for the finger that owns the look zone.
     * @param {PointerEvent} e - The pointermove event
     */
    function updateLook(e) {
        if (lookPointerId !== e.pointerId) return;
        // movementX/Y is a MOUSE concept: on touch it is usually 0 (or coalesced
        // oddly), so the delta is computed from our own last point.
        const dx = e.clientX - lookLastX;
        const dy = e.clientY - lookLastY;
        lookLastX = e.clientX;
        lookLastY = e.clientY;
        if (dx === 0 && dy === 0) return;
        const sensitivity = dynamicLookSensitivity(lookSpan);
        applyLook(dx, dy, sensitivity);
    }

    // -- Joystick --------------------------------------------------------------------
    /**
     * Push the joystick knob to follow the finger and drive movement.
     * @param {PointerEvent} e - The pointermove event
     */
    function updateJoystick(e) {
        if (joyPointerId !== e.pointerId) return;
        applyJoystick(e.clientX, e.clientY, true);
    }

    /**
     * Shared joystick core for the press and the drag: move the knob, then write
     * the movement keys the player_position mod reads (KeyW/A/S/D) from the
     * stick vector.
     * @param {number} x - finger clientX
     * @param {number} y - finger clientY
     * @param {boolean} dispatch - whether to fire keydown/keyup hooks
     */
    function applyJoystick(x, y, dispatch) {
        let dx = x - joyCenterX;
        let dy = y - joyCenterY;
        const distance = Math.hypot(dx, dy);
        if (distance > JOY_MAX_DISTANCE) {
            // Clamp to the rim so the knob never flies off the base.
            const k = JOY_MAX_DISTANCE / distance;
            dx *= k;
            dy *= k;
        }
        setKnobOffset(dx, dy);

        const nx = dx / JOY_MAX_DISTANCE;
        const ny = dy / JOY_MAX_DISTANCE;
        const magnitude = Math.hypot(nx, ny);
        // Inside the deadzone the stick is treated as centred, which releases
        // every direction key — that is what makes the player stop when the
        // finger returns to the middle without lifting.
        if (magnitude < JOY_DEADZONE) {
            setJoystickKeys(null, dispatch);
            return;
        }
        // Each axis only registers past the deadzone, so a straight vertical
        // push does not also drift sideways. The comparison is `<=` on purpose:
        // it matches the early return above, so a tiny drag can never pass the
        // magnitude test and then still register on an axis.
        const dir = {
            x: Math.abs(nx) <= JOY_DEADZONE ? 0 : Math.sign(nx),
            y: Math.abs(ny) <= JOY_DEADZONE ? 0 : Math.sign(ny),
        };
        if (dir.x === 0 && dir.y === 0) return setJoystickKeys(null, dispatch);
        setJoystickKeys(dir, dispatch);
    }

    /**
     * Map a stick direction onto the movement keys. Any direction that is no
     * longer active is RELEASED, so sliding from forward to left cannot leave
     * KeyW stuck down alongside KeyA.
     * @param {{x:number,y:number}|null} dir - current direction, or null to release
     * @param {boolean} dispatch - whether to fire keydown/keyup hooks
     */
    function setJoystickKeys(dir, dispatch) {
        // Screen up (negative y) is forward.
        const wanted = {
            KeyW: !!dir && dir.y < 0,
            KeyS: !!dir && dir.y > 0,
            KeyA: !!dir && dir.x < 0,
            KeyD: !!dir && dir.x > 0,
        };
        for (const [code, shouldBeDown] of Object.entries(wanted)) {
            const isDown = gameState.isKeyDown(code);
            if (isDown === shouldBeDown) continue;
            setKey(code, shouldBeDown);
            if (dispatch)
                wsRegistry.dispatch(shouldBeDown ? "core:keydown" : "core:keyup", gameState);
        }
    }

    /**
     * Move the knob via the --dx/--dy CSS variables touch.css reads.
     * @param {number} dx - Horizontal knob offset in px
     * @param {number} dy - Vertical knob offset in px
     */
    function setKnobOffset(dx, dy) {
        const knob = joyEl && joyEl.querySelector("[data-knob]");
        if (!knob) return;
        knob.style.setProperty("--dx", `${dx}px`);
        knob.style.setProperty("--dy", `${dy}px`);
    }

    /**
     * Recentre the knob. Harmless when there is no joystick mounted.
     */
    function resetKnob() {
        if (!joyEl) return;
        setKnobOffset(0, 0);
    }

    // -- Release ----------------------------------------------------------------------
    /**
     * Release handler for a BUTTON press: the pressed look, its key state, and
     * its hold-to-repeat timer.
     *
     * Hoisted so ensureTouchListeners() can reference it.
     * @param {PointerEvent} e - The pointerup/pointercancel/lostpointercapture event
     */
    function releaseTouchPointer(e) {
        const btn = touchPointers.get(e.pointerId);
        if (!btn) return;
        touchPointers.delete(e.pointerId);
        btn.classList.remove("is-pressed");
        stopActionRepeat(e.pointerId);
        actionPointers.delete(e.pointerId);
        if (btn.dataset.key) {
            setKey(btn.dataset.key, false);
            // Release dispatches keyup, not keydown — the hook contract in
            // engine/docs/hooks.md states gameState already holds the released
            // key's state before the hook fires.
            wsRegistry.dispatch("core:keyup", gameState);
        }
    }

    /**
     * Release handler for the LOOK and JOYSTICK gestures.
     *
     * Every up/cancel/lost event routes here, so a single guarded call cannot
     * leave a gesture half released: the look finger simply stops, and the stick
     * snaps back to centre and RELEASES its keys (otherwise the joystick's KeyW
     * would stick down).
     * @param {PointerEvent} e - The pointerup/pointercancel/lostpointercapture event
     */
    function releaseGesture(e) {
        if (e.pointerId === lookPointerId) {
            lookPointerId = null;
            lookSpan = null;
        }
        if (e.pointerId === joyPointerId) {
            joyPointerId = null;
            // Re-centre BEFORE dropping the node reference, or the knob stays
            // stuck out at the rim until the next grab.
            setJoystickKeys(null, true);
            resetKnob();
            joyEl = null;
        }
    }

    /**
     * Release EVERY gesture at once, for teardown.
     *
     * Unlike releaseGesture() this fires no hooks: teardown runs on disconnect,
     * so the socket is already gone and only the local key/gesture state still
     * needs to be flushed.
     */
    function releaseAllGestures() {
        for (const pointerId of [...actionTimers.keys()]) stopActionRepeat(pointerId);
        lookPointerId = null;
        lookSpan = null;
        if (joyPointerId !== null) {
            setJoystickKeys(null, false);
            joyPointerId = null;
        }
        resetKnob();
        joyEl = null;
        actionPointers.clear();
    }

    // -- Remount after layout changes ------------------------------------------------
    /**
     * Remount the touch overlay after a debounced layout change.
     *
     * Rotation (and any viewport resize) can tear the overlay down: a transient
     * socket close fires core:on_disconnect, and uiRegistry has no client-side
     * lifecycle hook to bring it back. Remount here so the controls return the
     * next time a resize/resolution settles, instead of needing a page reload.
     */
    let resizeTimer = null;
    function onViewportChange() {
        if (resizeTimer) clearTimeout(resizeTimer);
        resizeTimer = setTimeout(() => {
            resizeTimer = null;
            mountTouch();
        }, 150);
    }
    // Deliberately NOT in TOUCH_LISTENER_NAMES and registered outside
    // ensureTouchListeners(): these must SURVIVE teardownTouch(). They are what
    // brings the overlay back after a disconnect-induced teardown, so removing
    // them in teardown would strand the user with no controls until a reload.
    uiRegistry.register_listener(window, "resize", onViewportChange, "touch_resize");
    uiRegistry.register_listener(window, "orientationchange", onViewportChange, "touch_orientationchange");

    // Touch-only cleanup: on desktop this mod has no overlay, so it must not
    // touch touchView/touchLink there.
    /**
     * @param {GameState} gameState
     * @param {Registry} wsRegistry
     */
    wsRegistry.register_handler(
        "core:on_disconnect",
        (gameState, wsRegistry) => teardownTouch(),
        "touch_cleanup",
    );
}

console.log(
    IS_TOUCH
        ? "[inputLib] touch input handlers registered (look + joystick + buttons)."
        : "[inputLib] full input handlers registered (keyboard + mouse + wheel).",
);
