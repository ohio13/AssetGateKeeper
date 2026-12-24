#!/usr/bin/env python3
"""Rebuilding faces, hands, ears and joints (engine/retopo.py), on a person modelled
here (tests/modelled_figure.py): nothing is downloaded and nobody's work is used."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "engine"), str(ROOT / "tests")]
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

failures: list[str] = []


def expect(label: str, condition: bool, detail: object = "") -> None:
    print(("  ok   " if condition else "  FAIL ") + label
          + (f"  [{str(detail)[:400]}]" if not condition and detail != "" else ""), flush=True)
    if not condition:
        failures.append(label)


def finish() -> None:
    print("FAILURES:", failures if failures else "none")
    raise SystemExit(1 if failures else 0)


try:
    import fast_simplification as simplify
    import numpy as np
    import xatlas  # noqa: F401 - the bake needs it
    from scipy.spatial import cKDTree
except Exception as exc:                # missing, or broken on this Python (3.9)
    print(f"  skip rebuilding: the bake libraries are not here ({exc.__class__.__name__}: {exc})")
    finish()

import modelled_figure  # noqa: E402
import polypaint  # noqa: E402
import retopo  # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="agk_retopo_"))


def uses(faces):
    """(edges of one triangle, edges of three or more)"""
    pairs = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    count = np.unique(pairs, axis=0, return_counts=True)[1]
    return int((count == 1).sum()), int((count > 2).sum())


def volume(points, faces):
    a, b, c = (points[faces[:, k]] for k in range(3))
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6)


def spread(points, faces, count, seed=0, whose=False):
    """Points spread evenly over a surface (``whose``: and their triangles)."""
    chance = np.random.RandomState(seed)
    a, b, c = (points[faces[:, k]] for k in range(3))
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    pick = chance.choice(len(faces), count, p=area / area.sum())
    u, v = np.sqrt(chance.rand(count))[:, None], chance.rand(count)[:, None]
    out = a[pick] * (1 - u) + b[pick] * u * (1 - v) + c[pick] * u * v
    return (out, pick) if whose else out


def off(source, low):
    """How far the source's surface is from the low mesh, in millimetres: (mean, worst 1%)"""
    at = spread(*source, 40000, 1)
    points, faces = np.asarray(low[0], float), np.asarray(low[1])
    spots, whose = spread(points, faces, 100000, whose=True)
    near = whose[cKDTree(spots).query(at, k=12)[1]]
    a, b, c = (points[faces[near][..., k]] for k in range(3))
    v, w = polypaint._closest_on_triangles(a - at[:, None], b - a, c - a)
    far = np.linalg.norm(a + v[..., None] * (b - a) + w[..., None] * (c - a) - at[:, None], axis=2)
    far = np.nanmin(far, axis=1) * 1000
    return float(far.mean()), float(np.percentile(far, 99))


def parts_of(points, faces, triangles):
    return retopo.Parts(simplify, polypaint._reduce, polypaint._reduce_weighted,
                        polypaint._complexity, polypaint._closest_on_triangles,
                        points, faces, triangles)


