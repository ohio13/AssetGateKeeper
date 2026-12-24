#!/usr/bin/env python3
"""FBX -> .glb conversion for the Art Workstation's 3D preview.

The browser cannot draw FBX, and the gate already parses it (binary and ASCII,
no Autodesk SDK). This module turns that same node tree into a small GLB so a
reviewer can orbit the mesh. It is a *preview*, and the viewer says so:

* positions, triangles, UVs (first set) and the file's own normals, per corner,
  so hard edges and UV seams survive;
* each material slot's base-colour (diffuse) texture, referenced by file name -
  the server stores the asset's textures beside the preview, so they load when
  they were uploaded with the FBX; a slot without one gets a flat colour;
* no animation, skinning, blend shapes, cameras or lights;
* object transforms are applied (translation, pre-rotation, rotation with its
  rotation order, scaling, geometric offsets) but rotation/scaling pivots and
  inherit modes are not, so an unusual rig can sit differently than in the DCC;
* the file's axis system and unit scale are converted to glTF's (Y up, metres).

What is drawn matches what the gate counts: Unreal collision meshes (UCX_, UBX_,
USP_, UCP_) and LOD1+ levels of an LOD group are left out, and polygons are fan
triangulated the same way, so the preview's triangle count equals the verdict's.

    python engine/fbx_preview.py model.fbx out.glb
"""

from __future__ import annotations

import json
import math
import struct
from urllib.parse import quote
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import asset_gatekeeper as agk  # noqa: E402 - the validated FBX parser

try:
    import numpy as np
except ImportError:                                   # pragma: no cover
    np = None

#: What the viewer prints over every converted preview. One place, so the API,
#: the report and the page cannot drift apart.
PREVIEW_WARNING = (
    "You are viewing a .glb converted from this FBX, not the FBX itself. "
    "Geometry, UVs, normals and base-colour textures (those packed inside the FBX "
    "or uploaded with it); "
    "a slot with no texture gets a flat colour. No animation, skinning or other "
    "material inputs; pivots are not applied, so placement can differ from your "
    "DCC or engine. The numbers on the right are measured from the FBX."
)

#: Material properties a base-colour texture is connected to, by DCC.
BASE_COLOUR_PROPERTIES = ("diffusecolor", "basecolor", "base_color", "maya|basecolor",
                          "maya|base_color", "3dsmax|parameters|base_color_map", "diffuse")

#: Distinguishable, mid-value slot colours (sRGB 0..1), cycled.
SLOT_COLOURS = (
    (0.62, 0.64, 0.68), (0.85, 0.55, 0.35), (0.40, 0.65, 0.85), (0.55, 0.78, 0.45),
    (0.80, 0.45, 0.65), (0.90, 0.78, 0.40), (0.50, 0.50, 0.85), (0.45, 0.80, 0.78),
)


class FbxPreviewError(Exception):
    """The FBX can be measured but not converted (or not read at all)."""


def _props70(node) -> dict:
    """``Properties70`` as {name: values}: ``P: "Lcl Rotation", ..., x, y, z``."""
    table = {}
    block = node.child("Properties70") if node is not None else None
    for entry in (block.all("P") if block is not None else []):
        if entry.props and isinstance(entry.props[0], str):
            table[entry.props[0]] = entry.props[4:]
    return table


def _vec3(table: dict, name: str, default: tuple) -> tuple:
    values = table.get(name)
    if not values or len(values) < 3:
        return default
    try:
        return tuple(float(v) for v in values[:3])
    except (TypeError, ValueError):
        return default


def _matmul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _translate(t):
    return [[1, 0, 0, t[0]], [0, 1, 0, t[1]], [0, 0, 1, t[2]], [0, 0, 0, 1]]


def _scale(s):
    return [[s[0], 0, 0, 0], [0, s[1], 0, 0], [0, 0, s[2], 0], [0, 0, 0, 1]]


