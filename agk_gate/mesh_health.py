"""Is a mesh sound? What a budget cannot see (23 Dec 2026).

A model can be inside every budget and still be broken: a vertex at NaN, faces
turned inside out, a textured mesh with no UVs, skin vertices no bone moves.
Of 22 such models tried on 23 Dec 2026 the gate passed 21 without a word.

``health_parts`` reads any supported format into the same few arrays (one
``Part`` per mesh, in the file's own space, so a mirrored placement does not
read as flipped); ``health_findings`` judges them. Each finding belongs to a
rule with a severity in ``[severity]`` ("fail", "warn" or "off"):

================== ======= ==================================================
rule               default what it finds
================== ======= ==================================================
broken_vertices    fail    positions that are not numbers (NaN, infinity)
stray_vertices     warn    a few vertices far away from all the others
unweighted         fail    vertices of a skinned mesh that no bone moves
skin_weights       warn    glTF weights that do not add up to 1
flipped_faces      warn    neighbours facing opposite ways; a closed mesh
                           that is inside out
normals            warn    missing, zero-length, or pointing into the surface
uvs                warn    none on a textured mesh, all on one point, or so
                           far out that half precision loses the texture
duplicate_faces    warn    the same triangle twice, facing the same way
loose_vertices     warn    vertices no face uses
split_vertices     warn    glTF vertices stored again and again, unindexed
holes              off     open edges, and edges shared by three faces
================== ======= ==================================================

``holes`` is off by default because plenty of good assets are open: a cloak, a
leaf card, a building with no floor.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from agk_gate.common import GLTF_SUFFIXES, np
from agk_gate.usd import USD_SUFFIXES

#: rule -> default severity.
HEALTH_RULES: dict[str, str] = {
    "broken_vertices": "fail", "stray_vertices": "warn", "unweighted": "fail", "skin_weights": "warn",
    "flipped_faces": "warn", "normals": "warn", "uvs": "warn", "duplicate_faces": "warn",
    "loose_vertices": "warn", "split_vertices": "warn", "holes": "off",
}

#: A face is "against its normals" when the two disagree by more than this
#: (cosine); a sliver whose smooth normals lean past 90 degrees is not.
NORMAL_AGAINST = -0.2
#: Shares below which a finding is left unsaid: a stray face in a scan or a
#: handful of loose vertices is not worth an artist's time.
NORMALS_SHARE = 0.02
FLIPPED_EDGE_SHARE = 0.005
LOOSE_SHARE, LOOSE_COUNT = 0.01, 10
SPLIT_SHARE, SPLIT_COUNT = 0.5, 300
#: "Far away": this many times further from the middle than 99% of the mesh,
#: for at most this share of its vertices.
STRAY_TIMES, STRAY_SHARE = 50.0, 0.005
#: Beyond this a 16-bit UV (Unreal's default) moves in steps of 1/16 of the
#: texture or coarser.
FAR_UV = 64.0
WEIGHT_SUM_TOLERANCE = 0.05
WEIGHT_NONE = 1e-4
#: Unreal's collision meshes (the same list as readers.FBX_COLLISION_PREFIXES).
COLLISION_PREFIXES = ("ucx_", "ubx_", "usp_", "ucp_")
#: Meshes past this many triangles are not judged edge by edge (memory).
EDGE_LIMIT = 6_000_000


@dataclass
class Part:
    """One mesh: ``points`` (v, 3), ``faces`` (t, 3) into them, and per face
    corner ``normals`` (t, 3, 3) and ``uvs`` (t, 3, 2) when the format has them.
    None means "this format or reader does not say", never "missing"."""

    name: str
    points: object
    faces: object
    normals: object = None
    uvs: object = None
    missing_normals: bool = False
    missing_uvs: bool = False        # none, although its material has a texture
    textured: bool = False
    weights: object = None           # sum of the bone weights of each used vertex
    weights_sum_to_one: bool = False  # the format says they must (glTF)
    loose: int = 0
    vertices: int = 0
    repeated: int = 0                # stored vertices identical to another in every attribute
    extra: dict = field(default_factory=dict)


# - reading - #

def health_parts(path: Path) -> list[Part]:
    from agk_gate.readers import FBX_SUFFIXES
    suffix = Path(path).suffix.lower()
    if suffix in FBX_SUFFIXES:
        return _fbx_parts(path)
    if suffix in GLTF_SUFFIXES:
        return _gltf_parts(path)
    if suffix in USD_SUFFIXES:
        from agk_gate.readers import usd_summary
        return [Part(f"mesh {i}", points, faces) for i, (points, faces)
                in enumerate(usd_summary(path).meshes) if len(faces)]
    from agk_gate.readers import load_scene
    scene = load_scene(path)
    items = scene.geometry.items() if hasattr(scene, "geometry") else [(Path(path).stem, scene)]
    parts = []
    for name, mesh in items:
        faces, points = getattr(mesh, "faces", None), getattr(mesh, "vertices", None)
        if faces is None or points is None or not len(faces):
            continue
        parts.append(Part(str(name), np.asarray(points, np.float64), np.asarray(faces, np.int64)))
    return parts


def _gltf_parts(path: Path) -> list[Part]:
    from agk_gate.readers import (
        _accessor_numpy, _gltf_draco, _gltf_render_meshes, _gltf_triangles,
        gltf_undecodable_compression, gltf_document,
    )
    document = gltf_document(path)
    if gltf_undecodable_compression(path):
        return []                       # the gate already says the shape checks are skipped
    render = _gltf_render_meshes(document)
    materials = document.get("materials") or []
    buffers: dict = {}
    parts = []
    placed = {node["mesh"]: node.get("name") for node in document.get("nodes") or []
              if isinstance(node.get("mesh"), int)}
    for index, mesh in enumerate(document.get("meshes") or []):
        if index not in render:
            continue
        name = mesh.get("name") or placed.get(index) or f"mesh {index}"
        seen_vertices: set = set()
        for primitive in mesh.get("primitives") or []:
            attributes = primitive.get("attributes") or {}
            if _gltf_draco(primitive) or "POSITION" not in attributes:
                continue
            faces = _gltf_triangles(path, document, primitive, buffers)
            if faces is None or not len(faces):
                continue
            points = _accessor_numpy(path, document, attributes["POSITION"], buffers)[:, :3]
            if int(faces.max()) >= len(points) or int(faces.min()) < 0:
                continue                # damaged: the triangle checks fail it with the reason
            part = Part(name, points, faces, vertices=len(points))
            used = np.zeros(len(points), dtype=bool)
            used[faces.reshape(-1)] = True

            def read(key, width):
                values = _accessor_numpy(path, document, attributes[key], buffers)[:, :width]
                return values if len(values) == len(points) else None

            columns = [points]
            normals = read("NORMAL", 3) if "NORMAL" in attributes else None
            part.missing_normals = "NORMAL" not in attributes
            if normals is not None:
                part.normals = normals[faces]
            material = primitive.get("material")
            material = materials[material] if isinstance(material, int) \
                and 0 <= material < len(materials) else {}
            part.textured, sets = _gltf_texture_sets(material)
            first = min(sets) if sets else 0
            key = f"TEXCOORD_{first}"
            if sets and sets[first] is not None:
                part.extra["uv_transform"] = sets[first]
            if key in attributes:
                uv = read(key, 2)
                part.uvs = uv[faces] if uv is not None else None
            else:
                part.missing_uvs = part.textured
            part.weights, part.weights_sum_to_one = _gltf_weights(attributes, read, used), True
            # Several primitives often share one vertex buffer: each vertex is
            # judged once, and only as loose when none of them uses it.
            signature = tuple(sorted((key, value) for key, value in attributes.items()
                                     if isinstance(value, int)))
            part.extra["buffer"] = (index, signature)
            part.extra["used"] = used
            if signature not in seen_vertices:
                seen_vertices.add(signature)
                for key in sorted(attributes):
                    if key != "POSITION":
                        values = _accessor_numpy(path, document, attributes[key], buffers)
                        if len(values) == len(points):
                            columns.append(values)
                part.repeated = _repeated(np.concatenate(columns, axis=1)[used])
            parts.append(part)
    shared: dict = {}
    for part in parts:
        key = part.extra["buffer"]
        shared[key] = shared[key] | part.extra["used"] if key in shared else part.extra["used"]
    for part in parts:                  # the first part of each buffer carries its loose count
        used = shared.pop(part.extra["buffer"], None)
        if used is not None:
            part.loose = int(np.count_nonzero(~used))
    return parts


def _gltf_texture_sets(material: dict) -> tuple[bool, dict]:
    """(has a texture, {UV set its textures read: (matrix, offset) they read it
    through, or None when one reads it as stored})."""
    from agk_gate.readers import uv_transform
    sets: dict = {}

    def visit(value) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key.endswith("Texture") and isinstance(item, dict) \
                        and isinstance(item.get("index"), int):
                    channel, matrix, offset = uv_transform(item)
                    if "KHR_texture_transform" not in (item.get("extensions") or {}):
                        sets[channel] = None
                    else:
                        sets.setdefault(channel, (matrix, offset))
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(material)
    return bool(sets), sets


def _gltf_weights(attributes: dict, read, used):
    """Sum of every WEIGHTS_n of each used vertex, or None when not skinned."""
    names = [key for key in attributes if key.startswith("WEIGHTS_") and key[8:].isdigit()]
    if not names or not any(key.startswith("JOINTS_") for key in attributes):
        return None
    total = None
    for key in names:
        values = read(key, 4)
        if values is None:
            return None
        total = values.sum(axis=1) if total is None else total + values.sum(axis=1)
    return total[used]


def _fbx_parts(path: Path) -> list[Part]:
    from agk_gate.readers import (
        _fbx_fan, _fbx_graph, _fbx_id, _fbx_layer_values, _fbx_mesh_label, _fbx_polygons,
        _fbx_skin_binds, _fbx_tree,
    )
    top = _fbx_tree(path)
    graph = _fbx_graph(top)
    objects = top.get("Objects")
    textures = {_fbx_id(node) for node in objects.children if node.name in ("Texture", "LayeredTexture")} \
        if objects is not None else set()
    parts = []
    for geometry_id in graph["rendered"]:
        geometry = graph["geometries"][geometry_id]
        index_node, vertex_node = geometry.child("PolygonVertexIndex"), geometry.child("Vertices")
        if index_node is None or not index_node.props or vertex_node is None or not vertex_node.props:
            continue
        points = np.asarray(vertex_node.props[0], dtype=np.float64)
        if points.size % 3:
            continue                    # corrupt: the triangle count already fails it
        points = points.reshape(-1, 3)
        corners, starts, sizes = _fbx_polygons(index_node.props[0])
        fan, _owner = _fbx_fan(starts, sizes)
        if not len(fan) or int(corners.max()) >= len(points):
            continue
        used = np.zeros(len(points), dtype=bool)
        used[corners] = True
        part = Part(_fbx_mesh_label(graph, geometry_id), points, corners[fan],
                    vertices=len(points), loose=int(np.count_nonzero(~used)))
        layer = geometry.child("LayerElementNormal")
        part.missing_normals = layer is None
        if layer is not None:
            values = _fbx_layer_values(layer, "Normals", "NormalsIndex", 3, corners)
            part.normals = values[fan] if values is not None else None
        owners = [item for item in graph["parents"].get(geometry_id, ()) if item in graph["models"]]
        part.textured = any(texture in textures for owner in owners
                            for material in graph["children"].get(owner, ())
                            if material in graph["materials"]
                            for texture in graph["children"].get(material, ()))
        layer = geometry.child("LayerElementUV")
        if layer is None:
            part.missing_uvs = part.textured
        else:
            values = _fbx_layer_values(layer, "UV", "UVIndex", 2, corners)
            part.uvs = values[fan] if values is not None else None
        binds = _fbx_skin_binds(graph, geometry_id)
        if binds:
            total = np.zeros(len(points))
            for cluster, _bone in binds:
                indexes, weights = cluster.child("Indexes"), cluster.child("Weights")
                if indexes is None or weights is None or not indexes.props or not weights.props:
                    continue
                at = np.asarray(indexes.props[0], dtype=np.int64).reshape(-1)
                amount = np.asarray(weights.props[0], dtype=np.float64).reshape(-1)
                size = min(len(at), len(amount))
                at, amount = at[:size], amount[:size]
                inside = (at >= 0) & (at < len(points))
                np.add.at(total, at[inside], amount[inside])
            part.weights = total[used]
        parts.append(part)
    return parts


# - judging - #

def _weld(points):
    """An id per point; points at the same place (to 1 part in 2 million of the
    mesh's size) share one. One sort of packed integers, so a sculpt is quick."""
    low, high = points.min(axis=0), points.max(axis=0)
    span = float((high - low).max())
    if span <= 0:
        return np.zeros(len(points), dtype=np.int64)
    grid = np.rint((points - low) / span * ((1 << 21) - 1)).astype(np.int64)
    packed = (grid[:, 0] << 42) | (grid[:, 1] << 21) | grid[:, 2]
    return np.unique(packed, return_inverse=True)[1].reshape(-1)


def _repeated(rows) -> int:
    """How many rows are exact copies of an earlier one."""
    if len(rows) < 2:
        return 0
    flat = np.ascontiguousarray(rows)
    view = flat.view(np.dtype((np.void, flat.dtype.itemsize * flat.shape[1])))
    return len(rows) - len(np.unique(view))


def _edge_facts(faces) -> dict:
    """Edges of welded faces: how many are open, shared by 3+, shared by two
    faces, and - of those - how many have both faces going the same way round."""
    a = np.concatenate([faces[:, 0], faces[:, 1], faces[:, 2]])
    b = np.concatenate([faces[:, 1], faces[:, 2], faces[:, 0]])
    forward = a < b
    low, high = np.where(forward, a, b), np.where(forward, b, a)
    key = (low << 32) | high
    order = np.argsort(key, kind="stable")
    key, forward = key[order], forward[order]
    start = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    count = np.diff(np.r_[start, len(key)])
    pairs = start[count == 2]
    return {"open": int(np.count_nonzero(count == 1)), "crowded": int(np.count_nonzero(count > 2)),
            "pairs": len(pairs),
            "against": int(np.count_nonzero(forward[pairs] == forward[pairs + 1]))}


def _join(found: list[tuple[str, int, int]], what: str) -> str:
    """``12 loose vertices (3%) in 'Body' and 2 more meshes``. ``what`` is
    "singular|plural"."""
    total = sum(count for _name, count, _of in found)
    what = what.split("|")[0 if total == 1 else -1]
    of = sum(whole for _name, _count, whole in found)
    share = f" ({_share_of(total, of)})" if of else ""
    where = f"'{max(found, key=lambda item: item[1])[0]}'"
    if len(found) > 1:
        where += f" and {len(found) - 1} more mesh{'es' if len(found) > 2 else ''}"
    return f"{total:,} {what}{share} in {where}"


def _share_of(count: int, of: int) -> str:
    percent = 100.0 * count / of
    return "under 1%" if percent < 1 else f"{percent:.0f}%"


def health_findings(path: Path, severity) -> list[tuple[str, str]]:
    """[(rule, sentence)] for everything wrong with the mesh's structure.

    ``severity(rule)`` gives "fail", "warn" or "off"; a rule that is off is not
    measured. Raises AssetError or ValueError when the file cannot be read."""
    if np is None:                                     # pragma: no cover
        return []
    wanted = {rule for rule in HEALTH_RULES if severity(rule) != "off"}
    if not wanted:
        return []
    found: dict = {}

    def add(kind: str, name: str, count: int, of: int = 0) -> None:
        if count:
            found.setdefault(kind, []).append((name, int(count), int(of)))

    asked = wanted
    for part in health_parts(path):
        # A collision hull is points to the engine: it needs no UVs or normals.
        wanted = asked & {"broken_vertices", "stray_vertices"} \
            if part.name.lower().startswith(COLLISION_PREFIXES) else asked
        finite = np.isfinite(part.points).all(axis=1)
        used = np.zeros(len(part.points), dtype=bool)
        used[part.faces.reshape(-1)] = True
        broken = int(np.count_nonzero(used & ~finite))
        if "broken_vertices" in wanted:
            add("broken", part.name, broken, int(used.sum()))
        if "stray_vertices" in wanted:
            _judge_stray(part, used & finite, add)
        faces = part.faces
        keep = finite[faces].all(axis=1)
        whole = bool(keep.all())
        faces = faces[keep]
        if "unweighted" in wanted and part.weights is not None:
            add("unweighted", part.name, np.count_nonzero(~(part.weights > WEIGHT_NONE)),
                len(part.weights))
        if "skin_weights" in wanted and part.weights is not None and part.weights_sum_to_one:
            off = (part.weights > WEIGHT_NONE) & (np.abs(part.weights - 1.0) > WEIGHT_SUM_TOLERANCE)
            add("sums", part.name, np.count_nonzero(off), len(part.weights))
        if "loose_vertices" in wanted and part.loose >= LOOSE_COUNT \
                and part.loose > LOOSE_SHARE * max(part.vertices, 1):
            add("loose", part.name, part.loose, part.vertices)
        if "split_vertices" in wanted and part.repeated >= SPLIT_COUNT \
                and part.repeated > SPLIT_SHARE * max(part.vertices, 1):
            add("split", part.name, part.repeated, part.vertices)
        if "uvs" in wanted:
            _judge_uvs(part, keep, add)
        if not len(faces):
            continue
        if wanted & {"flipped_faces", "duplicate_faces", "holes"} and len(faces) <= EDGE_LIMIT:
            _judge_surface(part, faces, finite, whole, wanted, add)
        if "normals" in wanted:
            # A flipped face disagrees with its normals too: one fault, said once.
            turned = any(entry[0] == part.name for kind in ("flipped", "inside_out")
                         for entry in found.get(kind, ()))
            _judge_normals(part, keep, add, turned)
    return [(rule, text) for rule, text in _sentences(found) if rule in asked]


def _judge_stray(part: Part, used, add) -> None:
    points = part.points[used]
    if len(points) < 50:
        return
    away = np.abs(points - np.median(points, axis=0)).max(axis=1)
    usual = float(np.percentile(away, 99))
    stray = int(np.count_nonzero(away > STRAY_TIMES * usual)) if usual > 0 else 0
    if stray and stray <= max(1, STRAY_SHARE * len(points)):
        add("stray", part.name, stray, len(points))


def _judge_uvs(part: Part, keep, add) -> None:
    if part.missing_uvs:
        add("no_uvs", part.name, 1)
        return
    if part.uvs is None:
        return
    uv = part.uvs[keep]
    if not len(uv):
        return
    if not np.isfinite(uv).all():
        add("bad_uvs", part.name, np.count_nonzero(~np.isfinite(uv).all(axis=(1, 2))), len(uv))
        return
    spread = uv.reshape(-1, 2).max(axis=0) - uv.reshape(-1, 2).min(axis=0)
    if float(spread.max()) < 1e-6 and len(uv) > 2:
        add("collapsed_uvs", part.name, 1)
        return
    far = float(np.abs(uv).max())
    if far > FAR_UV and "uv_transform" in part.extra:
        # Quantised UVs are stored as 0-4095 or 0-65535 and scaled back by the material.
        matrix, offset = part.extra["uv_transform"]
        far = min(far, float(np.abs(uv.reshape(-1, 2) @ matrix.T + offset).max()))
    if far > FAR_UV:
        add("far_uvs", part.name, int(far))


def _judge_normals(part: Part, keep, add, turned: bool = False) -> None:
    if part.missing_normals:
        add("no_normals", part.name, 1)
        return
    if part.normals is None:
        return
    normals = part.normals[keep]
    faces = part.faces[keep]
    length = np.linalg.norm(normals, axis=2)
    bad = ~(length > 1e-6)                             # zero, or not a number
    if bad.mean() > NORMALS_SHARE:
        add("zero_normals", part.name, np.count_nonzero(bad.any(axis=1)), len(faces))
    if turned:
        return
    corner = part.points[faces]
    facing = np.cross(corner[:, 1] - corner[:, 0], corner[:, 2] - corner[:, 0])
    size = np.linalg.norm(facing, axis=1)
    mean = np.nan_to_num(normals).sum(axis=1)
    mean_length = np.linalg.norm(mean, axis=1)
    known = (size > 0) & (mean_length > 1e-6)
    if not known.any():
        return
    cosine = (facing[known] * mean[known]).sum(axis=1) / (size[known] * mean_length[known])
    against = int(np.count_nonzero(cosine < NORMAL_AGAINST))
    if against > NORMALS_SHARE * len(cosine):
        add("against", part.name, against, len(cosine))


def _judge_surface(part: Part, faces, finite, whole: bool, wanted: set, add) -> None:
    ids = np.zeros(len(part.points), dtype=np.int64)
    ids[finite] = _weld(part.points[finite])
    welded = ids[faces]
    real = (welded[:, 0] != welded[:, 1]) & (welded[:, 1] != welded[:, 2]) & (welded[:, 2] != welded[:, 0])
    welded, faces = welded[real], faces[real]
    if not len(welded):
        return
    # Turned so the lowest id is first, two triangles are equal only when they
    # have the same corners and face the same way: a leaf card's back is not a copy.
    first = welded.argmin(axis=1)
    rows = np.arange(len(welded))
    turned = np.stack([welded[rows, (first + step) % 3] for step in range(3)], axis=1)
    order = np.lexsort((turned[:, 2], turned[:, 1], turned[:, 0]))
    same = np.all(turned[order][1:] == turned[order][:-1], axis=1)
    copies = int(np.count_nonzero(same))
    if "duplicate_faces" in wanted:
        add("duplicates", part.name, copies, len(welded))
    if copies:                                         # judged once, or every edge is "crowded"
        single = np.ones(len(welded), dtype=bool)
        single[order[1:][same]] = False
        welded, faces = welded[single], faces[single]
    edges = _edge_facts(welded)
    if "flipped_faces" in wanted:
        if edges["against"] > FLIPPED_EDGE_SHARE * max(edges["pairs"], 1):
            add("flipped", part.name, edges["against"], edges["pairs"])
        elif whole and not edges["open"] and not edges["crowded"] and not edges["against"]:
            corner = part.points[faces] - part.points[faces[0, 0]]
            volume = np.einsum("ij,ij->i", corner[:, 0], np.cross(corner[:, 1], corner[:, 2])).sum()
            if volume < 0:
                add("inside_out", part.name, 1)
    if "holes" in wanted:
        add("open", part.name, edges["open"])
        add("crowded", part.name, edges["crowded"])


def _meshes(found: list) -> str:
    names = list(dict.fromkeys(f"'{name}'" for name, _count, _of in found))
    shown = ", ".join(names[:2])
    more = len(names) - 2
    return shown + (f" and {more} more" if more > 0 else "")


def _sentences(found: dict):
    if "broken" in found:
        yield "broken_vertices", (_join(found["broken"], "vertex is not a number (NaN or infinity)|vertices are not "
                                  "numbers (NaN or infinity)")
                                  + ": engines drop the mesh, or draw spikes across the screen; "
                                    "re-export it")
    if "stray" in found:
        yield "stray_vertices", (_join(found["stray"], "vertex far away from the rest|vertices far away "
                                       "from the rest")
                                 + ": the bounds stretch out to it, so the mesh is drawn, and "
                                   "shadowed, when it is not in view; delete it or put it back")
    if "unweighted" in found:
        yield "unweighted", (_join(found["unweighted"], "skinned vertex no bone moves|skinned vertices no bone moves")
                             + ": they stay behind when the character moves; paint their weights")
    if "sums" in found:
        yield "skin_weights", (_join(found["sums"], "vertex whose bone weights do not add up to 1|vertices whose bone "
                                     "weights do not add up to 1")
                               + ": they stretch or shrink as the bones move; normalise the weights")
    if "flipped" in found:
        yield "flipped_faces", (_join(found["flipped"], "edge where neighbouring faces point opposite ways|"
                                      "edges where neighbouring faces point opposite ways")
                                + ": one side is invisible from outside; recalculate or unify the "
                                  "face directions")
    if "inside_out" in found:
        one = len({name for name, _count, _of in found["inside_out"]}) == 1
        yield "flipped_faces", (f"{_meshes(found['inside_out'])} {'is' if one else 'are'} inside out: invisible from "
                                "outside in engines that hide back faces; flip the faces, unless this "
                                "is meant to be seen from inside (a sky, a room)")
    if "no_normals" in found:
        yield "normals", (f"no normals on {_meshes(found['no_normals'])}: each engine works out its "
                          "own, so hard and soft edges may change; export normals")
    if "zero_normals" in found:
        yield "normals", (_join(found["zero_normals"], "face has normals of length zero|faces have normals of length zero")
                          + ": they shade black; recalculate the normals")
    if "against" in found:
        yield "normals", (_join(found["against"], "face whose normals point into the surface|faces whose normals "
                                "point into the surface")
                          + ": lit from the wrong side; recalculate the normals or flip the faces")
    if "no_uvs" in found:
        yield "uvs", (f"{_meshes(found['no_uvs'])} has a texture but no UVs to place it: it shows as "
                      "one flat colour; unwrap it")
    if "bad_uvs" in found:
        yield "uvs", _join(found["bad_uvs"], "face has UVs that are not numbers|faces have UVs that are "
                             "not numbers") + ": unwrap it again"
    if "collapsed_uvs" in found:
        yield "uvs", (f"every UV of {_meshes(found['collapsed_uvs'])} is on one point: its texture "
                      "shows as one flat colour; unwrap it, unless it picks a colour from a palette")
    if "far_uvs" in found:
        far = max(count for _name, count, _of in found["far_uvs"])
        yield "uvs", (f"UVs reach {far:,} on {_meshes(found['far_uvs'])}: at 16-bit precision (Unreal's "
                      "default) the texture wobbles that far out; move the islands back towards 0-1")
    if "duplicates" in found:
        yield "duplicate_faces", (_join(found["duplicates"], "face stored twice|faces stored twice")
                                  + ": they flicker and cost twice; delete the copies")
    if "loose" in found:
        yield "loose_vertices", (_join(found["loose"], "loose vertex no face uses|loose vertices no face uses")
                                 + ": they cost memory and stretch the bounds; delete them")
    if "split" in found:
        yield "split_vertices", (_join(found["split"], "vertex is an exact copy of another|vertices are exact copies of "
                                       "another")
                                 + ": the mesh was exported unindexed; weld it, or export with indices")
    if "open" in found:
        yield "holes", _join(found["open"], "open edge|open edges") + ": the surface is not closed"
    if "crowded" in found:
        yield "holes", (_join(found["crowded"], "edge shared by three or more faces|edges shared by three or more "
                               "faces")
                        + ": not a solid surface")
