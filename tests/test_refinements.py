"""Regression tests for what checking 2,000 real files with default settings found
(23 Dec 2026): false alarms, a network path followed on a model's say-so, work done
twice, and a long run that never said what to fix first.

Each check builds the smallest file that shows the problem.

Run: python tests/test_refinements.py
"""
from __future__ import annotations

import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import asset_gatekeeper as agk  # noqa: E402
from agk_gate import cli, common, materials, readers, report, texture_checks  # noqa: E402

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
failures = []


def expect(label, condition, detail=""):
    print(("  ok   " if condition else "  FAIL ") + label
          + (f"  [{str(detail)[:500]}]" if detail and not condition else ""))
    if not condition:
        failures.append(label)


WORK = Path(tempfile.mkdtemp(prefix="agk_refine_"))


def fresh(name: str) -> Path:
    folder = WORK / name
    folder.mkdir()
    return folder


def run_gate(folder, *extra):
    return subprocess.run([sys.executable, str(ROOT / "asset_gatekeeper.py"), str(folder), "--once",
                           "--no-color", "--no-cache", *extra], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def grid(count: int):
    """A flat grid of count x count quads: points, UVs (0-1), triangles."""
    steps = np.linspace(0, 1, count + 1)
    x, y = np.meshgrid(steps, steps)
    points = np.stack([x.ravel(), np.zeros(x.size), -y.ravel()], axis=1)
    uv = np.stack([x.ravel(), y.ravel()], axis=1)
    faces = []
    for row in range(count):
        for column in range(count):
            a = row * (count + 1) + column
            faces += [(a, a + 1, a + count + 2), (a, a + count + 2, a + count + 1)]
    return points, uv, np.asarray(faces)


def write_gltf(path: Path, points, uv, faces, material=None, images=(), quantised=False,
               buffer_uri: str = "", scale=1.0) -> Path:
    """A one-mesh glTF; ``quantised`` stores UVs as 0-4095 and positions as shorts."""
    blob, views, accessors = b"", [], []

    def add(array, component, kind, normalised=False):
        nonlocal blob
        blob += b"\0" * (-len(blob) % 4)
        data = np.ascontiguousarray(array).tobytes()
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(data)})
        blob += data
        entry = {"bufferView": len(views) - 1, "componentType": component, "count": len(array), "type": kind}
        if normalised:
            entry["normalized"] = True
        accessors.append(entry)
        return len(accessors) - 1

    node = {"mesh": 0}
    if quantised:
        stored = np.zeros((len(points), 4), np.int16)
        stored[:, :3] = np.round(points * 32767)
        attributes = {"POSITION": add(stored[:, :4], 5122, "VEC4", True),
                      "TEXCOORD_0": add(np.round(uv * 4095).astype(np.uint16), 5123, "VEC2")}
        accessors[0]["type"] = "VEC3"
        views[0]["byteStride"] = 8
    else:
        attributes = {"POSITION": add((points * scale).astype(np.float32), 5126, "VEC3"),
                      "TEXCOORD_0": add(uv.astype(np.float32), 5126, "VEC2")}
    normal = np.tile(np.array([[0, 1, 0]], np.float32), (len(points), 1))
    attributes["NORMAL"] = add(normal, 5126, "VEC3")
    indices = add(faces.astype(np.uint32).reshape(-1), 5125, "SCALAR")
    document = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [node],
                "meshes": [{"name": "Grid", "primitives": [{"attributes": attributes, "indices": indices,
                                                           "material": 0}]}],
                "materials": [material or {"name": "Mat"}],
                "images": [{"uri": name} for name in images],
                "textures": [{"source": index} for index in range(len(images))],
                "bufferViews": views, "accessors": accessors,
                "buffers": [{"uri": buffer_uri or path.stem + ".bin", "byteLength": len(blob)}]}
    target = path.parent / (buffer_uri or path.stem + ".bin")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(blob)
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def textured(index=0, transform=None, **extra):
    info = {"index": index}
    if transform:
        info["extensions"] = {"KHR_texture_transform": transform}
    return {"name": "Mat", "pbrMetallicRoughness": {"baseColorTexture": info, **extra}}


