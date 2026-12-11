# whiskerweb-template

A starting point for games made with [WhiskerWeb](https://github.com/Slynchy/whiskerweb), a TypeScript ECS framework on PixiJS v8 with 2D and 3D rendering. The framework is a git submodule (`src/lib/whiskerweb`) and is compiled from source along with the game, so there is nothing to build or link separately.

## Getting started

```bash
git clone https://github.com/Slynchy/whiskerweb-template.git
cd whiskerweb-template
npm run setup
npm start
```

`npm run setup` fetches the submodule and installs the template's and the framework's dependencies.

### Submodule or npm package

The framework can come from either place, and every command works the same with both:

| | Set up with | The framework is |
|---|---|---|
| Git submodule (the default) | `npm run setup` | its TypeScript source in `src/lib/whiskerweb`, compiled as part of the game. An edit to it shows up on the next rebuild, and the game is pinned to an exact commit. |
| npm package | `npm run setup:npm` | the published `whiskerweb` package in `node_modules`, added to `package.json` and updated like any other dependency. |

A fetched submodule wins over an installed package, so to move a clone from the submodule to the package, empty the submodule as well: `git submodule deinit -f src/lib/whiskerweb`, then `npm run setup:npm`. A game that settles on the package can delete the submodule for good (`git rm src/lib/whiskerweb`).

## Commands

| Command | What it does |
|---|---|
| `npm start` | Development: rebuilds on change, serves `.dev/` on http://localhost:8080 (or the next free port), reloads the browser |
| `npm run build` | Type-checks, then makes a production build in `dist/`: `bundle.js`, `index.html` and the assets folder |
| `npm run build:playable` | Type-checks, then makes a production build as one self-contained `dist/index.html` (script inlined, assets embedded), as playable-ad networks ask for |
| `npm run preview` | Serves `dist/` on http://localhost:8081 |
| `npm run analyze` | What the minified script is made of, by package (`-- pixi.js` for one package by folder, `-- --single-file` to count embedded assets) |
| `npm run typecheck` | Type-checks the game and the framework source |
| `npm run tools:test` | Self-test of the asset tools in `tools/` (needs Python with numpy and Pillow) |

## Where things are

- `src/index.ts` starts the engine with a state. It starts the 3D demo (`src/demo3d`); the other folders under `src/` are older samples.
- `src/assets` holds files the game loads by path. They are copied beside the script, or embedded in a single-file build.
- `esbuild.config.js` holds this project's build settings: what to leave out of the libraries (`TRIM`), model precision, the dev port, and whether the game is single-file only. The build itself is the framework's `build/project.js`.
- `whiskerweb.paths.js` finds the framework: `$WHISKERWEB_PATH`, then the submodule, then a sibling `../whiskerweb` checkout, then the npm package in `node_modules`. `tsconfig.json` lists the same places.
- `tools/` has offline Python tools for simplifying meshes, baking shadows and baking vertex animation; see [tools/README.md](tools/README.md).

The framework's [README](https://github.com/Slynchy/whiskerweb#readme) covers the engine, 3D, building, and keeping a build small.