def _rotate(degrees, order: int = 0):
    """Euler rotation. FBX order 0 = eEulerXYZ: X applied first, so R = Rz Ry Rx."""
    x, y, z = (math.radians(v) for v in degrees)
    cx, sx, cy, sy, cz, sz = math.cos(x), math.sin(x), math.cos(y), math.sin(y), math.cos(z), math.sin(z)
    rx = [[1, 0, 0, 0], [0, cx, -sx, 0], [0, sx, cx, 0], [0, 0, 0, 1]]
    ry = [[cy, 0, sy, 0], [0, 1, 0, 0], [-sy, 0, cy, 0], [0, 0, 0, 1]]
    rz = [[cz, -sz, 0, 0], [sz, cz, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    axes = {"X": rx, "Y": ry, "Z": rz}
    sequence = ("XYZ", "XZY", "YZX", "YXZ", "ZXY", "ZYX")[order] if 0 <= order <= 5 else "XYZ"
    result = [[1 if i == j else 0 for j in range(4)] for i in range(4)]
    for axis in sequence:                    # first-applied axis ends up rightmost
        result = _matmul(axes[axis], result)
    return result


def _local_matrix(model) -> list:
    table = _props70(model)
    order = table.get("RotationOrder")
    try:
        order = int(order[0]) if order else 0
    except (TypeError, ValueError):
        order = 0
    translation = _vec3(table, "Lcl Translation", (0.0, 0.0, 0.0))
    rotation = _vec3(table, "Lcl Rotation", (0.0, 0.0, 0.0))
    scaling = _vec3(table, "Lcl Scaling", (1.0, 1.0, 1.0))
    pre = _vec3(table, "PreRotation", (0.0, 0.0, 0.0))
    post = _vec3(table, "PostRotation", (0.0, 0.0, 0.0))
    matrix = _translate(translation)
    matrix = _matmul(matrix, _rotate(pre, 0))
    matrix = _matmul(matrix, _rotate(rotation, order))
    if any(post):
        inverse_post = _rotate(tuple(-v for v in post), 5)   # (Rz Ry Rx)^-1 = Rx^-1 Ry^-1 Rz^-1
        matrix = _matmul(matrix, inverse_post)
    return _matmul(matrix, _scale(scaling))


def _geometric_matrix(model) -> list:
    table = _props70(model)
    matrix = _translate(_vec3(table, "GeometricTranslation", (0.0, 0.0, 0.0)))
    matrix = _matmul(matrix, _rotate(_vec3(table, "GeometricRotation", (0.0, 0.0, 0.0)), 0))
    return _matmul(matrix, _scale(_vec3(table, "GeometricScaling", (1.0, 1.0, 1.0))))


def _axis_matrix(top: dict) -> tuple[list, float, str]:
    """File axes and units -> glTF (right +X, up +Y, front +Z, metres)."""
    table = _props70(top.get("GlobalSettings"))

    def setting(name: str, default: int) -> int:
        values = table.get(name)
        try:
            return int(values[0]) if values else default
        except (TypeError, ValueError):
            return default

    up, up_sign = setting("UpAxis", 1), setting("UpAxisSign", 1)
    front, front_sign = setting("FrontAxis", 2), setting("FrontAxisSign", 1)
    coord, coord_sign = setting("CoordAxis", 0), setting("CoordAxisSign", 1)
    if sorted((up, front, coord)) != [0, 1, 2]:
        up, up_sign, front, front_sign, coord, coord_sign = 1, 1, 2, 1, 0, 1
    unit = table.get("UnitScaleFactor")
    try:
        centimetres = float(unit[0]) if unit else 1.0
    except (TypeError, ValueError):
        centimetres = 1.0
    if not math.isfinite(centimetres) or centimetres <= 0:
        centimetres = 1.0
    scale = centimetres / 100.0
    rows = [[0.0] * 4 for _ in range(4)]
    rows[0][coord] = (1 if coord_sign >= 0 else -1) * scale
    rows[1][up] = (1 if up_sign >= 0 else -1) * scale
    rows[2][front] = (1 if front_sign >= 0 else -1) * scale
    rows[3][3] = 1.0
    names = "XYZ"
    described = (f"{'+' if up_sign >= 0 else '-'}{names[up]} up, "
                 f"1 unit = {centimetres:g} cm")
    return rows, scale, described


def _scene(path: Path):
    """The parsed FBX (top-level records by name). The gate's own cache, so a
    check that measures an FBX it has just read does not parse it again."""
    try:
        return agk._fbx_tree(Path(path))
    except agk.AssetError as exc:
        message = str(exc)
        if not isinstance(exc.__cause__, OSError):      # unreadable bytes, not a missing file
            message = message.replace("could not read FBX", "could not parse FBX", 1)
        raise FbxPreviewError(message) from exc
    except Exception as exc:
        raise FbxPreviewError(f"could not parse FBX ({type(exc).__name__}: {exc})") from exc


def _layer_values(geometry, layer_name: str, values_name: str, index_name: str, width: int,
                  corners, control_count: int):
    """Per-corner values (UVs, normals) from an FBX layer element, or None.

    Handles the mappings exporters actually write: ByPolygonVertex and
    ByControlPoint/ByVertice, each Direct or IndexToDirect.
    """
    layer = geometry.child(layer_name)
    if layer is None:
        return None
    values_node = layer.child(values_name)
    if values_node is None or not values_node.props:
        return None
    values = np.asarray(values_node.props[0], dtype=np.float64)
    if values.size == 0 or values.size % width:
        return None
    values = values.reshape(-1, width)
    mapping = agk._fbx_string(layer.child("MappingInformationType"))
    reference = agk._fbx_string(layer.child("ReferenceInformationType"))
    index_node = layer.child(index_name)
    indices = (np.asarray(index_node.props[0], dtype=np.int64)
               if index_node is not None and index_node.props else None)
    if mapping == "ByPolygonVertex":
        lookup = np.arange(len(corners))
    elif mapping in ("ByControlPoint", "ByVertice", "ByVertex"):
        lookup = corners
    else:
        return None
    if reference == "IndexToDirect" and indices is not None:
        if lookup.size and int(lookup.max()) >= len(indices):
            return None
        lookup = indices[lookup]
    if lookup.size and (int(lookup.max()) >= len(values) or int(lookup.min()) < 0):
        return None
    return values[lookup]


#: Image formats a glTF may carry, by their first bytes.
IMAGE_SIGNATURES = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"))

#: The preview stops packing textures past this many bytes: it is a preview,
#: and the browser has to hold every one of them.
EMBEDDED_BYTES_LIMIT = 96 * 1024 * 1024


def _image_type(content: bytes) -> str:
    """The glTF mime type of ``content``, or "" when a glTF cannot carry it."""
    for signature, mime in IMAGE_SIGNATURES:
        if content.startswith(signature):
            return mime
    return ""


def _as_web_image(content: bytes) -> bytes:
    """``content`` as a PNG or JPEG: itself, or converted (a packed .tga), or b""."""
    if _image_type(content):
        return content
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(content)) as image:
            out = io.BytesIO()
            image.convert("RGBA" if "A" in image.getbands() else "RGB").save(out, "PNG")
            return out.getvalue()
    except Exception:
        return b""


#: Material inputs that carry opacity (white = solid), as exporters name them.
OPACITY_PROPERTIES = ("transparentcolor", "maya|opacity", "opacity", "transparencyfactor",
                      "3dsmax|parameters|opacity_map")

#: Material numbers that say how solid the whole slot is (1 = solid). The
#: classic TransparencyFactor is left out: exporters disagree on which way it runs.
OPACITY_VALUES = ("Maya|opacity", "Opacity")

#: A see-through texture is drawn no larger than this in the preview (colour
#: and opacity are joined into one RGBA image, which is heavy at 4,096 px).
OPACITY_EDGE = 2048

#: An opacity image with fewer in-between pixels than this share is a cut-out
#: (hair cards, leaves): drawn solid-or-nothing, which needs no depth sorting.
OPACITY_SOFT_SHARE = 0.2

#: Stored normals are not trusted when more than this share of the polygons'
#: normals point away from the side the polygon faces.
NORMALS_WRONG_SHARE = 0.2


def _slot_opacity(material) -> float:
    """How solid a material is as a whole, 0..1, from the numbers it carries."""
    properties = material.child("Properties70")
    if properties is None:
        return 1.0
    for item in properties.children:
        if item.props and item.props[0] in OPACITY_VALUES:
            numbers = [float(v) for v in item.props[4:] if isinstance(v, (int, float))]
            if numbers:
                return min(1.0, max(0.0, sum(numbers) / len(numbers)))
    return 1.0


def _textures_by_material(objects, connections) -> tuple[dict, dict, dict]:
    """(material id -> the base-colour texture's path as the FBX names it,
    that path -> the image's bytes when the FBX carries the texture inside it,
    material id -> (opacity texture's path or "", how solid the slot is 0..1))."""
    textures, videos, solid = {}, {}, {}
    for node in objects.children:
        if node.name == "Material":
            solid[agk._fbx_id(node)] = _slot_opacity(node)
            continue
        if node.name == "Video":
            content = node.child("Content")
            if content is not None and content.props and isinstance(content.props[0], bytes) \
                    and content.props[0]:
                videos[agk._fbx_id(node)] = content.props[0]
            continue
        if node.name != "Texture":
            continue
        relative = agk._fbx_string(node.child("RelativeFilename")).replace("\\", "/")
        absolute = agk._fbx_string(node.child("FileName")).replace("\\", "/")
        # Where the workstation keeps it: the relative path as written, or the
        # bare file name for an absolute one (that is how sidecars are stored).
        chosen = relative if relative and ":" not in relative and not relative.startswith("/") \
            else (relative or absolute).rsplit("/", 1)[-1]
        chosen = chosen.removeprefix("./")
        if chosen:
            textures[agk._fbx_id(node)] = chosen
    found, packed, see_through = {}, {}, {}
    links = list(connections.all("C") if connections else [])
    for link in links:
        # A texture the FBX carries inside it: its Video node holds the bytes.
        # A file listed twice may carry the image only once; either copy serves.
        if len(link.props) >= 3 and link.props[0] == "OO" and link.props[1] in videos \
                and link.props[2] in textures:
            packed.setdefault(textures[link.props[2]], videos[link.props[1]])
    for link in links:
        if len(link.props) < 4 or link.props[0] != "OP":
            continue
        texture, material, slot = link.props[1], link.props[2], str(link.props[3]).lower()
        if texture not in textures:
            continue
        if slot in BASE_COLOUR_PROPERTIES and material not in found:
            found[material] = textures[texture]
        elif slot in OPACITY_PROPERTIES and material not in see_through:
            see_through[material] = textures[texture]
    opacity = {}
    for material, value in solid.items():
        image = see_through.get(material, "")
        # With an opacity image the number is only what the image replaces.
        if image or value < 1.0:
            opacity[material] = (image, 1.0 if image else value)
    return found, packed, opacity


def _checked_normals(positions, corners, starts, sizes, normals):
    """(normals to use per corner, the share of polygons whose stored normals
    point away from the side they face). Past NORMALS_WRONG_SHARE the stored
    ones are replaced by smooth normals worked out from the surface: a file
    like that shades in dark patches wherever its normals are believed."""
    if not len(sizes):
        return normals, 0.0
    first = positions[corners[starts]]
    second = positions[corners[starts + 1]]
    third = positions[corners[starts + 2]]
    last = positions[corners[starts + sizes - 1]]
    # Triangle: the two edges from the first corner. Larger: the two diagonals.
    facing = np.where((sizes > 3)[:, None], np.cross(third - first, last - second),
                      np.cross(second - first, third - first))
    area = np.linalg.norm(facing, axis=1)
    real = area > 1e-12
    if not real.any():
        return normals, 0.0
    stored = normals[starts] + normals[starts + 1] + normals[starts + 2]
    wrong = float(((facing * stored).sum(axis=1)[real] < 0).mean())
    if wrong <= NORMALS_WRONG_SHARE:
        return normals, wrong
    smooth = np.zeros_like(positions)
    np.add.at(smooth, corners, np.repeat(facing, sizes, axis=0))
    length = np.linalg.norm(smooth, axis=1, keepdims=True)
    smooth = np.divide(smooth, length, out=np.zeros_like(smooth), where=length > 1e-12)
    return smooth[corners], wrong


def _loose_image(folder: Path | None, name: str) -> bytes:
    """The bytes of a texture the FBX names, found beside it, or b""."""
    if folder is None or not name:
        return b""
    for candidate in (agk.beside(folder / "x", name), folder / name.rsplit("/", 1)[-1]):
        try:
            if candidate.is_file():
                return candidate.read_bytes()
        except OSError:
            continue
    return b""


def _with_opacity(colour: bytes, opacity: bytes) -> tuple[bytes, str]:
    """(the colour image with the opacity image as its alpha, as a PNG;
    "MASK" for a cut-out or "BLEND" for a soft one), or (b"", "") when the
    images cannot be joined or the opacity image is solid everywhere."""
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(colour)) as base, Image.open(io.BytesIO(opacity)) as mask:
            base, mask = base.convert("RGB"), mask.convert("L")
            if max(base.size) > OPACITY_EDGE:
                scale = OPACITY_EDGE / max(base.size)
                base = base.resize((max(1, round(base.width * scale)),
                                    max(1, round(base.height * scale))))
            if mask.size != base.size:
                mask = mask.resize(base.size)
            counts = mask.histogram()
            total = float(sum(counts)) or 1.0
            if sum(counts[:250]) / total < 0.001:
                return b"", ""
            soft = sum(counts[26:230]) / total
            base.putalpha(mask)
            out = io.BytesIO()
            base.save(out, "PNG", compress_level=3)
            return out.getvalue(), "BLEND" if soft > OPACITY_SOFT_SHARE else "MASK"
    except Exception:
        return b"", ""


