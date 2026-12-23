"""What changed between two versions of an asset (23 Dec 2026).

The gate says whether a file is good; a reviewer asks what the artist did to it.
:func:`compare` reads both files and answers in sentences: triangles added, a part
moved by so much, UVs changed, a texture repainted, a bone gone, a clip shorter -
and which of the gate's findings are fixed or new. A file that was only saved
again says so, whatever its bytes: vertex order, a new exporter and another
container are not changes.

It reports and never judges. What cannot be read is said to be unread, never
reported as unchanged.

``verdict``: ``identical`` (the same bytes), ``same`` (saved again, nothing in it
changed) or ``changed``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from agk_gate import texture_checks
from agk_gate.common import HEADER_ONLY_TEXTURES, MESH_SUFFIXES, TEXTURE_SUFFIXES, np

try:
    from PIL import Image
except ImportError:          # pragma: no cover - Pillow is a hard dependency
    Image = None

#: Positions closer than this share of the model's size are the same position.
SAME_SHARE = 2e-5
#: A surface further than this share from the other is a change of shape.
SHAPE_SHARE = 5e-4
#: Points measured on each surface.
SAMPLES = 1500
#: Meshes past this many triangles are compared by their counts only.
SHAPE_LIMIT = 3_000_000


@dataclass
class Change:
    about: str           # "shape" | "materials" | "uvs" | "normals" | "textures" | "rig" | "animation" |
    #                      "size" | "file" | "gate"
    text: str


@dataclass
class Comparison:
    verdict: str
    changes: list = field(default_factory=list)
    unread: list = field(default_factory=list)      # what could not be compared, and why

    def as_dict(self) -> dict:
        return {"verdict": self.verdict, "headline": self.headline(),
                "changes": [{"about": item.about, "text": item.text} for item in self.changes],
                "unread": list(self.unread)}

    def headline(self) -> str:
        if self.verdict == "identical":
            return "the same file, byte for byte"
        if self.verdict == "same":
            return "saved again: nothing in it changed"
        about = list(dict.fromkeys(_ABOUT_WORDS[item.about] for item in self.changes
                                   if item.about not in ("gate", "file")))
        return "changed: " + ", ".join(about) if about else "changed"


_ABOUT_WORDS = {"shape": "shape", "materials": "materials", "uvs": "UVs", "normals": "normals",
                "textures": "textures", "rig": "rig", "animation": "animation", "size": "size",
                "file": "file", "gate": "checks"}


def compare(before: Path, after: Path, budget=None) -> Comparison:
    """What changed from ``before`` to ``after``. With a ``budget`` the gate checks
    both, and its findings that are fixed or new are listed as well."""
    before, after = Path(before), Path(after)
    if _digest(before) == _digest(after) and not _files_beside_differ(before, after):
        return Comparison("identical")
    changes: list[Change] = []
    unread: list[str] = []
    kinds = [path.suffix.lower() for path in (before, after)]
    if all(kind in TEXTURE_SUFFIXES for kind in kinds):
        _compare_pictures(before, after, "", "", changes, unread)
    elif all(kind in MESH_SUFFIXES for kind in kinds):
        _compare_models(before, after, changes, unread)
    else:
        changes.append(Change("file", f"a {kinds[0]} file became a {kinds[1]} file"))
    if kinds[0] != kinds[1] and all(kind in MESH_SUFFIXES for kind in kinds):
        changes.append(Change("file", f"exported as {kinds[1][1:].upper()} instead of {kinds[0][1:].upper()}"))
    real = [item for item in changes if item.about != "file"]
    if budget is not None:
        changes.extend(_compare_verdicts(before, after, budget))
    return Comparison("changed" if real or unread else "same", changes, unread)


def _digest(path: Path) -> str:
    with open(path, "rb") as handle:
        digest = hashlib.sha256()
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _files_beside_differ(before: Path, after: Path) -> bool:
    """A .gltf or .obj can be the same while a texture or buffer it names is not."""
    from agk_gate.gate import resolve_references
    if before.suffix.lower() not in MESH_SUFFIXES:
        return False
    ours, theirs = ({written: target for written, target in resolve_references(path) if target.is_file()}
                    for path in (before, after))
    return set(ours) != set(theirs) or any(_digest(ours[name]) != _digest(theirs[name]) for name in ours)


# - meshes - #

@dataclass
class _Shape:
    points: object
    faces: object
    normals: object = None
    uvs: object = None


def _shapes(path: Path) -> dict[str, _Shape]:
    """{part name: its triangles}; parts of one name (one per material) are joined."""
    from agk_gate.mesh_health import health_parts
    grouped: dict = {}
    for part in health_parts(path):
        grouped.setdefault(part.name, []).append(part)
    found = {}
    for name, parts in grouped.items():
        start, points, faces = 0, [], []
        for part in parts:
            points.append(np.asarray(part.points, np.float64))
            faces.append(np.asarray(part.faces, np.int64) + start)
            start += len(part.points)
        found[name] = _Shape(
            np.concatenate(points), np.concatenate(faces),
            np.concatenate([part.normals for part in parts]) if all(p.normals is not None for p in parts) else None,
            np.concatenate([part.uvs for part in parts]) if all(p.uvs is not None for p in parts) else None)
    return found


def _compare_models(before: Path, after: Path, changes: list, unread: list) -> None:
    from agk_gate.readers import count_material_slots, count_triangles, mesh_size
    counts = []
    for path in (before, after):
        try:
            counts.append(count_triangles(path))
        except Exception as exc:
            unread.append(f"{path.name} cannot be read ({exc})")
            return
    # Each format has its own unit and up axis, so points only compare within one.
    alike = {before.suffix.lower(), after.suffix.lower()} in ({".glb", ".gltf"}, {before.suffix.lower()})
    try:
        ours, theirs = (_shapes(before), _shapes(after)) if alike else ({}, {})
    except Exception as exc:
        unread.append(f"the shape was not compared ({type(exc).__name__}: {exc})")
        ours, theirs = {}, {}
    if not alike:
        unread.append(f"the shape was compared by its counts only: {before.suffix.lower()} and "
                      f"{after.suffix.lower()} files measure differently")
    elif not ours and not theirs and any(counts):
        unread.append("the shape was not compared: its data is compressed, or in a form this check does not read")
    if counts[0] != counts[1]:
        delta = counts[1] - counts[0]
        share = f" ({delta / counts[0]:+.0%})" if counts[0] and abs(delta) >= 0.005 * counts[0] \
            else f" ({delta:+,})"
        changes.append(Change("shape", f"triangles {counts[0]:,} to {counts[1]:,}{share}"))
    # Several formats and readers name a mesh after its file: not a name anyone gave.
    unnamed = {word for path in (before, after) for word in (path.name, path.stem)}
    pairs = _pair_up(ours, theirs, changes, unnamed)
    whole = _extent(list(theirs.values()) or list(ours.values()))
    moved, slight, uvs, normals = [], [], [], []
    for name, a, b in pairs:
        if max(len(a.faces), len(b.faces)) > SHAPE_LIMIT:
            unread.append(f"'{name}' is too large to compare point by point; its counts are above")
            continue
        size = max(_extent([a, b]), 1e-12)
        if not _same_triangles(a, b, size):
            if len(a.faces) == len(b.faces) and _same_triangles(_turned(a), b, size):
                changes.append(Change("shape", f"the faces of '{name}' were turned the other way"))
                continue
            far, share = _furthest(a, b, size)
            if far > SHAPE_SHARE * size:
                moved.append((far / max(whole, 1e-12), share, name))
            elif len(a.faces) != len(b.faces):
                moved.append((0.0, 0.0, name))
            else:
                slight.append((far / max(whole, 1e-12), name))
        elif a.uvs is not None and b.uvs is not None and not _same_corners(a, b, a.uvs, b.uvs, size, 1e-4):
            uvs.append(name)
        if a.normals is not None and b.normals is not None and _same_triangles(a, b, size) \
                and not _same_corners(a, b, a.normals, b.normals, size, 0.02):
            normals.append(name)
        for there, was, now in (("uvs", a.uvs, b.uvs), ("normals", a.normals, b.normals)):
            if (was is None) != (now is None):
                changes.append(Change(there, f"'{name}' {'lost its' if now is None else 'now has'} "
                                             f"{'UVs' if there == 'uvs' else 'normals'}"))
    for far, share, name in sorted(moved, reverse=True)[:6]:
        changes.append(Change("shape", f"'{name}' has more or fewer triangles on the same surface" if not far else
                              f"'{name}' changed shape: up to {far:.1%} of the model's size, over {share:.0%} "
                              "of its surface"))
    if slight:
        far = max(share for share, _name in slight)
        changes.append(Change("shape", f"{_names([name for _share_of, name in slight])}: the same triangles, "
                              + (f"moved by at most {far:.2%} of the model's size" if far >= 5e-5
                                 else "cut or stored differently on the same surface")))
    if len(moved) > 6:
        changes.append(Change("shape", f"{len(moved) - 6} more parts changed shape"))
    if uvs:
        changes.append(Change("uvs", f"UVs changed on {_names(uvs)}: its textures sit differently"))
    if normals:
        changes.append(Change("normals", f"normals changed on {_names(normals)}: it is shaded differently"))
    try:
        was, now = (mesh_size(path)[0] for path in (before, after))
        if max(was) > 0 and max(abs(a - b) for a, b in zip(was, now)) > 0.01 * max(was):
            changes.append(Change("size", f"size {_dims(was)} to {_dims(now)} m"))
    except Exception as exc:
        unread.append(f"the real-world size was not compared ({exc})")
    try:
        slots = [count_material_slots(path) for path in (before, after)]
        if slots[0] != slots[1]:
            changes.append(Change("materials", f"material slots {slots[0]} to {slots[1]}"))
    except Exception:
        pass
    _compare_materials(before, after, changes, unread)
    _compare_rigs(before, after, changes, unread)


def _pair_up(ours: dict, theirs: dict, changes: list, unnamed: set) -> list:
    pairs = [(name, ours[name], theirs[name]) for name in ours if name in theirs]
    gone, new = [name for name in ours if name not in theirs], [name for name in theirs if name not in ours]
    if len(ours) == len(theirs) == 1 and gone:
        # One mesh, renamed (many exporters name it after the file).
        pairs.append((new[0], ours[gone[0]], theirs[new[0]]))
        if not any(name in unnamed or re.fullmatch(r"mesh \d+|geometry_\d+", name) for name in (gone[0], new[0])):
            changes.append(Change("shape", f"mesh '{gone[0]}' is now called '{new[0]}'"))
        return pairs
    # A renamed part keeps its triangles.
    for name in list(gone):
        twin = next((other for other in new if len(theirs[other].faces) == len(ours[name].faces)
                     and _same_triangles(ours[name], theirs[other], _extent([ours[name], theirs[other]]))), None)
        if twin is not None:
            gone.remove(name)
            new.remove(twin)
            pairs.append((twin, ours[name], theirs[twin]))
            changes.append(Change("shape", f"part '{name}' is now called '{twin}'"))
    if gone:
        changes.append(Change("shape", f"removed: {_names(gone)}"))
    if new:
        changes.append(Change("shape", f"added: {_names(new)}"))
    return pairs


def _extent(shapes: list) -> float:
    lows = [shape.points[np.isfinite(shape.points).all(axis=1)] for shape in shapes if len(shape.points)]
    if not lows:
        return 0.0
    low = np.min([points.min(axis=0) for points in lows if len(points)], axis=0)
    high = np.max([points.max(axis=0) for points in lows if len(points)], axis=0)
    return float(np.linalg.norm(high - low))


_MIX = np.array([0x9E3779B97F4A7C15, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9], np.uint64) if np is not None else None


def _corner_keys(shape: _Shape, step: float, shift: float):
    """One number for each corner's position on a grid of ``step``: (triangles, 3)."""
    grid = np.floor(shape.points / step + shift).astype(np.int64).astype(np.uint64)
    keys = grid * _MIX
    keys = keys[:, 0] ^ (keys[:, 1] << np.uint64(21)) ^ (keys[:, 1] >> np.uint64(43)) ^ (keys[:, 2] * _MIX[0])
    return keys[shape.faces]


