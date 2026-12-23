"""Mesh health, posed sizes and [severity] (23 Dec 2026).

Every fault here is built from one good sphere by breaking one thing, so a rule
that stays silent, or speaks about something else, shows. In December 2026 the
gate passed 21 of 22 such models without a word.
"""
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
import trimesh  # noqa: E402

import asset_gatekeeper as agk  # noqa: E402

WORK = Path("scratch") / "mesh_health"
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True)
failures = []


def expect(label, condition, detail=""):
    print(("  ok   " if condition else "  FAIL ") + label + (f"  [{detail}]" if detail != "" and not condition else ""))
    if not condition:
        failures.append(label)


def write_glb(name, points, faces=None, uv=None, normals=None, joints=None, weights=None,
              textured=False, bone=None, mode=4, sparse=None):
    """One mesh as a .glb, with exactly the arrays given."""
    blob, views, accessors = b"", [], []

    def add(array, component, kind, bounds=False):
        nonlocal blob
        array = np.asarray(array)
        blob += b"\0" * (-len(blob) % 4)
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": array.nbytes})
        blob += array.tobytes()
        entry = {"bufferView": len(views) - 1, "componentType": component,
                 "count": len(array), "type": kind}
        if bounds:
            clean = np.nan_to_num(array)
            entry["min"], entry["max"] = clean.min(0).tolist(), clean.max(0).tolist()
        accessors.append(entry)
        return len(accessors) - 1

    points = np.asarray(points, np.float32)
    attributes = {"POSITION": add(points, 5126, "VEC3", True)}
    if sparse is not None:                      # {vertex index: position}
        where = np.asarray(sorted(sparse), np.uint16)
        values = np.asarray([sparse[index] for index in sorted(sparse)], np.float32)
        base = accessors[attributes["POSITION"]]
        first, second = add(where, 5123, "SCALAR"), add(values, 5126, "VEC3")
        base["sparse"] = {"count": len(where),
                          "indices": {"bufferView": accessors[first]["bufferView"], "componentType": 5123},
                          "values": {"bufferView": accessors[second]["bufferView"]}}
    if normals is not None:
        attributes["NORMAL"] = add(np.asarray(normals, np.float32), 5126, "VEC3")
    if uv is not None:
        attributes["TEXCOORD_0"] = add(np.asarray(uv, np.float32), 5126, "VEC2")
    if joints is not None:
        attributes["JOINTS_0"] = add(np.asarray(joints, np.uint16), 5123, "VEC4")
        attributes["WEIGHTS_0"] = add(np.asarray(weights, np.float32), 5126, "VEC4")
    primitive = {"attributes": attributes, "material": 0, "mode": mode}
    if faces is not None:
        primitive["indices"] = add(np.asarray(faces, np.uint32).ravel(), 5125, "SCALAR")
    material = {"name": "Skin"}
    document = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
                "nodes": [{"mesh": 0, "name": "Ball"}], "meshes": [{"primitives": [primitive]}],
                "materials": [material]}
    if textured:
        material["pbrMetallicRoughness"] = {"baseColorTexture": {"index": 0}}
        document["textures"] = [{"source": 0}]
        document["images"] = [{"uri": "data:image/png;base64,"
                               "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="}]
    if joints is not None:
        node = {"name": "Root"}
        if bone is not None:
            node["matrix"] = np.asarray(bone, float).T.ravel().tolist()
        document["nodes"].append(node)
        document["scenes"][0]["nodes"].append(1)
        document["nodes"][0]["skin"] = 0
        inverse = add(np.eye(4, dtype=np.float32).ravel()[None], 5126, "MAT4")
        document["skins"] = [{"joints": [1], "inverseBindMatrices": inverse}]
    blob += b"\0" * (-len(blob) % 4)
    document.update(accessors=accessors, bufferViews=views, buffers=[{"byteLength": len(blob)}])
    text = json.dumps(document).encode()
    text += b" " * (-len(text) % 4)
    path = WORK / f"SM_{name}.glb"
    path.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(text) + len(blob))
                     + struct.pack("<II", len(text), 0x4E4F534A) + text
                     + struct.pack("<II", len(blob), 0x004E4942) + blob)
    return path


_ball = trimesh.creation.icosphere(3)
P, F = np.array(_ball.vertices), np.array(_ball.faces)
N = P / np.linalg.norm(P, axis=1)[:, None]
UV = np.c_[np.arctan2(P[:, 1], P[:, 0]) / 6.2832 + .5, P[:, 2] / 2.2 + .5]
JOINTS, WEIGHTS = np.zeros((len(P), 4)), np.zeros((len(P), 4))
WEIGHTS[:, 0] = 1


def rules_of(verdict):
    return ({getattr(item, "rule", "") for item in verdict.problems},
            {getattr(item, "rule", "") for item in verdict.warnings})


