"""Reduces the triangle count of meshes in a GLB.

  python simplify_mesh.py in.glb out.glb --amount 0.5
  python simplify_mesh.py in.glb out.glb --mesh body=0.6 --mesh wheel=200

An amount at or below 1 is the fraction of triangles to keep; above 1 it is a triangle
count. Without --mesh every mesh is simplified by --amount; with --mesh only the named
ones (the name of a mesh, or of a node that uses it), each by its own amount or by
--amount. Everything else in the file - other meshes, materials, nodes, skins,
animations, images, names - is carried over as it is.

The simplifier (meshkit.simplify) is a quadric edge collapse that only ever moves a
vertex onto a neighbouring one, so every vertex of the result is one of the original
vertices with all its attributes unchanged (skin weights, colours, ...). Hard edges,
texture seams, material borders and open borders are kept as such. --map writes which
original vertex each kept vertex was, for data stored per vertex outside the file (a
vertex-animation texture's columns).

Reads .glb or .gltf; always writes a .glb with one buffer. Not handled: morph targets,
sparse accessors, Draco/meshopt compression (a clear error), and primitives that are
not triangle lists (left as they are). Meant for game-sized meshes: a few thousand
triangles take seconds, a hundred thousand take minutes.
"""
import argparse
import collections
import json
import os
import sys

import numpy as np

sys.dont_write_bytecode = True  # no __pycache__ beside the tools
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import meshkit  # noqa: E402
from meshkit import ToolError  # noqa: E402

KNOWN_EXTENSIONS = (
    "KHR_materials_", "KHR_texture_", "KHR_lights_punctual", "KHR_mesh_quantization", "KHR_xmp",
    "EXT_texture_", "EXT_mesh_gpu_instancing", "EXT_lights_",
)


def accessor_slots(gltf):
    """Every place of the file that holds an accessor index, as (container, key) pairs."""
    slots = []
    for mesh in gltf.get("meshes", []):
        for primitive in mesh["primitives"]:
            slots += [(primitive["attributes"], name) for name in primitive["attributes"]]
            if "indices" in primitive:
                slots.append((primitive, "indices"))
            for target in primitive.get("targets", []):
                slots += [(target, name) for name in target]
    for skin in gltf.get("skins", []):
        if "inverseBindMatrices" in skin:
            slots.append((skin, "inverseBindMatrices"))
    for animation in gltf.get("animations", []):
        for sampler in animation["samplers"]:
            slots += [(sampler, "input"), (sampler, "output")]
    for node in gltf.get("nodes", []):
        instancing = node.get("extensions", {}).get("EXT_mesh_gpu_instancing")
        if instancing:
            slots += [(instancing["attributes"], name) for name in instancing["attributes"]]
    return slots


def bounds(array):
    cast = float if array.dtype.kind == "f" else int
    return [cast(v) for v in array.min(0)], [cast(v) for v in array.max(0)]


class Rewriter:
    """Replaces accessors of a document with new data, then rebuilds its buffer."""

    def __init__(self, doc):
        self.doc, self.gltf = doc, doc.gltf
        self.uses = collections.Counter(container[key] for container, key in accessor_slots(self.gltf))
        self.orphans = False

    def store(self, container, key, array, like, target, with_bounds):
        """Points container[key] at an accessor holding `array`, described like `like`."""
        accessor = {k: v for k, v in like.items() if k not in ("bufferView", "byteOffset", "count", "min", "max", "componentType")}
        accessor["componentType"] = meshkit.COMPONENT_CODE[array.dtype]
        accessor["count"] = len(array)
        if with_bounds and len(array):
            accessor["min"], accessor["max"] = bounds(array)
        data = np.ascontiguousarray(array).astype(array.dtype.newbyteorder("<")).tobytes()
        self.gltf["bufferViews"].append({"buffer": 0, "byteLength": len(data), "target": target, "_data": data})
        accessor["bufferView"] = len(self.gltf["bufferViews"]) - 1
        old = container.get(key)
        if old is not None and self.uses[old] == 1:
            self.gltf["accessors"][old] = accessor
            return
        if old is not None:
            self.uses[old] -= 1
            self.orphans = self.orphans or self.uses[old] == 0
        self.gltf["accessors"].append(accessor)
        container[key] = len(self.gltf["accessors"]) - 1
        self.uses[container[key]] = 1

    def finish(self):
        gltf = self.gltf
        if self.orphans:
            # accessors nothing points at any more: drop them and renumber the rest
            slots = accessor_slots(gltf)
            used = sorted({container[key] for container, key in slots})
            number = {old: new for new, old in enumerate(used)}
            for container, key in slots:
                container[key] = number[container[key]]
            gltf["accessors"] = [gltf["accessors"][old] for old in used]
        used = {a["bufferView"] for a in gltf["accessors"] if "bufferView" in a}
        used |= {image["bufferView"] for image in gltf.get("images", []) if "bufferView" in image}
        binary = bytearray()
        number, views = {}, []
        for index, view in enumerate(gltf["bufferViews"]):
            if index not in used:
                continue
            view = dict(view)
            data = view.pop("_data", None)
            if data is None:
                start = view.get("byteOffset", 0)
                data = self.doc.buffers[view.get("buffer", 0)][start : start + view["byteLength"]]
            view["buffer"] = 0
            view["byteOffset"] = len(binary)
            view["byteLength"] = len(data)
            binary.extend(meshkit.pad4(bytes(data)))
            number[index] = len(views)
            views.append(view)
        for accessor in gltf["accessors"]:
            if "bufferView" in accessor:
                accessor["bufferView"] = number[accessor["bufferView"]]
        for image in gltf.get("images", []):
            if "bufferView" in image:
                image["bufferView"] = number[image["bufferView"]]
        gltf["bufferViews"] = views
        gltf["buffers"] = [{"byteLength": len(binary)}]
        return binary


