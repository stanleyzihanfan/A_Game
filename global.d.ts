// Editor-only type declarations for browser globals the engine creates at
// runtime. Nothing here is executed: .d.ts files are invisible to the browser
// and the client loader never reads this file.
//
// Three.js types come from the dev-only `@types/three@0.128.0` package, which
// is pinned to match the exact build the page loads (see frontend.html:
// three.js/r128 via CDN). The types are imported (not referenced as a bare
// global) so the compiler binds them to that package regardless of whether the
// UMD `export as namespace THREE` global is picked up in this configuration.

import type * as THREE from "three";

export {};

declare global {
    interface Window {
        /**
         * Root Three.js scene, created by the `scene_setup` mod
         * (`window.scene = new THREE.Scene()`). Every 3D object in the game
         * hangs off this, so `scene.getObjectByName(...)` is how mods reach
         * named objects such as the `gridFloor` GridHelper.
         */
        scene: THREE.Scene;

        /**
         * Active perspective camera, created by the `scene_setup` mod
         * (`window.camera = new THREE.PerspectiveCamera(...)`). The
         * `player_position` mod drives its position and rotation directly.
         */
        camera: THREE.PerspectiveCamera;

        /**
         * WebGL renderer, created by the `scene_setup` mod. `main.js` uses it
         * for the render loop and pointer-lock checks (`domElement`).
         */
        renderer: THREE.WebGLRenderer;
    }
}
