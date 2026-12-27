"""What a model's materials say about its textures (23 Dec 2026).

A texture checked as a file is judged by its name: ``_Normal`` is a normal map,
``_ORM`` a packed mask. Of 125 metal-roughness maps in Khronos' samples 93 say
nothing of the kind in their name, and a texture packed inside the model has no
file at all. The material knows: it plugs each image into a slot. This module
reads those slots and judges each image as what it is used for.

* glTF / GLB: every material a drawn mesh uses, files and packed images.
* FBX: the property each texture is connected to (DiffuseColor, NormalMap,
  Maya's ``TEX_*_map``, 3ds Max's ``*_map``), files and embedded media.
* OBJ: the maps of its ``.mtl``.

What is said (each under its own [severity] rule):

* ``normal_maps``, ``packed_masks``, ``base_colour``: the checks a file gets by
  its name, for the images whose name did not already say it. glTF fixes green as
  up (OpenGL) whatever the project's engine, because its importers convert -
  unless the mesh carries tangents that turn it over, which some exporters do to
  keep a DirectX map: those are read too (two of 45 models tried, and both maps
  were DirectX, so they look right).
  Only the channels the material reads are judged: red of a metal-roughness map
  is judged only where the material uses it as occlusion.
* ``texture_slots``: an image whose name says one thing in a slot that needs
  another (``Rock_Normal`` as base colour).
* ``transparency``: a glTF material that asks for blending though nothing in it
  is see-through: it is sorted and drawn over everything for nothing.

A file already judged by its name is not judged again here.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

from agk_gate import texture_checks
from agk_gate.common import (
    beside, GLTF_SUFFIXES, HEADER_ONLY_TEXTURES, mtl_file_name, mtl_libraries, np,
)
from agk_gate.filestamp import file_stamp

try:
    from PIL import Image
except ImportError:          # pragma: no cover - Pillow is a hard dependency
    Image = None

#: Images whose pixels are read per model; a level with more says so.
PIXEL_LIMIT = 96
#: Alpha at or above this is solid.
SOLID = 250 / 255

SLOT_WORDS = {
    "base_colour": "base colour", "normal": "normal map", "metal_rough": "metal-roughness map",
    "roughness": "roughness map", "metallic": "metallic map", "occlusion": "occlusion map",
    "emissive": "emissive map", "opacity": "opacity map",
}


@dataclass
class Material:
    name: str
    factor: tuple = (1.0, 1.0, 1.0, 1.0)      # multiplies the base colour texture (linear)
    metallic: Optional[float] = None           # factor; None = the format does not say
    roughness: Optional[float] = None
    alpha: str = ""                            # "opaque" | "mask" | "blend" | "" (not said)
    glows: bool = False                        # emissive, or drawn without light
    tinted: bool = False                       # vertex colours multiply the base colour
    see_through: bool = False                  # glass and the like: blended for a reason
    green: str = ""                            # the green its meshes' tangents need ("opengl" | "directx")
    slots: dict = field(default_factory=dict)  # role -> Picture
    number: int = -1                           # its place in a glTF's list


@dataclass
class Picture:
    label: str
    path: Optional[Path] = None                # a file on disk ...
    data: Optional[bytes] = None               # ... or packed in the model

    @property
    def key(self):
        return str(self.path) if self.path is not None else id(self.data)

    @property
    def source(self):
        return self.path if self.path is not None else self.data


# - what kind of map a name claims - #

_KINDS = {
    "base_colour": "albedo basecolor basecolour diffuse diff col color colour",
    "normal": "normal nrm nor normalgl normaldx detailnormal",
    "roughness": "roughness rough smoothness gloss glossiness",
    "metallic": "metallic metalness metal",
    "occlusion": "ao occlusion ambientocclusion",
    "height": "height displacement disp bump",
    "emissive": "emissive emission glow",
    "packed": "orm arm rma mra occlusionroughnessmetallic maskmap metallicroughness roughnessmetallic",
}
_KIND_OF = {word: kind for kind, words in _KINDS.items() for word in words.split()}
_KIND_WORDS = {"base_colour": "a base colour", "normal": "a normal map", "roughness": "a roughness map",
               "metallic": "a metallic map", "occlusion": "an occlusion map", "height": "a height map",
               "emissive": "an emissive map", "packed": "a packed mask"}
#: slot -> kinds of map that cannot belong there.
_WRONG = {
    "base_colour": {"normal", "roughness", "metallic", "occlusion", "height", "packed"},
    "normal": {"base_colour", "roughness", "metallic", "occlusion", "height", "emissive", "packed"},
    "metal_rough": {"base_colour", "normal", "emissive", "height"},
    "roughness": {"base_colour", "normal", "emissive", "metallic"},
    "metallic": {"base_colour", "normal", "emissive", "occlusion"},
    "occlusion": {"base_colour", "normal", "emissive"},
    "emissive": {"normal", "roughness", "metallic", "occlusion", "height", "packed"},
}


def kind_of_name(label: str) -> str:
    """The kind of map the last word of a file name claims, or ''."""
    stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", label.replace("\\", "/").rsplit("/", 1)[-1])
    stem = re.sub(r"[_\-. ]\d+k?$", "", stem, flags=re.IGNORECASE)
    words = re.split(r"[_\-. ]+", stem)
    if len(words) < 2:
        return ""                    # "color.png", "normal.jpg": a name, not a convention
    last = words[-1].lower()
    if last in ("gl", "ogl", "opengl", "dx", "directx") and len(words) > 2:
        last = words[-2].lower()
    if last in ("color", "colour") and words[-2].lower() == "base":
        return "base_colour"
    return _KIND_OF.get(last, "")


# - reading the materials - #

def materials_of(path: Path) -> list[Material]:
    """Every material the model's drawn meshes use, with the images in its slots."""
    from agk_gate.readers import FBX_SUFFIXES
    suffix = Path(path).suffix.lower()
    if suffix in GLTF_SUFFIXES:
        return _gltf_materials(Path(path))
    if suffix in FBX_SUFFIXES:
        return _fbx_materials(Path(path))
    if suffix == ".obj":
        return _obj_materials(Path(path))
    return []