def _same_triangles(a: _Shape, b: _Shape, size: float) -> bool:
    """The same triangles facing the same way, whatever order they are stored in.

    Positions are compared on a grid. A point beside a grid line can fall on either
    side of it after a round trip, so a second grid half a step along is tried too."""
    if len(a.faces) != len(b.faces):
        return False
    step = max(size, 1e-12) * SAME_SHARE
    for shift in (0.0, 0.5):
        with np.errstate(over="ignore"):
            keys = [_triangle_keys(_corner_keys(shape, step, shift)) for shape in (a, b)]
        if np.array_equal(np.sort(keys[0]), np.sort(keys[1])):
            return True
    return _settles(a, b, step)


def _turned(shape: _Shape) -> _Shape:
    return _Shape(shape.points, shape.faces[:, ::-1])


def _triangle_keys(corners):
    """A number for each triangle that does not depend on which corner is first."""
    first = corners.argmin(axis=1)
    rows = np.arange(len(corners))
    x, y, z = (corners[rows, (first + turn) % 3] for turn in range(3))
    return x * _MIX[1] ^ (y * _MIX[2] + (z ^ (z >> np.uint64(29))) * _MIX[0])


def _settles(a: _Shape, b: _Shape, step: float) -> bool:
    """The same triangles in the same order, to within a step (a text format rounds)."""
    return a.faces.shape == b.faces.shape and bool(
        (np.abs(a.points[a.faces] - b.points[b.faces]).max(axis=(1, 2)) < step).all())


