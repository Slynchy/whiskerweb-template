"""Checks the tools in this folder against small scenes it builds itself.

  python selftest.py [scratch dir]

1. bake_vertex_animation: a two-bone cylinder under a moved, turned, scaled parent,
   with a LINEAR rotation and scale on the upper bone and a STEP translation on the
   lower one. The baked positions and normals are compared with ones worked out here
   directly from sines and cosines (no quaternions, no glTF traversal).
2. simplify_mesh: the same skinned cylinder at half its triangles; every vertex must be
   an original one with its skin weights, and the rest of the file must be unchanged.
3. bake_shadows: a square held above the ground under a parent node; its shadow must
   land where the light puts it, on two levels.

Prints one line per check and exits with 1 if any fails.
"""
import json
import math
import os
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True  # no __pycache__ beside the tools
sys.path.insert(0, HERE)
import bake_vertex_animation  # noqa: E402
import meshkit  # noqa: E402

failures = 0


def check(label, passed, detail=""):
    global failures
    failures += not passed
    print(("ok    " if passed else "FAIL  ") + label + (f"  ({detail})" if detail else ""))


def run(script, *args):
    return subprocess.run([sys.executable, "-I", os.path.join(HERE, script), *map(str, args)], capture_output=True, text=True)


# ---------------------------------------------------------------------------------
# the test model
# ---------------------------------------------------------------------------------

SEGMENTS, RINGS = 8, [0.0, 0.5, 1.0, 1.5, 2.0]
PARENT_T, PARENT_ANGLE, PARENT_S = (1.0, 2.0, 3.0), math.radians(30), 2.0  # turned about y
BEND = math.radians(90)  # the upper bone turns this far about z over one second


def cylinder():
    positions, normals, uvs, joints, weights, tris = [], [], [], [], [], []
    for r, y in enumerate(RINGS):
        for s in range(SEGMENTS):
            a = 2 * math.pi * s / SEGMENTS
            positions.append((0.3 * math.cos(a), y, 0.3 * math.sin(a)))
            normals.append((math.cos(a), 0.0, math.sin(a)))
            uvs.append((s / SEGMENTS, y / 2))
            joints.append((0, 1, 0, 0))
            weights.append((1, 0, 0, 0) if y < 1 else (0, 1, 0, 0) if y > 1 else (0.5, 0.5, 0, 0))
    for r in range(len(RINGS) - 1):
        for s in range(SEGMENTS):
            a, b = r * SEGMENTS + s, r * SEGMENTS + (s + 1) % SEGMENTS
            tris += [(a, a + SEGMENTS, b), (b, a + SEGMENTS, b + SEGMENTS)]
    return (np.array(positions, np.float32), np.array(normals, np.float32), np.array(uvs, np.float32),
            np.array(joints, np.uint8), np.array(weights, np.float32), np.array(tris, np.uint16))


def y_turn(angle):
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[c, 0, s, 0], [0, 1, 0, 0], [-s, 0, c, 0], [0, 0, 0, 1.0]])


def z_turn(angle):
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[c, -s, 0, 0], [s, c, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1.0]])


def move(x, y, z):
    out = np.eye(4)
    out[:3, 3] = (x, y, z)
    return out


def stretch(x, y, z):
    return np.diag([x, y, z, 1.0])


PARENT = move(*PARENT_T) @ y_turn(PARENT_ANGLE) @ stretch(PARENT_S, PARENT_S, PARENT_S)
BIND = [PARENT, PARENT @ move(0, 1, 0)]  # world matrices of the two bones at rest


