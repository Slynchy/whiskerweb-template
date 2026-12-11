"""Bakes a skinned, animated glTF model into a vertex-animation texture.

  python bake_vertex_animation.py model.glb out_dir --name character --fps 15 --triangles 220

Skinning costs bone matrices per vertex per instance. A crowd of hundreds of identical
units is far cheaper drawn instanced with every vertex's animated position read from a
texture: the model is skinned here, offline, at every frame of every clip.

Writes into out_dir:
  <name>.glb       the mesh in its first frame (POSITION, NORMAL, TEXCOORD_0 if the
                   model has one), one primitive; a vertex's index is its column
  <name>_anim.png  RGB, width = vertices, height = 2 x frames. Row f holds the positions
                   of frame f, row frames + f its normals; column = vertex index.
                   position = min + rgb / 255 * (max - min), normal = rgb / 255 * 2 - 1
  <name>.json      {"vertices", "frames", "min": [x, y, z], "max": [x, y, z],
                    "clips": {name: {"first", "frames", "fps"}}}

Positions are in the scene's space (node transforms above the skeleton applied).

  --name NAME      base name of the outputs (default: the model file's name)
  --fps N          frames sampled per second of animation (default 15)
  --node NAME      which skinned mesh node to bake (default: the first)
  --clip NAME      bake only this animation (repeatable; default: all, in file order)
  --include-end    also sample each clip's last instant. By default a clip of duration
                   d gets round(d x fps) frames starting at 0, right for loops whose
                   last key repeats the first.
  --triangles N    simplify to about N triangles (a count, or a fraction <= 1) with
                   meshkit.simplify, which keeps a subset of the vertices, measuring the
                   error in the animated poses rather than the rest pose alone. min and
                   max stay those of the full mesh, so levels of detail baked from one
                   model share them and their columns are columns of the full bake.
  --ignore-uv      let vertices that differ only in texture coordinates share a column
                   (for shaders that do not texture the mesh): fewer columns
  --no-weld        keep exact duplicate vertices (same position in every frame, normal
                   and uv) as separate columns; by default they are merged
  --volume-weight  with --triangles: extra cost for collapses that shrink the shape
                   (default 30; keeps limbs fuller. 0: plain quadrics)
  --poses N        with --triangles: how many frames, spread evenly, the error is
                   measured in (default 24)

Handled: node hierarchy, inverse bind matrices, any number of JOINTS_n/WEIGHTS_n sets,
LINEAR and STEP animation of translation, rotation (slerp) and scale. CUBICSPLINE
animation and morph targets stop the tool with a message rather than a wrong bake.
Positions are stored in 8 bits per axis of the model's animated bounds, as the runtime
expects: fine for small units on screen, coarse for a close-up hero.
"""
import argparse
import json
import os
import sys

import numpy as np
from PIL import Image

sys.dont_write_bytecode = True  # no __pycache__ beside the tools
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import meshkit  # noqa: E402
from meshkit import ToolError  # noqa: E402


