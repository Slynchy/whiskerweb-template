// This project's build settings. The build itself is the framework's build/project.js,
// shared by every game made from this template; that file documents each setting.
//
//   npm start                 development: rebuild on change, serve .dev/ on
//                             http://localhost:8080 (or the next free port), reload
//   npm run build             production build into dist/: bundle.js, index.html and
//                             the assets folder
//   npm run build:playable    production build as ONE file, dist/index.html, as
//                             playable-ad networks ask for
//   npm run analyze           what the minified script is made of, by package
//                             (`npm run analyze -- pixi.js` for one package by folder,
//                             `npm run analyze -- --single-file` to count the assets)
//
// esbuild compiles TypeScript without type-checking it; `npm run typecheck` does that
// (and the build scripts run it first).
const path = require("path");
const framework = require("./whiskerweb.paths");
const { createProject } = require(path.join(framework.root, "build", "project.js"));

/**
 * Parts of pixi.js and @pixi/3d to leave out of the bundle (see whiskerweb's
 * build/trim.js for what each choice removes). The template keeps everything:
 *
 *   renderer: "webgl"   drops the WebGPU backend of both libraries and the 2D-canvas
 *                       fallback: about 135 KB minified. The game then always runs on
 *                       WebGL.
 *   drop: [...]         "accessibility", "dom", "filters": optional Pixi systems, about
 *                       35 KB together. Using one that was dropped fails the build.
 *                       "meshopt" is the decoder for meshopt-compressed models (26 KB);
 *                       the build fails if a bundled model needs it.
 *   forbid: [...]       packages that must never be in the bundle (e.g. "firebase" for
 *                       a build that may make no network calls): the build fails,
 *                       naming who imports it.
 *
 * `npm run analyze` shows what the bundle is made of before and after.
 */
const TRIM = { renderer: "auto", drop: [], forbid: [] };

/**
 * How finely the vertex data of embedded models is kept (see whiskerweb's
 * build/embed.js): bits across each mesh's own size for positions, bits per unit for
 * normals and texture coordinates. `false` keeps models exact, at about 2.5 times the
 * size. Only assets that are embedded are affected: the ones the code imports, and in
 * a single-file build the assets folder too.
 */
const MODELS = { position: 14, normal: 9, uv: 12 };

const project = createProject({
  root: __dirname,
  framework,
  port: 8080,
  trim: TRIM,
  models: MODELS,
  // Loaded by path (`path: "models/Fox.glb"`): copied beside the script, or, in a
  // single-file build, embedded whole. A game that must be small imports its assets by
  // name instead, which carries only the ones it uses, and can set this to null.
  assets: "src/assets",
  // For a game that is only ever a playable ad: make `npm run build` a single file too,
  // and fail the build when it outgrows the network's limit.
  singleFile: false,
  // maxBytes: 5 * 1024 * 1024,
  // To refer to imported assets by name, from a generated file (build/manifest.js):
  // manifest: { out: "src/AssetManifest.ts", folders: { models: "MODELS", tex: "TEXTURES" } },
});

module.exports = project;

if (require.main === module) project.run();
