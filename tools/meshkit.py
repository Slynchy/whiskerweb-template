"""Shared helpers for the tools in this folder: reading and writing glTF, node
transforms, and the quadric edge-collapse simplifier. Needs numpy only."""
import base64
import heapq
import json
import os
import struct
import urllib.parse

import numpy as np

COMPONENT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
COMPONENT_CODE = {np.dtype(v): k for k, v in COMPONENT.items()}
WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER = 34962, 34963
# Extensions that store geometry where these tools do not look
UNREADABLE = ("KHR_draco_mesh_compression", "EXT_meshopt_compression")


class ToolError(Exception):
    """A problem with the input that the user can act on; printed without a traceback."""


def fail_cleanly(main):
    """Runs a tool's main(), turning ToolError into a one-line message and exit code 2."""
    try:
        main()
    except ToolError as error:
        raise SystemExit(f"error: {error}")


# ---------------------------------------------------------------------------------
# glTF files
# ---------------------------------------------------------------------------------


class Document:
    """A loaded glTF: `gltf` is the JSON, `buffers` the bytes of each buffer."""

    def __init__(self, gltf, buffers, path):
        self.gltf, self.buffers, self.path = gltf, buffers, path


def pad4(data, fill=b"\x00"):
    return data + fill * ((4 - len(data) % 4) % 4)


def load_gltf(path):
    """Reads a .glb, or a .gltf with its buffers (files beside it or data: URIs)."""
    with open(path, "rb") as handle:
        data = handle.read()
    embedded = None
    if data[:4] == b"glTF":
        _magic, _version, length = struct.unpack_from("<4sII", data, 0)
        offset, gltf = 12, None
        while offset + 8 <= min(length, len(data)):
            size, kind = struct.unpack_from("<I4s", data, offset)
            chunk = data[offset + 8 : offset + 8 + size]
            if kind == b"JSON":
                gltf = json.loads(chunk)
            elif kind == b"BIN\x00" and embedded is None:
                embedded = chunk
            offset += 8 + size + (-size % 4)
        if gltf is None:
            raise ToolError(f"{path}: no JSON chunk")
    else:
        try:
            gltf = json.loads(data.decode("utf-8-sig"))
        except ValueError:
            raise ToolError(f"{path}: neither a GLB nor glTF JSON")
    for name in UNREADABLE:
        if name in gltf.get("extensionsUsed", []):
            raise ToolError(f"{path} uses {name}; decompress it first (these tools read plain accessors only)")
    buffers = []
    for index, buffer in enumerate(gltf.get("buffers", [])):
        uri = buffer.get("uri")
        if uri is None:
            if embedded is None or index != 0:
                raise ToolError(f"{path}: buffer {index} has no data")
            buffers.append(embedded)
        elif uri.startswith("data:"):
            buffers.append(base64.b64decode(uri.split(",", 1)[1]))
        else:
            with open(os.path.join(os.path.dirname(os.path.abspath(path)), urllib.parse.unquote(uri)), "rb") as handle:
                buffers.append(handle.read())
    return Document(gltf, buffers, path)


def write_glb(path, gltf, binary):
    json_chunk = pad4(json.dumps(gltf, separators=(",", ":")).encode("utf-8"), b" ")
    bin_chunk = pad4(bytes(binary))
    total = 12 + 8 + len(json_chunk) + (8 + len(bin_chunk) if bin_chunk else 0)
    with open(path, "wb") as out:
        out.write(struct.pack("<4sII", b"glTF", 2, total))
        out.write(struct.pack("<I4s", len(json_chunk), b"JSON"))
        out.write(json_chunk)
        if bin_chunk:
            out.write(struct.pack("<I4s", len(bin_chunk), b"BIN\x00"))
            out.write(bin_chunk)
    return total