def changed(array, where, value):
    copy = np.array(array, float)
    copy[where] = value
    return copy


print("1. one fault, one finding")
flipped = F.copy()
flipped[:400] = flipped[:400, ::-1]
split = P[F].reshape(-1, 3)
good = dict(faces=F, uv=UV, normals=N)
CASES = (
    # name, what is written, the rule that must speak, does it fail
    ("ok", dict(points=P, **good), None, False),
    ("skinned_ok", dict(points=P, joints=JOINTS, weights=WEIGHTS, **good), None, False),
    ("nan_vertex", dict(points=changed(P, 5, np.nan), **good), "broken_vertices", True),
    ("no_weights", dict(points=P, joints=JOINTS, weights=changed(WEIGHTS, slice(0, 50), 0), **good),
     "unweighted", True),
    ("half_weights", dict(points=P, joints=JOINTS, weights=WEIGHTS * .5, **good), "skin_weights", False),
    ("some_flipped", dict(points=P, **dict(good, faces=flipped)), "flipped_faces", False),
    ("inside_out", dict(points=P, **dict(good, faces=F[:, ::-1])), "flipped_faces", False),
    ("normals_inverted", dict(points=P, **dict(good, normals=-N)), "normals", False),
    ("normals_zero", dict(points=P, **dict(good, normals=N * 0)), "normals", False),
    ("no_normals", dict(points=P, faces=F, uv=UV), "normals", False),
    ("no_uvs", dict(points=P, faces=F, normals=N, textured=True), "uvs", False),
    ("uv_one_point", dict(points=P, **dict(good, uv=UV * 0)), "uvs", False),
    ("uv_far", dict(points=P, **dict(good, uv=UV * 500)), "uvs", False),
    ("same_face_twice", dict(points=P, **dict(good, faces=np.r_[F, F[:300]])), "duplicate_faces", False),
    ("flyaway", dict(points=changed(P, 5, P[5] * 1e6), **good), "stray_vertices", False),
    ("loose", dict(points=np.r_[P, P * .5, P * .4], faces=F, uv=np.r_[UV, UV, UV],
                   normals=np.r_[N, N, N]), "loose_vertices", False),
    ("all_split", dict(points=split, faces=np.arange(len(split)), uv=UV[F].reshape(-1, 2),
                       normals=N[F].reshape(-1, 3)), "split_vertices", False),
)
files = {}
for name, arrays, rule, fails in CASES:
    files[name] = write_glb(name, **arrays)
    verdict = agk.Gatekeeper(agk.Budget()).check(files[name])
    failed, noted = rules_of(verdict)
    if rule is None:
        expect(f"{name}: nothing to say", verdict.passed and not verdict.warnings,
               verdict.problems + verdict.warnings)
    elif name == "flyaway":        # its size is absurd as well, and that is said too
        expect(f"{name}: {rule} notes", rule in noted, verdict.warnings)
    else:
        expect(f"{name}: {rule} {'fails' if fails else 'notes'}, and nothing else is said",
               (failed, noted) == (({rule}, set()) if fails else (set(), {rule})),
               verdict.problems + verdict.warnings)
kept = F[:-60]
used, kept = np.unique(kept, return_inverse=True)
open_ball = write_glb("holes", P[used], kept.reshape(-1, 3), uv=UV[used], normals=N[used])
expect("holes are said only where asked for: planes, hair and cloth are open on purpose",
       not agk.Gatekeeper(agk.Budget()).check(open_ball).warnings
       and rules_of(agk.Gatekeeper(agk.Budget().with_severity(holes="warn")).check(open_ball))[1]
       == {"holes"}, agk.Gatekeeper(agk.Budget().with_severity(holes="warn")).check(open_ball).warnings)
hull = trimesh.Scene()
hull.add_geometry(trimesh.creation.box((1, 1, 1)), node_name="UCX_Crate", geom_name="UCX_Crate")
hull.export(WORK / "SM_Hull.glb")
expect("a collision hull needs no normals or UVs",
       "normals" not in rules_of(agk.Gatekeeper(agk.Budget()).check(WORK / "SM_Hull.glb"))[1],
       agk.Gatekeeper(agk.Budget()).check(WORK / "SM_Hull.glb").warnings)
strip = write_glb("strip", [(0, 0, 0), (0, 1, 0), (1, 0, 0), (1, 1, 0), (2, 0, 0), (2, 1, 0)],
                  normals=[(0, 0, -1)] * 6, uv=[(0, 0), (0, 1), (.5, 0), (.5, 1), (1, 0), (1, 1)], mode=5)
expect("a triangle strip is not taken for flipped faces: every second triangle is wound the other way",
       not agk.Gatekeeper(agk.Budget()).check(strip).warnings,
       agk.Gatekeeper(agk.Budget()).check(strip).warnings)
