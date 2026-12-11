"""Bakes the shadows static scenery casts under one directional light into a mask.

  python bake_shadows.py scene.glb shadow_mask.png --to-light 0.61 0.71 0.35
         --area -20 -130 33 132 --density 12 --levels 0 -0.5 --exclude "^Cloud"

When the light and the scenery never move, their shadows can be worked out once
instead of being rendered every frame (no shadow pass, no depth texture - the costly
part on low-end phones). Every triangle of the scenery is slid along the light onto one
to three horizontal receiver planes and filled in; a ground or water shader then reads
the mask with one texture lookup.

  scene           .glb/.gltf; every mesh node of its default scene casts, placed by its
                  world transform (y is up)
  --to-light      direction from the scene towards the light; y must be positive
  --area          MIN_X MIN_Z WIDTH LENGTH of the rectangle of ground the mask covers
  --density       texels per world unit (default 8)
  --levels        heights of the receiver planes, one channel each: R, G, B (default 0)
  --include RE    only nodes matching the regular expression cast (repeatable)
  --exclude RE    nodes matching it do not cast (repeatable). Both are tested against
                  the node's path (Parent/Child), its mesh's name and its materials'.
  --skin          only the part of a triangle higher than this above a level casts on
                  it, so a surface does not shadow itself (default 0.01)
  --supersample   drawn this many times larger and averaged down (default 3)
  --json          where to write the description (default: beside the mask, .json)
  --preview       also save the mask turned a quarter, for a look at long levels
  --layout FILE   place the meshes of the scene file by a JSON list instead of by its
                  nodes: {"nodes": [{"n": name, "m": mesh name, "p": [x, y, z],
                  "q": [x, y, z, w], "s": [x, y, z], "cast": 0/1, "mat": material}]}.
                  Entries with "cast" 0 are skipped; "n", "m", "mat" are what
                  --include/--exclude test.

Output: an RGB PNG, WIDTH x LENGTH x density texels; column = x, row = z, row 0 at
MIN_Z; 255 = fully shadowed. The outermost texels are black, so that with clamped
sampling everything beyond the mask reads as lit. The JSON beside it records the area,
density, levels, slope and size. To sample from a shader, for a point (x, y, z) lying on
the plane of level L:

  u = (x - minX) / width      v = (z - minZ) / length

and for a point at another height, first slide it along the light onto the level:
  x += (y - L) * slope[0]     z += (y - L) * slope[1]
"""
import argparse
import json
import os
import re
import sys

import numpy as np
from PIL import Image, ImageDraw

sys.dont_write_bytecode = True  # no __pycache__ beside the tools
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import meshkit  # noqa: E402
from meshkit import ToolError  # noqa: E402


def mesh_triangles(doc):
    """Triangles of every mesh, as (count, 3, 3) corner positions in the mesh's space."""
    out = []
    for mesh in doc.gltf.get("meshes", []):
        parts = []
        for primitive in mesh["primitives"]:
            tris = meshkit.primitive_triangles(doc, primitive)
            if tris is None or not len(tris):
                continue
            accessor = doc.gltf["accessors"][primitive["attributes"]["POSITION"]]
            positions = meshkit.as_float(meshkit.read_accessor(doc, primitive["attributes"]["POSITION"]), accessor)
            parts.append(positions[tris])
        out.append(np.concatenate(parts) if parts else np.zeros((0, 3, 3)))
    return out


def material_names(gltf, mesh):
    materials = gltf.get("materials", [])
    return [materials[p["material"]].get("name", "") for p in mesh["primitives"] if "material" in p and p["material"] < len(materials)]


def scene_casters(doc, triangles):
    """(labels, world-space triangles) of every mesh node of the default scene."""
    gltf = doc.gltf
    world = meshkit.world_matrices(gltf)
    parents = meshkit.node_parents(gltf)
    for index in meshkit.scene_nodes(gltf):
        node = gltf["nodes"][index]
        if "mesh" not in node:
            continue
        path, at = [], index
        while at is not None:
            path.append(gltf["nodes"][at].get("name", ""))
            at = parents[at]
        mesh = gltf["meshes"][node["mesh"]]
        labels = ["/".join(reversed(path)), mesh.get("name", "")] + material_names(gltf, mesh)
        matrix = world[index]
        yield labels, triangles[node["mesh"]] @ matrix[:3, :3].T + matrix[:3, 3]


def layout_casters(doc, triangles, path):
    with open(path, encoding="utf-8") as handle:
        layout = json.load(handle)
    by_name = {mesh.get("name"): tris for mesh, tris in zip(doc.gltf.get("meshes", []), triangles)}
    for node in layout["nodes"] if isinstance(layout, dict) else layout:
        if ("cast" in node and not node["cast"]) or node["m"] not in by_name:
            continue
        labels = [str(node.get("n", "")), node["m"], str(node.get("mat", ""))]
        rotation = meshkit.quat_matrix(node.get("q", (0, 0, 0, 1)))
        yield labels, (by_name[node["m"]] * node.get("s", (1, 1, 1))) @ rotation.T + node.get("p", (0, 0, 0))


