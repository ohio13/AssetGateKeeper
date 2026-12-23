"""Textures judged by the material that uses them (23 Dec 2026).

glTF, FBX and OBJ models are built here around images whose fault is known: a
normal map with a known green, a base colour of a known brightness. File names
say nothing on purpose, so only the material can tell what an image is.
"""
import base64
import io
import json
import shutil
import struct
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import asset_gatekeeper as agk  # noqa: E402
from agk_gate import materials  # noqa: E402

WORK = Path("scratch") / "materials"
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True)
failures = []


def expect(label, condition, detail=""):
    print(("  ok   " if condition else "  FAIL ") + label + (f"  [{detail}]" if detail != "" and not condition else ""))
    if not condition:
        failures.append(label)


def png(array, mode=None):
    out = io.BytesIO()
    Image.fromarray(np.asarray(array, np.uint8), mode).save(out, "PNG")
    return out.getvalue()


def flat(*colour, size=64):
    return png(np.full((size, size, len(colour)), colour, np.uint8))


# A bumpy height field: its slopes give a normal map whose green is known.
_rng = np.random.default_rng(7)
_y, _x = np.mgrid[0:256, 0:256]
_height = sum(np.exp(-((_x - a) ** 2 + (_y - b) ** 2) / 300) for a, b in _rng.uniform(0, 256, (60, 2))) * 12
_down, _right = np.gradient(_height)
_up = np.stack([-_right, _down, np.ones_like(_height)], -1)          # OpenGL: green up
_up /= np.linalg.norm(_up, axis=-1, keepdims=True)
OPENGL = png((_up + 1) / 2 * 255)
DIRECTX = png((_up * (1, -1, 1) + 1) / 2 * 255)
GREY = flat(120, 120, 120)

QUAD = np.array([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], np.float32)
FACES = np.array([0, 1, 2, 0, 2, 3], np.uint16)
QUAD_UV = np.array([(0, 1), (1, 1), (1, 0), (0, 0)], np.float32)     # v runs down, as in glTF


def write_gltf(name, material, images, tangent=None, colours=False, packed=True):
    """A quad with one material. ``images``: [(image name, bytes)], texture i = image i."""
    blob, views, accessors = b"", [], []

    def view(data):
        nonlocal blob
        blob += b"\0" * (-len(blob) % 4)
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(data)})
        blob += data
        return len(views) - 1

    def add(array, component, kind):
        accessors.append({"bufferView": view(array.tobytes()), "componentType": component,
                          "count": len(array), "type": kind})
        return len(accessors) - 1

    attributes = {"POSITION": add(QUAD, 5126, "VEC3"),
                  "NORMAL": add(np.tile(np.array([0, 0, 1], np.float32), (4, 1)), 5126, "VEC3"),
                  "TEXCOORD_0": add(QUAD_UV, 5126, "VEC2")}
    accessors[0].update(min=[0, 0, 0], max=[1, 1, 0])
    if tangent is not None:
        attributes["TANGENT"] = add(np.tile(np.array([1, 0, 0, tangent], np.float32), (4, 1)), 5126, "VEC4")
    if colours:
        attributes["COLOR_0"] = add(np.full((4, 4), 0.5, np.float32), 5126, "VEC4")
    index = add(FACES, 5123, "SCALAR")
    document = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
                "nodes": [{"mesh": 0}], "materials": [dict({"name": "Paint"}, **material)],
                "meshes": [{"name": "Quad", "primitives": [
                    {"attributes": attributes, "indices": index, "material": 0}]}],
                "textures": [{"source": number} for number in range(len(images))], "images": []}
    folder = WORK / name
    folder.mkdir(exist_ok=True)
    for label, data in images:
        if packed:
            document["images"].append({"name": label, "mimeType": "image/png", "bufferView": view(data)})
        else:
            (folder / label).write_bytes(data)
            document["images"].append({"uri": label})
    blob += b"\0" * (-len(blob) % 4)
    document.update(accessors=accessors, bufferViews=views, buffers=[{"byteLength": len(blob)}])
    if not packed:
        document["buffers"][0]["uri"] = "data:application/octet-stream;base64," + base64.b64encode(blob).decode()
        path = folder / f"SM_{name}.gltf"
        path.write_text(json.dumps(document), encoding="utf-8")
        return path
    text = json.dumps(document).encode()
    text += b" " * (-len(text) % 4)
    path = folder / f"SM_{name}.glb"
    path.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(text) + len(blob))
                     + struct.pack("<II", len(text), 0x4E4F534A) + text
                     + struct.pack("<II", len(blob), 0x004E4942) + blob)
    return path