def convert(path: Path, out_path: Path, pack_files: bool = False) -> dict:
    """Write a preview GLB for ``path``; return what was converted.

    {"triangles", "vertices", "materials": [names], "meshes", "bounds": (min, max),
     "axes": "+Z up, 1 unit = 1 cm", "skipped": {"collision": n, "lower_lod": n}}

    ``pack_files`` also puts the textures found beside the FBX inside the GLB,
    so the result stands alone (the bake reads it from a scratch folder).
    """
    scene = _collect(path)
    _write_glb(Path(out_path), scene["positions"], scene["groups"], scene["material_names"],
               Path(path).stem, uvs=scene["uvs"], normals=scene["normals"],
               textures=scene["textures"], packed=scene["packed"], opacity=scene["opacity"],
               folder=Path(path).parent, pack_files=pack_files)
    return scene["info"]


def _collect(path: Path) -> dict:
    """The FBX's render geometry, placed in metres, one entry per polygon corner:
    {"positions", "uvs" or None, "normals" or None, "groups": [(slot, triangles)],
    "material_names", "textures" (per slot), "colours": bool, "info": {...}}."""
    if np is None:                                   # pragma: no cover
        raise FbxPreviewError("numpy is not installed; FBX cannot be converted")
    top = _scene(Path(path))
    objects = top.get("Objects")
    if objects is None:
        raise FbxPreviewError("the FBX has no Objects section")

    geometries, models, materials, model_names, lod_groups = {}, {}, {}, {}, []
    for node in objects.children:
        node_id = agk._fbx_id(node)
        kind = agk._fbx_class(node)
        if node.name == "Geometry" and kind == "Mesh":
            geometries[node_id] = node
        elif node.name == "Model":
            models[node_id] = node
            model_names[node_id] = agk._fbx_object_name(node)
            if kind == "LodGroup":
                lod_groups.append(node_id)
        elif node.name == "Material":
            materials[node_id] = node

    parents, children = {}, {}
    connections = top.get("Connections")
    for link in (connections.all("C") if connections else []):
        if len(link.props) < 3 or link.props[0] != "OO":
            continue
        child, parent = link.props[1], link.props[2]
        parents.setdefault(child, []).append(parent)
        children.setdefault(parent, []).append(child)

    material_textures, packed_textures, material_opacity = _textures_by_material(
        objects, connections)
    slot_opacity, rebuilt_normals = {}, []

    # Same selection as the gate: no collision hulls, no LOD1+ levels.
    collision = {m for m, name in model_names.items()
                 if name.lower().startswith(agk.FBX_COLLISION_PREFIXES)}
    lower_lod: set = set()

    def descendants(start) -> set:
        found, stack = set(), [start]
        while stack:
            for item in children.get(stack.pop(), ()):
                if item not in found:
                    found.add(item)
                    stack.append(item)
        return found

    for group in lod_groups:
        levels = [c for c in children.get(group, []) if c in models and c not in collision]
        for level in levels[1:]:
            lower_lod.add(level)
            lower_lod |= descendants(level)

    world_cache: dict = {}

    def world(model_id, depth: int = 0) -> list:
        if model_id in world_cache:
            return world_cache[model_id]
        local = _local_matrix(models[model_id])
        parent = next((p for p in parents.get(model_id, []) if p in models), None)
        matrix = local if parent is None or depth > 64 else _matmul(world(parent, depth + 1), local)
        world_cache[model_id] = matrix
        return matrix

    axis, unit_scale, axes_text = _axis_matrix(top)
    all_positions, all_uvs, all_normals, primitives = [], [], [], {}
    material_names: list = []
    material_texture: dict = {}      # material name -> texture path
    has_uv = has_normals = has_colours = False
    corner_total = 0
    vertex_total = triangle_total = 0
    skipped = {"collision": 0, "lower_lod": 0}
    meshes = 0

    # One entry per model that draws a geometry: a mesh shared by three models
    # (instances, linked copies) is on screen three times, as the gate counts it.
    placements = []
    for geometry_id, geometry in geometries.items():
        owners = [p for p in parents.get(geometry_id, []) if p in models]
        if owners and all(o in collision for o in owners):
            skipped["collision"] += 1
            continue
        if owners and all(o in lower_lod for o in owners):
            skipped["lower_lod"] += 1
            continue
        drawn = [o for o in dict.fromkeys(owners) if o not in collision and o not in lower_lod]
        placements.extend((geometry, owner) for owner in (drawn or owners[:1] or [None]))

    for geometry, model in placements:
        index_node, vertex_node = geometry.child("PolygonVertexIndex"), geometry.child("Vertices")
        if index_node is None or vertex_node is None or not index_node.props or not vertex_node.props:
            continue
        positions = np.asarray(vertex_node.props[0], dtype=np.float64)
        if positions.size == 0 or positions.size % 3:
            raise FbxPreviewError("corrupt FBX vertex array (not a multiple of 3)")
        positions = positions.reshape(-1, 3)
        corners, starts, sizes = agk._fbx_polygons(index_node.props[0])
        if corners.size and int(corners.max()) >= len(positions):
            raise FbxPreviewError("corrupt FBX polygon list (index past the last vertex)")
        if not np.all(np.isfinite(positions)):
            raise FbxPreviewError("the FBX has non-finite vertex positions")

        # Per-polygon material index -> this model's material slot names.
        slot_ids = [c for c in children.get(model, []) if c in materials] if model else []
        slot_names = [agk._fbx_object_name(materials[m]) or f"material {i}"
                      for i, m in enumerate(slot_ids)] or ["default"]
        for material_id, slot_name in zip(slot_ids, slot_names):
            if material_id in material_textures:
                material_texture.setdefault(slot_name, material_textures[material_id])
            if material_id in material_opacity:
                slot_opacity.setdefault(slot_name, material_opacity[material_id])
        per_polygon = np.zeros(len(sizes), dtype=np.int64)
        layer = geometry.child("LayerElementMaterial")
        if layer is not None:
            mapping = agk._fbx_string(layer.child("MappingInformationType"))
            values = layer.child("Materials")
            if values is not None and values.props:
                raw = np.asarray(values.props[0], dtype=np.int64)
                if mapping == "ByPolygon" and raw.size == len(sizes):
                    per_polygon = raw
                elif raw.size:
                    per_polygon[:] = raw[0]
        per_polygon = np.clip(per_polygon, 0, len(slot_names) - 1)

        transform = np.eye(4)
        if model is not None:
            transform = np.asarray(world(model), dtype=np.float64) @ np.asarray(
                _geometric_matrix(models[model]), dtype=np.float64)
        transform = np.asarray(axis, dtype=np.float64) @ transform
        # Unit scale is in the axis matrix; Lcl values are in file units.
        homogeneous = np.c_[positions, np.ones(len(positions))]
        placed = (homogeneous @ transform.T)[:, :3]
        flip = np.linalg.det(transform[:3, :3]) < 0

        # One preview vertex per polygon corner, so per-corner UVs and normals
        # (seams, hard edges) survive. The reported vertex count stays the
        # FBX's own control points.
        has_colours = has_colours or geometry.child("LayerElementColor") is not None
        uv = _layer_values(geometry, "LayerElementUV", "UV", "UVIndex", 2, corners,
                           len(positions))
        normals = _layer_values(geometry, "LayerElementNormal", "Normals", "NormalsIndex", 3,
                                corners, len(positions))
        corner_positions = placed[corners]
        if uv is None:
            uv = np.zeros((len(corners), 2))
        else:
            has_uv = True
            uv = np.c_[uv[:, 0], 1.0 - uv[:, 1]]          # FBX v is up, glTF v is down
        if normals is None:
            normals = np.zeros((len(corners), 3))
        else:
            has_normals = True
            normals, wrong = _checked_normals(positions, corners, starts, sizes, normals)
            if wrong > NORMALS_WRONG_SHARE:
                rebuilt_normals.append(wrong)
            inverse_transpose = np.linalg.inv(transform[:3, :3]).T
            normals = normals @ inverse_transpose.T
            length = np.linalg.norm(normals, axis=1, keepdims=True)
            normals = np.divide(normals, length, out=np.zeros_like(normals), where=length > 1e-12)

        base = corner_total
        all_positions.append(corner_positions)
        all_uvs.append(uv)
        all_normals.append(normals)
        corner_total += len(corners)
        vertex_total += len(placed)
        meshes += 1

        fan = np.clip(sizes - 2, 0, None)
        count = int(fan.sum())
        if not count:
            continue
        owner = np.repeat(np.arange(len(sizes)), fan)
        first = np.repeat(np.cumsum(fan) - fan, fan)
        step = np.arange(count) - first + 1
        a = starts[owner] + base
        b = starts[owner] + step + base
        c = starts[owner] + step + 1 + base
        triangles = np.stack([a, c, b] if flip else [a, b, c], axis=1)
        triangle_total += count
        for slot in np.unique(per_polygon[owner]):
            name = slot_names[int(slot)]
            if name not in material_names:
                material_names.append(name)
            primitives.setdefault(material_names.index(name), []).append(
                triangles[per_polygon[owner] == slot])

    if not all_positions or not triangle_total:
        raise FbxPreviewError("the FBX has no mesh geometry to preview")
    positions = np.vstack(all_positions).astype(np.float32)
    uvs = np.vstack(all_uvs).astype(np.float32) if has_uv else None
    normals_out = np.vstack(all_normals).astype(np.float32) if has_normals else None
    groups = [(slot, np.vstack(parts).astype(np.uint32)) for slot, parts in sorted(primitives.items())]
    textures = [material_texture.get(name, "") if has_uv else "" for name in material_names]
    opacity = [slot_opacity.get(name, ("", 1.0)) if has_uv else ("", slot_opacity.get(
        name, ("", 1.0))[1]) for name in material_names]
    wanted = set(textures) | {image for image, _ in opacity}
    packed = {name: content for name, content in packed_textures.items() if name in wanted}
    info = {
        "uvs": has_uv,
        "normals": has_normals,
        "textures": sorted({item for item in textures if item}),
        # Textures the FBX carries inside it: the preview shows these without
        # any file beside it.
        "packed_textures": sorted(name for name in packed if name in textures),
        # Slots the FBX makes see-through, by an opacity image or a number.
        "see_through": [name for name, (image, solid) in zip(material_names, opacity)
                        if image or solid < 1.0],
        # The largest share of polygons whose stored normals faced the wrong
        # way, when that was enough for the preview to work its own out; else 0.
        "normals_rebuilt": round(max(rebuilt_normals), 3) if rebuilt_normals else 0.0,
        "triangles": triangle_total,
        "vertices": vertex_total,
        "materials": material_names,
        "meshes": meshes,
        "bounds": (positions.min(axis=0).astype(float).tolist(),
                   positions.max(axis=0).astype(float).tolist()),
        "axes": axes_text,
        "unit_scale": unit_scale,
        "skipped": skipped,
    }
    return {"positions": positions, "uvs": uvs, "normals": normals_out, "groups": groups,
            "material_names": material_names, "textures": textures, "packed": packed,
            "opacity": opacity, "colours": has_colours, "info": info}


