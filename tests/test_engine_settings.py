"""What the engine will do with a file: Unity .meta, Godot .import, Nanite, and
Khronos' glTF validator (23 Dec 2026). The settings files are written here in the
form each engine writes them."""
import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

ROOT = Path(__file__).resolve().parent.parent
for extra in (str(ROOT), str(ROOT / "plugins" / "unreal")):
    sys.path.insert(0, extra)

import numpy as np  # noqa: E402
import trimesh  # noqa: E402
from PIL import Image  # noqa: E402

import asset_gatekeeper as agk  # noqa: E402
from agk_gate import engine_settings  # noqa: E402

WORK = Path("scratch") / "engine_settings"
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True)
failures = []


def expect(label, condition, detail=""):
    print(("  ok   " if condition else "  FAIL ") + label + (f"  [{detail}]" if detail != "" and not condition else ""))
    if not condition:
        failures.append(label)


def picture(name, colour=(120, 120, 120), size=512):
    path = WORK / name
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (size, size), colour).save(path)
    return path


def unity(path, usage=0, srgb=1, readable=0, mips=1, compression=1, flip=0):
    Path(f"{path}.meta").write_text(f"""fileFormatVersion: 2
guid: 9450e01400575f8408cf8c2258799a47
TextureImporter:
  internalIDToNameTable: []
  externalObjects: {{}}
  serializedVersion: 13
  mipmaps:
    mipMapMode: 0
    enableMipMap: {mips}
    sRGBTexture: {srgb}
    linearTexture: 0
    alphaTestReferenceValue: 0.5
  bumpmap:
    convertToNormalMap: 0
    heightScale: 0.25
    flipGreenChannel: {flip}
  isReadable: {readable}
  streamingMipmaps: 0
  maxTextureSize: 2048
  textureType: {usage}
  textureShape: 1
  platformSettings:
  - serializedVersion: 4
    buildTarget: DefaultTexturePlatform
    maxTextureSize: 2048
    textureCompression: {compression}
  - serializedVersion: 4
    buildTarget: Android
    maxTextureSize: 2048
    textureCompression: 0
""", encoding="utf-8")
    return path


def godot(path, mode=0, normal=0, mips="false", detect=1, invert="false"):
    Path(f"{path}.import").write_text(f"""[remap]

importer="texture"
type="CompressedTexture2D"
uid="uid://b0v3f3b7t1kq2"

[deps]

source_file="res://textures/{Path(path).name}"

[params]

compress/mode={mode}
compress/high_quality=false
compress/lossy_quality=0.7
compress/normal_map={normal}
mipmaps/generate={mips}
process/normal_map_invert_y={invert}
detect_3d/compress_to={detect}
""", encoding="utf-8")
    return path


def said(path, budget=None):
    verdict = agk.Gatekeeper(budget or agk.Budget()).check(path)
    return [str(item) for item in verdict.problems + verdict.warnings
            if getattr(item, "rule", "") == "import_settings"]


FLAT_NORMAL = (128, 128, 255)
print("1. Unity")
expect("a file with no .meta says nothing", said(picture("bare_Normal.png", FLAT_NORMAL)) == [])
expect("a normal map imported as Normal map is right",
       said(unity(picture("ok_Normal.png", FLAT_NORMAL), usage=1)) == [])
expect("... as a Default texture it is not", any("set Texture Type to Normal map" in line for line in
       said(unity(picture("wrong_Normal.png", FLAT_NORMAL)))))
expect("a colour map imported as a Normal map", any("set Texture Type to Default" in line for line in
       said(unity(picture("wrong_BaseColor.png"), usage=1))))
expect("an ORM read as sRGB holds the wrong numbers", any("untick sRGB" in line for line in
       said(unity(picture("rock_ORM.png")))))
expect("... and as linear data it is right", said(unity(picture("good_ORM.png"), srgb=0)) == [])
expect("a colour map read as data is washed out", any("tick sRGB" in line for line in
       said(unity(picture("rock_BaseColor.png"), srgb=0))))
expect("Read/Write on, no compression and no mip maps are each said",
       len(said(unity(picture("heavy_BaseColor.png"), readable=1, compression=0, mips=0))) == 3,
       said(WORK / "heavy_BaseColor.png"))
expect("a picture for the interface (Sprite) is left alone",
       said(unity(picture("icon_BaseColor.png"), usage=8, mips=0, compression=0)) == [])
expect("the default platform's compression counts, not Android's own",
       said(unity(picture("plain_BaseColor.png"))) == [], said(WORK / "plain_BaseColor.png"))
expect('[severity] import_settings = "fail" fails it',
       not agk.Gatekeeper(agk.Budget().with_severity(import_settings="fail")).check(WORK / "rock_ORM.png").passed)
