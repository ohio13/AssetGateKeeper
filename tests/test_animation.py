"""Animation clips and rigs (23 Dec 2026): glTF and FBX built here, one fault each."""
import json
import math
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

import asset_gatekeeper as agk  # noqa: E402
from agk_gate import animation  # noqa: E402

WORK = Path("scratch") / "animation"
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True)
failures = []


def expect(label, condition, detail=""):
    print(("  ok   " if condition else "  FAIL ") + label + (f"  [{detail}]" if detail != "" and not condition else ""))
    if not condition:
        failures.append(label)


def turn(degrees):
    """Quaternions about X for a list of degrees."""
    half = np.radians(np.asarray(degrees, float)) / 2
    return np.c_[np.sin(half), np.zeros((len(half), 2)), np.cos(half)].astype(np.float32)


def gltf(name, clips, bones=("Hips", "Spine"), mesh=True, scale=None):
    """A skinned triangle and its clips: {clip name: [(bone number, "rotation" | "translation",
    seconds, values)]}."""
    blob, views, accessors = b"", [], []

    def add(array, kind, component=5126, bounds=False):
        nonlocal blob
        array = np.asarray(array)
        blob += b"\0" * (-len(blob) % 4)
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": array.nbytes})
        blob += array.tobytes()
        entry = {"bufferView": len(views) - 1, "componentType": component, "count": len(array), "type": kind}
        if bounds:
            flat = array.reshape(len(array), -1)
            entry["min"], entry["max"] = flat.min(0).tolist(), flat.max(0).tolist()
        accessors.append(entry)
        return len(accessors) - 1

    nodes = [{"name": bone} for bone in bones]
    for number in range(len(nodes) - 1):
        nodes[number]["children"] = [number + 1]
    if scale is not None:
        nodes[scale]["scale"] = [0, 0, 0]
    document = {"asset": {"version": "2.0"}, "scene": 0, "nodes": nodes, "scenes": [{"nodes": [0]}]}
    if mesh:
        attributes = {
            "POSITION": add(np.array([(0, 0, 0), (1, 0, 0), (0, 1, 0)], np.float32), "VEC3", bounds=True),
            "NORMAL": add(np.array([(0, 0, 1)] * 3, np.float32), "VEC3"),
            "JOINTS_0": add(np.zeros((3, 4), np.uint8), "VEC4", 5121),
            "WEIGHTS_0": add(np.array([(1, 0, 0, 0)] * 3, np.float32), "VEC4")}
        document["meshes"] = [{"name": "Body", "primitives": [{"attributes": attributes}]}]
        document["skins"] = [{"joints": list(range(len(bones)))}]
        nodes.append({"name": "Body", "mesh": 0, "skin": 0})
        document["scenes"][0]["nodes"].append(len(nodes) - 1)
    if clips:
        document["animations"] = []
        for clip, channels in clips:
            entry = {"name": clip, "channels": [], "samplers": []}
            for bone, path, times, values in channels:
                entry["samplers"].append({
                    "input": add(np.asarray(times, np.float32), "SCALAR", bounds=True),
                    "output": add(np.asarray(values, np.float32), "VEC4" if path == "rotation" else "VEC3")})
                entry["channels"].append({"sampler": len(entry["samplers"]) - 1,
                                          "target": {"node": bone, "path": path}})
            document["animations"].append(entry)
    blob += b"\0" * (-len(blob) % 4)
    document.update(accessors=accessors, bufferViews=views, buffers=[{"byteLength": len(blob)}])
    text = json.dumps(document).encode()
    text += b" " * (-len(text) % 4)
    out = WORK / f"{name}.glb"
    out.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(text) + len(blob))
                    + struct.pack("<II", len(text), 0x4E4F534A) + text
                    + struct.pack("<II", len(blob), 0x004E4942) + blob)
    return out


def frames(count, rate=30.0):
    return np.arange(count) / rate


def check(path, text=""):
    budget = agk.Budget.from_mapping(agk.parse_rules_text(text)) if text else agk.Budget()
    verdict = agk.Gatekeeper(budget).check(path)
    own = [item for item in verdict.problems + verdict.warnings
           if getattr(item, "rule", "") in ("animation", "animation_limits", "rig", "skeleton")]
    return verdict, own


swing = turn([10 * math.sin(2 * math.pi * n / 30) for n in range(31)])
print("1. clips")
walk = gltf("walk", [("Walk", [(1, "rotation", frames(31), swing)])])
verdict, own = check(walk)
expect("a good clip: nothing to say, and its length is in the result",
       not own and "1 clip 1.0 s" in verdict.metric, (own, verdict.metric))
