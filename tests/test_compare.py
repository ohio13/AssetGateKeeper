"""What changed between two versions (23 Dec 2026): known edits, each made alone, and
the same model saved again in every way that is not a change."""
import io
import json
import shutil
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
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import trimesh  # noqa: E402
from PIL import Image  # noqa: E402

import asset_gatekeeper as agk  # noqa: E402
from agk_gate import compare as comparing  # noqa: E402

WORK = Path("scratch") / "compare"
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True)
failures = []


def expect(label, condition, detail=""):
    print(("  ok   " if condition else "  FAIL ") + label + (f"  [{detail}]" if detail != "" and not condition else ""))
    if not condition:
        failures.append(label)


ball = trimesh.creation.icosphere(4)
V, F = np.array(ball.vertices), np.array(ball.faces)
UV = V[:, :2] * .5 + .5
rng = np.random.default_rng(3)
noise = (rng.random((128, 128, 3)) * 60 + 90).astype(np.uint8)


def save(name, points=V, faces=F, uv=UV, picture=noise, colour=(255, 255, 255, 255), parts=(), suffix=".glb"):
    material = trimesh.visual.material.PBRMaterial(
        name="Paint", baseColorTexture=Image.fromarray(picture), baseColorFactor=colour, metallicFactor=0.0,
        roughnessFactor=0.8)
    mesh = trimesh.Trimesh(points, faces, process=False)
    mesh.visual = trimesh.visual.TextureVisuals(uv=uv, material=material)
    scene = trimesh.Scene()
    scene.add_geometry(mesh, geom_name="Body", node_name="Body")
    for part, place in parts:
        box = trimesh.creation.box((.4, .4, .4))
        box.apply_translation(place)
        scene.add_geometry(box, geom_name=part, node_name=part)
    path = WORK / f"{name}{suffix}"
    scene.export(path, include_normals=True)
    return path


base = save("base")


def said(path, since=base, **more):
    found = comparing.compare(since, path, **more)
    return found, [f"{item.about}: {item.text}" for item in found.changes], found.verdict


print("1. saved again is not a change")
expect("the same bytes", said(base)[2] == "identical")
order = rng.permutation(len(V))
back = np.argsort(order)
shuffled = np.roll(back[F][rng.permutation(len(F))], 1, axis=1)
expect("vertices and triangles in another order", said(save("order", V[order], shuffled, UV[order]))[2] == "same",
       said(WORK / "order.glb")[1])
expect("rounding in the last digits", said(save("round", V + rng.normal(0, 5e-7, V.shape)))[2] == "same",
       said(WORK / "round.glb")[1])
_jpeg, _png = WORK / "wall.jpg", WORK / "wall.png"
smooth = np.asarray(Image.fromarray(noise[:16, :16]).resize((256, 256), Image.BICUBIC))
Image.fromarray(smooth).save(_png)
Image.fromarray(smooth).save(_jpeg, quality=92)
expect("a picture saved as a good JPEG", said(_jpeg, _png)[2] == "same", said(_jpeg, _png)[1])

print("2. each change by name, and nothing else")
pulled = V.copy()
pulled[V[:, 2] > .9, 2] += .1
found, lines, _verdict = said(save("pulled", pulled))
expect("a part of the surface moved: how far, and how much of it",
       len(lines) == 2 and "up to 2.8" in lines[0] and "'Body' changed shape" in lines[0]
       and lines[1].startswith("size: "), lines)
expect("a change of a thousandth is still a change",
       said(save("grown", V * 1.001))[1] == ["shape: 'Body': the same triangles, moved by at most 0.03% of "
                                             "the model's size"], said(WORK / "grown.glb")[1])
expect("faces turned over", said(save("turned", V, F[:, ::-1]))[1][0]
       == "shape: the faces of 'Body' were turned the other way", said(WORK / "turned.glb")[1])
expect("UVs moved", said(save("slid", uv=UV + [.1, 0]))[1]
       == ["uvs: UVs changed on 'Body': its textures sit differently"], said(WORK / "slid.glb")[1])
box = trimesh.creation.box((1, 1, 1))
cut = box.subdivide()
for name, mesh in (("box", box), ("cut", cut)):
    trimesh.Scene(mesh).export(WORK / f"{name}.glb", include_normals=False)