def simplify_mesh(doc, rewriter, mesh, amount, options, explicit):
    """Simplifies the triangle-list primitives of one mesh together, so that the borders
    between its primitives stay closed. Returns a report dict, or None if left alone."""
    gltf = doc.gltf
    name = mesh.get("name", "?")
    parts = []
    for number, primitive in enumerate(mesh["primitives"]):
        if primitive.get("targets"):
            if explicit:
                raise ToolError(f"mesh {name} has morph targets, which are not handled")
            print(f"{name}: left as it is (morph targets)")
            return None
        tris = meshkit.primitive_triangles(doc, primitive)
        if tris is None or not len(tris):
            continue
        arrays = {key: meshkit.read_accessor(doc, index) for key, index in primitive["attributes"].items()}
        parts.append((number, primitive, tris, arrays))
    if not parts:
        return None

    counts = [len(arrays["POSITION"]) for _, _, _, arrays in parts]
    offsets = np.concatenate([[0], np.cumsum(counts)])
    total = int(offsets[-1])

    def column(key, width=None, part_filter=None):
        """An attribute over all the primitives as floats; zeros where one lacks it."""
        widths = [arrays[key].shape[1] for _, _, _, arrays in parts if key in arrays]
        width = width or max(widths)
        out = np.zeros((total, width))
        for (_, primitive, _, arrays), start in zip(parts, offsets):
            if key in arrays:
                values = meshkit.as_float(arrays[key], gltf["accessors"][primitive["attributes"][key]])
                out[start : start + len(values), : min(width, values.shape[1])] = values[:, :width]
        return out

    positions = column("POSITION")
    # attribute weights are relative to the mesh's size, so that scale does not matter
    size = float(np.linalg.norm(positions.max(0) - positions.min(0))) or 1.0
    names = sorted({key for _, _, _, arrays in parts for key in arrays} - {"POSITION"} - set(options.ignore))
    key = [np.repeat(np.arange(len(parts)), counts)[:, None].astype(np.float64)] + [column(key) for key in names]
    metric = []
    if "TEXCOORD_0" in names and options.uv_weight:
        metric.append(column("TEXCOORD_0") * (options.uv_weight * size))
    if "NORMAL" in names and options.normal_weight:
        metric.append(column("NORMAL") * (options.normal_weight * size))
    if "COLOR_0" in names and options.color_weight:
        metric.append(column("COLOR_0", 3) * (options.color_weight * size))
    everywhere = all("NORMAL" in arrays for _, _, _, arrays in parts)
    tris = np.concatenate([part[2] + start for part, start in zip(parts, offsets)])
    owner = np.repeat(np.arange(len(parts)), [len(part[2]) for part in parts])
    target = meshkit.triangle_target(amount, len(tris))
    out, info = meshkit.simplify(
        positions, tris, target,
        key=np.concatenate(key, axis=1),
        attrs=np.concatenate(metric, axis=1) if metric else None,
        normals=column("NORMAL") if everywhere and "NORMAL" not in options.ignore else None,
        border_weight=options.border_weight, seam_weight=options.seam_weight,
        volume_weight=options.volume_weight, component_floor=options.piece_floor,
    )
    owner = owner[info["kept_triangles"]]

    report = {"mesh": name, "primitives": []}
    before = after = 0
    for slot, ((number, primitive, old_tris, arrays), start) in enumerate(zip(parts, offsets)):
        mine = out[owner == slot] - start
        if not len(mine):
            # nothing but zero-area triangles: not worth touching
            before += len(arrays["POSITION"])
            after += len(arrays["POSITION"])
            continue
        kept, new_tris = meshkit.compact(mine)
        for attribute, array in arrays.items():
            like = gltf["accessors"][primitive["attributes"][attribute]]
            rewriter.store(primitive["attributes"], attribute, array[kept], like, meshkit.ARRAY_BUFFER,
                           attribute == "POSITION" or "min" in like)
        index_type = np.uint16 if len(kept) <= 65535 else np.uint32
        rewriter.store(primitive, "indices", new_tris.ravel().astype(index_type)[:, None], {"type": "SCALAR"},
                       meshkit.ELEMENT_ARRAY_BUFFER, False)
        before += len(arrays["POSITION"])
        after += len(kept)
        report["primitives"].append({"primitive": number, "kept": kept.tolist()})
    report.update(vertices=[before, after], triangles=[len(tris), len(out)])
    print("%s: vertices %d -> %d, triangles %d -> %d" % (name, before, after, len(tris), len(out))
          + ("" if len(out) <= target else f" (asked for {target}; nothing more could be removed safely)"))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source")
    parser.add_argument("output")
    parser.add_argument("--amount", type=float, help="fraction of triangles to keep (<= 1) or a triangle count")
    parser.add_argument("--mesh", action="append", default=[], metavar="NAME[=AMOUNT]",
                        help="simplify only this mesh (repeatable); a mesh name or the name of a node using it")
    parser.add_argument("--ignore", action="append", default=[], metavar="ATTRIBUTE",
                        help="an attribute that should not split vertices or count in the error, e.g. TEXCOORD_0 "
                             "for a mesh whose shader does not read it (repeatable)")
    parser.add_argument("--map", metavar="FILE.json", help="write the original index of every kept vertex")
    parser.add_argument("--uv-weight", type=float, default=0.3,
                        help="what an error of 1 in a texture coordinate counts as, in mesh sizes (0.3)")
    parser.add_argument("--normal-weight", type=float, default=0.01, help="the same for normals (0.01)")
    parser.add_argument("--color-weight", type=float, default=0.1, help="the same for vertex colours (0.1)")
    parser.add_argument("--seam-weight", type=float, default=4.0, help="how strongly seams keep their shape (4)")
    parser.add_argument("--border-weight", type=float, default=20.0, help="how strongly open borders keep theirs (20)")
    parser.add_argument("--volume-weight", type=float, default=0.0,
                        help="extra cost for collapses that shrink or swell the shape; try 30 for characters (0)")
    parser.add_argument("--piece-floor", type=float, default=0.0,
                        help="fraction of its triangles each separate piece of a mesh keeps at least (0)")
    options = parser.parse_args()

    doc = meshkit.load_gltf(options.source)
    gltf = doc.gltf
    unknown = [name for name in gltf.get("extensionsUsed", []) if not name.startswith(KNOWN_EXTENSIONS)]
    if unknown:
        print("warning: extensions this tool does not know; check the result if they point at accessors or buffer views:", unknown)

    wanted = {}
    for item in options.mesh:
        name, _, amount = item.partition("=")
        if not amount and options.amount is None:
            raise ToolError(f"--mesh {name} has no amount and there is no --amount")
        wanted[name] = float(amount) if amount else options.amount
    if not wanted and options.amount is None:
        raise ToolError("give --amount, or --mesh NAME=AMOUNT")

    meshes = gltf.get("meshes", [])
    amounts = {}
    if wanted:
        for name, amount in wanted.items():
            found = [i for i, mesh in enumerate(meshes) if mesh.get("name") == name]
            found += [node["mesh"] for node in gltf.get("nodes", []) if node.get("name") == name and "mesh" in node]
            if not found:
                raise ToolError(f"no mesh or mesh node named {name!r}; meshes: {[m.get('name') for m in meshes]}")
            for index in found:
                amounts[index] = amount
    else:
        amounts = {index: options.amount for index in range(len(meshes))}

    rewriter = Rewriter(doc)
    reports = []
    for index in sorted(amounts):
        report = simplify_mesh(doc, rewriter, meshes[index], amounts[index], options, bool(wanted))
        if report:
            reports.append(report)
    binary = rewriter.finish()
    size = meshkit.write_glb(options.output, gltf, binary)
    print(f"{options.output}: {size} bytes (was {os.path.getsize(options.source)})")
    if options.map:
        with open(options.map, "w", encoding="utf-8") as out:
            json.dump({"meshes": reports}, out, separators=(",", ":"))


if __name__ == "__main__":
    meshkit.fail_cleanly(main)
