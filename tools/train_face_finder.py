#!/usr/bin/env python3
"""
Makes engine/face_finder.npz, the numbers engine/retopo.py finds a face with.
=============================================================================
    git clone --depth 1 https://github.com/makehumancommunity/makehuman
    python tools/train_face_finder.py makehuman [--faces 3600]

Not needed to use the tool: the file is in the repository. This is how it was
made, so that anyone can check it or make it again (a few minutes).

There are no photographs, scans or artists' models in it. The faces are generated from the
MakeHuman project's base mesh and shape targets, which its authors have put in
the public domain (CC0): random mixes of builds, ages and features, some with
an expression, stretched and squeezed as drawn characters are, turned a
little, some reduced to a few hundred triangles. Each
is drawn from the front as a picture of which way the surface leans, and five
linear steps (ridge regression, after Xiong and De la Torre's supervised
descent, 2013) learn to move an average face's points onto its features. The
result is a table of numbers, applied with numpy in a few milliseconds.
"""
from __future__ import annotations

import argparse
import multiprocessing
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "engine")]

import numpy as np  # noqa: E402

import retopo  # noqa: E402

#: Where each point is on the base mesh, (across, up) in metres.
PLACES = {"eye_in": (.0172, .7265), "eye_out": (.0433, .729), "lid_up": (.031, .7325),
          "lid_low": (.032, .7243), "nasion": (0, .727), "nose_tip": (0, .692),
          "nose_base": (0, .6795), "ala": (.0172, .692), "mouth": (0, .661),
          "corner": (.0262, .661), "lip_up": (0, .6685), "lip_low": (0, .649),
          "chin": (0, .628), "jawtip": (0, .6165), "jaw": (.042, .6385), "brow": (.030, .7455),
          "forehead": (0, .775), "cheek": (.040, .700), "side": (.062, .715)}
FEATURES = ("eyes", "nose", "mouth", "chin", "head", "forehead", "cheek", "eyebrows")
SPREAD = (0, .11, .075, .05, .035)      # how far apart each step's samples are, in eye distances
KEPT = 160                              # directions of the samples each step may use
RANK = 24                               # ... and of its answer, which is what makes the file small
SIZE, COUNT = retopo.FACE_PICTURE, len(retopo.FACE_POINTS)


class Human:
    """The base mesh and its shape targets."""

    def __init__(self, folder: Path):
        self.data = folder / "makehuman" / "data"
        points, quads, group = [], {}, ""
        for line in open(self.data / "3dobjs" / "base.obj"):
            if line.startswith("v "):
                points.append([float(x) for x in line.split()[1:4]])
            elif line.startswith("g "):
                group = line.split()[1]
            elif line.startswith("f "):
                face = [int(p.split("/")[0]) - 1 for p in line.split()[1:]]
                quads.setdefault(group, []).append(face if len(face) == 4 else face + face[-1:])
        self.points = np.array(points) * 0.1
        self.skin = np.array(quads["body"])
        self.eyes = np.array(quads["helper-l-eye"] + quads["helper-r-eye"])
        self.targets: dict = {}
        used = np.unique(self.skin)
        front = self._front()
        self.marks = [front(*PLACES[name]) for name in retopo.FACE_POINTS]
        for name in retopo.FACE_SIDES:
            mirrored = self.points[self.marks[retopo.FACE_POINTS.index(name)]] * [-1, 1, 1]
            self.marks.append(int(used[np.argmin(np.linalg.norm(self.points[used] - mirrored, axis=1))]))

    def _front(self):
        triangles = _triangles(self.skin)
        view = retopo._View(self.points, triangles)
        low, high = self.points[self.skin].min(axis=(0, 1)), self.points[self.skin].max(axis=(0, 1))
        middle = (low + high)[:2] / 2
        size = 2200
        unit = 1.04 * float((high - low)[:2].max()) / size
        seen = view.seen(0.0, middle, unit, size, size)

        def nearest(x, y):
            """The vertex nearest this place, of those that can be seen there."""
            row, column = int(size / 2 - (y - middle[1]) / unit), int((x - middle[0]) / unit + size / 2)
            faces = np.unique(seen[row - 8:row + 9, column - 8:column + 9])
            corners = np.unique(triangles[faces[faces >= 0]])
            far = np.hypot(*(self.points[corners, :2] - [x, y]).T)
            if far.min() > 0.004:
                raise SystemExit(f"no point of the base mesh at {x}, {y}: is this MakeHuman's?")
            return int(corners[np.argmin(far)])
        return nearest

    def target(self, name: str):
        if name not in self.targets:
            rows = [line.split() for line in open(self.data / "targets" / name)
                    if not line.startswith("#")]
            rows = [row for row in rows if len(row) == 4]
            self.targets[name] = (np.array([int(row[0]) for row in rows], np.int64),
                                  np.array([[float(x) for x in row[1:]] for row in rows]).reshape(-1, 3))
        return self.targets[name]

    def names(self, *folders):
        root = self.data / "targets"
        return sorted(str(p.relative_to(root).as_posix()) for folder in folders
                      if (root / folder).is_dir() for p in (root / folder).rglob("*.target"))

    def face(self, pick: random.Random):
        """One made-up person's points."""
        macro = self.names("macrodetails")
        builds = [n for n in macro if n.split("/")[-1].split("-")[0] in ("african", "asian", "caucasian")
                  and n.count("/") == 1 and n.split("-")[-1].split(".")[0] in ("young", "old", "child")]
        bodies = [n for n in macro if n.split("/")[-1].startswith("universal-") and "-baby-" not in n]
        first, second = pick.sample(builds, 2)
        share = pick.random()
        _, sex, age = first.split("/")[-1].split(".")[0].split("-")
        like = [n for n in bodies if f"-{sex}-" in n and f"-{age}-" in n] or bodies
        chosen = [(first, share), (second, 1 - share), (pick.choice(like), 1.0)]
        chosen += [(n, 1.2 * pick.random()) for n in pick.sample(self.names(*FEATURES), 14)]
        chosen += [(n, 0.7 * pick.random()) for n in pick.sample(self.names("expression", "asym"), 3)]
        points = self.points.copy()
        for name, weight in chosen:
            index, move = self.target(name)
            points[index] += 0.1 * weight * move
        return points