@lru_cache(maxsize=64)
def _gltf_images_near(folder: str, stamp: tuple) -> frozenset:
    """Files the .gltf files of one folder use as textures (resolved paths)."""
    from agk_gate.readers import gltf_document
    used = set()
    for name, _file in stamp:
        path = Path(folder) / name
        try:
            images = gltf_document(path).get("images") or []
        except Exception:                      # judged, and failed, on its own
            continue
        for image in images:
            uri = image.get("uri") if isinstance(image, dict) else None
            if isinstance(uri, str) and not uri.startswith("data:") and "://" not in uri:
                used.add(str(beside(path, unquote(uri.split("?")[0])).resolve()))
    return frozenset(used)


def used_by_gltf(texture: Path) -> bool:
    """Does a .gltf beside this texture, or one folder up, use it?

    Its materials say more than the file's name: red in an ``_ORM`` is occlusion only
    if a material reads it as that, a base colour may be tinted, and green is the
    format's own. So the pixels are judged with the model, and not twice."""
    texture = Path(texture).resolve()
    for folder in (texture.parent, texture.parent.parent):
        try:
            stamp = tuple(sorted((item.name, file_stamp(item)) for item in folder.glob("*.gltf")))
        except OSError:
            continue
        if stamp and len(stamp) <= 200 and str(texture) in _gltf_images_near(str(folder), stamp):
            return True
    return False