found = said(WORK / "cut.glb", WORK / "box.glb")[1]
expect("more triangles on the same surface", len(found) == 2 and "triangles 12 to 48 (+300%)" in found[0]
       and "more or fewer triangles on the same surface" in found[1], found)
painted = noise.copy()
painted[:32, :, 0] = 255
found = said(save("painted", picture=painted))[1]
expect("a texture packed in the model repainted: how much of it, and its tone",
       len(found) == 1 and "the base colour of 'Paint' looks different: 25% of it" in found[0]
       and "redder" in found[0], found)
expect("a texture made smaller", any("128x128 to 64x64" in line for line in said(save(
    "small", picture=np.asarray(Image.fromarray(noise).resize((64, 64), Image.BOX))))[1]))
expect("a material's colour", said(save("tint", colour=(255, 200, 200, 255)))[1]
       == ["materials: 'Paint': its colour changed"], said(WORK / "tint.glb")[1])
two = save("two", parts=[("Hat", (0, 0, 1.2))])
expect("a part added", any("added: 'Hat'" in line for line in said(two)[1]), said(two)[1])
expect("... and one renamed is not one gone and one new",
       any("part 'Hat' is now called 'Cap'" in line for line in
           said(save("cap", parts=[("Cap", (0, 0, 1.2))]), two)[1])
       and not any("added" in line or "removed" in line for line in said(WORK / "cap.glb", two)[1]))

print("3. distances are exact")
bumpy = comparing._Shape(V * (1 + .1 * np.sin(V[:, :1] * 9)), F)
points = comparing._scatter(bumpy)[::15] + rng.normal(0, .05, (100, 3))
each = np.array([comparing._to_triangles(point[None], bumpy.points[F][None])[0] for point in points])
expect("the quick search finds what trying every triangle finds",
       np.abs(comparing._distance(points, bumpy) - each).max() < 1e-12)

print("4. what is not known is said")
scene = trimesh.Scene(ball)
scene.export(WORK / "ball.obj")
found, lines, verdict = said(WORK / "ball.obj")
expect("another format is compared by its counts, and says so",
       verdict == "changed" and any("measure differently" in text for text in found.unread), (lines, found.unread))
(WORK / "broken.glb").write_bytes(b"glTF nothing")
found, _lines, verdict = said(WORK / "broken.glb")
expect("a file that cannot be read is never 'nothing changed'",
       verdict == "changed" and any("cannot be read" in text for text in found.unread), found)

print("5. the checks: fixed and new")
loud = said(save("loud", np.r_[V, V + 3], np.r_[F, F + len(V)], np.r_[UV, UV]),
            budget=agk.Budget(max_triangles=6000))[1]
expect("a budget it now breaks", "gate: it passed the checks before and fails now" in loud
       and any(line.startswith("gate: new failure: 10,240 triangles exceeds") for line in loud), loud)
calm = said(base, WORK / "loud.glb", budget=agk.Budget(max_triangles=6000))[1]
expect("... and the other way round it is fixed", "gate: it failed the checks before and passes now" in calm
       and any(line.startswith("gate: fixed: ") for line in calm), calm)
expect("without a budget the checks are not mentioned", not any(line.startswith("gate") for line in
       said(WORK / "loud.glb")[1]))

print("6. rig and clips")
TICKS = 46_186_158_000