def _texture_edge(fbx: Path, name: str) -> int:
    """sqrt(width x height) of a texture the FBX names, found beside it, or 0."""
    if not name:
        return 0
    for candidate in (agk.beside(fbx, name), fbx.parent / name.rsplit("/", 1)[-1]):
        try:
            if not candidate.is_file():
                continue
            with candidate.open("rb") as handle:
                size = agk.image_size_from_bytes(handle.read(1 << 20))
        except OSError:
            continue
        if size and min(size) >= 16:
            return int(round(math.sqrt(size[0] * size[1])))
    return 0


def measure(path: Path, assumed_texture: int = 1024) -> dict:
    """Vertex count, vertex colours and texel density of an FBX, as the gate's
    ``mesh_facts`` gives them for glTF and OBJ.

    * vertices: what an engine builds - corners that share a position, normal
      and UV within one material section are one vertex; a UV seam or a hard
      edge splits it (the control-point count would undercount, the corner
      count overcount);
    * texel density: sqrt(UV area x texture pixels / surface area in square
      metres), area-weighted over every section with UVs, in the file's own
      unit converted to metres. The texture is the base-colour map the material
      names when it sits beside the FBX, else ``assumed_texture``.
    """
    try:
        scene = _collect(Path(path))
    except FbxPreviewError as exc:
        if "no mesh geometry" not in str(exc):
            raise
        return {"vertices": 0, "colours": False, "texel_density": None,
                "with_uv": 0, "without_uv": 0, "assumed_texture": False}
    positions, uvs, normals = scene["positions"], scene["uvs"], scene["normals"]
    columns = [np.round(positions.astype(np.float64), 6)]
    if normals is not None:
        columns.append(np.round(normals.astype(np.float64), 3))
    if uvs is not None:
        columns.append(np.round(uvs.astype(np.float64), 6))
    keys = np.hstack(columns)
    vertices = 0
    weighted = world_total = 0.0
    with_uv = without_uv = 0
    assumed = False
    for slot, triangles in scene["groups"]:
        used = np.unique(triangles.reshape(-1))
        vertices += len(np.unique(keys[used], axis=0))
        if uvs is None:
            without_uv += 1
            continue
        with_uv += 1
        p = positions[triangles].astype(np.float64)
        world = 0.5 * np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1).sum()
        t = uvs[triangles].astype(np.float64)
        uv_area = 0.5 * np.abs((t[:, 1, 0] - t[:, 0, 0]) * (t[:, 2, 1] - t[:, 0, 1])
                               - (t[:, 2, 0] - t[:, 0, 0]) * (t[:, 1, 1] - t[:, 0, 1])).sum()
        edge = _texture_edge(Path(path), scene["textures"][slot] if slot < len(scene["textures"]) else "")
        if not edge:
            edge, assumed = assumed_texture, True
        weighted += float(uv_area) * edge * edge
        world_total += float(world)
    density = math.sqrt(weighted / world_total) if world_total > 0 and weighted > 0 else None
    return {"vertices": int(vertices), "colours": bool(scene["colours"]), "texel_density": density,
            "with_uv": with_uv, "without_uv": without_uv, "assumed_texture": assumed}