def said(path, budget=None):
    """{rule: sentence} of a check, whether it fails or notes."""
    verdict = agk.Gatekeeper(budget or agk.Budget()).check(path)
    return {getattr(item, "rule", ""): str(item) for item in verdict.problems + verdict.warnings}


def base(index=0, **pbr):
    return {"pbrMetallicRoughness": dict({"baseColorTexture": {"index": index}, "metallicFactor": 0}, **pbr)}


print("1. glTF: an image is judged by its slot")
good = write_gltf("Good", dict(base(), normalTexture={"index": 1}), [("a", GREY), ("b", OPENGL)])
expect("a good material: nothing to say", said(good) == {}, said(good))
flipped = write_gltf("Flipped", {"normalTexture": {"index": 0}}, [("image", DIRECTX)])
expect("a packed DirectX normal map is noted: glTF is always OpenGL",
       "'image', the normal map of 'Paint': green reads as DirectX" in said(flipped).get("normal_maps", ""),
       said(flipped))
unreal = agk.Budget.from_mapping(agk.parse_rules_text('[texture]\nnormal_convention = "directx"\n'))
expect("... also in an Unreal project, whose glTF importer flips it", "normal_maps" in said(flipped, unreal)
       and said(good, unreal) == {}, (said(flipped, unreal), said(good, unreal)))
expect('[severity] normal_maps = "fail" fails the model for it',
       not agk.Gatekeeper(agk.Budget().with_severity(normal_maps="fail")).check(flipped).passed)
down = write_gltf("TurnedOver", {"normalTexture": {"index": 0}}, [("image", DIRECTX)], tangent=-1.0)
expect("a mesh whose tangents turn green over shows a DirectX map correctly: nothing to say",
       said(down) == {}, said(down))
up = write_gltf("Upright", {"normalTexture": {"index": 0}}, [("image", DIRECTX)], tangent=1.0)
expect("... and tangents that do not, do not", "normal_maps" in said(up), said(up))
wrong = write_gltf("TurnedWrong", {"normalTexture": {"index": 0}}, [("image", OPENGL)], tangent=-1.0)
expect("an OpenGL map on turned-over tangents is noted", "this mesh's tangents need" in
       said(wrong).get("normal_maps", ""), said(wrong))
outside = write_gltf("Outside", {"normalTexture": {"index": 0}}, [("T_Rock_Normal.png", OPENGL)], packed=False)
expect("a texture file a .gltf uses is not held to the engine's green on its own check either",
       said(outside.parent / "T_Rock_Normal.png", unreal) == {}, said(outside.parent / "T_Rock_Normal.png", unreal))
(WORK / "Alone").mkdir()
shutil.copy(outside.parent / "T_Rock_Normal.png", WORK / "Alone" / "T_Rock_Normal.png")
expect("... while the same file on its own is", "normal_maps" in said(WORK / "Alone" / "T_Rock_Normal.png", unreal))

print("2. base colour, with what the material knows")
BLACK, WHITE = flat(8, 8, 8), flat(252, 252, 252)
expect("a black base colour is noted", "base_colour" in said(write_gltf("Black", base(), [("x", BLACK)])))
expect("... not on a surface that glows (a screen)",
       said(write_gltf("Screen", dict(base(), emissiveFactor=[1, 1, 1]), [("x", BLACK)])) == {})
expect("a white one is noted", "base_colour" in said(write_gltf("White", base(), [("x", WHITE)])))
expect("... not under a colour factor that darkens it",
       said(write_gltf("Tinted", base(baseColorFactor=[.4, .3, .2, 1]), [("x", WHITE)])) == {})