def rig(name, bones, seconds, reach=10):
    values = [reach * np.sin(2 * np.pi * n / 30) for n in range(31)]
    times = ",".join(str(int(n * seconds / 30 * TICKS)) for n in range(31))
    path = WORK / f"{name}.fbx"
    path.write_text("; FBX 7.4.0 project file\nFBXHeaderExtension:  {\nFBXVersion: 7400\n}\nObjects:  {\n"
                    'Geometry: 1, "Geometry::T", "Mesh" {\nVertices: *9 {\na: 0,0,0,1,0,0,0,1,0\n}\n'
                    'PolygonVertexIndex: *3 {\na: 0,1,-3\n}\n}\nModel: 2, "Model::T", "Mesh" {\n}\n'
                    + "".join(f'Model: {9 + n}, "Model::{bone}", "LimbNode" {{\n}}\n' for n, bone in enumerate(bones))
                    + 'AnimationStack: 100, "AnimStack::Walk", "" {\n}\nAnimationLayer: 101, "AnimLayer::B", "" {\n}\n'
                    'AnimationCurveNode: 102, "AnimCurveNode::R", "" {\n}\nAnimationCurve: 103, "AnimCurve::", "" {\n'
                    f'KeyTime: *31 {{\na: {times}\n}}\nKeyValueFloat: *31 {{\na: {",".join(map(str, values))}\n}}\n}}\n'
                    '}\nConnections:  {\nC: "OO",2,0\nC: "OO",1,2\nC: "OO",101,100\nC: "OO",102,101\n'
                    'C: "OP",102,9, "Lcl Rotation"\nC: "OP",103,102, "d|X"\n}\n', encoding="utf-8")
    return path


walk = rig("walk", ["Hips", "Arm"], 1.0)
expect("bones added and gone", said(rig("walk2", ["Hips", "Wing"], 1.0), walk)[1]
       == ["rig: bone removed: 'Arm'", "rig: bone added: 'Wing'"], said(WORK / "walk2.fbx", walk)[1])
expect("a clip made longer", said(rig("walk3", ["Hips", "Arm"], 1.5), walk)[1]
       == ["animation: 'Walk' 1.00 s to 1.50 s"], said(WORK / "walk3.fbx", walk)[1])
expect("a clip that moves differently in the same time", said(rig("walk4", ["Hips", "Arm"], 1.0, 25), walk)[1]
       == ["animation: 'Walk' moves differently"], said(WORK / "walk4.fbx", walk)[1])

print("7. the command line, against a file and against Git")


def run(*args, cwd=None):
    done = subprocess.run([sys.executable, str(ROOT / "asset_gatekeeper.py"), *map(str, args)], cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    return done.returncode, done.stdout, done.stderr


code, out, _err = run(WORK / "pulled.glb", "--compare-to", base)
expect("--compare-to another file", code == 0 and "'Body' changed shape" in out, out)
code, out, _err = run(WORK / "slid.glb", "--compare-to", base, "--json")
expect("... as JSON", code == 0 and json.loads(out)["verdict"] == "changed"
       and json.loads(out)["changes"][0]["about"] == "uvs", out)
if shutil.which("git") is None:
    print("  skip git is not installed")
else:
    repo = (WORK / "repo").resolve()
    (repo / "Art").mkdir(parents=True)

    def git(*args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

    git("init", "-q")
    crate = repo / "Art" / "crate.obj"
    crate.write_text("mtllib crate.mtl\nusemtl Wood\nv 0 0 0\nv 1 0 0\nv 0 1 0\nvn 0 0 1\nvt 0 0\nvt 1 0\nvt 0 1\n"
                     "f 1/1/1 2/2/1 3/3/1\n", encoding="utf-8")
    (repo / "Art" / "crate.mtl").write_text("newmtl Wood\nmap_Kd wood.png\n", encoding="utf-8")
    Image.fromarray(noise).save(repo / "Art" / "wood.png")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    code, out, _err = run(crate, "--compare-to", "HEAD")
    expect("nothing changed since the last commit", code == 0 and "byte for byte" in out, (out, _err))
    Image.fromarray(painted).save(repo / "Art" / "wood.png")
    code, out, _err = run(crate, "--compare-to", "HEAD")
    expect("only its texture changed since: the model is compared with the texture it had then",
           code == 0 and "the base colour of 'Wood' looks different" in out, (out, _err))
    code, out, err = run(crate, "--compare-to", "nosuchtag")
    expect("a revision that does not exist: exit 2 with the reason", code == 2 and "nosuchtag" in out + err, out + err)
    code, out, err = run(crate, "--compare-to", "--upload-pack=x")
    expect("... and an option in its place is not run", code == 2, (code, out, err))
panels = Image.open(io.BytesIO(comparing.picture_panels(_png, WORK / "wall.jpg")))
expect("the picture of a texture's change: before, after, difference", panels.size == (256 * 3 + 16, 256), panels.size)

print()
print("FAILURES:", failures if failures else "none")
raise SystemExit(1 if failures else 0)