verdict, own = check(gltf("still", [("Walk", [(1, "rotation", frames(31), turn([5] * 31))])]))
expect("a clip where nothing moves is noted", len(own) == 1 and "nothing moves in 'Walk'" in own[0]
       and verdict.passed, own)
expect("... not a T-pose, nor a one-frame pose",
       not check(gltf("pose", [("TPose", [(1, "rotation", frames(31), turn([0] * 31))]),
                               ("Rest", [(1, "rotation", [0, 1 / 30], turn([0, 0]))])]))[1])
expect("the same turn written as q and as -q is standing still, not half a turn",
       any("nothing moves" in line for line in
           check(gltf("signs", [("Walk", [(1, "rotation", frames(30), turn([40] * 30)
                                           * np.where(np.arange(30) % 2, -1, 1)[:, None])])]))[1]))
expect("two clips of one name", any("2 clips are called 'Walk'" in line for line in
       check(gltf("twice", [("Walk", [(1, "rotation", frames(31), swing)])] * 2))[1]))
holed = swing.copy()
holed[5] = np.nan
expect("keys that are not numbers", any("not numbers" in line for line in
       check(gltf("nan", [("Walk", [(1, "rotation", frames(31), holed)])]))[1]))
expect("a loop that closes is fine", not check(gltf("loop", [("Run_Loop", [(1, "rotation", frames(31), swing)])]))[1])
jump = check(gltf("jump", [("Run_Loop", [(1, "rotation", frames(31), turn(np.linspace(0, 40, 31)))])]))[1]
expect("one that does not is noted with the bone and the gap",
       len(jump) == 1 and "'Spine' ends 40 degrees" in jump[0], jump)
expect("... only where the name says it loops",
       not check(gltf("once", [("Fall", [(1, "rotation", frames(31), turn(np.linspace(0, 40, 31)))])]))[1])
alone = gltf("alone", [("Walk", [(1, "rotation", frames(31), swing)])], mesh=False)
expect("clips exported without their mesh pass: not an empty export",
       check(alone)[0].passed and "animation only" in check(alone)[0].metric, check(alone)[0])
expect("... and a file with neither still fails",
       not check(gltf("nothing", [("Walk", [(1, "rotation", frames(31), turn([0] * 31))])], mesh=False))[0].passed)

print("2. [animation]")
long = gltf("long", [("A_Idle", [(1, "rotation", frames(301), turn(np.sin(np.arange(301) / 9) * 9))]),
                     ("Idle2", [(1, "rotation", frames(31, 24), swing)])])
expect("off until written", not check(long)[1], check(long)[1])
expect("too long", any("'A_Idle' over the 5 second limit (longest 10.0 s)" in line
                       for line in check(long, "[animation]\nmax_seconds = 5\n")[1]))
verdict, own = check(long, "[animation]\nfps = 30\n")
expect("keys at another rate fail", len(own) == 1 and "'Idle2' has 24 keys a second" in own[0]
       and not verdict.passed, own)
thinned = gltf("thin", [("Walk", [(1, "rotation", frames(16, 15), swing[::2])])])
expect("... keys on every second frame are still on the project's frames",
       not check(thinned, "[animation]\nfps = 30\n")[1])
expect("too many clips, and their names", len(check(
    long, '[animation]\nmax_clips = 1\nname_prefixes = ["A_"]\n')[1]) == 2)
static = gltf("static", [])
expect("require: a file in an animation folder must hold one",
       not check(static, "[animation]\nrequire = true\n")[0].passed and check(static)[0].passed)
tags = agk.build_tag_budgets(agk.parse_rules_text("[tags.anims.animation]\nrequire = true\n"))
(WORK / "Anims").mkdir()
shutil.copy(static, WORK / "Anims" / "static.glb")
gate = agk.Gatekeeper(agk.Budget(), tag_budgets=tags)
expect("... for one category", not gate.check(WORK / "Anims" / "static.glb").passed and gate.check(static).passed)

print("3. rigs")
expect("two bones of one name", any("more than one bone is called 'Arm'" in line for line in
       check(gltf("twins", [], bones=("Hips", "Arm", "Arm")))[1]))
expect("a bone scaled to nothing", any("'Spine' is scaled to nothing" in line for line in
       check(gltf("flat", [], scale=1))[1]))
verdict, own = check(gltf("wanted", []), '[skeleton]\nrequired_bones = ["hips", "Head", "Tail"]\n')
expect("required bones, whatever their case", len(own) == 1 and "2 of the 3 bones" in own[0]
       and "Head, Tail" in own[0] and not verdict.passed, own)