model = WORK / "SM_Crate.obj"
trimesh.creation.box((1, 1, 1)).export(model)
Path(f"{model}.meta").write_text("fileFormatVersion: 2\nModelImporter:\n  serializedVersion: 22200\n  meshes:\n"
                                 "    globalScale: 1\n    isReadable: 1\n", encoding="utf-8")
expect("a model with Read/Write on keeps a second copy", any("second copy of the mesh" in line for line in said(model)))

print("2. Godot")
expect("settings Godot works out by itself (Detect 3D) are left alone",
       said(godot(picture("g/detect_BaseColor.png"))) == [])
expect("... with Detect 3D off, no compression and no mip maps are said",
       len(said(godot(picture("g/off_BaseColor.png"), detect=0))) == 2, said(WORK / "g/off_BaseColor.png"))
expect("a normal map told it is not one", any("Compress > Normal Map" in line for line in
       said(godot(picture("g/rock_Normal.png", FLAT_NORMAL), normal=2))))

print("2b. Godot from the command line ([severity] godot_strict)")
strict = agk.Budget().with_severity(godot_strict="fail")


def failed(path, budget=strict):
    return [str(item) for item in agk.Gatekeeper(budget).check(path).problems
            if getattr(item, "rule", "") == "godot_strict"]


untouched = godot(picture("g/untouched_Normal.png", FLAT_NORMAL))
expect("off unless asked for: Godot's own first settings pass", agk.Gatekeeper(agk.Budget()).check(untouched).passed)
expect("asked for, one line names all three things and how to set them", len(failed(untouched)) == 1
       and all(text in failed(untouched)[0] for text in (
           "uncompressed in video memory, without mip maps and not packed as a normal map",
           "Mode to VRAM Compressed", "Generate to On", "Normal Map to Enable")), failed(untouched))
expect("what the open editor writes after drawing it passes (4.2.2 and 4.8 write the same)",
       failed(godot(picture("g/drawn_Normal.png", FLAT_NORMAL), mode=2, normal=1, mips="true", detect=0)) == [])
expect("Basis Universal is compressed as well",
       failed(godot(picture("g/basis_BaseColor.png"), mode=4, mips="true", detect=0)) == [])
expect("a normal map left on Detect is packed as colours", any("not packed as a normal map" in line and "mip" not in line
       for line in failed(godot(picture("g/half_Normal.png", FLAT_NORMAL), mode=2, mips="true", detect=0))))
chosen = godot(picture("g/chosen_BaseColor.png"), detect=0)
expect("Detect 3D switched off is somebody's choice: a note as before, never this failure",
       failed(chosen) == [] and len(said(chosen, strict)) == 2, said(chosen, strict))
expect("a small texture, or one whose name is no surface map, is left alone",
       failed(godot(picture("g/tiny_BaseColor.png", size=128))) == []
       and failed(godot(picture("g/title_screen.png"))) == [])
expect("a macro map is a surface map too", failed(godot(picture("g/rock_Macro.png", size=256))) != [])
kept = picture("g/kept_BaseColor.png")
Path(f"{kept}.import").write_text('[remap]\n\nimporter="keep"\n', encoding="utf-8")
expect("a file Godot is told to keep as it is has nothing to set", failed(kept) == [])
expect("outside a Godot project a texture without a .import says nothing", failed(picture("bare_BaseColor.png")) == [])