def _gltf_materials(path: Path) -> list[Material]:
    from agk_gate.readers import _gltf_render_meshes, _glb_binary_chunk, gltf_document
    document = gltf_document(path)
    listed = document.get("materials") or []
    render = _gltf_render_meshes(document)
    used: dict = {}
    tangents: dict = {}
    for index, mesh in enumerate(document.get("meshes") or []):
        if index not in render:
            continue
        for primitive in mesh.get("primitives") or []:
            number = primitive.get("material")
            if isinstance(number, int) and 0 <= number < len(listed):
                used[number] = used.get(number, False) or "COLOR_0" in (primitive.get("attributes") or {})
                if "TANGENT" in (primitive.get("attributes") or {}):
                    tangents.setdefault(number, primitive)
    textures, images = document.get("textures") or [], document.get("images") or []
    views = document.get("bufferViews") or []
    pictures: dict = {}
    binary: list = []

    def picture(info) -> Optional[Picture]:
        number = info.get("index") if isinstance(info, dict) else None
        if not isinstance(number, int) or not 0 <= number < len(textures):
            return None
        texture = textures[number]
        source = texture.get("source")
        if not isinstance(source, int):
            source = next((extra.get("source") for extra in (texture.get("extensions") or {}).values()
                           if isinstance(extra, dict) and isinstance(extra.get("source"), int)), None)
        if not isinstance(source, int) or not 0 <= source < len(images):
            return None
        if source in pictures:
            return pictures[source]
        image = images[source]
        uri, found = image.get("uri"), None
        label = str(image.get("name") or "") or f"image {source + 1} of {len(images)}"
        if isinstance(uri, str) and uri.startswith("data:"):
            try:
                found = Picture(label, data=base64.b64decode(uri.split(",", 1)[1]))
            except (ValueError, IndexError):
                found = None
        elif isinstance(uri, str) and "://" not in uri:
            target = beside(path, unquote(uri.split("?")[0]))
            found = Picture(target.name, path=target) if target.is_file() else None
        elif isinstance(image.get("bufferView"), int) and image["bufferView"] < len(views) \
                and path.suffix.lower() == ".glb":
            if not binary:
                binary.append(_glb_binary_chunk(path))
            view = views[image["bufferView"]]
            start = int(view.get("byteOffset", 0) or 0)
            data = binary[0][start:start + int(view.get("byteLength", 0) or 0)]
            found = Picture(label, data=data) if data else None
        pictures[source] = found
        return found

    result = []
    for number, tinted in sorted(used.items()):
        entry = listed[number]
        pbr = entry.get("pbrMetallicRoughness") or {}
        extensions = entry.get("extensions") or {}
        glows = "KHR_materials_unlit" in extensions or bool(entry.get("emissiveTexture")) \
            or any(float(value or 0) > 0 for value in entry.get("emissiveFactor") or ()) \
            or "KHR_materials_sheen" in extensions     # velvet: a black cloth lit by its sheen
        material = Material(
            str(entry.get("name") or f"material {number + 1}"),
            factor=tuple(float(value) for value in (pbr.get("baseColorFactor") or (1, 1, 1, 1)))[:4],
            metallic=float(pbr.get("metallicFactor", 1.0)), roughness=float(pbr.get("roughnessFactor", 1.0)),
            alpha=str(entry.get("alphaMode") or "OPAQUE").lower(), glows=glows, tinted=tinted,
            see_through=any(name in extensions for name in
                            ("KHR_materials_transmission", "KHR_materials_volume",
                             "KHR_materials_diffuse_transmission")))
        old = extensions.get("KHR_materials_pbrSpecularGlossiness")
        if isinstance(old, dict) and not pbr:
            # The older workflow: its diffuse colour and no metal-roughness map.
            pbr = {"baseColorTexture": old.get("diffuseTexture")}
            material.factor = tuple(float(value) for value in old.get("diffuseFactor") or (1, 1, 1, 1))[:4]
            material.metallic = None
        for role, info in (("base_colour", pbr.get("baseColorTexture")),
                           ("metal_rough", pbr.get("metallicRoughnessTexture")),
                           ("normal", entry.get("normalTexture")),
                           ("occlusion", entry.get("occlusionTexture")),
                           ("emissive", entry.get("emissiveTexture"))):
            found = picture(info)
            if found is not None:
                material.slots[role] = found
        if "normal" in material.slots:
            info = entry.get("normalTexture") or {}
            material.green = "opengl" if number not in tangents else _tangent_green(
                path, document, tangents[number], f"TEXCOORD_{int(info.get('texCoord', 0) or 0)}")
        material.number = number
        result.append(material)
    return result