def write_model(path):
    positions, normals, uvs, joints, weights, tris = cylinder()
    inverse_bind = np.stack([np.linalg.inv(m).T for m in BIND]).astype(np.float32)  # column-major
    times = np.array([0.0, 1.0], np.float32)
    half = PARENT_ANGLE / 2
    chunks = [
        (positions, "VEC3", 34962), (normals, "VEC3", 34962), (uvs, "VEC2", 34962), (joints, "VEC4", 34962),
        (weights, "VEC4", 34962), (tris.reshape(-1, 1), "SCALAR", 34963), (inverse_bind.reshape(2, 16), "MAT4", None),
        (times.reshape(-1, 1), "SCALAR", None),
        # upper bone: rotation about z, 0 -> BEND
        (np.array([[0, 0, 0, 1], [0, 0, math.sin(BEND / 2), math.cos(BEND / 2)]], np.float32), "VEC4", None),
        # upper bone: scale 1 -> (1, 1.5, 1)
        (np.array([[1, 1, 1], [1, 1.5, 1]], np.float32), "VEC3", None),
        # lower bone: translation jumps to (0, 0, 1) at half a second
        (np.array([[0.0], [0.5]], np.float32), "SCALAR", None),
        (np.array([[0, 0, 0], [0, 0, 1]], np.float32), "VEC3", None),
    ]
    binary, views, accessors = bytearray(), [], []
    for array, kind, target in chunks:
        view = {"buffer": 0, "byteOffset": len(binary), "byteLength": array.nbytes}
        if target:
            view["target"] = target
        views.append(view)
        accessor = {"bufferView": len(views) - 1, "componentType": meshkit.COMPONENT_CODE[array.dtype], "count": len(array), "type": kind}
        if kind == "SCALAR" or len(accessors) == 0:
            accessor["min"], accessor["max"] = [float(v) for v in array.min(0)], [float(v) for v in array.max(0)]
        accessors.append(accessor)
        binary.extend(meshkit.pad4(array.tobytes()))
    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0, 3]}],
        "nodes": [
            {"name": "Parent", "children": [1], "translation": list(PARENT_T),
             "rotation": [0, math.sin(half), 0, math.cos(half)], "scale": [PARENT_S] * 3},
            {"name": "Lower", "children": [2]},
            {"name": "Upper", "translation": [0, 1, 0]},
            {"name": "Tube", "mesh": 0, "skin": 0},
        ],
        "meshes": [{"name": "Tube", "primitives": [{
            "attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2, "JOINTS_0": 3, "WEIGHTS_0": 4}, "indices": 5, "material": 0}]}],
        "materials": [{"name": "TubeMaterial"}],
        "skins": [{"joints": [1, 2], "inverseBindMatrices": 6}],
        "animations": [{"name": "Bend", "samplers": [
            {"input": 7, "output": 8, "interpolation": "LINEAR"},
            {"input": 7, "output": 9, "interpolation": "LINEAR"},
            {"input": 10, "output": 11, "interpolation": "STEP"},
        ], "channels": [
            {"sampler": 0, "target": {"node": 2, "path": "rotation"}},
            {"sampler": 1, "target": {"node": 2, "path": "scale"}},
            {"sampler": 2, "target": {"node": 1, "path": "translation"}},
        ]}],
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(binary)}],
    }
    meshkit.write_glb(path, gltf, binary)


def expected(time):
    """Positions and normals at `time`, straight from the definition of skinning."""
    positions, normals, _uvs, _joints, weights, _tris = cylinder()
    lower = PARENT @ (move(0, 0, 1) if time >= 0.5 else np.eye(4))
    upper = lower @ move(0, 1, 0) @ z_turn(BEND * time) @ stretch(1, 1 + 0.5 * time, 1)
    bones = [lower @ np.linalg.inv(BIND[0]), upper @ np.linalg.inv(BIND[1])]
    out_p, out_n = [], []
    for p, n, w in zip(positions.astype(np.float64), normals.astype(np.float64), weights):
        blend = w[0] * bones[0] + w[1] * bones[1]
        out_p.append((blend @ np.append(p, 1.0))[:3])
        turned = np.linalg.inv(blend[:3, :3]).T @ n
        out_n.append(turned / np.linalg.norm(turned))
    return np.array(out_p), np.array(out_n)


def test_vertex_animation(folder):
    model = os.path.join(folder, "tube_skinned.glb")
    write_model(model)
    fps = 10
    baked = bake_vertex_animation.bake(meshkit.load_gltf(model), fps=fps)
    want = [expected(f / fps) for f in range(10)]
    want_p, want_n = np.stack([w[0] for w in want]), np.stack([w[1] for w in want])
    check("skinning: 10 frames at 10 fps for a 1 s clip", baked["positions"].shape == (10, 40, 3) and baked["clips"] == {"Bend": {"first": 0, "frames": 10, "fps": 10}},
          str(baked["clips"]))
    error = float(np.abs(baked["positions"] - want_p).max())
    check("skinning: positions match the direct calculation", error < 1e-5, "largest difference %.2e units" % error)
    error = float(np.abs(baked["normals"] - want_n).max())
    check("skinning: normals match the direct calculation", error < 1e-5, "largest difference %.2e" % error)
    moved = float(np.abs(want_p[9] - want_p[0]).max())
    check("skinning: the test animation really moves the mesh", moved > 1.0, "up to %.2f units" % moved)

    # the files, through the command line, with the clip's last instant included
    result = run("bake_vertex_animation.py", model, folder, "--name", "tube", "--fps", fps, "--include-end", "--no-weld")
    check("bake_vertex_animation.py runs", result.returncode == 0, result.stderr.strip()[-200:])
    meta = json.load(open(os.path.join(folder, "tube.json"), encoding="utf-8"))
    check("json: keys and counts", sorted(meta) == ["clips", "frames", "max", "min", "vertices"] and meta["vertices"] == 40
          and meta["frames"] == 11 and meta["clips"] == {"Bend": {"first": 0, "frames": 11, "fps": 10}}, json.dumps(meta["clips"]))
    texture = np.asarray(Image.open(os.path.join(folder, "tube_anim.png")).convert("RGB"), np.float64)
    check("texture: width = vertices, height = 2 x frames", texture.shape == (22, 40, 3), str(texture.shape))
    lo, hi = np.array(meta["min"]), np.array(meta["max"])
    want = [expected(f / fps) for f in range(11)]
    want_p, want_n = np.stack([w[0] for w in want]), np.stack([w[1] for w in want])
    step = (hi - lo) / 255
    error = np.abs(lo + texture[:11] / 255 * (hi - lo) - want_p) / step
    check("texture: decoded positions within half a step of 1/255 of the bounds", float(error.max()) <= 0.5 + 1e-6, "largest %.3f steps" % error.max())
    error = np.abs(texture[11:] / 255 * 2 - 1 - want_n) * 255 / 2
    check("texture: decoded normals within half a step", float(error.max()) <= 0.5 + 1e-6, "largest %.3f steps" % error.max())
    static = meshkit.load_gltf(os.path.join(folder, "tube.glb"))
    primitive = static.gltf["meshes"][0]["primitives"][0]
    rest = meshkit.read_accessor(static, primitive["attributes"]["POSITION"])
    check("mesh: first frame, one primitive, position + normal + uv",
          sorted(primitive["attributes"]) == ["NORMAL", "POSITION", "TEXCOORD_0"] and len(static.gltf["meshes"]) == 1
          and float(np.abs(rest - want_p[0]).max()) < 1e-5 and len(meshkit.primitive_triangles(static, primitive)) == 64)

    # a lower-detail bake keeps a subset of the columns
    result = run("bake_vertex_animation.py", model, os.path.join(folder, "low"), "--name", "tube", "--fps", fps, "--include-end", "--triangles", 0.5)
    check("bake_vertex_animation.py --triangles runs", result.returncode == 0, result.stderr.strip()[-200:])
    low_meta = json.load(open(os.path.join(folder, "low", "tube.json"), encoding="utf-8"))
    low = np.asarray(Image.open(os.path.join(folder, "low", "tube_anim.png")).convert("RGB"))
    full = np.asarray(Image.open(os.path.join(folder, "tube_anim.png")).convert("RGB"))
    mesh = meshkit.load_gltf(os.path.join(folder, "low", "tube.glb"))
    tris = meshkit.primitive_triangles(mesh, mesh.gltf["meshes"][0]["primitives"][0])
    columns = {full[:, i].tobytes() for i in range(full.shape[1])}
    # (the bending tube cannot lose half its triangles without one turning over in some pose)
    check("--triangles: fewer triangles, indices inside the texture", len(tris) < 64 and tris.max() < low.shape[1] == low_meta["vertices"] < 40,
          f"{len(tris)} triangles, {low.shape[1]} columns")
    check("--triangles: same bounds, and every column is a column of the full bake",
          low_meta["min"] == meta["min"] and low_meta["max"] == meta["max"] and all(low[:, i].tobytes() in columns for i in range(low.shape[1])))
    return model


def test_simplify(folder, model):
    out = os.path.join(folder, "tube_half.glb")
    mapping = os.path.join(folder, "tube_half.json")
    result = run("simplify_mesh.py", model, out, "--amount", 0.5, "--map", mapping)
    check("simplify_mesh.py runs", result.returncode == 0, result.stderr.strip()[-200:])
    old, new = meshkit.load_gltf(model), meshkit.load_gltf(out)
    p0, p1 = old.gltf["meshes"][0]["primitives"][0], new.gltf["meshes"][0]["primitives"][0]
    a0 = {k: meshkit.read_accessor(old, i) for k, i in p0["attributes"].items()}
    a1 = {k: meshkit.read_accessor(new, i) for k, i in p1["attributes"].items()}
    kept = json.load(open(mapping, encoding="utf-8"))["meshes"][0]["primitives"][0]["kept"]
    tris = meshkit.primitive_triangles(new, p1)
    check("simplify: half the triangles", len(tris) <= 32 and len(kept) == len(a1["POSITION"]), f"{len(tris)} triangles, {len(kept)} vertices")
    check("simplify: every vertex is the original one the map names, with all attributes",
          sorted(a0) == sorted(a1) and all(a0[k].dtype == a1[k].dtype and np.array_equal(a0[k][kept], a1[k]) for k in a0))
    check("simplify: nodes, skin, animation and materials untouched",
          all(old.gltf[k] == new.gltf[k] for k in ("nodes", "scenes", "materials", "skins", "animations"))
          and all(np.array_equal(meshkit.read_accessor(old, i), meshkit.read_accessor(new, i)) for i in range(6, 12)))
    # the simplified, still skinned model bakes, and its vertices move as the originals did
    baked = bake_vertex_animation.bake(meshkit.load_gltf(out), fps=10)
    want = np.stack([expected(f / 10)[0] for f in range(10)])[:, kept]
    error = float(np.abs(baked["positions"] - want).max())
    check("simplify: the result still skins correctly", error < 1e-5, "largest difference %.2e units" % error)


def test_shadows(folder):
    # a 2 x 2 square, 1 above the ground, centred on (5, 5) through its parent
    positions = np.array([[-1, 0, -1], [1, 0, -1], [1, 0, 1], [-1, 0, 1]], np.float32)
    scene = os.path.join(folder, "scene.glb")
    meshkit.write_static_glb(scene, "Square", positions, np.tile([0, 1, 0], (4, 1)), None, np.array([[0, 2, 1], [0, 3, 2]]))
    doc = meshkit.load_gltf(scene)
    doc.gltf["nodes"] = [{"name": "Group", "translation": [5, 0, 5], "children": [1]}, {"name": "Roof", "mesh": 0, "translation": [0, 1, 0]},
                         {"name": "Ignored", "mesh": 0, "translation": [2, 1, 2]}]
    doc.gltf["scenes"] = [{"nodes": [0, 2]}]
    meshkit.write_glb(scene, doc.gltf, doc.buffers[0])
    mask = os.path.join(folder, "mask.png")
    # light from +x and above at 45 degrees: a shadow lands 1 unit towards -x per unit of height
    result = run("bake_shadows.py", scene, mask, "--to-light", 1, 1, 0, "--area", 0, 0, 10, 10, "--density", 10,
                 "--levels", 0, -1, "--exclude", "^Ignored$")
    check("bake_shadows.py runs", result.returncode == 0, result.stderr.strip()[-200:])
    image = np.asarray(Image.open(mask).convert("RGB"))
    meta = json.load(open(os.path.join(folder, "mask.json"), encoding="utf-8"))
    check("shadows: size, slope and levels recorded", image.shape == (100, 100, 3) and meta["width"] == 100 and meta["levels"] == [0, -1]
          and np.allclose(meta["slope"], [-1, 0]) and meta["area"] == {"minX": 0, "minZ": 0, "width": 10, "length": 10}, str(meta["slope"]))
    for channel, (x0, x1) in enumerate([(3, 5), (2, 4)]):  # height 1 above level 0, 2 above level -1
        # texels on the shadow's edge may be partly covered: test one texel in and out
        inside = np.zeros((100, 100), bool)
        inside[41:59, x0 * 10 + 1 : x1 * 10 - 1] = True
        outside = np.ones((100, 100), bool)
        outside[39:61, x0 * 10 - 1 : x1 * 10 + 1] = False
        got = image[:, :, channel]
        check("shadows: level %g lands on x %d..%d, z 4..6" % (meta["levels"][channel], x0, x1),
              bool((got[inside] == 255).all() and (got[outside] == 0).all()), "%d texels shadowed" % (got > 0).sum())
    check("shadows: third channel empty, border black", bool((image[:, :, 2] == 0).all() and (image[0] == 0).all() and (image[:, 0] == 0).all()))


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="tools_selftest_")
    os.makedirs(folder, exist_ok=True)
    model = test_vertex_animation(folder)
    test_simplify(folder, model)
    test_shadows(folder)
    print("scratch files in", folder)
    print("ALL OK" if not failures else f"{failures} CHECK(S) FAILED")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