def _pad(blob: bytes, filler: bytes) -> bytes:
    return blob + filler * ((4 - len(blob) % 4) % 4)


def _write_glb(path: Path, positions, groups, material_names: list, name: str,
               uvs=None, normals=None, textures: list | None = None,
               packed: dict | None = None, opacity: list | None = None,
               folder: Path | None = None, pack_files: bool = False) -> None:
    """One mesh, one primitive per material slot, vertex arrays shared. GLB 2.0.

    ``textures`` names each material's base-colour image by the path the
    workstation stores it under; the viewer resolves it against the asset's
    files, so a texture uploaded with the FBX shows, and one that was not
    falls back to the slot colour. ``packed`` holds the bytes of the textures
    the FBX carries inside it; those go into the preview itself. ``opacity``
    gives each material (opacity image or "", how solid 0..1): the image
    becomes the colour image's alpha (looked for in ``packed``, then beside the
    FBX in ``folder``). ``pack_files`` packs the loose colour images as well."""
    position_bytes = positions.tobytes()
    buffer = bytearray(_pad(position_bytes, b"\x00"))
    views = [{"buffer": 0, "byteOffset": 0, "byteLength": len(position_bytes), "target": 34962}]
    accessors = [{
        "bufferView": 0, "componentType": 5126, "count": int(len(positions)), "type": "VEC3",
        # float32 values, so min/max match the data exactly (validator-clean).
        "min": [float(v) for v in positions.min(axis=0)],
        "max": [float(v) for v in positions.max(axis=0)],
    }]
    attributes = {"POSITION": 0}
    for key, array, kind in (("NORMAL", normals, "VEC3"), ("TEXCOORD_0", uvs, "VEC2")):
        if array is None:
            continue
        blob = array.tobytes()
        offset = len(buffer)
        buffer += _pad(blob, b"\x00")
        views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(blob), "target": 34962})
        accessors.append({"bufferView": len(views) - 1, "componentType": 5126,
                          "count": int(len(array)), "type": kind})
        attributes[key] = len(accessors) - 1
    mesh_primitives = []
    for slot, triangles in groups:
        index_bytes = triangles.reshape(-1).tobytes()
        offset = len(buffer)
        buffer += _pad(index_bytes, b"\x00")
        views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(index_bytes),
                      "target": 34963})
        accessors.append({"bufferView": len(views) - 1, "componentType": 5125,
                          "count": int(triangles.size), "type": "SCALAR"})
        mesh_primitives.append({"attributes": dict(attributes), "indices": len(accessors) - 1,
                                "material": int(slot), "mode": 4})
    textures = textures or [""] * len(material_names)
    packed = packed or {}

    def content_of(image: str) -> bytes:
        return packed.get(image) or _loose_image(folder, image)

    # One image per (colour, opacity) pair: the same colour image can be solid
    # on one material and cut out on another.
    images, material_list = [], []
    for i, material in enumerate(material_names):
        image = textures[i] if i < len(textures) else ""
        cut, solid = opacity[i] if opacity and i < len(opacity) else ("", 1.0)
        pbr = {"metallicFactor": 0.0, "roughnessFactor": 0.8}
        entry = {"name": material, "doubleSided": True, "pbrMetallicRoughness": pbr}
        if image:
            joined, mode = _with_opacity(content_of(image), content_of(cut)) if cut else (b"", "")
            key = (image, cut if joined else "")
            if key not in [item[0] for item in images]:
                images.append((key, joined))
            pbr["baseColorFactor"] = [1.0, 1.0, 1.0, float(solid)]
            pbr["baseColorTexture"] = {"index": [item[0] for item in images].index(key)}
            if joined:
                entry["alphaMode"] = mode
                if mode == "MASK":
                    entry["alphaCutoff"] = 0.5
        else:
            pbr["baseColorFactor"] = list(SLOT_COLOURS[i % len(SLOT_COLOURS)]) + [float(solid)]
        if solid < 1.0:
            entry["alphaMode"] = "BLEND"
        material_list.append(entry)
    document = {
        "asset": {"version": "2.0", "generator": "AssetGatekeeper fbx_preview (preview only)"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": name}],
        "meshes": [{"name": name, "primitives": mesh_primitives}],
        "materials": material_list,
        "buffers": [{"byteLength": len(buffer)}],
        "bufferViews": views,
        "accessors": accessors,
    }
    if images:
        document["images"] = []
        packed_total = 0
        for (image, _cut), joined in images:
            content = joined or _as_web_image(
                packed.get(image, b"") or (_loose_image(folder, image) if pack_files else b""))
            if content and packed_total + len(content) <= EMBEDDED_BYTES_LIMIT:
                packed_total += len(content)
                offset = len(buffer)
                buffer += _pad(content, b"\x00")
                views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(content)})
                document["images"].append({"bufferView": len(views) - 1,
                                           "mimeType": _image_type(content),
                                           "name": image.rsplit("/", 1)[-1]})
            else:
                document["images"].append(
                    {"uri": "/".join(quote(part) for part in image.split("/"))})
        document["buffers"][0]["byteLength"] = len(buffer)
        document["samplers"] = [{"wrapS": 10497, "wrapT": 10497}]
        document["textures"] = [{"source": i, "sampler": 0} for i in range(len(images))]
    json_blob = _pad(json.dumps(document, separators=(",", ":")).encode("utf-8"), b" ")
    bin_blob = bytes(buffer)
    total = 12 + 8 + len(json_blob) + 8 + len(bin_blob)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(struct.pack("<III", 0x46546C67, 2, total))
        handle.write(struct.pack("<II", len(json_blob), 0x4E4F534A) + json_blob)
        handle.write(struct.pack("<II", len(bin_blob), 0x004E4942) + bin_blob)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("usage: fbx_preview.py model.fbx out.glb", file=sys.stderr)
        return 2
    try:
        info = convert(Path(args[0]), Path(args[1]))
    except FbxPreviewError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{args[1]}: {info['triangles']:,} triangles, {len(info['materials'])} material slot(s), "
          f"{info['axes']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