fixtures = ROOT / "tests" / "fixtures" / "fbx"
verdict = agk.Gatekeeper(agk.Budget()).check(fixtures / "skin4.fbx")
expect("an FBX with two vertices no bone moves fails, naming the mesh",
       any("2 skinned vertices no bone moves (50%) in 'Plane'" in line for line in verdict.problems),
       verdict.problems)

print("2. sizes: skinned models are measured where their bones put them")
grown = np.diag([3.0, 3.0, 3.0, 1.0])
size = agk.mesh_size(write_glb("posed", P, F, uv=UV, normals=N, joints=JOINTS, weights=WEIGHTS, bone=grown))
expect("a ball 2 m across under a bone scaled by 3 is 6 m", abs(max(size[0]) - 6.0) < 0.01, size)
size = agk.mesh_size(write_glb("sparse", np.zeros((4, 3)), [[0, 1, 2], [0, 2, 3]],
                               sparse={1: (5, 0, 0), 2: (5, 1, 0), 3: (0, 1, 0)}))
expect("a sparse accessor's replacements are read (they were left at zero)",
       abs(max(size[0]) - 5.0) < 0.01, size)

print("3. [severity]")


def budget_of(text):
    return agk.Budget.from_mapping(agk.parse_rules_text(text))


def refused(text):
    try:
        budget_of(text)
    except agk.ConfigError as exc:
        return str(exc)
    return ""


flip = files["some_flipped"]
expect('"fail" makes a note a failure',
       rules_of(agk.Gatekeeper(budget_of('[severity]\nflipped_faces = "fail"\n')).check(flip))[0]
       == {"flipped_faces"})
expect('"off" says nothing',
       not agk.Gatekeeper(budget_of('[severity]\nuvs = "off"\n')).check(files["uv_far"]).warnings)
heavy = budget_of('[mesh]\nmax_triangles = 100\n[severity]\ntriangles = "warn"\n')
verdict = agk.Gatekeeper(heavy).check(files["ok"])
expect('a budget can be a note too: triangles = "warn"',
       verdict.passed and rules_of(verdict)[1] == {"triangles"}, verdict.warnings)
expect("true and false read as fail and off",
       budget_of("[severity]\nnaming = true\nuvs = false\n").severity == (("naming", "fail"), ("uvs", "off")))
expect("a misspelt rule is refused with the one meant",
       "did you mean flipped_faces?" in refused('[severity]\nfliped_faces = "warn"\n'),
       refused('[severity]\nfliped_faces = "warn"\n'))
expect("a word that is not a level is refused",
       '"fail", "warn" or "off"' in refused('[severity]\nnaming = "loud"\n'),
       refused('[severity]\nnaming = "loud"\n'))
bad = WORK / "SM_Broken.glb"
bad.write_bytes(b"glTF not really")
everything_off = agk.Budget().with_severity(**dict.fromkeys(agk.RULE_SEVERITY, "off"))
expect("a file that cannot be read fails even with every rule off",
       not agk.Gatekeeper(everything_off).check(bad).passed)
expect("... and a good one then passes with nothing to say",
       agk.Gatekeeper(everything_off).check(files["nan_vertex"]).passed
       and not agk.Gatekeeper(everything_off).check(files["nan_vertex"]).warnings,
       agk.Gatekeeper(everything_off).check(files["nan_vertex"]).problems)
tags = agk.build_tag_budgets(agk.parse_rules_text('[tags.hero.severity]\nflipped_faces = "fail"\n'))
(WORK / "Hero").mkdir()
shutil.copy(flip, WORK / "Hero" / "SM_Hero.glb")
gate = agk.Gatekeeper(agk.Budget(), tag_budgets=tags)
expect("one category can be stricter than the rest",
       not gate.check(WORK / "Hero" / "SM_Hero.glb").passed and gate.check(flip).passed)
try:
    agk.build_tag_budgets(agk.parse_rules_text('[tags.hero.severity]\nuvs = "off"\n'))
    said = ""
except agk.ConfigError as exc:
    said = str(exc)
expect("... but cannot switch a rule off for itself", "cannot turn a rule" in said, said)
expect("every rule has words for the Rules page, once",
       sorted(rule for _group, rules in agk.RULE_WORDS for rule, _words in rules)
       == sorted(agk.RULE_SEVERITY))
expect("presets of machines that need power-of-two sizes still fail on them",
       [row["severity"] for row in agk.preset_summary() if row["name"] == "n64"]
       == [{"power_of_two": "fail"}])

print("4. several platforms in one run")


def targets(names, text=""):
    document = agk.parse_rules_text(text) if text else {}
    return agk.resolve_targets(document, agk.read_target_names(names))


