# Asset tools

Offline Python tools that make 3D assets cheaper to draw and smaller to download.
They matter most for playable ads and low-end phones, where triangles, skinning and
real-time shadows are what the frame budget runs out on.

| Tool | Use it when |
| --- | --- |
| `simplify_mesh.py` | a model has more triangles than its size on screen needs |
| `bake_shadows.py` | the light and the scenery never move, so shadows need not be rendered every frame |
| `bake_vertex_animation.py` | many copies of one animated character are on screen (a crowd) |

`meshkit.py` holds what they share (glTF reading and writing, the simplifier).
`selftest.py` checks all three against small scenes it builds itself.

## Requirements

Python 3.9 or newer with `numpy` and `pillow` (`pip install numpy pillow`). Nothing
else; no Node packages. Run a tool with `--help` for every option.

```
python tools/selftest.py
```

should end with `ALL OK`.

## simplify_mesh.py

Reduces the triangle count of some or all meshes of a GLB. Everything else in the file
(other meshes, materials, nodes, skins, animations, images, names) is carried over.

```
python tools/simplify_mesh.py in.glb out.glb --mesh body=0.6 --mesh wheel=200
python tools/simplify_mesh.py in.glb out.glb --amount 0.5
```

An amount at or below 1 is the fraction of triangles to keep; above 1 it is a triangle
count. `--mesh` takes the name of a mesh or of a node that uses it.

- Every vertex of the result is one of the original vertices, with all its attributes
  (uv, colour, skin weights). Hard edges, uv seams and open borders stay where they are.
- Look at the result. Round shapes (wheels, barrels) show their corners first; if half
  is too much, try 0.6 to 0.7.
- `--volume-weight 30` keeps thin rounded parts such as limbs fuller.
- `--ignore TEXCOORD_0` lets vertices that differ only in uv merge, for meshes whose
  shader does not read it.
- `--map kept.json` writes which original vertex each kept vertex was.
- Do not run it over a mesh whose vertices are numbered by a vertex-animation texture:
  re-bake that with `bake_vertex_animation.py --triangles` instead.
- Not handled: morph targets, sparse accessors, Draco or meshopt compressed files.

Output: a GLB with one buffer.

## bake_shadows.py

Projects the scenery along one directional light onto one to three horizontal planes
(ground, water, ...) and writes the result as a mask a shader reads with one lookup.

```
python tools/bake_shadows.py scene.glb src/assets/tex/shadow_mask.png \
    --to-light 0.61 0.71 0.35 --area -20.5 -131 33 132 --density 12 \
    --levels 0 -0.49 --exclude "^Cloud"
```

- `scene.glb`: every mesh node of the default scene casts, placed by its world
  transform. `--include` / `--exclude` pick nodes by regular expression (tested against
  the node path `Parent/Child`, the mesh name and the material names).
- `--area MIN_X MIN_Z WIDTH LENGTH` is the rectangle of ground covered, `--density` the
  texels per world unit, `--levels` the heights of the receiving planes.
- `--layout world.json` places the file's meshes from a JSON list of
  `{n, m, p, q, s, cast, mat}` entries instead of from its nodes.

Output:

- the PNG, `WIDTH x density` by `LENGTH x density` texels. Column = x, row = z, row 0 at
  `MIN_Z`. Red = first level, green = second, blue = third; 255 = shadowed. The outer
  ring of texels is black, so clamped sampling outside the mask reads as lit.
- a JSON beside it: `image`, `width`, `height`, `area {minX, minZ, width, length}`,
  `density`, `levels`, `channels`, `slope`, `toLight`, `skin`.

Sampling, for a point on the plane of level L: `u = (x - minX) / width`,
`v = (z - minZ) / length`. For a point at another height, first slide it onto the
level: `x += (y - L) * slope[0]`, `z += (y - L) * slope[1]`.

Anything that moves or disappears during play has to be left out (`--exclude`) and
shadowed some other way.

## bake_vertex_animation.py

Skins an animated glTF model offline at every frame and stores the vertices in a
texture, so a crowd can be drawn instanced with no bones at run time.

```
python tools/bake_vertex_animation.py Fox.glb out --name fox --fps 15 --triangles 300
```

Output, in the given folder:

- `<name>.glb`: the mesh in its first frame (POSITION, NORMAL, TEXCOORD_0 if present),
  one primitive. A vertex's index is its column in the texture.
- `<name>_anim.png`: RGB, width = vertices, height = 2 x frames. Row `f` = positions of
  frame `f`, row `frames + f` = its normals.
  `position = min + rgb / 255 * (max - min)`, `normal = rgb / 255 * 2 - 1`.
  Sample it with nearest filtering and clamping.
- `<name>.json`:
  `{"vertices", "frames", "min": [x,y,z], "max": [x,y,z], "clips": {name: {"first", "frames", "fps"}}}`.

Notes:

- A clip of duration `d` gets `round(d x fps)` frames, which suits loops; add
  `--include-end` for clips that must reach their last pose.
- `--triangles N` (a count, or a fraction) simplifies with the animation taken into
  account; `min`/`max` stay those of the full model, so levels of detail share them.
- `--ignore-uv` merges vertices that differ only in uv, for untextured (matcap,
  flat-colour) shaders: fewer columns.
- Positions are stored in 8 bits per axis: fine for small units, coarse for a model
  that fills the screen.
- Texture width is the vertex count; keep it under 4096 (2048 for old phones).
- Handled: node hierarchy, inverse bind matrices, LINEAR and STEP keys (slerp for
  rotations). CUBICSPLINE keys and morph targets stop with an error; re-export with
  sampled keys.