def _tangent_green(path: Path, document: dict, primitive: dict, uv: str) -> str:
    """The green a mesh's own tangents need: "opengl", "directx", or "" when its
    parts disagree. The bitangent (normal x tangent x w) is what green moves the
    light along; up the image is OpenGL."""
    from agk_gate.readers import _accessor_numpy, _gltf_draco, _gltf_triangles
    attributes = primitive.get("attributes") or {}
    if _gltf_draco(primitive) or uv not in attributes or "NORMAL" not in attributes:
        return "opengl"
    try:
        buffers: dict = {}
        faces = _gltf_triangles(path, document, primitive, buffers)[:20000]
        points, normals, tangents, places = (
            _accessor_numpy(path, document, attributes[name], buffers).astype(np.float64)
            for name in ("POSITION", "NORMAL", "TANGENT", uv))
        side, other = points[faces[:, 1]] - points[faces[:, 0]], points[faces[:, 2]] - points[faces[:, 0]]
        uv_side, uv_other = places[faces[:, 1]] - places[faces[:, 0]], places[faces[:, 2]] - places[faces[:, 0]]
        area = uv_side[:, 0] * uv_other[:, 1] - uv_other[:, 0] * uv_side[:, 1]
        down = (uv_side[:, :1] * other - uv_other[:, :1] * side) * np.sign(area)[:, None]
        first = faces[:, 0]
        bitangent = np.cross(normals[first], tangents[first, :3]) * tangents[first, 3:4]
        turn = -(bitangent * down).sum(axis=1)
        turn = turn[np.isfinite(turn) & (np.abs(area) > 1e-12) & (np.abs(turn) > 0)]
    except Exception:                 # tangents that cannot be read: as if there were none
        return "opengl"
    if not len(turn):
        return "opengl"               # empty tangents: importers work out their own
    up = float(np.mean(turn > 0))
    return "opengl" if up > 0.7 else "directx" if up < 0.3 else ""


#: FBX property (lower case, after the last "|") -> slot. Bump slots are left
#: out: Maya and OBJ put height maps and normal maps there alike.
_FBX_SLOTS = {
    "diffusecolor": "base_colour", "basecolor": "base_colour", "base_color_map": "base_colour",
    "tex_color_map": "base_colour", "tex_base_color_map": "base_colour",
    "normalmap": "normal", "tex_normal_map": "normal", "norm_map": "normal",
    "tex_roughness_map": "roughness", "roughness_map": "roughness",
    "tex_metallic_map": "metallic", "metalness_map": "metallic",
    "tex_ao_map": "occlusion", "ao_map": "occlusion",
    "emissivecolor": "emissive", "tex_emissive_map": "emissive", "emit_color_map": "emissive",
    "transparentcolor": "opacity", "transparencyfactor": "opacity",
}


def _fbx_materials(path: Path) -> list[Material]:
    from agk_gate.readers import (
        _fbx_graph, _fbx_id, _fbx_object_name, _fbx_reference_target, _fbx_string, _fbx_tree,
    )
    top = _fbx_tree(path)
    objects, connections = top.get("Objects"), top.get("Connections")
    if objects is None or connections is None:
        return []
    graph = _fbx_graph(top)
    owners = {parent for geometry in graph["rendered"]
              for parent in graph["parents"].get(geometry, ()) if parent in graph["models"]}
    textures = {_fbx_id(node): node for node in objects.children if node.name == "Texture"}
    videos = {_fbx_id(node): node for node in objects.children if node.name == "Video"}
    layered = {_fbx_id(node) for node in objects.children if node.name == "LayeredTexture"}
    found: dict = {}
    pictures: dict = {}

    def picture(texture_id) -> Optional[Picture]:
        if texture_id in pictures:
            return pictures[texture_id]
        node = textures[texture_id]
        relative, absolute = (_fbx_string(node.child(name)) for name in ("RelativeFilename", "FileName"))
        label = (relative or absolute).replace("\\", "/").rsplit("/", 1)[-1] or "a texture"
        result = None
        for video in graph["children"].get(texture_id, ()):
            content = videos[video].child("Content") if video in videos else None
            if content is not None and content.props and isinstance(content.props[0], bytes) \
                    and content.props[0]:
                result = Picture(label, data=content.props[0])
        if result is None and (relative or absolute):
            target = _fbx_reference_target(path, tuple(item for item in (relative, absolute) if item))
            result = Picture(target.name, path=target) if target.is_file() else None
        pictures[texture_id] = result
        return result

    for link in connections.all("C"):
        if len(link.props) < 4 or link.props[0] != "OP" or link.props[2] not in graph["materials"]:
            continue
        texture_id, material_id = link.props[1], link.props[2]
        role = _FBX_SLOTS.get(str(link.props[3]).rsplit("|", 1)[-1].lower())
        if texture_id in layered:        # several images blended: judge none of them alone
            continue
        if role is None or texture_id not in textures:
            continue
        if owners and not owners & set(graph["parents"].get(material_id, ())):
            continue                     # a material no drawn mesh uses
        material = found.setdefault(material_id, Material(
            _fbx_object_name(graph["materials"][material_id]) or "material"))
        image = picture(texture_id)
        if image is not None:
            material.slots.setdefault(role, image)
    return list(found.values())