OBJ = "v 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 0 1\nusemtl rock\nf 1/1 2/2 3/3\n"

try:
    print("1. File names with spaces in them (Blender writes them unquoted)")
    folder = fresh("spaces")
    (folder / "my rock.obj").write_text("mtllib my rock.mtl\n" + OBJ, encoding="utf-8")
    (folder / "my rock.mtl").write_text("newmtl rock\nmap_Kd -s 1 1 1 my rock_BaseColor.png\n"
                                        "map_Bump -bm 0.5 my rock_Normal.png\n", encoding="utf-8")
    for name in ("my rock_BaseColor.png", "my rock_Normal.png"):
        Image.new("RGB", (64, 64), (128, 128, 255)).save(folder / name)
    expect("nothing is missing", agk.missing_references(folder / "my rock.obj") == [],
           agk.missing_references(folder / "my rock.obj"))
    slots = materials.materials_of(folder / "my rock.obj")[0].slots
    expect("... and the material finds its texture", slots["base_colour"].label == "my rock_BaseColor.png", slots)
    (folder / "my rock_Normal.png").unlink()
    expect("a texture that is missing is named whole",
           [written for written, _ in agk.missing_references(folder / "my rock.obj")] == ["my rock_Normal.png"])
    (folder / "two.obj").write_text("mtllib a.mtl b.mtl\n" + OBJ, encoding="utf-8")
    expect("two libraries on one line are still two",
           [written for written, _ in agk.missing_references(folder / "two.obj")] == ["a.mtl", "b.mtl"])
    for line, name in (("wood.png", "wood.png"), ("-o 1 2 wood fine.png", "wood fine.png"),
                       ("-s 1 1 1 -bm 0.5 2 planks.png", "2 planks.png"), ("-clamp on a b.png", "a b.png"),
                       ("-odd.png", "-odd.png"), ('"c d.png"', "c d.png"), ("-bm 0.5", "")):
        expect(f"map line '{line}' names '{name}'", common.mtl_file_name(line) == name, common.mtl_file_name(line))

    print("2. A model cannot send the gate to another computer")
    for written, host in ((r"\\evil\share\a.png", "evil"), ("//evil/share/a.png", "evil"),
                          (r"\\?\UNC\Evil\share\a.png", "evil"), (r"\\?\C:\art\a.png", ""),
                          (r"C:\art\a.png", ""), ("../a.png", ""), ("textures/a.png", ""), ("", "")):
        expect(f"{written!r} is on {host or 'this computer'}", common.network_host(written) == host)
    folder = fresh("network")
    remote = r"\\files.example\art\wood_BaseColor.png"
    (folder / "SM_Net.obj").write_text("mtllib SM_Net.mtl\n" + OBJ, encoding="utf-8")
    (folder / "SM_Net.mtl").write_text(f"newmtl rock\nmap_Kd {remote}\n", encoding="utf-8")
    points, uv, faces = grid(4)
    write_gltf(folder / "SM_NetG.gltf", points, uv, faces, textured(), ("//files.example/art/wood.png",))
    asked = []
    real_stat, real_open = os.stat, open

    def watch(path, *args, **kwargs):
        if "files.example" in str(path):
            asked.append(str(path))
        return real_stat(path, *args, **kwargs)

    def watch_open(path, *args, **kwargs):
        if "files.example" in str(path):
            asked.append(str(path))
        return real_open(path, *args, **kwargs)

    sys.path.insert(0, str(ROOT / "server"))
    import art_workstation_server as server
    with patch("os.stat", watch), patch("builtins.open", watch_open):
        gate = agk.Gatekeeper(agk.Budget(), root=folder)
        verdicts = {name: gate.check(folder / name) for name in ("SM_Net.obj", "SM_NetG.gltf")}
        cli.dependency_paths(folder / "SM_Net.obj")
        agk.download_bytes(folder / "SM_NetG.gltf")
        # The previews, the bake and the Workstation follow a model's files too.
        preview, bake = common.engine_module("fbx_preview"), common.engine_module("polypaint")
        preview._loose_image(folder, remote.replace("\\", "/"))
        preview._texture_edge(folder / "SM_A.fbx", remote.replace("\\", "/"))
        bake.bake_problem(folder / "SM_Net.obj")
        (folder / "SM_Lib.obj").write_text(f"mtllib {remote[:-4]}.mtl\n" + OBJ, encoding="utf-8")
        bake.bake_problem(folder / "SM_Lib.obj")
        bake.bake_materials(folder / "SM_Lib.obj")
        gate.check(folder / "SM_Lib.obj")
        cli.dependency_paths(folder / "SM_Lib.obj")
        server.missing_references(folder / "SM_NetG.gltf")
        server.analyse_asset(folder / "SM_NetG.gltf")
    expect("no check asks for the file", asked == [], asked)
    for name, verdict in verdicts.items():
        expect(f"{name} fails and says why", any("another computer (files.example)" in p for p in verdict.problems),
               verdict.problems)
    expect("a model on that computer still finds its own textures",
           common.beside(Path("//files.example/art/SM_A.fbx"), "//FILES.example/art/a.png")
           == Path("//FILES.example/art/a.png"))
    resolver = readers._SideFiles(str(folder / "x.obj"), outside=True)
    try:
        resolver.get(remote)
        expect("the mesh library is not sent there either", False)
    except FileNotFoundError:
        expect("the mesh library is not sent there either", True)

    print("3. Buffers shared with a folder above")
    folder = fresh("shared")
    (folder / "b").mkdir()
    path = write_gltf(folder / "b" / "SM_Shared.gltf", points, uv, faces, buffer_uri="../common/SM_Shared.bin")
    verdict = agk.Gatekeeper(agk.Budget(), root=folder).check(path)
    expect("a .bin in a neighbouring folder is read", verdict.passed
           and dict(verdict.stats)["degenerate_triangles"] == 0, verdict.problems)
    (folder / "common" / "SM_Shared.bin").write_bytes(b"\0" * 40)
    verdict = agk.Gatekeeper(agk.Budget(), root=folder).check(path)
    expect("one that is cut short still fails, in words", not verdict.passed
           and any("runs past the end of its buffer" in p for p in verdict.problems), verdict.problems)

    print("4. Compressed (quantised) models read as what they are")
    folder = fresh("quantised")
    points, uv, faces = grid(8)
    Image.new("RGB", (256, 256), (120, 110, 90)).save(folder / "T_G_BaseColor.png")
    plain = write_gltf(folder / "SM_Plain.gltf", points, uv, faces, textured(), ("T_G_BaseColor.png",))
    small = write_gltf(folder / "SM_Small.gltf", points, uv, faces,
                       textured(transform={"scale": [1 / 4095, 1 / 4095]}), ("T_G_BaseColor.png",), quantised=True)
    facts = [readers.mesh_facts(path) for path in (plain, small)]
    expect("texel density is the same (256 px over 1 m)",
           all(abs(fact["texel_density"] - 256) < 1 for fact in facts), facts)
    sizes = [readers.mesh_size(path)[0] for path in (plain, small)]
    expect("... and the size is (1 m, not 32 km)", all(abs(size[0] - 1) < 0.001 for size in sizes), sizes)
    verdict = agk.Gatekeeper(agk.Budget()).check(small)
    expect("... and its UVs are not called far away", not any("UVs reach" in w for w in verdict.warnings),
           verdict.warnings)
    far = write_gltf(folder / "SM_Far.gltf", points, uv + 200, faces, textured(), ("T_G_BaseColor.png",))
    verdict = agk.Gatekeeper(agk.Budget()).check(far)
    expect("UVs that really are far away still are", any("UVs reach 201" in w for w in verdict.warnings),
           verdict.warnings)
    tiled = write_gltf(folder / "SM_Tiled.gltf", points, uv, faces, textured(transform={"scale": [4, 4]}),
                       ("T_G_BaseColor.png",))
    expect("a texture tiled 4 x 4 by its material is 4 times as dense",
           abs(readers.mesh_facts(tiled)["texel_density"] - 1024) < 2, readers.mesh_facts(tiled))
    with patch.object(readers, "load_scene", side_effect=AssertionError("loaded")):
        agk.Gatekeeper(agk.Budget()).check(plain)
        readers.mesh_facts(plain)
    expect("a glTF is read once, by the gate's own reader", True)

    print("5. A few flat triangles are a note, many are a failure")
    folder = fresh("flat")

    def with_flat(name, count):
        points, uv, faces = grid(20)                   # 800 triangles
        faces = faces.copy()
        faces[:count, 2] = faces[:count, 1]
        return write_gltf(folder / name, points, uv, faces)

    few, many = with_flat("SM_Few.gltf", 2), with_flat("SM_Many.gltf", 40)
    verdict = agk.Gatekeeper(agk.Budget()).check(few)
    expect("2 of 800 pass with a note", verdict.passed
           and any("2 degenerate triangles (no area; under 1%" in w for w in verdict.warnings), verdict)
    verdict = agk.Gatekeeper(agk.Budget()).check(many)
    expect("40 of 800 fail and say how much of the mesh that is",
           any("40 degenerate triangles (no area; 5% of the mesh)" in p for p in verdict.problems), verdict.problems)
    rules = folder / "rules.toml"
    for text, failed, noted in (('[mesh]\ndegenerate = "block"\n', True, False),
                                ('[mesh]\ndegenerate = "auto"\n', False, True),
                                ('[mesh]\nallow_degenerate = true\n', False, False),
                                ('[severity]\ndegenerate = "off"\n', False, False),
                                ('[severity]\ndegenerate = "fail"\n', False, True)):
        rules.write_text(text, encoding="utf-8")
        verdict = agk.Gatekeeper(agk.load_rules(rules)[0]).check(few)
        expect(f"{text.strip().splitlines()[-1]} on 2 of 800: {'fails' if failed else 'note' if noted else 'nothing'}",
               (any("degenerate" in p for p in verdict.problems), any("degenerate" in w for w in verdict.warnings))
               == (failed, noted), verdict)
    rules.unlink()

    print("6. A glTF's textures are judged by how it uses them, once")
    folder = fresh("masks")
    mask = np.zeros((64, 64, 3), np.uint8)
    mask[..., 1] = np.linspace(80, 220, 64).astype(np.uint8)       # red empty: nothing reads it
    Image.fromarray(mask).save(folder / "Engine_ORM.png")
    points, uv, faces = grid(4)
    material = {"name": "Mat", "pbrMetallicRoughness": {"metallicRoughnessTexture": {"index": 0}}}
    path = write_gltf(folder / "SM_Engine.gltf", points, uv, faces, material, ("Engine_ORM.png",))
    gate = agk.Gatekeeper(agk.Budget())
    said = gate.check(folder / "Engine_ORM.png").warnings + gate.check(path).warnings
    expect("an empty red is fine when no material reads occlusion from it",
           not any("occlusion" in w for w in said), said)
    material["occlusionTexture"] = {"index": 0}
    write_gltf(folder / "SM_Engine.gltf", points, uv, faces, material, ("Engine_ORM.png",))
    os.utime(path, (time.time() + 5, time.time() + 5))
    mesh, texture = gate.check(path).warnings, gate.check(folder / "Engine_ORM.png").warnings
    expect("... and black shadow when one does, said once",
           sum("almost black" in w for w in mesh) == 1 and not any("almost black" in w for w in texture),
           (mesh, texture))
    path.unlink()
    (folder / "SM_Engine.bin").unlink()
    expect("without a glTF the file's name decides, as before",
           any("almost black" in w for w in gate.check(folder / "Engine_ORM.png").warnings))
    Image.new("RGB", (64, 64), (8, 8, 9)).save(folder / "Velvet_BaseColor.png")
    velvet = textured()
    velvet["extensions"] = {"KHR_materials_sheen": {"sheenColorFactor": [0.5, 0.1, 0.1]}}
    path = write_gltf(folder / "SM_Velvet.gltf", points, uv, faces, velvet, ("Velvet_BaseColor.png",))
    expect("black velvet is lit by its sheen, not its base colour",
           not any("base colour" in w for w in gate.check(path).warnings), gate.check(path).warnings)
    path = write_gltf(folder / "SM_Black.gltf", points, uv, faces, textured(), ("Velvet_BaseColor.png",))
    expect("... and the same black on anything else is still a note",
           any("darker than coal" in w for w in gate.check(path).warnings), gate.check(path).warnings)

    cache = WORK / "cache.json"

    def cached():
        store = agk.VerdictCache(cache, folder, agk.rules_fingerprint(gate))
        found = store.lookup(folder / "Engine_ORM.png")
        verdict = found or gate.check(folder / "Engine_ORM.png")
        if found is None:
            store.store(folder / "Engine_ORM.png", verdict)
        store.save()
        return found is not None, verdict

    cached()
    again, verdict = cached()
    expect("the cache keeps which rule each note came from",
           again and [w.rule for w in verdict.warnings if "almost black" in w] == ["packed_masks"], verdict)
    material.pop("occlusionTexture")
    write_gltf(folder / "SM_Engine.gltf", points, uv, faces, material, ("Engine_ORM.png",))
    again, verdict = cached()
    expect("a model that starts using a texture is noticed by the cache",
           not again and not any("almost black" in w for w in verdict.warnings), verdict)

    print("7. Each image is decoded once")
    folder = fresh("decode")
    rows = np.linspace(0, 6 * math.pi, 256)
    slope = 0.4 * np.sin(rows)[None, :].repeat(256, 0)
    vectors = np.stack([slope, slope.T, np.ones_like(slope)], axis=-1)
    vectors /= np.linalg.norm(vectors, axis=-1, keepdims=True)
    Image.fromarray(((vectors + 1) * 127.5).astype(np.uint8)).save(folder / "T_A_Normal.png")
    shutil.copy(folder / "T_A_Normal.png", folder / "T_B_Normal.png")
    texture_checks._REMEMBERED.clear()
    with patch.object(texture_checks, "_judge_normal", wraps=texture_checks._judge_normal) as judged, \
            patch.object(Image, "open", wraps=Image.open) as opened:
        first = gate.check(folder / "T_A_Normal.png")
        count = opened.call_count
        second = gate.check(folder / "T_B_Normal.png")
    expect("a copy of a texture is not judged again", judged.call_count == 1 and first.warnings == second.warnings,
           judged.call_count)
    expect("the size check and the pixel check share one decode (the animation check reads a header)",
           count <= 2, count)
    expect("nothing is held afterwards", texture_checks._DECODED == {})

    print("8. A big folder uses several processors without being asked")
    with patch("os.cpu_count", return_value=16):
        expect("the default grows with the folder, up to 8",
               [cli.resolve_jobs(None, files) for files in (1, 59, 60, 5000)] == [1, 1, 8, 8])
        expect("--jobs still says exactly how many", [cli.resolve_jobs(n, 5000) for n in (0, 1, 12)] == [16, 1, 12])
    folder = fresh("many")
    for number in range(70):
        Image.new("RGB", (32, 32 if number % 7 else 30), (number, 90, 90)).save(folder / f"pic{number:02}.png")
    one, auto = run_gate(folder, "--jobs", "1", "--json"), run_gate(folder, "--json")

    def verdict_lines(run):                     # the other lines carry the time
        return [line for line in run.stdout.splitlines() if line.startswith("{")]

    expect("the verdicts and their order are the same", verdict_lines(one) == verdict_lines(auto)
           and len(verdict_lines(one)) == 71 and one.returncode == auto.returncode == 0, auto.stderr[-300:])
    if os.name != "nt":
        for number in range(400):
            shutil.copy(folder / "pic01.png", folder / f"more{number:03}.png")
        process = subprocess.Popen([sys.executable, str(ROOT / "asset_gatekeeper.py"), str(folder), "--once",
                                    "--jobs", "2", "--no-cache"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        process.stdout.readline()
        children = []
        for _attempt in range(100):
            table = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
            children = [int(pid) for pid, parent in (line.split() for line in table.splitlines())
                        if int(parent) == process.pid]
            if children or process.poll() is not None:
                break
            time.sleep(0.05)
        process.send_signal(signal.SIGKILL)
        process.wait()

        def alive(pid):
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
            return bool(state.strip()) and not state.strip().startswith("Z")

        deadline = time.time() + 10
        while time.time() < deadline and any(alive(pid) for pid in children):
            time.sleep(0.1)
        expect("a run that is killed takes its workers with it", children and not any(alive(pid) for pid in children), children)

    print("9. A long run ends with what it found most")
    done = run_gate(WORK / "many", "--jobs", "1")
    text = done.stdout + done.stderr
    expect("notes are counted by kind, in plain words",
           "notes: name does not follow the convention (" in text and "texture size is not a power of two (10)" in text,
           text[-600:])
    expect("... with what to do when nearly every name is noted", "--wizard sets yours" in text, text[-400:])
    few_files = run_gate(WORK / "decode")
    expect("a short run stays short", "notes: " not in few_files.stdout + few_files.stderr)
    lines = [json.loads(line) for line in verdict_lines(one)]
    expect("--json names the rule of each note and counts them",
           lines[0]["warning_rules"] == ["power_of_two", "naming"] and lines[0]["problem_rules"] == []
           and lines[-1]["summary"]["noted_by_rule"] == {"naming": 70, "power_of_two": 10}
           and lines[-1]["summary"]["failed_by_rule"] == {}, (lines[0], lines[-1]))
    expect("a .bin or .mtl is part of its model, not a skipped file",
           report.skipped_files([Path("a/SM.bin"), Path("a/SM.mtl"), Path("a/x.psb")])["unsupported"] == {".psb": 1})
    strict = replace(agk.Budget(), degenerate_mode="block")
    expect("the start of a run says which rule for flat triangles is on",
           "degenerate=over-1%" in cli.describe_budget(agk.Budget())
           and "degenerate=blocked" in cli.describe_budget(strict))

    print("10. Small things")
    expect("Microsoft's and Khronos' _roughnessMetallic is a known name",
           agk.texture_name_problem("Lantern_roughnessMetallic", agk.Budget()) == ""
           and materials.kind_of_name("Lantern_roughnessMetallic.png") == "packed")
    curves = fresh("curves") / "SM_Curve.fbx"
    text = (ROOT / "tests" / "fixtures" / "fbx" / "curve_ascii.fbx")
    shutil.copy(text, curves)
    verdict = agk.Gatekeeper(agk.Budget()).check(curves)
    expect("an FBX of curves says so, not 'corrupt export'",
           any("it holds only 2 NURBS curves" in p for p in verdict.problems), verdict.problems)

    print("11. TextureGenerator's previews (27 Dec 2026)")

    def paint(folder, name, size=(64, 64)):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", size, (120, 110, 100)).save(path)
        return path

    def material(folder, layout):
        """One material as TextureGenerator lays it out: the pictures apart ("now") or among the sets ("before")."""
        for where, name in (("high", "Wall"), ("variant_B/high", "WallB")):
            paint(folder, f"{where}/T_{name}_BaseColor.png")
            (folder / where / f"T_{name}.json").write_text('{"generator": "texgen 0.1.0"}', encoding="utf-8")
        paint(folder, "T_Wall_Macro.png")
        pictures = ["Overview_Wall.png", "Wall_3D_test.jpg", "Wall_mixed_high.jpg", "Wall_mixed_n64.jpg"]
        if layout == "now":
            pictures = ["preview/" + name for name in pictures] + [
                "preview/high/Preview_Wall_tiling3x3.png", "preview/high/Preview_Wall_sphere.png",
                "preview/variant_B/high/WallB_AntiTile_preview.jpg", "preview/weather_before_after.jpg"]
        else:
            pictures += ["high/preview/Preview_Wall_tiling3x3.png", "high/preview/Preview_Wall_cube.png",
                         "high/T_Wall_AntiTile_preview.jpg"]
        for name in pictures:
            paint(folder, name, (1536, 1536))
        return len(pictures)

    for layout in ("now", "before"):
        game = fresh(f"game_{layout}")
        (game / "rules.toml").write_text('[texture]\nmax_edge = 1024\n[naming]\npreset = ["godot"]\n', encoding="utf-8")
        count = material(game / "textures" / "Wall", layout)
        run = run_gate(game)
        expect(f"a material copied into a project ({layout}): its textures pass with no note, its pictures are counted",
               run.returncode == 0 and "3 asset(s): 3 passed" in run.stdout and "note:" not in run.stdout
               and f"{count} TextureGenerator previews" in run.stdout, run.stdout[-600:])
        for manifest in game.rglob("T_*.json"):
            manifest.unlink()
        named = run_gate(game)
        loose = 1 if layout == "now" else 0          # weather_before_after.jpg: nothing but the folder says so
        expect("... with the .json files left behind, the names and the set beside them are enough",
               f"{count - loose} TextureGenerator previews" in named.stdout, named.stdout[-600:])
    (game / "rules.toml").write_text('[texture]\nmax_edge = 1024\n[filters]\npreviews = true\n', encoding="utf-8")
    run = run_gate(game)
    expect("[filters] previews = true checks them", run.returncode == 1 and "TextureGenerator preview" not in run.stdout
           and "1536x1536 exceeds the 1024x1024" in run.stdout, run.stdout[-400:])
    (game / "rules.toml").write_text('[filters]\npreviews = "yes"\n', encoding="utf-8")
    expect("... and anything but true or false is refused", run_gate(game).returncode == 2)
    own = fresh("own")
    for name in ("Rock_BaseColor.png", "Rock_Mixed_AO.png", "preview/title.png", "Overview_Castle.png",
                 "Preview_Sword_sphere.png", "Crowd_models.png", "Overview.png"):
        paint(own, name)
    (own / "T_Notes.json").write_text('{"generator": "something else"}', encoding="utf-8")
    run = run_gate(own)
    expect("somebody's own pictures with such names are checked: no set of that name is near them",
           "7 asset(s)" in run.stdout and "preview" not in run.stdout.rsplit("asset(s)", 1)[-1], run.stdout[-600:])
    stone = np.zeros((64, 64, 3), np.uint8)
    stone[..., 1] = np.random.default_rng(3).integers(70, 255, (64, 64))
    Image.fromarray(stone).save(own / "Rock_MaskMap.png")
    expect("Unity's mask map of a stone: no metal and no detail mask, so two black channels and no note",
           texture_checks.mask_findings(own / "Rock_MaskMap.png", ("metallic", "occlusion", "detail mask")) == [])
    stone[..., 0] = stone[..., 2] = np.random.default_rng(4).integers(0, 255, (64, 64))
    Image.fromarray(stone).save(own / "Wrong_MaskMap.png")
    expect("... a detail mask copied into metallic is still said", any("copy of the detail mask" in line for line in
           texture_checks.mask_findings(own / "Wrong_MaskMap.png", ("metallic", "occlusion", "detail mask"))))
    tiling = next((WORK / "game_now").rglob("Preview_Wall_tiling3x3.png"))
    alone = run_gate(tiling, "--json")
    row = json.loads(alone.stdout.splitlines()[0])
    expect("asked for by name: a SKIPPED line with the reason, exit 0, and no summary that calls it a pass",
           alone.returncode == 0 and row["status"] == "SKIPPED" and "TextureGenerator" in row["skipped"]
           and row["problems"] == [] and "not checked:" in alone.stderr, alone.stdout)
finally:
    shutil.rmtree(WORK, ignore_errors=True)

print("FAILURES:", failures if failures else "none")
raise SystemExit(1 if failures else 0)
