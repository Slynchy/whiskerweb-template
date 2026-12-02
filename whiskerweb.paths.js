// Locates the whiskerweb framework source, so the template compiles it straight from
// TypeScript (edits to the framework show up on the next rebuild; no `npm link`, no
// separate framework build step).
//
// Looked for, in order:
//   1. $WHISKERWEB_PATH             - any checkout you point at
//   2. ./src/lib/whiskerweb         - the git submodule (`git submodule update --init`)
//   3. ../whiskerweb                - a sibling checkout, for working on both at once
//
// tsconfig.json lists the same two folders under "paths"; keep them in sync.
const fs = require("fs");
const path = require("path");

const candidates = [
  process.env.WHISKERWEB_PATH,
  path.resolve(__dirname, "src/lib/whiskerweb"),
  path.resolve(__dirname, "../whiskerweb"),
].filter(Boolean);

const root = candidates.find((dir) =>
  fs.existsSync(path.join(dir, "src", "index.ts")),
);

if (!root) {
  throw new Error(
    "whiskerweb source not found. Run `git submodule update --init` to fetch it " +
      "into src/lib/whiskerweb, or set WHISKERWEB_PATH to a checkout.\nLooked in:\n  " +
      candidates.join("\n  "),
  );
}

// The framework's own dependencies (pixi.js, @pixi/3d, ...) are resolved from its
// node_modules first, so the game and the framework always share one copy of Pixi.
const nodeModules = path.join(root, "node_modules");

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
  /** Folder containing the framework's package.json */
  root,
  /** The framework's TypeScript entry point; "whiskerweb" is aliased to this */
  entry: path.join(root, "src", "index.ts"),
  /**
   * The framework's source folder; deep imports written against the built package
   * ("whiskerweb/dist/engine/...") are aliased here so they keep working
   */
  src: path.join(root, "src"),
  /** Where the framework's dependencies are installed */
  nodeModules,
};