bones = tuple(f"mixamorig:{bone}" for bone in animation.template_bones("mixamo"))
expect('template = "mixamo" knows Mixamo\'s bones, with or without its prefix',
       not check(gltf("mixamo", [], bones=bones), '[skeleton]\ntemplate = "mixamo"\n')[1])
expect("... and a mannequin is not one", "of the" in " ".join(check(
    gltf("ue", [], bones=animation.template_bones("ue5")), '[skeleton]\ntemplate = "mixamo"\n')[1]))
expect("the UE5 mannequin's bones satisfy the UE4 rig as well",
       not check(WORK / "ue.glb", '[skeleton]\ntemplate = "ue4"\n')[1])

print("4. FBX")
TICKS = animation.FBX_TICKS


def fbx(name, stacks):
    """A triangle and one bone; stacks: [(name, seconds, [degrees] or None)]."""
    lines, links = [], ['C: "OO",2,0', 'C: "OO",1,2', 'C: "OO",9,0']
    for number, (stack, seconds, values) in enumerate(stacks):
        at = 100 + number * 10
        lines.append(f'AnimationStack: {at}, "AnimStack::{stack}", "" {{\nProperties70:  {{\n'
                     f'P: "LocalStop", "KTime", "Time", "",{int(seconds * TICKS)}\n}}\n}}')
        lines.append(f'AnimationLayer: {at + 1}, "AnimLayer::Base", "" {{\n}}')
        links.append(f'C: "OO",{at + 1},{at}')
        if values is None:
            continue
        times = ",".join(str(int(n * seconds / (len(values) - 1) * TICKS)) for n in range(len(values)))
        lines.append(f'AnimationCurveNode: {at + 2}, "AnimCurveNode::R", "" {{\n}}')
        lines.append(f'AnimationCurve: {at + 3}, "AnimCurve::", "" {{\nKeyTime: *{len(values)} {{\na: {times}\n}}\n'
                     f'KeyValueFloat: *{len(values)} {{\na: {",".join(map(str, values))}\n}}\n}}')
        links += [f'C: "OO",{at + 2},{at + 1}', f'C: "OP",{at + 2},9, "Lcl Rotation"',
                  f'C: "OP",{at + 3},{at + 2}, "d|X"']
    path = WORK / f"{name}.fbx"
    path.write_text("; FBX 7.4.0 project file\nFBXHeaderExtension:  {\nFBXVersion: 7400\n}\nObjects:  {\n"
                    'Geometry: 1, "Geometry::T", "Mesh" {\nVertices: *9 {\na: 0,0,0,1,0,0,0,1,0\n}\n'
                    'PolygonVertexIndex: *3 {\na: 0,1,-3\n}\n}\nModel: 2, "Model::T", "Mesh" {\n}\n'
                    'Model: 9, "Model::Arm", "LimbNode" {\n}\n' + "\n".join(lines) + "\n}\nConnections:  {\n"
                    + "\n".join(links) + "\n}\n", encoding="utf-8")
    return path


degrees = [10 * math.sin(2 * math.pi * n / 30) for n in range(31)]
clips = animation.clips_of(fbx("good", [("Walk", 1.0, degrees)]))
expect("an FBX clip: its name, length, keys a second and bone",
       [(clip.name, round(clip.seconds, 3), round(clip.rate), clip.moving[0].target) for clip in clips]
       == [("Walk", 1.0, 30, "Arm")], clips)
expect("... with nothing to say", not check(WORK / "good.fbx")[1], check(WORK / "good.fbx")[1])
expect("an empty take beside the real one (Mixamo's 'Take 001')",
       any("'Take 001' is empty beside the real clip" in line for line in
           check(fbx("takes", [("Take 001", 3.3, None), ("Walk", 1.0, degrees)]))[1]))
expect("a full turn closes a loop, a third of one does not",
       not check(fbx("spin", [("Spin_Loop", 1.0, list(np.linspace(0, 360, 31)))]))[1]
       and any("120 degrees" in line for line in
               check(fbx("third", [("Spin_Loop", 1.0, list(np.linspace(0, 120, 31)))]))[1]))
for table, needle in (("[animation]\nfps = -1\n", "fps"), ("[animation]\nspeed = 2\n", "speed"),
                      ('[skeleton]\ntemplate = "robot"\n', "template")):
    try:
        agk.Budget.from_mapping(agk.parse_rules_text(table))
        said = ""
    except agk.ConfigError as exc:
        said = str(exc)
    expect(f"refused, naming {needle}", needle in said, said)

print()
print("FAILURES:", failures if failures else "none")
raise SystemExit(1 if failures else 0)