def read_accessor(doc, index):
    """An accessor's values as an array (count, components) of its own component type."""
    accessor = doc.gltf["accessors"][index]
    if "sparse" in accessor:
        raise ToolError("sparse accessors are not handled")
    width = WIDTH[accessor["type"]]
    dtype = np.dtype(COMPONENT[accessor["componentType"]])
    count = accessor["count"]
    if "bufferView" not in accessor:
        return np.zeros((count, width), dtype)
    view = doc.gltf["bufferViews"][accessor["bufferView"]]
    binary = doc.buffers[view["buffer"]]
    start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
    size = width * dtype.itemsize
    stride = view.get("byteStride", 0) or size
    if count == 0:
        return np.zeros((0, width), dtype)
    if stride == size:
        return np.frombuffer(binary, dtype.newbyteorder("<"), count * width, start).reshape(count, width).astype(dtype)
    raw = np.frombuffer(binary, np.uint8, stride * (count - 1) + size, start)
    pick = np.arange(count)[:, None] * stride + np.arange(size)[None, :]
    return np.frombuffer(raw[pick].tobytes(), dtype.newbyteorder("<")).reshape(count, width).astype(dtype)


def as_float(array, accessor):
    """Accessor values as float64, with `normalized` integers mapped to 0..1 / -1..1."""
    out = array.astype(np.float64)
    if accessor.get("normalized") and array.dtype.kind in "iu":
        out = np.maximum(out / np.iinfo(array.dtype).max, -1.0)
    return out


def primitive_triangles(doc, primitive):
    """A triangle-list primitive's (count, 3) vertex indices, or None for other modes."""
    if primitive.get("mode", 4) != 4:
        return None
    if "indices" in primitive:
        indices = read_accessor(doc, primitive["indices"]).astype(np.int64).ravel()
    else:
        indices = np.arange(doc.gltf["accessors"][primitive["attributes"]["POSITION"]]["count"], dtype=np.int64)
    return indices[: len(indices) // 3 * 3].reshape(-1, 3)


def write_static_glb(path, name, positions, normals, uvs, triangles):
    """Writes one mesh with POSITION, NORMAL and (unless uvs is None) TEXCOORD_0."""
    buffer = bytearray()
    views, accessors = [], []

    def add(array, target, kind, bounds=False):
        data = np.ascontiguousarray(array).astype(array.dtype.newbyteorder("<")).tobytes()
        views.append({"buffer": 0, "byteOffset": len(buffer), "byteLength": len(data), "target": target})
        buffer.extend(pad4(data))
        accessor = {"bufferView": len(views) - 1, "componentType": COMPONENT_CODE[array.dtype], "count": len(array), "type": kind}
        if bounds:
            accessor["min"] = [float(v) for v in array.min(0)]
            accessor["max"] = [float(v) for v in array.max(0)]
        accessors.append(accessor)
        return len(accessors) - 1

    positions = np.asarray(positions, np.float32)
    attributes = {"POSITION": add(positions, ARRAY_BUFFER, "VEC3", True), "NORMAL": add(np.asarray(normals, np.float32), ARRAY_BUFFER, "VEC3")}
    if uvs is not None:
        attributes["TEXCOORD_0"] = add(np.asarray(uvs, np.float32), ARRAY_BUFFER, "VEC2")
    flat = np.asarray(triangles).ravel()
    indices = add(flat.astype(np.uint16 if len(positions) <= 65535 else np.uint32), ELEMENT_ARRAY_BUFFER, "SCALAR")
    gltf = {
        "asset": {"version": "2.0", "generator": "whiskerweb tools"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": name, "mesh": 0}],
        "meshes": [{"name": name, "primitives": [{"attributes": attributes, "indices": indices, "material": 0}]}],
        "materials": [{"name": name}],
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(buffer)}],
    }
    return write_glb(path, gltf, buffer)


# ---------------------------------------------------------------------------------
# Transforms. Matrices are 4 x 4 arrays acting on column vectors.
# ---------------------------------------------------------------------------------


def quat_matrix(q):
    x, y, z, w = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])


def compose(translation, rotation, scale):
    out = np.eye(4)
    out[:3, :3] = quat_matrix(rotation) * np.asarray(scale, np.float64)[None, :]
    out[:3, 3] = translation
    return out


def local_matrix(node):
    if "matrix" in node:
        return np.array(node["matrix"], np.float64).reshape(4, 4).T
    return compose(node.get("translation", (0, 0, 0)), node.get("rotation", (0, 0, 0, 1)), node.get("scale", (1, 1, 1)))


def node_parents(gltf):
    parents = [None] * len(gltf.get("nodes", []))
    for index, node in enumerate(gltf.get("nodes", [])):
        for child in node.get("children", []):
            parents[child] = index
    return parents