game = WORK / "game"
fresh = picture("game/art/new_BaseColor.png")
(game / "project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="t"\n', encoding="utf-8")
expect("in one, it gets Godot's own first settings: said before the first import",
       any("no Godot import settings yet (new_BaseColor.png.import)" in line for line in failed(fresh)), failed(fresh))
expect("... not for a format Godot does not import", failed(picture("game/art/scan_BaseColor.tif")) == [])
(game / "project.godot").write_text(
    'config_version=5\n\n[importer_defaults]\n\ntexture={\n"compress/mode": 2,\n"mipmaps/generate": true\n}\n'
    '\n[rendering]\n\na="b"\n', encoding="utf-8")
expect("... nor when Project Settings > Import Defaults gives new textures the right ones", failed(fresh) == [], failed(fresh))
expect("... which cannot know a normal map", any("not packed as a normal map" in line and "mip" not in line
       for line in failed(picture("game/art/new_Normal.png", FLAT_NORMAL))))
(game / "project.godot").write_text("config_version=5\n", encoding="utf-8")
(game / "art" / ".gdignore").write_text("", encoding="utf-8")
expect("a folder with a .gdignore is not imported at all", failed(fresh) == [])
(game / "art" / ".gdignore").unlink()


def run_gate(*arguments):
    return subprocess.run([sys.executable, str(ROOT / "asset_gatekeeper.py"), *map(str, arguments), "--once", "--no-color"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


(game / "rules.toml").write_text("[tags.art]\nmax_texture_edge = 512\n", encoding="utf-8")
expect("the folder passes as it always did", run_gate(game).returncode == 0)
asked_for = run_gate(game, "--godot-strict")
expect("--godot-strict fails it, inside a category too",
       asked_for.returncode == 1 and "no Godot import settings yet" in asked_for.stdout, asked_for.stdout[-500:])
godot(fresh, mode=2, mips="true", detect=0)
godot(WORK / "game/art/new_Normal.png", mode=2, normal=1, mips="true", detect=0)
settled = run_gate(game, "--godot-strict")
expect("... and passes it once the .import files are right, though the pictures did not change (no stale verdict)",
       settled.returncode == 0, settled.stdout[-500:])
(game / "rules.toml").write_text('[severity]\ngodot_strict = "warn"\n', encoding="utf-8")
Path(f"{fresh}.import").unlink()
noted = run_gate(game)
expect('[severity] godot_strict = "warn" notes it', noted.returncode == 0
       and "note: no Godot import settings yet" in noted.stdout, noted.stdout[-500:])

print("3. a green channel the engine turns over")
_rng = np.random.default_rng(7)
_y, _x = np.mgrid[0:256, 0:256]
_height = sum(np.exp(-((_x - a) ** 2 + (_y - b) ** 2) / 300) for a, b in _rng.uniform(0, 256, (60, 2))) * 12
_down, _right = np.gradient(_height)
_up = np.stack([-_right, _down, np.ones_like(_height)], -1)
_up /= np.linalg.norm(_up, axis=-1, keepdims=True)


def green(name, sign):
    path = WORK / name
    Image.fromarray(((_up * (1, sign, 1) + 1) / 2 * 255).astype(np.uint8)).save(path)
    return path


def normal_notes(path, budget):
    return [str(item) for item in agk.Gatekeeper(budget).check(path).warnings
            if getattr(item, "rule", "") == "normal_maps"]


opengl = agk.Budget.from_mapping({"texture": {"normal_convention": "opengl"}})
expect("a DirectX map in a Unity project is noted",
       normal_notes(unity(green("dx_Normal.png", -1), usage=1), opengl) != [])
expect("... not when Unity flips its green as it imports it",
       normal_notes(unity(green("dxf_Normal.png", -1), usage=1, flip=1), opengl) == [])
expect("... and an OpenGL one that Unity flips is noted",
       normal_notes(unity(green("glf_Normal.png", 1), usage=1, flip=1), opengl) != [])
expect("Godot's Invert Y does the same", normal_notes(godot(green("inv_Normal.png", -1), invert="true"), opengl) == [])

print("4. Nanite")
statue = WORK / "Environment" / "SM_Statue.glb"
statue.parent.mkdir()
sphere = trimesh.creation.icosphere(6)                    # 81,920 triangles
trimesh.Scene(sphere).export(statue)
expect("over the ordinary budget without Nanite",
       any("exceeds the 50,000 budget" in line for line in agk.Gatekeeper(agk.Budget()).check(statue).problems))
tags = agk.build_tag_budgets(agk.parse_rules_text("[tags.environment]\nnanite = true\n"))
verdict = agk.Gatekeeper(agk.Budget(), tag_budgets=tags).check(statue)
expect("[tags.environment] nanite = true gives it the Nanite budget",
       verdict.passed and "81,920 tris (Nanite)" in verdict.metric, verdict)
expect("... which is still a budget", not agk.Gatekeeper(
    agk.Budget(nanite=True, nanite_max_triangles=60_000)).check(statue).passed)
both = agk.resolve_targets({}, ("ps5", "phone"))
verdict = agk.Gatekeeper(agk.Budget(nanite=True), targets=both).check(statue)
expect("with targets it counts where Nanite runs: fine on PS5, too much for a phone",
       verdict.metric.endswith("fits ps5") and any("Phones (mid-range): 81,920" in line
                                                   for line in verdict.problems), verdict)
document = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
            "materials": [{"name": "Glass", "alphaMode": "BLEND",
                           "pbrMetallicRoughness": {"baseColorFactor": [1, 1, 1, 0.3]}}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1}, "material": 0}]}],
            "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                           "min": [0, 0, 0], "max": [1, 1, 0]},
                          {"bufferView": 1, "componentType": 5126, "count": 3, "type": "VEC3"}],
            "bufferViews": [{"buffer": 0, "byteLength": 36}, {"buffer": 0, "byteOffset": 36, "byteLength": 36}],
            "buffers": [{"byteLength": 72}]}