expect("... nor under vertex colours", said(write_gltf("Painted", base(), [("x", WHITE)], colours=True)) == {})
expect("... nor on metal", said(write_gltf("Chrome", base(metallicFactor=1), [("x", WHITE)])) == {})
_card = np.zeros((64, 64, 4), np.uint8)
_card[20:44, 20:44] = (90, 130, 60, 255)
expect("behind a cutout's alpha black is fine",
       said(write_gltf("Leaf", dict(base(), alphaMode="MASK"), [("x", png(_card))])) == {})
expect("... but an opaque material shows it",
       "base_colour" in said(write_gltf("LeafOpaque", base(), [("x", png(_card // 4))])))

print("3. metal-roughness and occlusion: only the channels that are read")
_noise = (_rng.random((64, 64)) * 200 + 30).astype(np.uint8)
_mask = np.zeros((64, 64), np.uint8)
_mask[:20] = 255
_nothing = np.zeros((64, 64), np.uint8)
packed = png(np.stack([_nothing, _noise, _mask], -1))
mr = {"pbrMetallicRoughness": {"metallicRoughnessTexture": {"index": 0}}}
expect("empty red is fine where no occlusion is read from it (most glTF files)",
       said(write_gltf("NoAO", mr, [("x", packed)])) == {}, said(write_gltf("NoAO", mr, [("x", packed)])))
expect("... and is a surface in full shadow where it is", "red (occlusion) is almost black" in
       said(write_gltf("BlackAO", dict(mr, occlusionTexture={"index": 0}), [("x", packed)])).get("packed_masks", ""))
twin = png(np.stack([_nothing, _noise, _noise], -1))
expect("metallic that is a copy of the roughness is noted", "copy of the roughness" in
       said(write_gltf("Twin", mr, [("x", twin)])).get("packed_masks", ""))
off = {"pbrMetallicRoughness": {"metallicRoughnessTexture": {"index": 0}, "metallicFactor": 0}}
expect("... not when the metallic factor is 0: that channel is switched off",
       said(write_gltf("TwinOff", off, [("x", twin)])) == {})

print("4. slots and blending")
crossed = write_gltf("Crossed", dict(base(0), normalTexture={"index": 1}),
                     [("Rock_Roughness", GREY), ("Rock_Normal", OPENGL)])
expect("a roughness map in the base colour slot, by its own name",
       "'Rock_Roughness' is named as a roughness map but 'Paint' uses it as its base colour"
       in said(crossed).get("texture_slots", ""), said(crossed))
expect("a name that is only a word is no claim", materials.kind_of_name("normal.png") == ""
       and materials.kind_of_name("Rock_Base_Color_2k.png") == "base_colour"
       and materials.kind_of_name("rock_nor_gl_4k.png") == "normal"
       and materials.kind_of_name("Grass_Tile.png") == "")
solid = write_gltf("Solid", dict(base(), alphaMode="BLEND"), [("x", GREY)])
expect("blending with nothing see-through is noted", "alphaMode BLEND" in said(solid).get("transparency", ""),
       said(solid))
glass = write_gltf("Glass", dict(base(baseColorFactor=[1, 1, 1, .4]), alphaMode="BLEND"), [("x", GREY)])
_veil = np.full((64, 64, 4), 120, np.uint8)
veil = write_gltf("Veil", dict(base(), alphaMode="BLEND"), [("x", png(_veil))])
expect("... and glass, by its factor or its texture, is not", said(glass) == {} and said(veil) == {},
       (said(glass), said(veil)))

print("5. said once per model, and never a crash")
many = {"name": "Many", "pbrMetallicRoughness": {"baseColorTexture": {"index": 0}, "metallicFactor": 0}}
path = write_gltf("Many", many, [(f"x{n}", flat(n, n, n)) for n in range(1, 6)])
document_text = path.read_bytes()
size = struct.unpack("<I", document_text[12:16])[0]
document = json.loads(document_text[20:20 + size])
document["materials"] = [dict(many, name=f"M{n}", pbrMetallicRoughness={
    "baseColorTexture": {"index": n}, "metallicFactor": 0}) for n in range(5)]
primitive = document["meshes"][0]["primitives"][0]
document["meshes"][0]["primitives"] = [dict(primitive, material=n) for n in range(5)]
text = json.dumps(document).encode()
text += b" " * (-len(text) % 4)
rest = document_text[20 + size:]
path.write_bytes(b"glTF" + struct.pack("<II", 2, 20 + len(text) + len(rest))
                 + struct.pack("<II", len(text), 0x4E4F534A) + text + rest)
budget = agk.Budget(max_material_slots=8)
notes = [line for line in agk.Gatekeeper(budget).check(path).warnings if "base colour" in line]
expect("five black base colours are one note", len(notes) == 1 and "and 4 more base colours" in notes[0], notes)
broken = write_gltf("Broken", {"normalTexture": {"index": 0}}, [("x", b"not an image at all")])
expect("an image that cannot be read breaks nothing", agk.Gatekeeper(agk.Budget()).check(broken).passed)
everything = agk.Budget().with_severity(normal_maps="off", packed_masks="off", base_colour="off",
                                        texture_slots="off", transparency="off")
expect("with the rules off, nothing is read", materials.material_findings(crossed, everything) == [])

print("6. OBJ and FBX")
obj = WORK / "obj"
obj.mkdir()
(obj / "one.png").write_bytes(DIRECTX)
(obj / "the skin.png").write_bytes(BLACK)
(obj / "crate.mtl").write_text("newmtl Wood\nmap_Kd the skin.png\nnorm -bm 1.0 one.png\n", encoding="utf-8")
(obj / "SM_Crate.obj").write_text("mtllib crate.mtl\nusemtl Wood\nv 0 0 0\nv 1 0 0\nv 0 1 0\nvn 0 0 1\nvt 0 0\n"
                                  "vt 1 0\nvt 0 1\nf 1/1/1 2/2/1 3/3/1\n", encoding="utf-8")
opengl = agk.Budget.from_mapping(agk.parse_rules_text('[texture]\nnormal_convention = "opengl"\n'))
expect("an OBJ's .mtl says which map is which, spaces and options included",
       {"base_colour", "normal_maps"} <= set(said(obj / "SM_Crate.obj", opengl)), said(obj / "SM_Crate.obj", opengl))
expect("... and with no engine named, its green is not judged",
       "normal_maps" not in said(obj / "SM_Crate.obj"), said(obj / "SM_Crate.obj"))
fbx = WORK / "fbx"
fbx.mkdir()
(fbx / "bumps.png").write_bytes(DIRECTX)
(fbx / "skin.png").write_bytes(BLACK)
(fbx / "SM_Tri.fbx").write_text('''; FBX 7.4.0 project file
FBXHeaderExtension:  {
	FBXVersion: 7400
}
Objects:  {
	Geometry: 1, "Geometry::Tri", "Mesh" {
		Vertices: *9 {
			a: 0,0,0,1,0,0,0,1,0
		}
		PolygonVertexIndex: *3 {
			a: 0,1,-3
		}
	}
	Model: 2, "Model::Tri", "Mesh" {
	}
	Material: 3, "Material::Hide", "" {
	}
	Material: 4, "Material::Unused", "" {
	}
	Texture: 5, "Texture::a", "" {
		FileName: "C:\\\\art\\\\bumps.png"
		RelativeFilename: "bumps.png"
	}
	Texture: 6, "Texture::b", "" {
		FileName: "C:\\\\art\\\\skin.png"
		RelativeFilename: "skin.png"
	}
}
Connections:  {
	C: "OO",2,0
	C: "OO",1,2
	C: "OO",3,2
	C: "OP",5,3, "NormalMap"
	C: "OP",6,4, "DiffuseColor"
}
''', encoding="utf-8")
found = said(fbx / "SM_Tri.fbx", opengl)
expect("an FBX's normal map slot is judged against the project's engine",
       "'bumps.png', the normal map of 'Hide'" in found.get("normal_maps", ""), found)
expect("... and a material no drawn mesh uses is left alone", "base_colour" not in found, found)
expect("an embedded FBX texture is read from the file",
       [picture.data is not None for material in
        materials.materials_of(ROOT / "tests" / "fixtures" / "fbx" / "tex_embedded.fbx")
        for picture in material.slots.values()] == [True])

print()
print("FAILURES:", failures if failures else "none")
raise SystemExit(1 if failures else 0)