def world_matrices(gltf, locals_=None):
    """World matrix of every node, from `locals_` (default: the nodes' own transforms)."""
    nodes = gltf.get("nodes", [])
    if locals_ is None:
        locals_ = [local_matrix(node) for node in nodes]
    parents = node_parents(gltf)
    world = [None] * len(nodes)

    def resolve(index):
        chain = []
        while index is not None and world[index] is None:
            chain.append(index)
            index = parents[index]
        for node in reversed(chain):
            world[node] = locals_[node] if parents[node] is None else world[parents[node]] @ locals_[node]

    for index in range(len(nodes)):
        resolve(index)
    return world


def scene_nodes(gltf, scene=None):
    """Indices of the nodes of a scene (default: the file's default scene), parents first."""
    scenes = gltf.get("scenes")
    if scenes:
        roots = scenes[gltf.get("scene", 0) if scene is None else scene].get("nodes", [])
    else:
        parents = node_parents(gltf)
        roots = [i for i, parent in enumerate(parents) if parent is None]
    out, stack = [], list(reversed(roots))
    while stack:
        index = stack.pop()
        out.append(index)
        stack.extend(reversed(gltf["nodes"][index].get("children", [])))
    return out


# ---------------------------------------------------------------------------------
# Simplification
# ---------------------------------------------------------------------------------


def _triangle_quadrics(X, tris, weight):
    """Garland & Heckbert's n-dimensional quadrics: squared distance to each triangle's
    plane in position + attribute space. X: (F, n, D). Returns A (F, m, D, D), b (F, m, D),
    c (F, m)."""
    p, q, r = X[:, tris[:, 0]], X[:, tris[:, 1]], X[:, tris[:, 2]]
    e1 = q - p
    e1 /= np.maximum(np.linalg.norm(e1, axis=-1, keepdims=True), 1e-30)
    e2 = r - p
    e2 -= e1 * (e2 * e1).sum(-1, keepdims=True)
    e2 /= np.maximum(np.linalg.norm(e2, axis=-1, keepdims=True), 1e-30)
    D = X.shape[-1]
    A = np.eye(D)[None, None] - e1[..., :, None] * e1[..., None, :] - e2[..., :, None] * e2[..., None, :]
    pe1 = (p * e1).sum(-1, keepdims=True)
    pe2 = (p * e2).sum(-1, keepdims=True)
    b = pe1 * e1 + pe2 * e2 - p
    c = (p * p).sum(-1) - pe1[..., 0] ** 2 - pe2[..., 0] ** 2
    return A * weight[..., None, None], b * weight[..., None], c * weight