blob = struct.pack("<18f", 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 1, 0, 0, 1)


def glb(name, document):
    text = json.dumps(document).encode()
    text += b" " * (-len(text) % 4)
    path = WORK / name
    path.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(text) + len(blob))
                     + struct.pack("<II", len(text), 0x4E4F534A) + text
                     + struct.pack("<II", len(blob), 0x004E4942) + blob)
    return path


window = glb("SM_Window.glb", document)
expect("glass on a Nanite mesh is noted", any("Nanite does not draw see-through materials ('Glass')" in line
       for line in agk.Gatekeeper(agk.Budget(nanite=True)).check(window).warnings))
expect("... and only there", not any("Nanite" in line for line in agk.Gatekeeper(agk.Budget()).check(window).warnings))

print("5. Khronos' glTF validator")
asked = agk.Budget(gltf_validator=True)
command = engine_settings.gltf_validator_command
try:
    engine_settings.gltf_validator_command = lambda: None
    verdict = agk.Gatekeeper(asked).check(window)
    expect("asked for and not installed: a note on how to get it, never a failure",
           verdict.passed and any("npm install -g gltf-validator" in line for line in verdict.warnings), verdict)
    stand_in = WORK / "stand_in.py"
    stand_in.write_text("import json\nprint(json.dumps({'issues': {'messages': [\n"
                        " {'code': 'A', 'message': 'Bad accessor.', 'severity': 0, 'pointer': '/accessors/0'},\n"
                        " {'code': 'A', 'message': 'Bad accessor.', 'severity': 0, 'pointer': '/accessors/1'},\n"
                        " {'code': 'B', 'message': 'Odd.', 'severity': 1}, {'code': 'C', 'message': 'Hint.', "
                        "'severity': 3}]}}))\n", encoding="utf-8")
    engine_settings.gltf_validator_command = lambda: ((sys.executable, str(stand_in)), {})
    verdict = agk.Gatekeeper(asked).check(window)
    expect("its errors fail, once per kind; its warnings are notes; its hints are left out",
           verdict.problems == ("glTF validator: Bad accessor. (/accessors/0, and 1 more like it)",)
           and "glTF validator: Odd." in verdict.warnings and not any("Hint" in line for line in verdict.warnings),
           verdict)
finally:
    engine_settings.gltf_validator_command = command
if command() is None:
    print("  skip the real validator is not installed (npm install -g gltf-validator)")
else:
    broken = json.loads(json.dumps(document))
    broken["accessors"][0]["max"] = [9, 9, 9]
    expect("the real one passes a sound file and fails a wrong accessor",
           agk.Gatekeeper(asked).check(window).passed
           and any("glTF validator" in line for line in
                   agk.Gatekeeper(asked).check(glb("SM_Wrong.glb", broken)).problems),
           agk.Gatekeeper(asked).check(WORK / "SM_Wrong.glb"))

print("6. the Unreal plug-in asks the same of an imported asset")
import agk_validator  # noqa: E402
notes: list = []
agk_validator.texture_problems({"width": 512, "height": 512, "name": "T_Rock_N", "srgb": False,
                                "compression": "<TextureCompressionSettings.TC_DEFAULT: 0>"}, agk.Budget(), agk,
                               notes=notes)
agk_validator.texture_problems({"width": 512, "height": 512, "name": "T_Rock_ORM", "srgb": True,
                                "compression": "<TextureCompressionSettings.TC_DEFAULT: 0>"}, agk.Budget(), agk,
                               notes=notes)
expect("a normal map without Normalmap compression, and a packed map read as sRGB",
       len(notes) == 2 and "Normalmap" in notes[0] and "untick sRGB" in notes[1], notes)
notes.clear()
agk_validator.texture_problems({"width": 512, "height": 512, "name": "T_Rock_N", "srgb": False,
                                "compression": "<TextureCompressionSettings.TC_NORMALMAP: 1>"}, agk.Budget(), agk,
                               notes=notes)
agk_validator.texture_problems({"width": 512, "height": 512, "name": "T_Rock_ORM"}, agk.Budget(), agk, notes=notes)
expect("... right settings, or settings that could not be read, say nothing", notes == [], notes)
expect("a mesh with Nanite switched on in the editor gets the Nanite budget",
       agk_validator.mesh_problems({"triangles": 400_000, "material_slots": 1, "nanite": True}, agk.Budget()) == []
       and agk_validator.mesh_problems({"triangles": 400_000, "material_slots": 1}, agk.Budget()) != [])

print()
print("FAILURES:", failures if failures else "none")
raise SystemExit(1 if failures else 0)