def _triangles(quads):
    triangles = np.concatenate([quads[:, [0, 1, 2]], quads[:, [0, 2, 3]]])
    return triangles[(triangles[:, 0] != triangles[:, 1]) & (triangles[:, 1] != triangles[:, 2])
                     & (triangles[:, 2] != triangles[:, 0])]


def _restyle(points, marks, chance):
    """A person drawn by somebody: the parts of the face moved up and down
    against each other, wider here and narrower there, flatter or deeper."""
    middle = marks[4]
    apart = float(np.linalg.norm(marks[:2].mean(axis=0) - marks[COUNT:COUNT + 2].mean(axis=0)))
    knots = np.array([-3.2, -1.85, -1.2, -.65, 0, .3, .95, 1.8])           # chin, mouth, nose, eyes, brow
    much = chance.choice([0.3, 1.0, 1.6])
    moved = knots + much * chance.normal(0, .09, len(knots)) * [0, 1, 1, 1, 0, .7, 1, 1]
    moved = np.maximum.accumulate(moved + 1e-3 * np.arange(len(knots)))
    wide = 1 + much * chance.normal(0, .08, len(knots))
    deep = float(np.clip(1 + much * chance.normal(0, .16), .6, 1.6))

    def apply(p):
        level = (p[:, 1] - middle[1]) / apart
        inside = np.clip(level, knots[0], knots[-1])
        return np.c_[p[:, 0] * np.interp(inside, knots, wide),
                     middle[1] + apart * (np.interp(inside, knots, moved) + level - inside),
                     middle[2] + (p[:, 2] - middle[2]) * deep]
    return apply(points), apply(marks)


def _place(points, centre, apart):
    """Points (across, up) in the picture: 0-1, down."""
    return np.c_[(points[:, 0] - centre[0]) / (retopo.FACE_SPAN * apart) + .5,
                 .5 - (points[:, 1] - centre[1] + retopo.FACE_LOWER * apart) / (retopo.FACE_SPAN * apart)]