_MTL_SLOTS = {"map_kd": "base_colour", "norm": "normal", "map_pr": "roughness", "map_pm": "metallic",
              "map_ke": "emissive", "map_d": "opacity"}


def _obj_materials(path: Path) -> list[Material]:
    found: list[Material] = []
    with open(path, encoding="utf-8", errors="replace") as handle:
        libraries = [name for line in handle if line[:7].lower() == "mtllib "
                     for name in mtl_libraries(path.parent, line[7:])]
    for library in libraries:
        target = beside(path, library)
        if not target.is_file():
            continue
        for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) < 2:
                continue
            word = parts[0].lower()
            if word == "newmtl":
                found.append(Material(parts[1].strip()))
            elif word in ("ke",) and found:
                found[-1].glows = any(value not in ("0", "0.0", "0.000000") for value in parts[1].split())
            elif word in _MTL_SLOTS and found:
                image = beside(target, mtl_file_name(parts[1]) or ".")
                if image.is_file():
                    found[-1].slots.setdefault(_MTL_SLOTS[word], Picture(image.name, path=image))
    return found


# - judging them - #

def _readable(picture: Picture) -> bool:
    return picture.path is None or picture.path.suffix.lower() not in HEADER_ONLY_TEXTURES


def _named_as(picture: Picture, role: str, budget) -> bool:
    """Is this file judged as ``role`` already, by its own name, when it is checked?
    (Not when a glTF uses it: see used_by_gltf.)"""
    if picture.path is None:
        return False
    if role == "normal":
        return texture_checks.normal_name_convention(picture.path)[0]
    if role == "base_colour":
        stem = picture.path.stem.lower()
        return any(stem.endswith(suffix.lower()) for suffix in budget.pbr_suffixes)
    return texture_checks.packed_layout(picture.path) is not None