def simplify(
    frames,
    tris,
    target,
    key=None,
    attrs=None,
    normals=None,
    border_weight=20.0,
    seam_weight=4.0,
    volume_weight=0.0,
    component_floor=0.0,
    flip_cos=0.2,
    max_cost=None,
):
    """Quadric-error edge collapse, cheapest first, until `target` triangles remain.

    Every collapse moves one point of the surface onto a neighbouring point, so the
    result uses a SUBSET of the input vertices, each with its own position and
    attributes: per-vertex data kept elsewhere (a vertex-animation texture) stays valid.

    Vertices that coincide (in every pose) are one point of the surface; each of them
    is a "wedge" of that point with its own attributes (a hard edge, a texture seam). A
    point with wedges only moves along its seam; a point where three or more wedges
    meet, a point on an edge shared by more than two triangles, or a point of an open
    border that would have to leave the border never moves.

    frames  (F, n, 3) vertex positions in F poses (F = 1, or (n, 3), for a static mesh);
            the cost of a collapse is the mean of its quadric error over the poses
    tris    (m, 3) vertex indices
    key     (n, k) values that tell two coincident vertices apart (normals, texture
            coordinates); coincident vertices with equal keys are welded. None: every
            coincident vertex is welded.
    attrs   (n, a) attributes that count in the error, already scaled to position units
    normals (n, 3) or (F, n, 3) vertex normals: a collapse is refused if it leaves a
            triangle facing against the normals of its corners
    border_weight, seam_weight
            how strongly open borders and seams resist changing shape
    volume_weight
            extra cost for the volume a collapse adds or removes (0: plain quadrics);
            keeps thin rounded parts, such as limbs, fuller
    component_floor
            fraction of its triangles every connected piece keeps at least
    flip_cos  a collapse is refused if it turns a triangle's normal by more than this
    max_cost  stop when the cheapest collapse costs more than this

    Returns (tris, info). tris index the ORIGINAL vertices (the lowest-numbered vertex
    of each welded group). info: `kept_triangles` (which input triangles survive, in
    order), `pieces` ((before, after) triangles of each connected piece) and counts.
    """
    frames = np.asarray(frames, np.float64)
    if frames.ndim == 2:
        frames = frames[None]
    F, n, _ = frames.shape
    tris = np.asarray(tris, np.int64).reshape(-1, 3)
    extent = float(np.linalg.norm(frames.reshape(-1, 3).max(0) - frames.reshape(-1, 3).min(0))) or 1.0

    # points: vertices that coincide in every pose
    flat = np.round(frames.transpose(1, 0, 2).reshape(n, -1) / (extent * 1e-6))
    _, point_of = np.unique(flat, axis=0, return_inverse=True)
    point_of = point_of.ravel()
    # wedges: weld the vertices of a point that have the same key
    if key is None:
        wkey = point_of[:, None].astype(np.float64)
    else:
        wkey = np.concatenate([point_of[:, None], np.round(np.asarray(key, np.float64), 5)], axis=1)
    _, first, inverse = np.unique(wkey, axis=0, return_index=True, return_inverse=True)
    rep = first[inverse.ravel()]  # lowest vertex index of each wedge
    tris = rep[tris]
    pts = point_of[tris]
    degenerate = (pts[:, 0] == pts[:, 1]) | (pts[:, 1] == pts[:, 2]) | (pts[:, 0] == pts[:, 2])
    tris = tris[~degenerate]
    m = len(tris)
    point_count = int(point_of.max()) + 1 if n else 0
    P = np.zeros((F, point_count, 3))
    P[:, point_of] = frames
    if normals is not None:
        normals = np.asarray(normals, np.float64)
        if normals.ndim == 2:
            normals = np.broadcast_to(normals[None], (F,) + normals.shape)

    X = frames if attrs is None else np.concatenate(
        [frames, np.broadcast_to(np.asarray(attrs, np.float64)[None], (F, n, np.shape(attrs)[1]))], axis=2
    )
    D = X.shape[2]

    # per-wedge quadrics
    a, b, c = frames[:, tris[:, 0]], frames[:, tris[:, 1]], frames[:, tris[:, 2]]
    normal = np.cross(b - a, c - a)
    area = 0.5 * np.linalg.norm(normal, axis=-1)  # (F, m)
    unit = normal / np.maximum(2 * area[..., None], 1e-30)
    tA, tb, tc = _triangle_quadrics(X, tris, area)
    QA = np.zeros((F, n, D, D))
    Qb = np.zeros((F, n, D))
    Qc = np.zeros((F, n))
    for k in range(3):
        np.add.at(QA, (slice(None), tris[:, k]), tA)
        np.add.at(Qb, (slice(None), tris[:, k]), tb)
        np.add.at(Qc, (slice(None), tris[:, k]), tc)

    # edges of the surface
    edge_tris = {}
    for t in range(m):
        for k in range(3):
            u, v = int(point_of[tris[t, k]]), int(point_of[tris[t, (k + 1) % 3]])
            edge_tris.setdefault((u, v) if u < v else (v, u), []).append((t, k))
    border = np.zeros(point_count, bool)
    locked = np.zeros(point_count, bool)
    seams = 0

    def constrain(t, k, weight):
        """A plane through the edge, square to the triangle, keeps the edge where it is."""
        i, j = tris[t, k], tris[t, (k + 1) % 3]
        p, q = frames[:, i], frames[:, j]
        e = q - p
        side = np.cross(e, unit[:, t])
        side /= np.maximum(np.linalg.norm(side, axis=-1, keepdims=True), 1e-30)
        d = -(side * p).sum(-1)
        w = weight * (e * e).sum(-1)
        A3 = side[:, :, None] * side[:, None, :] * w[:, None, None]
        for wedge in (i, j):
            QA[:, wedge, :3, :3] += A3
            Qb[:, wedge, :3] += side * (d * w)[:, None]
            Qc[:, wedge] += d * d * w

    for (u, v), uses in edge_tris.items():
        if len(uses) == 1:
            border[u] = border[v] = True
            constrain(*uses[0], border_weight)
        elif len(uses) > 2:
            locked[u] = locked[v] = True
        else:
            (t0, k0), (t1, k1) = uses
            w0 = {int(point_of[tris[t0, k0]]): tris[t0, k0], int(point_of[tris[t0, (k0 + 1) % 3]]): tris[t0, (k0 + 1) % 3]}
            w1 = {int(point_of[tris[t1, k1]]): tris[t1, k1], int(point_of[tris[t1, (k1 + 1) % 3]]): tris[t1, (k1 + 1) % 3]}
            if w0[u] != w1[u] or w0[v] != w1[v]:
                seams += 1
                constrain(t0, k0, seam_weight)
                constrain(t1, k1, seam_weight)

    T = tris.copy()
    alive = np.ones(m, bool)
    point_tris = [set() for _ in range(point_count)]
    for t in range(m):
        for k in range(3):
            point_tris[int(point_of[T[t, k]])].add(t)
    point_alive = np.array([len(s) > 0 for s in point_tris], bool)

    # connected pieces, for `component_floor`
    parent = list(range(point_count))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for t in range(m):
        ra = find(int(point_of[T[t, 0]]))
        for k in (1, 2):
            parent[find(int(point_of[T[t, k]]))] = ra
    piece = np.array([find(x) for x in range(point_count)], np.int64)
    piece_left = {}
    for t in range(m):
        root = int(piece[point_of[T[t, 0]]])
        piece_left[root] = piece_left.get(root, 0) + 1
    piece_start = dict(piece_left)
    piece_min = {root: int(np.ceil(count * component_floor)) for root, count in piece_left.items()}

    def neighbours(u):
        out = set()
        for t in point_tris[u]:
            for k in range(3):
                out.add(int(point_of[T[t, k]]))
        out.discard(u)
        return out

    tiny = 1e-12 * extent * extent

    def evaluate(u, v):
        """Returns (cost, wedge map, edge triangles) of moving point u onto v, or None."""
        if locked[u]:
            return None
        shared = point_tris[u] & point_tris[v]
        if not shared or len(shared) > 2:
            return None
        if border[u] and len(shared) != 1:
            return None
        if piece_left[int(piece[u])] - len(shared) < piece_min[int(piece[u])]:
            return None
        opposite = set()
        wedge_map = {}
        for t in shared:
            for k in range(3):
                w = int(T[t, k])
                p = int(point_of[w])
                if p == u:
                    wu = w
                elif p == v:
                    wv = w
                else:
                    opposite.add(p)
            if wedge_map.setdefault(wu, wv) != wv:
                return None
        if (neighbours(u) & neighbours(v)) != opposite:
            return None
        moved = point_tris[u] - shared
        if not moved:
            return None
        existing = set()
        for t in point_tris[v] - shared:
            existing.add(frozenset(int(point_of[w]) for w in T[t]))
        before = np.empty((len(moved), 3), np.int64)
        after = np.empty((len(moved), 3), np.int64)
        corners = np.empty((len(moved), 3), np.int64)
        for row, t in enumerate(moved):
            pts_after = []
            for k in range(3):
                w = int(T[t, k])
                p = int(point_of[w])
                before[row, k] = p
                if p == u:
                    if w not in wedge_map:
                        return None
                    p = v
                    w = wedge_map[w]
                after[row, k] = p
                corners[row, k] = w
                pts_after.append(p)
            if frozenset(pts_after) in existing:
                return None
        n0 = np.cross(P[:, before[:, 1]] - P[:, before[:, 0]], P[:, before[:, 2]] - P[:, before[:, 0]])
        n1 = np.cross(P[:, after[:, 1]] - P[:, after[:, 0]], P[:, after[:, 2]] - P[:, after[:, 0]])
        l0 = np.linalg.norm(n0, axis=-1)
        l1 = np.linalg.norm(n1, axis=-1)
        if ((n0 * n1).sum(-1) < flip_cos * l0 * l1 - 1e-30).any() or (l1 < tiny).any():
            return None
        if normals is not None and ((n1 * normals[:, corners].sum(2)).sum(-1) <= 0).any():
            return None
        cost = 0.0
        if volume_weight:
            # the volume the surface sweeps through as u moves onto v, signed: collapses
            # that only shrink (or only swell) a rounded shape cost more
            sweep = (n0 * (P[:, v] - P[:, u])[:, None, :]).sum(-1).sum(-1) / 6
            cost += volume_weight * float((sweep * sweep / np.maximum(0.5 * l0.sum(-1), 1e-30)).mean())
        for wu, wv in wedge_map.items():
            x = X[:, wv]
            A = QA[:, wu] + QA[:, wv]
            cost += float(
                (np.einsum("fi,fij,fj->f", x, A, x) + 2 * ((Qb[:, wu] + Qb[:, wv]) * x).sum(-1) + Qc[:, wu] + Qc[:, wv]).mean()
            )
        return max(cost, 0.0), wedge_map, shared

    heap = []
    queued = set()
    parked = [set() for _ in range(point_count)]
    seq = 0

    def offer(u, v):
        nonlocal seq
        if (u, v) in queued:
            return
        result = evaluate(u, v)
        if result is None:
            parked[u].add(v)
            return
        parked[u].discard(v)
        queued.add((u, v))
        seq += 1
        heapq.heappush(heap, (result[0], seq, u, v))

    if m > target:
        for u, v in edge_tris:
            offer(u, v)
            offer(v, u)

    left = m
    last_cost = 0.0
    collapses = 0
    while left > target and heap:
        cost, _, u, v = heapq.heappop(heap)
        queued.discard((u, v))
        if not (point_alive[u] and point_alive[v]):
            continue
        result = evaluate(u, v)
        if result is None:
            if point_tris[u] & point_tris[v]:
                parked[u].add(v)
            continue
        now, wedge_map, shared = result
        if now > cost * (1 + 1e-9) + 1e-30:
            queued.add((u, v))
            seq += 1
            heapq.heappush(heap, (now, seq, u, v))
            continue
        if max_cost is not None and now > max_cost:
            break
        for t in shared:
            alive[t] = False
            for k in range(3):
                point_tris[int(point_of[T[t, k]])].discard(t)
        for t in list(point_tris[u]):
            for k in range(3):
                w = int(T[t, k])
                if int(point_of[w]) == u:
                    T[t, k] = wedge_map[w]
            point_tris[v].add(t)
        point_tris[u] = set()
        point_alive[u] = False
        for wu, wv in wedge_map.items():
            QA[:, wv] += QA[:, wu]
            Qb[:, wv] += Qb[:, wu]
            Qc[:, wv] += Qc[:, wu]
        left -= len(shared)
        piece_left[int(piece[u])] -= len(shared)
        last_cost = now
        collapses += 1
        for x in neighbours(v):
            offer(v, x)
            offer(x, v)
            for y in list(parked[x]):
                if point_alive[y]:
                    offer(x, y)
                else:
                    parked[x].discard(y)

    out = T[alive]
    info = {
        "kept_triangles": np.flatnonzero(~degenerate)[alive],
        "pieces": sorted(((piece_start[root], piece_left[root]) for root in piece_start), reverse=True),
        "points": point_count,
        "wedges": int(len(first)),
        "seam_edges": seams,
        "border_points": int(border.sum()),
        "locked_points": int(locked.sum()),
        "degenerate_dropped": int(degenerate.sum()),
        "triangles_in": int(m),
        "triangles": int(len(out)),
        "vertices": int(len(np.unique(out))),
        "collapses": collapses,
        "last_cost": last_cost,
    }
    return out, info


def compact(tris):
    """Returns (kept vertex indices in ascending order, tris renumbered to them)."""
    tris = np.asarray(tris, np.int64)
    kept = np.unique(tris)
    lookup = np.full(int(kept.max()) + 1 if len(kept) else 0, -1, np.int64)
    lookup[kept] = np.arange(len(kept))
    return kept, lookup[tris]


def triangle_target(amount, triangles):
    """`amount` at or below 1 is the fraction of triangles to keep, above 1 a count."""
    return int(round(triangles * amount)) if amount <= 1 else int(amount)