def load_skinned(doc, node_name=None):
    """The skinned mesh node's geometry, all its triangle primitives merged."""
    gltf = doc.gltf
    for index in meshkit.scene_nodes(gltf):
        node = gltf["nodes"][index]
        if "mesh" in node and "skin" in node and node_name in (None, node.get("name")):
            break
    else:
        raise ToolError(f"no skinned mesh node{'' if node_name is None else ' named ' + repr(node_name)} in the scene")
    mesh = gltf["meshes"][node["mesh"]]
    parts = {"positions": [], "normals": [], "uvs": [], "joints": [], "weights": [], "tris": []}
    offset = 0
    for primitive in mesh["primitives"]:
        if primitive.get("targets"):
            raise ToolError(f"mesh {mesh.get('name')} has morph targets, which are not handled")
        tris = meshkit.primitive_triangles(doc, primitive)
        if tris is None:
            continue
        at = primitive["attributes"]

        def read(key):
            return meshkit.as_float(meshkit.read_accessor(doc, at[key]), gltf["accessors"][at[key]])

        if "JOINTS_0" not in at or "WEIGHTS_0" not in at:
            raise ToolError(f"a primitive of mesh {mesh.get('name')} has no JOINTS_0/WEIGHTS_0")
        sets = sorted(int(key[7:]) for key in at if key.startswith("JOINTS_"))
        positions = read("POSITION")
        parts["positions"].append(positions)
        parts["normals"].append(read("NORMAL") if "NORMAL" in at else None)
        parts["uvs"].append(read("TEXCOORD_0")[:, :2] if "TEXCOORD_0" in at else None)
        parts["joints"].append(np.concatenate([read(f"JOINTS_{k}") for k in sets], axis=1).astype(np.int64))
        parts["weights"].append(np.concatenate([read(f"WEIGHTS_{k}") for k in sets], axis=1))
        parts["tris"].append(tris + offset)
        offset += len(positions)
    if not parts["tris"]:
        raise ToolError(f"mesh {mesh.get('name')} has no triangle primitives")

    def merged(key):
        if any(item is None for item in parts[key]):
            return None
        return np.concatenate(parts[key])

    influences = max(j.shape[1] for j in parts["joints"])
    joints = np.concatenate([np.pad(j, ((0, 0), (0, influences - j.shape[1]))) for j in parts["joints"]])
    weights = np.concatenate([np.pad(w, ((0, 0), (0, influences - w.shape[1]))) for w in parts["weights"]])
    total = weights.sum(axis=1, keepdims=True)
    weights = np.where(total > 0, weights / np.maximum(total, 1e-30), weights)
    skin = gltf["skins"][node["skin"]]
    count = len(skin["joints"])
    if joints.max() >= count:
        raise ToolError("a vertex refers to a joint the skin does not have")
    if "inverseBindMatrices" in skin:
        inverse_bind = meshkit.read_accessor(doc, skin["inverseBindMatrices"]).astype(np.float64).reshape(-1, 4, 4).transpose(0, 2, 1)
    else:
        inverse_bind = np.broadcast_to(np.eye(4), (count, 4, 4)).copy()
    return {
        "name": mesh.get("name") or node.get("name") or "mesh",
        "positions": np.concatenate(parts["positions"]),
        "normals": merged("normals"),
        "uvs": merged("uvs"),
        "joints": joints,
        "weights": weights,
        "tris": np.concatenate(parts["tris"]),
        "skin_joints": skin["joints"],
        "inverse_bind": inverse_bind,
    }


class Clip:
    """One animation: its channels read once, sampled at any time."""

    def __init__(self, doc, animation, number):
        self.name = animation.get("name") or f"clip{number}"
        self.channels = []
        self.duration = 0.0
        gltf = doc.gltf
        for channel in animation["channels"]:
            target = channel["target"]
            if "node" not in target:
                continue
            path = target["path"]
            if path == "weights":
                raise ToolError(f"animation {self.name!r} animates morph target weights, which are not handled")
            if path not in ("translation", "rotation", "scale"):
                continue
            sampler = animation["samplers"][channel["sampler"]]
            mode = sampler.get("interpolation", "LINEAR")
            if mode not in ("LINEAR", "STEP"):
                raise ToolError(f"animation {self.name!r} uses {mode} interpolation; only LINEAR and STEP are handled "
                                "(re-export with sampled/baked keys)")
            if "matrix" in gltf["nodes"][target["node"]]:
                raise ToolError(f"animated node {gltf['nodes'][target['node']].get('name')!r} has a matrix instead of TRS")
            times = meshkit.read_accessor(doc, sampler["input"]).astype(np.float64).ravel()
            values = meshkit.as_float(meshkit.read_accessor(doc, sampler["output"]), gltf["accessors"][sampler["output"]])
            if len(times) == 0:
                continue
            self.duration = max(self.duration, float(times[-1]))
            self.channels.append((target["node"], path, mode, times, values))

    def locals_at(self, gltf, time):
        """Local matrix of every node at `time`."""
        nodes = gltf["nodes"]
        pose = {}
        for node, path, mode, times, values in self.channels:
            if node not in pose:
                source = nodes[node]
                pose[node] = {
                    "translation": np.array(source.get("translation", (0, 0, 0)), np.float64),
                    "rotation": np.array(source.get("rotation", (0, 0, 0, 1)), np.float64),
                    "scale": np.array(source.get("scale", (1, 1, 1)), np.float64),
                }
            pose[node][path] = sample(times, values, time, mode, path == "rotation")
        return [
            meshkit.compose(pose[i]["translation"], pose[i]["rotation"], pose[i]["scale"]) if i in pose else meshkit.local_matrix(node)
            for i, node in enumerate(nodes)
        ]


def sample(times, values, time, mode, rotation):
    if time <= times[0]:
        value = values[0]
    elif time >= times[-1]:
        value = values[-1]
    else:
        i = int(np.searchsorted(times, time, side="right")) - 1
        if mode == "STEP":
            value = values[i]
        else:
            f = (time - times[i]) / (times[i + 1] - times[i])
            a, b = values[i], values[i + 1]
            if rotation:
                dot = float(a @ b)
                if dot < 0:
                    b, dot = -b, -dot
                if dot > 0.9995:
                    value = a + (b - a) * f
                else:
                    angle = np.arccos(min(dot, 1.0))
                    value = (np.sin((1 - f) * angle) * a + np.sin(f * angle) * b) / np.sin(angle)
            else:
                value = a + (b - a) * f
    if rotation:
        value = value / max(np.linalg.norm(value), 1e-30)
    return value