def _same_corners(a: _Shape, b: _Shape, was, now, size: float, slack: float) -> bool:
    """Do the corners of the same triangles carry the same values (UVs, normals)?"""
    step = max(size, 1e-12) * SAME_SHARE
    if _settles(a, b, step):
        return _close(was, now, slack)
    with np.errstate(over="ignore"):
        ours, theirs = (_ordered(shape, values, step) for shape, values in ((a, was), (b, now)))
    return _close(ours, theirs, slack)


def _ordered(shape: _Shape, values, step: float):
    """Corner values with the triangles, and each one's corners, in one fixed order."""
    corners = _corner_keys(shape, step, 0.0)
    first = corners.argmin(axis=1)
    rows = np.arange(len(corners))[:, None]
    turned = values[rows, (first[:, None] + np.arange(3)) % 3]
    middle = np.nan_to_num(turned).sum(axis=(1, 2))
    return turned[np.lexsort((np.round(middle, 4), _triangle_keys(corners)))]


def _close(was, now, slack: float) -> bool:
    away = np.abs(np.nan_to_num(was) - np.nan_to_num(now)).max(axis=(1, 2))
    # A handful of twins (two triangles in one place) can swap places in the order.
    return bool(np.count_nonzero(away > slack) <= 0.002 * len(away))