def material_findings(path: Path, budget) -> list[tuple[str, str]]:
    """[(rule, sentence)] about the images the model's materials use."""
    if Image is None or np is None:                    # pragma: no cover
        return []
    rules = {rule for rule in ("normal_maps", "packed_masks", "base_colour", "texture_slots", "transparency")
             if budget.severity_of(rule) != "off" and (rule != "base_colour" or budget.pbr_check)}
    if not rules:
        return []
    materials = materials_of(path)
    is_gltf = Path(path).suffix.lower() in GLTF_SUFFIXES
    expected = texture_checks.expected_convention(budget)
    found: list[tuple[str, str]] = []
    said: dict = {}                     # (rule, role, the sentence without its numbers) -> images
    judged: set = set()
    skipped = 0

    def once(picture: Picture, what) -> bool:
        """Judge each image once for each use of it; count what is over the limit."""
        nonlocal skipped
        if (picture.key, what) in judged or not _readable(picture):
            return False
        if len(judged) >= PIXEL_LIMIT:
            skipped += 1
            return False
        judged.add((picture.key, what))
        return True

    def say(rule: str, picture: Picture, role: str, material: Material, sentences) -> None:
        for sentence in sentences:
            said.setdefault((rule, role, re.sub(r"[\d.,]+", "#", sentence)), []).append(
                (picture.label, material.name, sentence))

    for material in materials:
        slots = material.slots
        if "texture_slots" in rules:
            for role, picture in slots.items():
                kind = kind_of_name(picture.label)
                if kind in _WRONG.get(role, ()) and (picture.key, "slot " + role) not in judged:
                    judged.add((picture.key, "slot " + role))
                    found.append(("texture_slots", f"'{picture.label}' is named as {_KIND_WORDS[kind]} but '"
                                  f"{material.name}' uses it as its {SLOT_WORDS[role]}: check which "
                                  "texture is plugged in"))
        picture = slots.get("normal")
        # A glTF fixes the green itself, so its maps are judged here even when their
        # name says what they are; the file's own check leaves green to this one.
        if picture is not None and "normal_maps" in rules \
                and (is_gltf or not _named_as(picture, "normal", budget)) \
                and once(picture, ("normal", material.green)):
            claimed = texture_checks.normal_name_convention(
                Path(picture.label + ".png") if picture.path is None else picture.path)[1]
            by_format = "" if not is_gltf else "this mesh's tangents need" \
                if material.green == "directx" else "glTF is always"
            sentences = texture_checks.normal_findings(
                picture.source, material.green if is_gltf else expected, claimed=claimed,
                by_format=by_format)
            if is_gltf and _named_as(picture, "normal", budget):
                sentences = [line for line in sentences if line.startswith("green reads")]
            say("normal_maps", picture, "normal", material, sentences)
        if "packed_masks" in rules:
            _judge_masks(material, budget, once, say, is_gltf)
        picture = slots.get("base_colour")
        if picture is not None and "base_colour" in rules \
                and (is_gltf or not _named_as(picture, "base_colour", budget)) \
                and once(picture, ("base_colour", material.factor, material.alpha)):
            sentence = base_colour_finding(picture.source, budget, material)
            say("base_colour", picture, "base_colour", material, [sentence] if sentence else [])
        if "transparency" in rules:
            sentence = _needless_blend(material)
            if sentence:
                found.append(("transparency", sentence))
    for (rule, role, _shape), images in said.items():
        label, owner, sentence = images[0]
        more = len(images) - 1
        words = SLOT_WORDS[role]
        found.append((rule, f"'{label}', the {words} of '{owner}'"
                      + (f", and {more} more {words}{'s' if more > 1 else ''}" if more else "")
                      + f": {sentence}"))
    if skipped:
        found.append(("", f"{skipped} more textures were not read: only the first {PIXEL_LIMIT} of a "
                          "model are"))
    return found


def _judge_masks(material: Material, budget, once, say, gltf: bool = False) -> None:
    packed = material.slots.get("metal_rough")
    occlusion = material.slots.get("occlusion")
    shared = packed is not None and occlusion is not None and packed.key == occlusion.key
    if packed is not None and (gltf or not _named_as(packed, "metal_rough", budget)):
        # A factor of 0 switches a channel off, whatever the image holds.
        layout = ("occlusion" if shared else "", "roughness" if material.roughness else "",
                  "metallic" if material.metallic else "")
        if any(layout) and once(packed, layout):
            say("packed_masks", packed, "metal_rough", material,
                texture_checks.mask_findings(packed.source, layout))
    if occlusion is not None and not shared and (gltf or not _named_as(occlusion, "occlusion", budget)) \
            and once(occlusion, "occlusion"):
        say("packed_masks", occlusion, "occlusion", material,
            texture_checks.mask_findings(occlusion.source, ("occlusion", "", "")))


def _clearest(source) -> int:
    """The lowest alpha in an image (255 = nothing in it is see-through)."""
    with texture_checks.image_of(source) as image:
        if "A" in image.getbands() or "transparency" in image.info:
            return int(image.convert("RGBA").getchannel("A").getextrema()[0])
    return 255


def _needless_blend(material: Material) -> str:
    """glTF alphaMode BLEND with nothing see-through in it."""
    if material.alpha != "blend" or material.see_through or material.tinted \
            or (len(material.factor) > 3 and material.factor[3] < SOLID):
        return ""
    picture = material.slots.get("base_colour")
    if picture is not None:
        if not _readable(picture):
            return ""
        try:
            if texture_checks.remembered(picture.source, ("clearest",),
                                         lambda: _clearest(picture.source)) < 250:
                return ""
        except Exception:                     # unreadable: said by the reference checks
            return ""
    return (f"'{material.name}' is set to blend (alphaMode BLEND) but nothing in it is see-through: it is "
            "sorted and drawn over everything behind it for no reason; use OPAQUE")