def skin_frame(gltf, model, locals_):
    """World-space positions and normals (None if the model has none) for one pose."""
    world = meshkit.world_matrices(gltf, locals_)
    joint = np.stack([world[node] for node in model["skin_joints"]]) @ model["inverse_bind"]
    blend = np.einsum("nk,nkij->nij", model["weights"], joint[model["joints"]])
    positions = np.einsum("nij,nj->ni", blend[:, :3, :3], model["positions"]) + blend[:, :3, 3]
    if model["normals"] is None:
        return positions, None
    linear = blend[:, :3, :3]
    det = np.linalg.det(linear)
    safe = np.abs(det) > 1e-20
    # normals go by the inverse transpose, which matters under uneven scale
    inverse = np.linalg.inv(np.where(safe[:, None, None], linear, np.eye(3)))
    normals = np.where(safe[:, None], np.einsum("nji,nj->ni", inverse, model["normals"]),
                       np.einsum("nij,nj->ni", linear, model["normals"]))
    return positions, normals / np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-30)


def smooth_normals(frames, tris, group):
    """Area-weighted vertex normals per frame, shared by the vertices of a group."""
    out = np.zeros_like(frames)
    count = int(group.max()) + 1
    for f, positions in enumerate(frames):
        face = np.cross(positions[tris[:, 1]] - positions[tris[:, 0]], positions[tris[:, 2]] - positions[tris[:, 0]])
        total = np.zeros((count, 3))
        for k in range(3):
            np.add.at(total, group[tris[:, k]], face)
        out[f] = total[group]
    return out / np.maximum(np.linalg.norm(out, axis=2, keepdims=True), 1e-30)


def bake(doc, node=None, fps=15.0, clips=None, include_end=False):
    """Skins the model at every frame. Returns a dict with `positions` and `normals`
    (frames, vertices, 3), `uvs`, `tris`, `clips` {name: {first, frames, fps}}, `name`."""
    gltf = doc.gltf
    model = load_skinned(doc, node)
    animations = [Clip(doc, animation, i) for i, animation in enumerate(gltf.get("animations", []))]
    if clips:
        missing = [name for name in clips if name not in [a.name for a in animations]]
        if missing:
            raise ToolError(f"no animation named {missing}; the file has {[a.name for a in animations]}")
        animations = [a for a in animations if a.name in clips]
    table, positions, normals = {}, [], []
    fps = int(fps) if float(fps).is_integer() else fps
    poses = []
    if not animations:
        poses.append([meshkit.local_matrix(n) for n in gltf["nodes"]])
        table["Rest"] = {"first": 0, "frames": 1, "fps": fps}
    for clip in animations:
        frames = max(1, int(round(clip.duration * fps))) + (1 if include_end else 0)
        name, suffix = clip.name, 2
        while name in table:
            name, suffix = f"{clip.name}_{suffix}", suffix + 1
        table[name] = {"first": len(poses), "frames": frames, "fps": fps}
        poses += [clip.locals_at(gltf, min(f / fps, clip.duration)) for f in range(frames)]
    for locals_ in poses:
        p, n = skin_frame(gltf, model, locals_)
        positions.append(p)
        normals.append(n)
    positions = np.stack(positions)
    if model["normals"] is None:
        # no normals in the file: smooth ones, shared by the vertices that move as one
        rows = np.concatenate([model["positions"], model["joints"], model["weights"]], axis=1)
        _, group = np.unique(np.round(rows, 6), axis=0, return_inverse=True)
        normals = smooth_normals(positions, model["tris"], group.ravel())
    else:
        normals = np.stack(normals)
    return {"name": model["name"], "positions": positions, "normals": normals, "uvs": model["uvs"], "tris": model["tris"], "clips": table}