def _furthest(a: _Shape, b: _Shape, size: float) -> tuple[float, float]:
    """(furthest distance between the two surfaces, share of the new one that moved),
    measured both ways from points spread over each surface."""
    there, back = _distance(_scatter(b), a), _distance(_scatter(a), b)
    return float(max(there.max(initial=0), back.max(initial=0))), float(np.mean(there > SHAPE_SHARE * size))


def _scatter(shape: _Shape):
    """Points spread evenly over a surface, the same ones every time."""
    corners = shape.points[shape.faces]
    corners = corners[np.isfinite(corners).all(axis=(1, 2))]
    if not len(corners):
        return np.zeros((0, 3))
    area = np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1)
    if area.sum() <= 0:
        return corners[:, 0][:SAMPLES]
    rng = np.random.default_rng(20261223)
    chosen = np.searchsorted(np.cumsum(area) / area.sum(), (np.arange(SAMPLES) + 0.5) / SAMPLES)
    chosen = np.minimum(chosen, len(corners) - 1)
    u, v = rng.random((2, SAMPLES))
    over = u + v > 1
    u[over], v[over] = 1 - u[over], 1 - v[over]
    face = corners[chosen]
    return face[:, 0] + u[:, None] * (face[:, 1] - face[:, 0]) + v[:, None] * (face[:, 2] - face[:, 0])