def make(job):
    """``count`` faces as (pictures, where the points are in each)."""
    import fast_simplification
    folder, count, seed = job
    human, pick, chance = Human(Path(folder)), random.Random(seed), np.random.RandomState(seed)
    pictures, answers = [], []
    mirror = np.r_[[k if name in retopo.FACE_MIDDLE else COUNT + retopo.FACE_SIDES.index(name)
                    for k, name in enumerate(retopo.FACE_POINTS)],
                   [retopo.FACE_POINTS.index(name) for name in retopo.FACE_SIDES]].astype(int)
    for _ in range(count):
        points = human.face(pick)
        points, marks = _restyle(points, points[human.marks], chance)
        quads = human.skin if chance.rand() < 0.35 else np.r_[human.skin, human.eyes]
        triangles = _triangles(quads)
        apart = float(np.linalg.norm(marks[:2].mean(axis=0) - marks[COUNT:COUNT + 2].mean(axis=0)))
        triangles = triangles[points[triangles].mean(axis=1)[:, 1] > marks[0, 1] - 2.4 * apart]
        used, triangles = np.unique(triangles, return_inverse=True)
        mesh, triangles = points[used], triangles.reshape(-1, 3)
        if chance.rand() < 0.7:                                  # finer, as a sculpt is
            mesh, triangles = retopo._split(mesh, triangles)
        if chance.rand() < 0.4:                                  # or coarse, as a game model
            mesh, triangles = fast_simplification.simplify(
                mesh.astype(np.float32), triangles.astype(np.int32),
                target_count=int(chance.uniform(600, 6000)))
        turn = np.radians(chance.normal(0, 5, 3)) * [1, 1, .5]
        (cx, cy, cz), (sx, sy, sz) = np.cos(turn), np.sin(turn)
        pose = (np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
                @ np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
                @ np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]) @ np.diag(chance.normal(1, .07, 3)))
        mesh, marks = (mesh - marks[4]) @ pose.T, (marks - marks[4]) @ pose.T
        view = retopo._View(np.asarray(mesh, float), np.asarray(triangles, np.int64))
        eyes = marks[:2, :2].mean(axis=0), marks[COUNT:COUNT + 2, :2].mean(axis=0)
        middle, apart = (eyes[0] + eyes[1]) / 2, float(np.linalg.norm(eyes[0] - eyes[1]))
        for _ in range(3):
            near, wide = middle + chance.normal(0, .10, 2) * apart, apart * np.exp(chance.normal(0, .09))
            unit = retopo.FACE_SPAN * wide / SIZE / 2
            picture = retopo._shrink(view.slopes(
                0.0, (near[0], near[1] - retopo.FACE_LOWER * wide), unit, 2 * SIZE, 2 * SIZE), 2)
            pictures.append(picture.astype(np.float32))
            answers.append(_place(marks, near, wide))
        pictures.append(pictures[-1][:, ::-1] * np.float32([-1, 1]))
        answers.append(np.c_[1 - answers[-1][:, 0], answers[-1][:, 1]][mirror])
    return np.array(pictures), np.array(answers)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("makehuman", type=Path, help="a clone of the MakeHuman repository")
    parser.add_argument("--faces", type=int, default=3600)
    parser.add_argument("--jobs", type=int, default=multiprocessing.cpu_count())
    parser.add_argument("--out", type=Path, default=ROOT / "engine" / "face_finder.npz")
    args = parser.parse_args(argv)
    started = time.time()
    with multiprocessing.Pool(args.jobs) as pool:
        made = pool.map(make, [(str(args.makehuman), args.faces // 16, seed) for seed in range(16)], 1)
    pictures = np.concatenate([part[0] for part in made])
    truth = np.concatenate([part[1] for part in made])
    print(f"{len(pictures):,} pictures in {time.time() - started:.0f} s", flush=True)
    unseen = np.arange(len(pictures)) >= int(.92 * len(pictures))
    average = truth[~unseen].mean(axis=0)
    now = np.repeat(average[None], len(pictures), axis=0)
    out = {"mean": average, "reach": np.array(SPREAD),
           "picture": np.mean([retopo._shrink(p, SIZE // 32) for p in pictures], axis=0)}
    for number in range(5):
        looked = np.array([retopo._look(picture, points, number, SPREAD[number])
                           for picture, points in zip(pictures, now)], np.float32)
        middle = np.round(looked[~unseen].mean(axis=0) * 127) / 127
        known = looked[~unseen] - middle
        directions = np.linalg.eigh(known.T @ known / len(known))[1][:, -KEPT:].astype(np.float32)
        short = known @ directions
        wanted = (truth - now)[~unseen].reshape(len(known), -1)
        shift = wanted.mean(axis=0)
        square = short.T @ short
        answer = np.linalg.solve(square + .02 * np.diag(square).mean() * np.eye(KEPT),
                                 short.T @ (wanted - shift))
        left, strength, right = np.linalg.svd(directions @ answer, full_matrices=False)
        left = left[:, :RANK] * strength[:RANK]
        scale = np.abs(left).max(axis=0) / 127
        whole = np.round(left / scale).astype(np.int8)
        now = now + (((looked - middle) @ (whole * scale)) @ right[:RANK] + shift).reshape(now.shape)
        out.update({f"mean{number}": np.round(middle * 127).astype(np.int8), f"left{number}": whole,
                    f"scale{number}": scale, f"right{number}": right[:RANK], f"offset{number}": shift})
        off = np.linalg.norm(now - truth, axis=2) * retopo.FACE_SPAN
        print(f"step {number + 1}: off by {off[~unseen].mean():.4f} of the eye distance, "
              f"{off[unseen].mean():.4f} on faces it was not shown", flush=True)
    apart = (average[:2].mean(axis=0) - average[COUNT:COUNT + 2].mean(axis=0))[0] * retopo.FACE_SPAN
    eyes = np.concatenate([average[:2], average[COUNT:COUNT + 2]]).mean(axis=0)
    out["average"] = ((average[:COUNT] - eyes) * [1, -1] * retopo.FACE_SPAN / apart)
    np.savez_compressed(args.out, **{name: value if value.dtype == np.int8 else value.astype(np.float32)
                                     for name, value in out.items()})
    print(f"wrote {args.out} ({args.out.stat().st_size:,} bytes) in {time.time() - started:.0f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