def base_colour_finding(source, budget, material: Optional[Material] = None) -> Optional[str]:
    """Is this base colour inside the range real surfaces have?

    The mean reflectance in linear light - the scale measured materials are
    listed in, and what the shader works with - against ``pbr_floor`` and
    ``pbr_ceiling``. See-through pixels are left out: the colour behind a leaf's
    alpha is never drawn. Sampled at 64x64: a 4k texture costs the same as a 512
    to inspect, and one that is uniformly black is so at any resolution.

    With the material known, its colour factor counts, alpha counts only where it
    is used, a surface that glows may be black, and metal may be bright.
    """
    if Image is None or np is None:            # pragma: no cover - Pillow is optional
        return None
    def sample():
        with texture_checks.image_of(source) as image:
            image.draft("RGB", (256, 256))     # a JPEG is decoded small: same mean, much faster
            if image.mode in ("RGB", "RGBA", "L"):
                image.thumbnail((64, 64), Image.BOX)       # smaller first: far fewer pixels to turn
            image = image.convert("RGBA")
            image.thumbnail((64, 64), Image.BOX)
            return np.asarray(image, dtype=np.uint8).reshape(-1, 4)

    try:
        pixels = texture_checks.remembered(source, ("colour",), sample) / 255.0
    except Exception:                          # unreadable: the texture check already fails it
        return None
    if material is None or material.alpha != "opaque":
        solid = pixels[:, 3] > 0.03
        if solid.any():
            pixels = pixels[solid]
    pixels = pixels[:, :3]
    if not len(pixels):
        return None
    linear = np.where(pixels <= 0.04045, pixels / 12.92, ((pixels + 0.055) / 1.055) ** 2.4)
    changed = False
    if material is not None:
        factor = np.asarray(material.factor[:3], np.float64)
        changed = material.tinted or bool(np.abs(factor - 1.0).max() > 0.01)
        linear = linear * factor
    weights = np.array([0.2126, 0.7152, 0.0722])
    mean = float((linear @ weights).mean())
    dark_is_fine = material is not None and material.glows
    bright_is_fine = material is not None and (material.tinted or material.glows or material.see_through
                                                    or _is_metal(material))   # clear glass is white
    if mean < budget.pbr_floor and not dark_is_fine:
        return (f"base colour reflects {mean:.3f} of the light on average, below the "
                f"{budget.pbr_floor:.3g} floor: darker than coal, so light barely shows on it")
    if mean > budget.pbr_ceiling and not bright_is_fine:
        return (f"base colour reflects {mean:.2f} of the light on average, above the "
                f"{budget.pbr_ceiling:.2g} ceiling: brighter than fresh snow, so it glows in "
                "strong light" + (" (fine for polished metal)" if material is None
                                  or material.metallic is None else ""))
    # A texture can average mid-grey and still be two clipped extremes.
    stored = pixels @ weights
    extreme = float(((stored <= 0.01) | (stored >= 0.99)).mean())
    if extreme > 0.9 and not changed and not (dark_is_fine or bright_is_fine):
        return (f"{extreme:.0%} of the base colour is pure black or pure white: "
                "no surface detail is left in it")
    return None


def _is_metal(material: Material) -> bool:
    """Mostly metal: by the factor, and by the map's blue channel when there is one."""
    if not material.metallic or material.metallic < 0.5:
        return False
    picture = material.slots.get("metal_rough")
    if picture is None:
        return True
    def blue() -> float:
        with texture_checks.image_of(picture.source) as image:
            image.draft("RGB", (256, 256))
            return float(np.asarray(image.convert("RGB").resize((32, 32), Image.BOX))[..., 2].mean()) / 255.0

    try:
        return texture_checks.remembered(picture.source, ("blue",), blue) * material.metallic > 0.5
    except Exception:
        return False
