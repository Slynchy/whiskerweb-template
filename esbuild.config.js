// Builds the template with esbuild.
//
//   node esbuild.config.js            production build into dist/ (minified)
//   node esbuild.config.js --serve    development: rebuild on change, serve dist/ on
//                                     http://localhost:8080 and reload the browser
//
// esbuild compiles TypeScript without type-checking it; `npm run typecheck` does that
// (and `npm run build` runs it first).
const fs = require("fs");
const path = require("path");
const esbuild = require("esbuild");
const framework = require("./whiskerweb.paths");

const serve = process.argv.includes("--serve");
const port = Number(process.env.PORT) || 8080;
const root = __dirname;
const outdir = path.join(root, "dist");
const htmlSource = path.join(root, "src", "index.html");
const assetsSource = path.join(root, "src", "assets");

// Reloads the page after each rebuild; only added to the HTML in --serve mode
const LIVE_RELOAD =
  '<script>new EventSource("/esbuild").addEventListener("change", () => location.reload());</script>';

/**
 * Resolves "whiskerweb" to the framework's TypeScript source (see whiskerweb.paths.js),
 * so it is compiled as part of the game. Deep imports written against the built package
 * ("whiskerweb/dist/engine/...") are pointed at the matching source file.
 */
const frameworkSource = {
  name: "whiskerweb-source",
  setup(build) {
    build.onResolve({ filter: /^whiskerweb$/ }, () => ({
      path: framework.entry,
    }));
    build.onResolve({ filter: /^whiskerweb\/dist\// }, (args) =>
      build.resolve("./" + args.path.slice("whiskerweb/dist/".length), {
        resolveDir: framework.src,
        kind: args.kind,
      }),
    );
  },
};

/**
 * Copies files from one folder to another, skipping any that are already up to date
 * (same size and modification time), so repeat runs cost almost nothing
 */
function syncDir(from, to) {
  if (!fs.existsSync(from)) return;
  fs.mkdirSync(to, { recursive: true });
  for (const entry of fs.readdirSync(from, { withFileTypes: true })) {
    const source = path.join(from, entry.name);
    const target = path.join(to, entry.name);
    if (entry.isDirectory()) {
      syncDir(source, target);
      continue;
    }
    const stat = fs.statSync(source);
    const existing = fs.existsSync(target) ? fs.statSync(target) : null;
    if (
      existing &&
      existing.size === stat.size &&
      existing.mtimeMs === stat.mtimeMs
    ) {
      continue;
    }
    fs.copyFileSync(source, target);
    fs.utimesSync(target, stat.atime, stat.mtime);
  }
}

/** Puts index.html and the assets folder next to the bundle */
function copyStatic() {
  fs.mkdirSync(outdir, { recursive: true });
  let html = fs.readFileSync(htmlSource, "utf8");
  if (serve) html = html.replace("</body>", `${LIVE_RELOAD}\n</body>`);
  fs.writeFileSync(path.join(outdir, "index.html"), html);
  syncDir(assetsSource, path.join(outdir, "assets"));
}

const options = {
  entryPoints: { bundle: path.join(root, "src", "index.ts") },
  outdir,
  bundle: true,
  // One self-contained script: a single request, and it also runs from file:// and
  // inside app webviews, where ES module scripts can be refused.
  // The alternative is `format: "esm"` + `splitting: true` (and type="module" on the
  // script tag), which loads rarely-used code on demand. Measured on this template it
  // saves about 70 KB of 2 MB and costs around 25 extra requests, so it isn't worth it
  // until the game has large optional parts of its own.
  format: "iife",
  platform: "browser",
  target: "es2020",
  // One tsconfig for the game and the framework source alike
  tsconfig: path.join(root, "tsconfig.json"),
  plugins: [frameworkSource],
  // Lets game code import the framework's own dependencies (pixi.js and friends) from
  // the framework's node_modules, so there is only ever one copy of each
  nodePaths: [framework.nodeModules],
  define: {
    "process.env.NODE_ENV": serve ? '"development"' : '"production"',
    // Node's name for the global object, which webpack used to provide and some
    // packages still expect in the browser
    global: "globalThis",
  },
  // A separate .map file, so only a browser with dev tools open downloads it (it is
  // several times the size of the code, which matters when testing on a phone)
  sourcemap: serve ? "linked" : false,
  minify: !serve,
  legalComments: "none",
  logLevel: "info",
};

async function main() {
  framework.assertDependenciesInstalled();
  // Start from an empty dist/, so nothing lingers from earlier builds
  fs.rmSync(outdir, { recursive: true, force: true });
  copyStatic();

  if (!serve) {
    await esbuild.build(options);
    return;
  }

  const ctx = await esbuild.context(options);
  await ctx.watch();
  // esbuild prints the addresses it is serving on. It listens on every network
  // interface, so a phone on the same network can open the "Network" one.
  await ctx.serve({ servedir: outdir, port });

  // esbuild watches the code; watch the static files too. A rebuild after copying them
  // is what tells the browser to reload.
  let pending = null;
  const onStaticChange = () => {
    clearTimeout(pending);
    pending = setTimeout(() => {
      try {
        copyStatic();
        ctx.rebuild().catch(() => {});
      } catch (err) {
        console.error(err);
      }
    }, 100);
  };
  fs.watch(htmlSource, onStaticChange);
  if (fs.existsSync(assetsSource)) {
    fs.watch(assetsSource, { recursive: true }, onStaticChange);
  }

  // WebGPU needs a secure context, which a plain http:// network address is not, so a
  // phone opening that address gets WebGL
  console.log(
    `\n  Phones on the "Network" address run WebGL (WebGPU needs https or localhost).\n` +
      `  For WebGPU on Android: adb reverse tcp:${port} tcp:${port}, then open ` +
      `http://localhost:${port} on the phone.\n`,
  );
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
