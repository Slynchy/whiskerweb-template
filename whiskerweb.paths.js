// Locates the whiskerweb framework. A checkout of it is compiled straight from its
// TypeScript source as part of the game (edits to the framework show up on the next
// rebuild; no `npm link`, no separate framework build step); the npm package is used
// as built, like any other dependency.
//
// Looked for, in order:
//   1. $WHISKERWEB_PATH             - any checkout you point at
//   2. ./src/lib/whiskerweb         - the git submodule (`git submodule update --init`)
//   3. ../whiskerweb                - a sibling checkout, for working on both at once
//   4. ./node_modules/whiskerweb    - the npm package (`npm install whiskerweb`)
//
// tsconfig.json lists folders 2 and 3 under "paths" and falls back to the npm package
// the same way; keep the two in sync.
const fs = require("fs");
const path = require("path");

const candidates = [
  process.env.WHISKERWEB_PATH,
  path.resolve(__dirname, "src/lib/whiskerweb"),
  path.resolve(__dirname, "../whiskerweb"),
].filter(Boolean);

const checkout = candidates.find((dir) =>
  fs.existsSync(path.join(dir, "src", "index.ts")),
);
const installed = path.resolve(__dirname, "node_modules", "whiskerweb");
/** True when the framework is the npm package rather than a checkout */
const packaged = !checkout && fs.existsSync(path.join(installed, "package.json"));
const root = checkout || (packaged ? installed : null);

if (!root) {
  throw new Error(
    "whiskerweb not found. Run `git submodule update --init` to fetch its source " +
      "into src/lib/whiskerweb, or `npm install whiskerweb` to use the npm package, " +
      "or set WHISKERWEB_PATH to a checkout.\nLooked in:\n  " +
      [...candidates, installed].join("\n  "),
  );
}

// A checkout's own dependencies (pixi.js, @pixi/3d, ...) are resolved from its
// node_modules first, so the game and the framework always share one copy of Pixi.
// The npm package's dependencies are in the game's node_modules, like its own.
const nodeModules = packaged
  ? path.resolve(__dirname, "node_modules")
  : path.join(root, "node_modules");

/**
 * Throws a helpful error if the framework's dependencies haven't been installed yet.
 * Called by the build, not when this file loads: `npm run framework:install` needs the
 * paths below before those dependencies exist.
 */
function assertDependenciesInstalled() {
  const hasFrameworkDeps = fs.existsSync(path.join(nodeModules, "pixi.js"));
  const hasTemplateDeps = fs.existsSync(
    path.resolve(__dirname, "node_modules", "pixi.js"),
  );
  if (!hasFrameworkDeps && !hasTemplateDeps) {
    throw new Error(
      `whiskerweb's dependencies are not installed. Run \`npm run framework:install\` ` +
        `(or \`npm install\` inside ${root}).`,
    );
  }
}

module.exports = {
  assertDependenciesInstalled,
  packaged,
  /** Folder containing the framework's package.json */
  root,
  /**
   * The framework's TypeScript entry point; "whiskerweb" is aliased to this.
   * Undefined (as is `src`) for the npm package, which is resolved as any package is.
   */
  entry: packaged ? undefined : path.join(root, "src", "index.ts"),
  /**
   * The framework's source folder; deep imports written against the built package
   * ("whiskerweb/dist/engine/...") are aliased here so they keep working
   */
  src: packaged ? undefined : path.join(root, "src"),
  /** Where the framework's dependencies are installed */
  nodeModules,
};