def weld(positions, key, tris):
    """Merges vertices equal in every frame's position and in `key`; drops triangles
    that collapse. Returns (kept vertex indices, renumbered tris)."""
    count = positions.shape[1]
    extent = float(np.linalg.norm(positions.reshape(-1, 3).max(0) - positions.reshape(-1, 3).min(0))) or 1.0
    rows = np.concatenate([np.round(positions.transpose(1, 0, 2).reshape(count, -1) / (extent * 1e-6)), np.round(key, 5)], axis=1)
    _, first, inverse = np.unique(rows, axis=0, return_index=True, return_inverse=True)
    tris = first[inverse.ravel()][tris]
    tris = tris[(tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])]
    return meshkit.compact(tris)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("model")
    parser.add_argument("out_dir")
    parser.add_argument("--name")
    parser.add_argument("--fps", type=float, default=15.0)
    parser.add_argument("--node")
    parser.add_argument("--clip", action="append", default=[])
    parser.add_argument("--include-end", action="store_true")
    parser.add_argument("--triangles", type=float)
    parser.add_argument("--ignore-uv", action="store_true")
    parser.add_argument("--no-weld", action="store_true")
    parser.add_argument("--volume-weight", type=float, default=30.0)
    parser.add_argument("--poses", type=int, default=24)
    options = parser.parse_args(argv)
    if options.fps <= 0:
        raise ToolError("--fps must be positive")

    doc = meshkit.load_gltf(options.model)
    baked = bake(doc, options.node, options.fps, options.clip, options.include_end)
    positions, normals, uvs, tris = baked["positions"], baked["normals"], baked["uvs"], baked["tris"]
    frames, count = positions.shape[:2]
    source = (count, len(tris))

    # what tells two coincident vertices apart: the normal, and the uv unless ignored
    key = [normals[0]]
    if uvs is not None and not options.ignore_uv:
        key.append(uvs)
    key = np.concatenate(key, axis=1)
    # the bounds of the full mesh, so that every level of detail of a model quantises
    # its vertices identically and can share one set of shader constants
    lo = np.floor(positions.reshape(-1, 3).min(0) * 1e5) / 1e5
    hi = np.ceil(positions.reshape(-1, 3).max(0) * 1e5) / 1e5
    hi = np.where(hi - lo < 1e-5, lo + 1e-5, hi)
    kept = None
    if options.triangles is not None:
        some = np.unique(np.linspace(0, frames - 1, min(frames, max(1, options.poses))).round().astype(int))
        target = meshkit.triangle_target(options.triangles, len(tris))
        extent = float(np.linalg.norm(positions.reshape(-1, 3).max(0) - positions.reshape(-1, 3).min(0))) or 1.0
        attrs = uvs * (0.3 * extent) if uvs is not None and not options.ignore_uv else None
        new_tris, _info = meshkit.simplify(positions[some], tris, target, key=key, attrs=attrs, normals=normals[some],
                                           volume_weight=options.volume_weight)
        kept, tris = meshkit.compact(new_tris)
        if len(tris) > target:
            print(f"note: asked for {target} triangles; stopped at {len(tris)}, where any further collapse would "
                  "fold or flip a triangle in some pose")
    elif not options.no_weld:
        kept, tris = weld(positions, key, tris)
    if kept is not None:
        positions, normals = positions[:, kept], normals[:, kept]
        uvs = uvs[kept] if uvs is not None else None
        count = len(kept)

    image = np.zeros((frames * 2, count, 3), np.uint8)
    image[:frames] = np.clip(np.round((positions - lo) / (hi - lo) * 255), 0, 255)
    image[frames:] = np.clip(np.round((normals * 0.5 + 0.5) * 255), 0, 255)

    name = options.name or os.path.splitext(os.path.basename(options.model))[0]
    os.makedirs(options.out_dir, exist_ok=True)
    png = os.path.join(options.out_dir, name + "_anim.png")
    glb = os.path.join(options.out_dir, name + ".glb")
    Image.fromarray(image, "RGB").save(png, optimize=True)
    meshkit.write_static_glb(glb, baked["name"], positions[0], normals[0], uvs, tris)
    meta = {
        "vertices": int(count),
        "frames": int(frames),
        "min": [round(float(v), 5) for v in lo],
        "max": [round(float(v), 5) for v in hi],
        "clips": baked["clips"],
    }
    with open(os.path.join(options.out_dir, name + ".json"), "w", encoding="utf-8") as out:
        json.dump(meta, out, separators=(",", ":"))
    print(f"{baked['name']}: vertices {source[0]} -> {count}, triangles {source[1]} -> {len(tris)}, {frames} frames")
    print("clips:", {clip: (value["first"], value["frames"]) for clip, value in meta["clips"].items()})
    print(f"{png}: {count} x {frames * 2}, {os.path.getsize(png)} bytes; {glb}: {os.path.getsize(glb)} bytes")
    if count > 4096:
        print(f"warning: {count} columns is wider than many phones' largest texture (4096); use --triangles")


if __name__ == "__main__":
    meshkit.fail_cleanly(main)