def shadow(triangle, level, skin, slope, origin, scale):
    """The part of a triangle above a level, slid along the light onto it, in pixels."""
    floor = level + skin
    out = []
    previous = triangle[2]
    for point in triangle:
        if (previous[1] > floor) != (point[1] > floor):
            t = (floor - previous[1]) / (point[1] - previous[1])
            out.append(previous + (point - previous) * t)
        if point[1] > floor:
            out.append(point)
        previous = point
    if len(out) < 3:
        return None
    return [((p[0] + (p[1] - level) * slope[0] - origin[0]) * scale,
             (p[2] + (p[1] - level) * slope[1] - origin[1]) * scale) for p in out]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scene")
    parser.add_argument("output")
    parser.add_argument("--to-light", type=float, nargs=3, required=True, metavar=("X", "Y", "Z"))
    parser.add_argument("--area", type=float, nargs=4, required=True, metavar=("MIN_X", "MIN_Z", "WIDTH", "LENGTH"))
    parser.add_argument("--density", type=float, default=8.0)
    parser.add_argument("--levels", type=float, nargs="+", default=[0.0])
    parser.add_argument("--include", action="append", default=[])
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("--skin", type=float, default=0.01)
    parser.add_argument("--supersample", type=int, default=3)
    parser.add_argument("--json")
    parser.add_argument("--preview")
    parser.add_argument("--layout")
    options = parser.parse_args()

    light = options.to_light
    if light[1] <= 0:
        raise ToolError("--to-light must point upwards (y > 0)")
    if not 1 <= len(options.levels) <= 3:
        raise ToolError("--levels takes one to three heights")
    slope = (-light[0] / light[1], -light[2] / light[1])
    min_x, min_z, area_width, area_length = options.area
    width = round(area_width * options.density)
    height = round(area_length * options.density)
    if width < 3 or height < 3 or options.supersample < 1:
        raise ToolError("the area, density or supersample is too small")
    include = [re.compile(pattern) for pattern in options.include]
    exclude = [re.compile(pattern) for pattern in options.exclude]

    doc = meshkit.load_gltf(options.scene)
    triangles = mesh_triangles(doc)
    casters = layout_casters(doc, triangles, options.layout) if options.layout else scene_casters(doc, triangles)

    scale = options.density * options.supersample
    big = (width * options.supersample, height * options.supersample)
    images = [Image.new("L", big, 0) for _ in options.levels]
    draws = [ImageDraw.Draw(image) for image in images]
    lowest = min(options.levels)
    used = drawn = 0
    for labels, points in casters:
        if include and not any(pattern.search(label) for pattern in include for label in labels):
            continue
        if any(pattern.search(label) for pattern in exclude for label in labels):
            continue
        used += 1
        for triangle in points[points[:, :, 1].max(axis=1) > lowest + options.skin]:
            drawn += 1
            for level, draw in zip(options.levels, draws):
                polygon = shadow(triangle, level, options.skin, slope, (min_x, min_z), scale)
                if polygon:
                    draw.polygon(polygon, fill=255)
    if not used:
        raise ToolError("no node casts a shadow; check --include/--exclude and that the scene has mesh nodes")

    channels = []
    for image in images:
        image = image.resize((width, height), Image.BOX)
        # the outermost texels stay black, so that what lies beyond the mask reads as lit
        ImageDraw.Draw(image).rectangle([0, 0, width - 1, height - 1], outline=0)
        channels.append(image)
    while len(channels) < 3:
        channels.append(Image.new("L", (width, height), 0))
    mask = Image.merge("RGB", channels)
    mask.save(options.output, optimize=True)
    if options.preview:
        mask.transpose(Image.ROTATE_90).save(options.preview)

    description = {
        "image": os.path.basename(options.output),
        "width": width,
        "height": height,
        "area": {"minX": min_x, "minZ": min_z, "width": area_width, "length": area_length},
        "density": options.density,
        "levels": list(options.levels),
        "channels": ["r", "g", "b"][: len(options.levels)],
        "slope": [slope[0], slope[1]],
        "toLight": list(light),
        "skin": options.skin,
    }
    json_path = options.json or os.path.splitext(options.output)[0] + ".json"
    with open(json_path, "w", encoding="utf-8") as out:
        json.dump(description, out, indent=2)
    print(f"{used} casters, {drawn} triangles -> {options.output} {width}x{height}, "
          f"{os.path.getsize(options.output)} bytes; {json_path}")


if __name__ == "__main__":
    meshkit.fail_cleanly(main)