def _refused_target(name):
    try:
        targets(name)
    except agk.ConfigError as exc:
        return str(exc)
    return ""


def _rules_file():
    path = WORK / "targets.toml"
    path.write_text('targets = ["ps5", "phone"]\n[mesh]\nmax_triangles = 9\n', encoding="utf-8")
    return path


ball = files["ok"]                       # 1,280 triangles, 1 material
heavy = write_glb("heavy", np.r_[P, P * 1.1 + 3], np.r_[F, F + len(P)], uv=np.r_[UV, UV],
                  normals=np.r_[N, N])  # 2,560 triangles
plain = agk.Budget(max_triangles=100)
verdict = agk.Gatekeeper(plain, targets=targets("ps5,nds,ps1")).check(ball)
lines = [line for line in verdict.problems if "triangles" in line]
expect("one line per rule, the tightest platform first, and the project's own number replaced",
       lines == ["Nintendo DS: 1,280 triangles exceeds the 900 budget (+380); also over on Sony PlayStation "
                 "(1,100)"], verdict.problems)
expect("... the result says which it fits", verdict.metric.endswith("fits ps5")
       and dict(verdict.stats)["targets_fit"] == 1, verdict.metric)
verdict = agk.Gatekeeper(plain, targets=targets("ps5,switch2")).check(ball)
expect("fitting them all passes", verdict.passed and verdict.metric.endswith("fits all 2"), verdict)
own = '[platforms.kiosk]\nmax_triangles = 1000\n'
verdict = agk.Gatekeeper(agk.Budget(), targets=targets(["kiosk", "pc"], own)).check(ball)
expect("a project's own [platforms.*] is a target like a preset",
       any(line.startswith("kiosk: 1,280 triangles exceeds the 1,000 budget") for line in verdict.problems),
       verdict.problems)
tagged = agk.build_tag_budgets(agk.parse_rules_text("[tags.hero]\nmax_triangles = 1200\n[tags.prop]\n"))
(WORK / "Prop").mkdir()
shutil.copy(heavy, WORK / "Prop" / "SM_Heavy.glb")
both = agk.Gatekeeper(agk.Budget(), tag_budgets=tagged, targets=targets("ps2,ps5"))
expect("a category's own number still counts beside the platforms'",
       any("exceeds the 1,200 budget" in line for line in both.check(WORK / "Hero" / "SM_Hero.glb").problems),
       both.check(WORK / "Hero" / "SM_Hero.glb").problems)
expect("a mesh in a prop category gets the platform's prop number (PS2: 1,800, not 5,000)",
       any("exceeds the 1,800 budget" in line for line in both.check(WORK / "Prop" / "SM_Heavy.glb").problems)
       and both.check(heavy).passed, both.check(WORK / "Prop" / "SM_Heavy.glb").problems)
verdict = agk.Gatekeeper(agk.Budget().with_severity(triangles="warn"), targets=targets("nds,ps5")).check(ball)
expect('[severity] triangles = "warn" makes it a note on every platform',
       verdict.passed and any("Nintendo DS: 1,280" in line for line in verdict.warnings), verdict)
expect("a misspelt platform is refused with the one meant",
       "did you mean switch2?" in _refused_target("swich2"), _refused_target("swich2"))
picture = WORK / "beside"
picture.mkdir()
(picture / "big.bin").write_bytes(b"\0" * 700_000)
(picture / "web.gltf").write_text(json.dumps({
    "asset": {"version": "2.0"}, "buffers": [{"uri": "big.bin", "byteLength": 700_000}],
    "bufferViews": [{"buffer": 0, "byteLength": 36}],
    "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                   "min": [0, 0, 0], "max": [0, 0, 0]}],
    "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}], "nodes": [{"mesh": 0}],
    "scenes": [{"nodes": [0]}], "scene": 0}), encoding="utf-8")
verdict = agk.Gatekeeper(agk.Budget(), targets=targets("web,web-ad")).check(picture / "web.gltf")
said = [line for line in verdict.problems if "to download" in line]
expect("the download counts the files beside the model: 0.7 MB fits a page, not a banner",
       len(said) == 1 and "Web (banner" in said[0] and "exceeds the 0.5 MB budget" in said[0]
       and "the 1 file it uses" in said[0], verdict.problems)
expect("the rules file's targets are read, and --platform or --preset asks for that one only",
       [t.name for t in agk.targets_for(WORK, agk.build_parser().parse_args([str(WORK), "--rules",
                                        str(_rules_file())]))] == ["ps5", "phone"]
       and agk.targets_for(WORK, agk.build_parser().parse_args(
           [str(WORK), "--rules", str(_rules_file()), "--preset", "pc"])) == ())

print()
print("FAILURES:", failures if failures else "none")
raise SystemExit(1 if failures else 0)