try:
    print("the face's layout")
    for _, kind, splits in retopo.FACES:
        layout = retopo._layout(kind, splits)
        points, faces = layout["points"], layout["faces"]
        area = retopo._double_area(*(points[faces[:, k]] for k in range(3)))
        edges = {tuple(e) for e in retopo._edges(faces).tolist()}
        loops = [layout["rim"], *layout["lids"], *layout["sockets"]]
        ring = all(tuple(sorted((int(a), int(b)))) in edges
                   for loop in loops for a, b in zip(loop, np.roll(loop, -1)))
        mirrored = cKDTree(points).query(points * [-1, 1])[0].max()
        expect(f"{len(faces):,} triangles: none folded over, the loops round the eyes are edges, "
               "the right half is the left's mirror image",
               area.min() > 0 and ring and mirrored < 1e-9
               and uses(faces) == (len(layout["rim"]), 0),
               (area.min(), ring, mirrored, uses(faces), len(layout["rim"])))

    print("a dense sculpt with splinters")
    started = time.time()
    body, triangles = modelled_figure.figure()
    print(f"  (a person of {len(triangles):,} triangles modelled in {time.time() - started:.0f} s)")
    expect("the figure is one closed surface", uses(triangles) == (0, 0), uses(triangles))
    plain = polypaint._reduce(simplify, body, triangles, 3000)
    mean, worst = off((body, triangles), plain)
    # In one go at the library's own pace it stopped at 39,798 with its fingers gone.
    expect("the even reduction reaches 3,000 and keeps the shape (24 Dec 2026)",
           2900 <= len(plain[1]) <= 3000 and mean < 1.6 and worst < 5,
           (len(plain[1]), mean, worst))

    print("the person at 3,000 triangles")
    parts = parts_of(body, triangles, 3000)
    expect("ten fingers and the face are found",
           [len(hand) for hand in parts.hands] == [5, 5]
           and parts.face is not None,
           ([len(hand) for hand in parts.hands], parts.face))
    made = parts.reduce(3000)
    expect("... and all rebuilt", made is not None and made[2]["fingers"] == 10
           and made[2]["face"] > 0, made and made[2] or parts.why)
    points, faces, what = made
    expect("the budget holds to the triangle", 2990 <= len(faces) <= 3000, len(faces))
    expect("the parts meet the rest: no open edge, none of three triangles", uses(faces) == (0, 0),
           uses(faces))
    expect("... and every point is used once", len(np.unique(points, axis=0)) == len(points)
           == len(np.unique(faces)))
    expect("the fronts are outside, the size is kept",
           abs(volume(points, faces) / volume(body, triangles) - 1) < 0.03,
           (volume(points, faces), volume(body, triangles)))
    expect("the fingertips reach as far as the sculpt's",
           np.allclose(points[:, 0].min(), body[:, 0].min(), atol=0.004)
           and np.allclose(points[:, 0].max(), body[:, 0].max(), atol=0.004),
           (np.ptp(points[:, 0]), np.ptp(body[:, 0])))
    mean, worst = off((body, triangles), (points, faces))
    expect("the whole stays close to the sculpt", mean < 0.8 and worst < 9, (mean, worst))
    most, retopo.FIT_MOST = retopo.FIT_MOST, 0
    loose = parts.reduce(3000)
    retopo.FIT_MOST = most
    before = off((body, triangles), loose[:2])
    expect("... closer for the rest having been fitted to it", mean < 0.9 * before[0],
           (mean, before[0]))
    expect("... with the triangles as they were and none turned over",
           np.array_equal(loose[1], faces)
           and (retopo._normals(points, faces) * retopo._normals(loose[0], faces)).sum(axis=1).min() > 0)
    # 24 Dec 2026: for a day the front of a bare foot was one form round all five toes.
    toes = [len(retopo._sections(points, faces, np.flatnonzero(
        (points[faces][:, :, 0] * side > 0).all(axis=1) & (points[faces][:, :, 1] < .1).all(axis=1)),
        np.array([side * .14, .015, .135]), np.array([0.0, 0.0, 1.0]))) for side in (-1, 1)]
    expect("bare feet keep their toes apart", min(toes) >= 3, toes)
    face = parts.face
    eyes = face.centre[1] + 0.45 * face.apart
    expect("the eyes are found where they were modelled (62 mm apart, 1.69 m up)",
           abs(face.apart - .062) < .005 and abs(eyes - 1.69) < .008, (face.apart, eyes))
    mouth = {name: face.target[retopo.FACE_POINTS.index(name), 1] for name in ("lip_up", "mouth", "lip_low")}
    expect("... and the mouth between the lips, at 1.616 m",
           mouth["lip_up"] > mouth["mouth"] > mouth["lip_low"] and abs(mouth["mouth"] - 1.6155) < .008, mouth)
    at = retopo._average_face()[0]
    expect("the average face has its features in order, brow to chin",
           [name for name in sorted(at, key=lambda name: -at[name][1]) if name in retopo.FACE_MIDDLE]
           == ["forehead", "nasion", "nose_tip", "nose_base", "lip_up", "mouth", "lip_low", "chin", "jawtip"])
    front = points[(np.abs(points[:, 0]) < .045) & (points[:, 1] > 1.6) & (points[:, 1] < 1.74)
                   & (points[:, 2] > .05)]
    halves = cKDTree(front).query(front * [-1, 1, 1])[0]
    expect("the two halves of the face match", float(np.percentile(halves, 90)) < .003,
           np.percentile(halves, [50, 90, 100]))

    print("ears and joints")
    listed = [(name, round(float(x), 3)) for limb in parts.limbs for name, x, _ in limb.joints()]
    expect("both arms and both legs are traced, with an elbow or a knee each",
           sorted(name for name, _ in listed if name in ("elbow", "knee")) == ["elbow"] * 2 + ["knee"] * 2,
           listed)
    expect("... at the same place left and right",
           all(abs(a - b) < .025 for name in ("elbow", "knee")
               for a, b in [[x for kind, x in listed if kind == name]]), listed)
    arms = [limb for limb in parts.limbs if limb.arm]
    whole = [limb.joints()[0][1] for limb in arms]
    kept = arms[0].places, arms[0].top
    arms[0].places, arms[0].top = arms[0].places[:-5], arms[0].top - .05
    short = arms[0].joints()[0][1]
    arms[0].places, arms[0].top = kept
    expect("... also when one arm could not be traced as far as the other",
           abs(short - whole[0]) < .012, (short, whole))
    expect("at least six of the eight joints get rings", what["joints"] >= 6, what)
    limbs, parts.limbs = parts.limbs, []
    without = parts.reduce(3000)
    parts.limbs = limbs

    def bent(at, centre, way, across, size, turn):
        """The limb bent at a joint, weighted smoothly from one bone to the other."""
        t = np.clip(((at - centre) @ way / size + 1) / 2, 0, 1)
        weight = (1 - t * t * (3 - 2 * t))[:, None]
        away = at - centre
        around = (away * np.cos(turn) + np.cross(across, away) * np.sin(turn)
                  + across * (away @ across)[:, None] * (1 - np.cos(turn)))
        return at + weight * (around - away)

    def bending(mesh, joint):
        """How far (mm) a bent game mesh is off the sculpt bent the same way."""
        out = []
        for limb in limbs:
            for name, x, _ in limb.joints():
                if name != joint:
                    continue
                centre, way = limb.at(x)
                size = float(np.interp((x - limb.start) / limb.step, np.arange(len(limb.sizes)),
                                       limb.sizes)) * parts.height
                across = np.cross(way, [0.0, 0.0, 1.0 if joint == "elbow" else -1.0])
                across /= np.linalg.norm(across)
                pose = (centre, way, across, size, -np.radians(100))
                close = np.linalg.norm(body[triangles].mean(axis=1) - centre, axis=1) < 2.2 * size
                near = np.linalg.norm(mesh[0][mesh[1]].mean(axis=1) - centre, axis=1) < 5 * size
                out.append(off((bent(body, *pose), triangles[close]),
                               (bent(mesh[0], *pose), mesh[1][near]))[0])
        return float(np.mean(out))
    # A reducer leaves long triangles down a straight limb: nothing to bend at.
    for joint in ("elbow", "knee"):
        plain, ringed = bending(without, joint), bending(made, joint)
        expect(f"a bent {joint} follows the sculpt's better for its rings", ringed < 0.8 * plain,
               (ringed, plain))
    standing = off((body, triangles), without[:2])[0]
    expect("... and standing still costs next to nothing", mean < standing + 0.25, (mean, standing))
    eared = modelled_figure.head_with_ears()
    heads = parts_of(*eared, 3000)
    ears = heads.face.ears if heads.face else []
    expect("two ears are found where they were modelled", len(ears) == 2
           and all(abs(ear.middle[1] - 1.682) < .006 and abs(ear.outline.max() - .032) < .005 for ear in ears),
           [(ear.middle, ear.outline.max()) for ear in ears])
    built = heads.reduce(3000)
    expect("... and built, with the head closed round them",
           built is not None and built[2]["ears"] == 2 and uses(built[1]) == (0, 0),
           built and (built[2], uses(built[1])))
    reach = [float(np.abs(at[0][:, 0]).max()) for at in (built, eared)]
    expect("... standing as far off the head as the sculpt's", abs(reach[0] - reach[1]) < .003, reach)
    expect("with more triangles the ears are the reducer's",
           parts_of(*eared, 8000).reduce(8000)[2]["ears"] == 0)
    cap = modelled_figure.surface(lambda p: np.maximum(np.maximum(
        modelled_figure._egg(p, (0, 1.70, -.02), (.108, .115, .095)),
        -modelled_figure._egg(p, (0, 1.70, -.02), (.104, .111, .091))), p[..., 2] - .03),
        np.array([-.12, 1.57, -.13]), np.array([.12, 1.83, .05]), .0015)
    hidden = parts_of(np.concatenate([eared[0], cap[0]]),
                      np.concatenate([eared[1], cap[1] + len(eared[0])]), 3000)
    expect("ears under hair or a hood are left alone", hidden.face is None or hidden.face.ears == [],
           hidden.face and len(hidden.face.ears))

    print("other sizes and models")
    for budget in (1600, 6000, 12000, 25000):
        again = parts_of(body, triangles, budget).reduce(budget)
        expect(f"{budget:,} triangles: within budget and closed",
               again is not None and 0.98 * budget <= len(again[1]) <= budget
               and uses(again[1]) == (0, 0) and again[2]["fingers"] == 10,
               again and (len(again[1]), uses(again[1]), again[2]))
    light = polypaint._reduce(simplify, body, triangles, 9000)
    again = parts_of(*light, 3000).reduce(3000)
    expect("a game model of 9,000 triangles is rebuilt too",
           again is not None and again[2]["fingers"] >= 8 and uses(again[1]) == (0, 0),
           again and (again[2], uses(again[1])))
    side = body[:, [2, 1, 0]] * [1, 1, -1]
    turned = parts_of(side, triangles, 3000)
    expect("a person looking to the side has a face as well",
           turned.face is not None and abs(abs(np.degrees(turned.face.yaw)) - 90) < 14,
           turned.face and np.degrees(turned.face.yaw))
    for speaking in (False, True):
        bust = modelled_figure.head(speaking=speaking)
        parts = parts_of(*bust, 3000)
        made = parts.reduce(3000)
        what = "an open mouth keeps its opening" if speaking else "a head by itself, its mouth closed"
        mouth = retopo._layout(2, 0)["mouth"]
        plan = retopo._bend(retopo._average_face()[1], parts.face.target,
                            retopo._layout(2, 0)["points"]) if parts.face else None
        expect(f"{what}, and the mesh is closed",
               made is not None and made[2]["face"] > 0 and uses(made[1]) == (0, 0)
               and (parts.face._parted(plan, mouth) is not None) == speaking,
               (parts.why, made and (made[2], uses(made[1]))))
    print("eyes")
    points, faces, skin = modelled_figure.head_with_eyeballs()

    def eyes_seen(points, faces, ball):
        """(texels of each eyeball seen from the front, holes in it, its outline)"""
        view = retopo._View(points, faces)
        out = []
        for side in (-1, 1):
            seen = view.seen(0.0, (side * .031, 1.69), .0001, 400, 260)
            mine = (seen >= 0) & ball[seen]
            low, high = np.where(mine.any(axis=0), mine.argmax(axis=0), 260), 260 - mine[::-1].argmax(axis=0)
            rows = np.arange(260)[:, None]
            out.append((int(mine.sum()), int((~mine & (rows > low) & (rows < high - 1) & mine.any(axis=0)).sum()),
                        mine if side > 0 else mine[:, ::-1]))
        return out
    was = eyes_seen(points, faces, np.arange(len(faces)) >= skin)
    for budget in (2000, 3000, 6000, 12000):
        made = parts_of(points, faces, budget).reduce(budget)
        label = retopo._labels(len(made[0]), made[1])[made[1][:, 0]]
        size = np.bincount(label)
        now = eyes_seen(made[0], made[1], label != size.argmax())
        # 24 Dec 2026: one lid was pulled up to a point, skin poked through the
        # other ball, and each ball was 22 triangles of its own.
        expect(f"{budget:,} triangles: two round eyeballs of the same make",
               made[2]["eyes"] == 2 and len(size[size > 0]) == 3
               and np.sort(size)[-2] == np.sort(size)[-3], (made[2], size))
        expect("... nothing pokes through them, and as much of them shows as on the sculpt",
               all(eye[1] <= 0.004 * eye[0] for eye in now)
               and all(0.75 < eye[0] / old[0] < 1.25 for eye, old in zip(now, was)),
               ([eye[:2] for eye in now], [eye[:2] for eye in was]))
        normal = np.cross(made[0][made[1][:, 1]] - made[0][made[1][:, 0]],
                          made[0][made[1][:, 2]] - made[0][made[1][:, 0]])
        seen = retopo._View(made[0], made[1]).seen(0.0, (0.0, 1.69), .0001, 1100, 300)
        expect("... and there is no gap beside them to look into the head",
               not (normal[seen[seen >= 0]][:, 2] < 0).any(), int((normal[seen[seen >= 0]][:, 2] < 0).sum()))
        alike = (now[0][2] & now[1][2]).sum() / (now[0][2] | now[1][2]).sum()
        expect("... and the two eyes have the same shape", alike > 0.93, alike)
    # The same head without its eyeballs, looked at again.
    face = parts_of(points, faces, 3000).face
    by_ball, face.balls = face.openings, [None, None]
    label = retopo._labels(len(face.skin.positions), face.skin.faces)
    face.openings = face._openings(face.skin, label, int(label[face.skin.faces[0, 0]]))
    same = [None not in (a, b) and abs(abs(a[1] - a[0]) - abs(b[1] - b[0])) < .006
            for a, b in zip(by_ball, face.openings)]
    laid = face.lay(2, 0)
    expect("empty sockets: the lids are found where they were with the eyeballs in",
           all(same), (by_ball, face.openings))
    expect("... and the sockets are closed at the back",
           laid is not None and uses(laid[1]) == (len(laid[2]), 0), laid and (uses(laid[1]), len(laid[2])))
    expect("eyes that are one surface with the lids are not cut open",
           parts_of(*modelled_figure.head(), 3000).face.balls == [None, None])
    blank = modelled_figure.figure(cell=.005, face=False)
    parts = parts_of(*blank, 3000)
    expect("a blank head is not given a face", parts.face is None, parts.face and parts.face.sure)
    expect("... its hands are still rebuilt", (parts.reduce(3000) or (0, 0, {}))[2].get("fingers", 0) >= 8,
           parts.why)
    grid = np.stack(np.meshgrid(np.arange(60), np.arange(120), indexing="ij"), -1).reshape(-1, 2)
    a, b = np.pi * grid[:, 0] / 59, 2 * np.pi * grid[:, 1] / 120
    ball = np.c_[np.sin(a) * np.cos(b), np.cos(a), np.sin(a) * np.sin(b)]
    rows = np.arange(59 * 120)
    after = rows - rows % 120 + (rows + 1) % 120
    ball_faces = np.r_[np.c_[rows, after, rows + 120], np.c_[after, after + 120, rows + 120]]
    ball, ball_faces = polypaint._weld(ball, ball_faces)[:2]
    ball_faces = retopo.tidy(ball_faces)
    parts = parts_of(ball, ball_faces, 2000)
    expect("a ball has no parts, and says so",
           not parts and parts.reduce(2000) is None and "no face" in parts.why, parts.why)
    parts = parts_of(*light, 3000)
    expect("too small, too large and hardly less are left to the reducer",
           parts.reduce(1400) is None and "1,500" in parts.why and parts.reduce(5000) is None
           and "already" in parts.why and parts.reduce(70000) is None, parts.why)

    print("through the bake")
    points, faces = polypaint._reduce(simplify, body, triangles, 60000)
    skin = np.where(points[:, 1:2] > 1.5, [[.8, .6, .5]], [[.2, .3, .6]])
    source = WORK / "SM_Person_HP.obj"
    with open(source, "w", encoding="utf-8") as out:
        np.savetxt(out, np.c_[points, skin], fmt="v %.6f %.6f %.6f %.4f %.4f %.4f")
        np.savetxt(out, faces + 1, fmt="f %d %d %d")
    result = polypaint.bake(source, WORK / "new", triangles=3000, texture=256)
    expect("the bake rebuilds by itself and says what",
           result["rebuilt"].get("fingers") == 10 and "10 fingers" in result["note"]
           and result["triangles"] <= 3000,
           (result["rebuilt"], result["note"]))
    result = polypaint.bake(source, WORK / "old", triangles=3000, texture=256, rebuild=False)
    expect("... and not when told not to", result["rebuilt"] == {} and "rebuilt" not in result["note"],
           result["note"])
    turned = WORK / "SM_Turned_HP.obj"
    with open(turned, "w", encoding="utf-8") as out:
        np.savetxt(out, np.c_[points, skin], fmt="v %.6f %.6f %.6f %.4f %.4f %.4f")
        np.savetxt(out, faces[:, ::-1] + 1, fmt="f %d %d %d")
    result = polypaint.bake(turned, WORK / "turned", triangles=3000, texture=256)
    import trimesh
    mesh = trimesh.load(result["mesh"], force="mesh")
    expect("a sculpt that is inside out comes out the right way, and is rebuilt as well",
           "inside out" in result["note"] and result["rebuilt"].get("fingers") == 10
           and volume(np.asarray(mesh.vertices), np.asarray(mesh.faces)) > 0, result["note"])
    expect("the setting is on unless switched off",
           polypaint.resolve_settings("")["rebuild"] is True
           and polypaint.resolve_settings("", rebuild=False)["rebuild"] is False)
    done = subprocess.run([sys.executable, str(ROOT / "asset_gatekeeper.py"), str(source), "--bake",
                           "--bake-triangles", "3000", "--bake-texture", "256", "--bake-no-rebuild",
                           "--no-color"], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=600)
    expect("--bake-no-rebuild on the command line",
           (WORK / "SM_Person_LP.glb").is_file() and "rebuilt" not in done.stdout + done.stderr,
           (done.stdout + done.stderr)[-400:])
finally:
    shutil.rmtree(WORK, ignore_errors=True)
finish()