def _distance(points, shape: _Shape):
    """Distance from each point to the surface."""
    corners = shape.points[shape.faces]
    corners = corners[np.isfinite(corners).all(axis=(1, 2))]
    if not len(points) or not len(corners):
        return np.zeros(len(points))
    if len(corners) <= 600:
        return np.concatenate([_to_triangles(block, np.broadcast_to(corners, (len(block), *corners.shape)))
                               for block in np.array_split(points, max(1, len(points) // 200))])
    # Neighbouring triangles are put side by side and taken in groups, so a point
    # looks at the few groups near it and not at every triangle of a large mesh.
    corners = corners[np.argsort(_place(corners.mean(axis=1)), kind="stable")]
    group = 128
    short = -len(corners) % group
    if short:
        corners = np.concatenate([corners, np.repeat(corners[-1:], short, axis=0)])
    packs = corners.reshape(-1, group, 3, 3)
    middle = packs.mean(axis=(1, 2))
    reach = np.linalg.norm(packs - middle[:, None, None], axis=3).max(axis=(1, 2))
    centre = packs.mean(axis=2)
    radius = np.linalg.norm(packs - centre[:, :, None], axis=3).max(axis=2)
    found = np.empty(len(points))
    keep = min(10, len(packs))
    for start in range(0, len(points), 50):
        block = points[start:start + 50]
        away = np.linalg.norm(block[:, None] - middle[None], axis=2) - reach
        near = np.argpartition(away, keep - 1, axis=1)[:, :keep] if keep < len(packs) \
            else np.broadcast_to(np.arange(keep), (len(block), keep))
        close = (np.linalg.norm(block[:, None, None] - centre[near], axis=3) - radius[near]).reshape(len(block), -1)
        best = np.argpartition(close, 47, axis=1)[:, :48]
        candidates = packs[near].reshape(len(block), -1, 3, 3)
        guess = _to_triangles(block, np.take_along_axis(candidates, best[:, :, None, None], axis=1))
        # The guess is a distance to a real triangle, so the answer is no further.
        # Whatever could still be nearer is tried; then it is exact.
        for row, limit in enumerate(guess):
            packs_left = np.flatnonzero(away[row] < limit)
            nearer = np.linalg.norm(block[row] - centre[packs_left], axis=2) - radius[packs_left] < limit
            left = packs[packs_left][nearer]
            if len(left):
                limit = min(limit, float(_to_triangles(block[row:row + 1], left[None])[0]))
            found[start + row] = limit
    return found


def _place(points):
    """A number for each point that is near for points near each other (Morton order)."""
    low = points.min(axis=0)
    cells = ((points - low) / max(float((points.max(axis=0) - low).max()), 1e-30) * 1023).astype(np.int64)
    code = np.zeros(len(points), np.int64)
    for bit in range(10):
        for axis in range(3):
            code |= ((cells[:, axis] >> bit) & 1) << (3 * bit + axis)
    return code


def _to_triangles(points, triangles):
    """Nearest distance from point i to the triangles[i] given for it."""
    a, b, c = triangles[..., 0, :], triangles[..., 1, :], triangles[..., 2, :]
    p = points[:, None, :]
    normal = np.cross(b - a, c - a)
    length = np.linalg.norm(normal, axis=-1)
    flat = length > 1e-30
    unit = normal / np.where(flat, length, 1)[..., None]
    height = ((p - a) * unit).sum(-1)
    foot = p - height[..., None] * unit
    inside = flat.copy()
    for start, end in ((a, b), (b, c), (c, a)):
        inside &= (np.cross(end - start, foot - start) * unit).sum(-1) >= 0
    best = np.where(inside, np.abs(height), np.inf)
    for start, end in ((a, b), (b, c), (c, a)):
        edge = end - start
        along = ((p - start) * edge).sum(-1) / np.maximum((edge ** 2).sum(-1), 1e-30)
        near = start + np.clip(along, 0, 1)[..., None] * edge
        best = np.minimum(best, np.linalg.norm(p - near, axis=-1))
    return best.min(axis=1)


def _names(names: list, shown: int = 4) -> str:
    return ", ".join(f"'{name}'" for name in names[:shown]) + (f" and {len(names) - shown} more"
                                                              if len(names) > shown else "")


def _dims(size) -> str:
    return " x ".join(f"{value:.3g}" for value in size)


# - materials and textures - #

def _compare_materials(before: Path, after: Path, changes: list, unread: list) -> None:
    from agk_gate.materials import SLOT_WORDS, materials_of
    try:
        ours, theirs = ({material.name: material for material in materials_of(path)} for path in (before, after))
    except Exception as exc:
        unread.append(f"the materials were not compared ({type(exc).__name__}: {exc})")
        return
    gone, new = [name for name in ours if name not in theirs], [name for name in theirs if name not in ours]
    if gone:
        changes.append(Change("materials", f"material{'s' if len(gone) > 1 else ''} removed: {_names(gone)}"))
    if new:
        changes.append(Change("materials", f"material{'s' if len(new) > 1 else ''} added: {_names(new)}"))
    seen = set()
    for name in ours:
        if name not in theirs:
            continue
        a, b = ours[name], theirs[name]
        if max((abs(x - y) for x, y in zip(a.factor, b.factor)), default=0) > 0.004:
            changes.append(Change("materials", f"'{name}': its colour changed"))
        for what, was, now in (("metallic", a.metallic, b.metallic), ("roughness", a.roughness, b.roughness)):
            if was is not None and now is not None and abs(was - now) > 0.004:
                changes.append(Change("materials", f"'{name}': {what} {was:.2f} to {now:.2f}"))
        if a.alpha != b.alpha and a.alpha and b.alpha:
            changes.append(Change("materials", f"'{name}': {a.alpha} to {b.alpha}"))
        for role in dict.fromkeys([*a.slots, *b.slots]):
            was, now = a.slots.get(role), b.slots.get(role)
            if was is None or now is None:
                changes.append(Change("textures", f"'{name}' {'lost' if now is None else 'gained'} a "
                                                  f"{SLOT_WORDS[role]}"))
                continue
            if (was.key, now.key) in seen:
                continue
            seen.add((was.key, now.key))
            _compare_pictures(was.source, now.source, f"the {SLOT_WORDS[role]} of '{name}'",
                              now.label, changes, unread)


def _compare_pictures(before, after, what: str, label: str, changes: list, unread: list) -> None:
    """Two images: files, or bytes packed in a model."""
    def raw(source) -> bytes:
        return source.read_bytes() if isinstance(source, Path) else bytes(source)

    subject = what or "the picture"
    try:
        if raw(before) == raw(after):
            return
    except OSError as exc:
        unread.append(f"{subject} was not compared ({exc})")
        return
    if any(isinstance(source, Path) and source.suffix.lower() in HEADER_ONLY_TEXTURES
           for source in (before, after)):
        from agk_gate.readers import measure_texture
        try:
            was, now = measure_texture(before), measure_texture(after)
        except Exception as exc:
            unread.append(f"{subject} was not compared ({exc})")
            return
        if was != now:
            changes.append(Change("textures", f"{subject}: {was[0]}x{was[1]} to {now[0]}x{now[1]}"))
        unread.append(f"{subject} changed, but the pixels of this format are not decoded here")
        return
    try:
        facts = picture_change(before, after)
    except Exception as exc:
        unread.append(f"{subject} was not compared ({type(exc).__name__})")
        return
    if facts["size"][0] != facts["size"][1]:
        (a, b), (c, d) = facts["size"]
        changes.append(Change("textures", f"{subject}: {a}x{b} to {c}x{d}"))
    if facts["alpha"][0] != facts["alpha"][1]:
        changes.append(Change("textures", f"{subject} {'gained' if facts['alpha'][1] else 'lost'} an alpha channel"))
    if facts["changed"] > 0.0005:
        whole = "all over" if facts["changed"] > 0.95 else f"{_share_said(facts['changed'])} of it"
        changes.append(Change("textures", f"{subject} looks different: {whole}"
                              + (f", {facts['tone']} overall" if facts["tone"] else "")))


def _share_said(value: float) -> str:
    return "under 1%" if value < 0.01 else f"{value:.0%}"


def _loaded(source, size=None):
    with Image.open(texture_checks.opened(source)) as image:
        image.seek(0)
        alpha = "A" in image.getbands() or "transparency" in image.info
        image = image.convert("RGBA")
        full = image.size
        if size is not None and image.size != size:
            image = image.resize(size, Image.BOX if image.size[0] >= size[0] else Image.BILINEAR)
        return np.asarray(image, np.int16), alpha, full


def picture_change(before, after, edge: int = 1024) -> dict:
    """Numbers for two images: sizes, whether alpha is there, the share of pixels
    that look different, and which way the colour went on the whole.

    Compared at one size, the smaller of the two. A JPEG saved again moves values by
    a few steps everywhere; that is not a change anyone sees, so a pixel counts from
    8 steps of 255 on, or 24 in a picture that was already lossy at block edges."""
    with Image.open(texture_checks.opened(before)) as image:
        was = image.size
    with Image.open(texture_checks.opened(after)) as image:
        now = image.size
    shared = (min(was[0], now[0], edge), min(was[1], now[1], edge))
    ours, had, _ = _loaded(before, shared)
    theirs, has, _ = _loaded(after, shared)
    # The colour behind a fully clear pixel is never drawn.
    clear = (ours[..., 3] == 0) & (theirs[..., 3] == 0)
    away = np.abs(ours - theirs).max(axis=2)
    away[clear] = 0
    noise = 8
    if was != now or any(_is_jpeg(source) for source in (before, after)):
        noise = 24
    shift = (theirs[..., :3].astype(np.float64) - ours[..., :3])[~clear].mean(axis=0) if (~clear).any() \
        else np.zeros(3)
    return {"size": (was, now), "alpha": (had, has), "changed": float(np.mean(away >= noise)),
            "largest": int(away.max(initial=0)), "tone": _tone(shift)}


def _is_jpeg(source) -> bool:
    with Image.open(texture_checks.opened(source)) as image:
        return image.format in ("JPEG", "WEBP")


def _tone(shift) -> str:
    light = float(np.asarray(shift) @ (0.2126, 0.7152, 0.0722))
    said = []
    if abs(light) >= 3:
        said.append("lighter" if light > 0 else "darker")
    tint = np.asarray(shift) - np.mean(shift)
    if np.abs(tint).max() >= 4:
        said.append(("redder", "greener", "bluer")[int(np.argmax(tint))] if tint.max() >= -tint.min()
                    else ("less red", "less green", "less blue")[int(np.argmin(tint))])
    return " and ".join(said)


def picture_panels(before, after, edge: int = 512) -> bytes:
    """A PNG of before, after and where they differ, side by side."""
    import io
    with Image.open(texture_checks.opened(after)) as image:
        width, height = image.size
    scale = min(1.0, edge / max(width, height))
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    ours, theirs = _loaded(before, size)[0], _loaded(after, size)[0]
    away = np.abs(ours - theirs).max(axis=2)
    grey = (theirs[..., :3].mean(axis=2) * 0.35).astype(np.uint8)
    marked = np.stack([grey] * 3, axis=-1)
    strength = np.clip((away - 8) * 4, 0, 255)[..., None] / 255.0
    marked = (marked * (1 - strength) + np.array([255, 120, 30]) * strength).astype(np.uint8)
    sheet = Image.new("RGB", (size[0] * 3 + 16, size[1]), (13, 16, 22))
    for number, pixels in enumerate((ours[..., :3].astype(np.uint8), theirs[..., :3].astype(np.uint8), marked)):
        sheet.paste(Image.fromarray(pixels), (number * (size[0] + 8), 0))
    out = io.BytesIO()
    sheet.save(out, "PNG")
    return out.getvalue()


# - rig, clips, checks - #

def _compare_rigs(before: Path, after: Path, changes: list, unread: list) -> None:
    from agk_gate.animation import bones_of, clips_of
    try:
        was, now = (list(dict.fromkeys(bones_of(path)[0])) for path in (before, after))
        gone, new = [bone for bone in was if bone not in now], [bone for bone in now if bone not in was]
        if gone:
            changes.append(Change("rig", f"bone{'s' if len(gone) > 1 else ''} removed: {_names(gone)}"))
        if new:
            changes.append(Change("rig", f"bone{'s' if len(new) > 1 else ''} added: {_names(new)}"))
        ours, theirs = ({clip.name: clip for clip in clips_of(path) if clip.tracks or clip.unread}
                        for path in (before, after))
        gone, new = [name for name in ours if name not in theirs], [name for name in theirs if name not in ours]
        if gone:
            changes.append(Change("animation", f"clip{'s' if len(gone) > 1 else ''} removed: {_names(gone)}"))
        if new:
            changes.append(Change("animation", f"clip{'s' if len(new) > 1 else ''} added: {_names(new)}"))
        for name in ours:
            if name not in theirs:
                continue
            a, b = ours[name], theirs[name]
            if abs(a.seconds - b.seconds) > 0.02:
                changes.append(Change("animation", f"'{name}' {a.seconds:.2f} s to {b.seconds:.2f} s"))
            elif _motion(a) != _motion(b):
                changes.append(Change("animation", f"'{name}' moves differently"))
    except Exception as exc:
        unread.append(f"the rig and clips were not compared ({type(exc).__name__}: {exc})")


def _motion(clip) -> tuple:
    """The poses of a clip at ten moments, coarse enough that baking it again is the same."""
    said = []
    for track in sorted(clip.moving, key=lambda track: (track.target, track.kind)):
        times, values = np.asarray(track.times, np.float64), np.asarray(track.values, np.float64)
        if values.shape[1] == 4:
            values = values * np.where(values[:, 3:4] < 0, -1, 1)
        moments = np.linspace(times[0], times[-1], 10)
        said.append((track.target, track.kind, tuple(
            tuple(np.round(np.interp(moments, times, values[:, axis]), 2)) for axis in range(values.shape[1]))))
    return tuple(said)


def _compare_verdicts(before: Path, after: Path, budget) -> list[Change]:
    """The gate's findings that went away and that are new, by rule and by words."""
    from agk_gate.gate import Gatekeeper
    gate = Gatekeeper(budget)
    was, now = (gate.check(path) for path in (before, after))

    def keyed(verdict) -> dict:
        def shape(text: str) -> str:            # the same finding with other numbers, or
            for word in (verdict.path.name, verdict.path.stem):      # under a new file name
                text = text.replace(f"'{word}'", "'@'")
            return re.sub(r"[\d.,]+", "#", text)

        return {(getattr(item, "rule", ""), shape(str(item))): (str(item), item in verdict.problems)
                for item in (*verdict.problems, *verdict.warnings)}

    ours, theirs = keyed(was), keyed(now)
    found = [Change("gate", f"fixed: {text}") for key, (text, _fails) in ours.items() if key not in theirs]
    found += [Change("gate", f"new {'failure' if fails else 'note'}: {text}")
              for key, (text, fails) in theirs.items() if key not in ours]
    if was.passed != now.passed:
        found.insert(0, Change("gate", "it failed the checks before and passes now" if now.passed
                               else "it passed the checks before and fails now"))
    return found


# - a file as a Git revision has it - #

def file_at_revision(path: Path, revision: str, into: Path) -> Path:
    """``path`` as it was at a Git revision (HEAD, a tag, a branch, a commit), written
    under ``into`` with the buffers and textures it named then. Large files kept in
    Git LFS come out whole when git-lfs is installed. Raises ValueError with the reason."""
    import subprocess

    def git(*args: str) -> bytes:
        done = subprocess.run(["git", "-C", str(path.parent), *args], capture_output=True, timeout=120)
        if done.returncode:
            said = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
            raise ValueError(said[-1] if said else "git failed")
        return done.stdout

    path = path.resolve()
    try:
        top = Path(git("rev-parse", "--show-toplevel").decode("utf-8").strip()).resolve()
        commit = git("rev-parse", "--verify", "--quiet", "--end-of-options", revision + "^{commit}")
    except FileNotFoundError as exc:
        raise ValueError("git is not installed") from exc
    except ValueError as exc:
        raise ValueError(f"'{revision}' is not a file, nor a revision of a Git repository holding "
                         f"{path.name}" + (f" ({exc})" if str(exc) != "git failed" else "")) from exc
    commit = commit.decode().strip()

    def fetch(target: Path):
        try:
            inside = target.resolve().relative_to(top)
        except ValueError:
            return None                               # outside the repository
        data = git("cat-file", "--filters", f"{commit}:{inside.as_posix()}")
        if data.startswith(b"version https://git-lfs"):
            raise ValueError(f"{inside.name} is in Git LFS and was not downloaded: install git-lfs")
        out = into / inside
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        return out

    try:
        old = fetch(path)
    except ValueError as exc:
        raise ValueError(f"{path.name} at {revision}: {exc}") from exc
    if old is None:
        raise ValueError(f"{path.name} is outside the repository")
    from agk_gate.gate import resolve_references
    pending, seen = [old], {old}
    while pending:
        for _written, target in resolve_references(pending.pop()):
            real = Path(target)
            try:
                inside = real.resolve().relative_to(into.resolve())
                if (into / inside) in seen:
                    continue
                seen.add(into / inside)
                fetched = fetch(top / inside)
            except ValueError:
                continue                              # it was missing then too: both say so
            if fetched is not None and fetched.suffix.lower() == ".mtl":
                pending = [old]                       # its textures can be read now
    return old


def comparison_text(comparison: Comparison, before: str, after: str) -> str:
    """The comparison as text for a terminal, a commit message or a review."""
    lines = [f"{after}, compared to {before}: {comparison.headline()}"]
    checks = [item for item in comparison.changes if item.about == "gate"]
    lines += [f"  - {item.text}" for item in comparison.changes if item.about != "gate"]
    if checks:
        lines += ["  the checks:"] + [f"  - {item.text}" for item in checks]
    lines += [f"  not compared: {text}" for text in comparison.unread]
    return "\n".join(lines)
