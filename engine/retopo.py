#!/usr/bin/env python3
"""
Rebuilding faces, hands and joints for a game mesh (24 Dec 2026)
==============================================================
The bake (engine/polypaint.py) brings a sculpt down to a triangle budget by
edge collapse: it removes, one after another, the edges that change the shape
least. That is right for a back, a thigh and a foot, and wrong for a face and a
hand: at 3,000 triangles fingers came out as lopsided spikes, and the two halves
of a face did not match.

This module does those parts the way a modeller does: it finds each one and
builds it afresh, laid out for what it is, over the sculpt's surface:

* **Fingers** - rings of the same number of points square to the finger's own
  centre line, closer together at the joints, and a cap.
* **The face** - a layout of our own (_layout): loops round the eyes and the
  mouth, a line down the nose, the right side the mirror image of the left.
  The features are found on the shape alone by a small regression (see
  tools/train_face_finder.py), so an unpainted sculpt works too.
* **The ears** of a small mesh - a ring on the head, one where the ear's back
  meets it, the rim, and rings into the bowl. With more triangles the reducer
  does an ear as well.
* **Joints** - bands of even rings round the elbows, knees, shoulders and hips. A
  reducer sees a straight arm as one long tube and leaves nothing there to bend.

Each part ends in a ring. The sculpt is cut there, the hole's edge is moved
onto the ring's points, the rest is reduced with those points held, and the two
meet vertex on vertex: no gap, no extra pass.

Whatever is not found with confidence (a helmet, a mitten, a robot's hand, a
fist) is left to the reducer, as before. Upright models only, Y up.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

#: Below this many triangles nothing is rebuilt: the parts would take them all.
LEAST_TRIANGLES = 1500
#: Above this many the reducer keeps every knuckle by itself.
MOST_TRIANGLES = 60000
#: The parts together may take this much of the budget; past it they are built
#: one size simpler.
MOST_SHARE = 0.42
#: The mesh the parts are cut from: this many times the budget, within limits.
CUT_FROM = (8, 30000, 160000)
#: What the finder must score before a face is rebuilt: people score 0.87-0.94,
#: one behind large glasses 0.80 ...
FACE_CONFIDENCE = 0.77
#: ... and its fine relief (lids, nostrils, lips) on the skin alone: likeness and
#: strength both. People 0.79-1.2, cartoon eyes behind glasses 0.54, a helmet and
#: two robots' plates 0.14-0.31.
FACE_RELIEF = 0.50
#: The mouth's place between the eyes and the point of the jaw, 0-1: outside
#: this something else was taken for it (300 made-up faces with expressions have
#: it at 0.48-0.70, eight models of people at 0.54-0.65; a face mask, 0.47).
FACE_MOUTH = (0.48, 0.72)

#: triangles up to -> (sides, stations along the finger: 0 its root, 1 its tip)
FINGERS = (
    (2500, 4, (0, .52, .95)),
    (4500, 5, (0, .40, .68, .96)),
    (8000, 6, (0, .34, .46, .70, .80, .94)),
    (20000, 6, (0, .18, .34, .40, .46, .64, .70, .76, .90, .97)),
    (MOST_TRIANGLES, 8, (0, .1, .2, .3, .36, .42, .48, .56, .64, .70, .76, .84, .91, .96, .985)),
)
#: The last ring of a finger with a flat end, against the finger just below it.
BLUNT = 0.86
#: triangles up to -> (face layout, times each triangle is split in four)
FACES = ((2500, 1, 0), (4500, 2, 0), (8000, 1, 1), (16000, 2, 1), (32000, 1, 2), (MOST_TRIANGLES, 2, 2))

#: triangles up to -> (points round an ear, its rings inside the rim as shares of
#: the way out). Past the last there are enough for the reducer to do it as well.
EARS = (
    (2500, 6, (.45,)),
    (3500, 8, (.62, .34)),
)
#: triangles up to -> (points round an arm, round a leg, rings at an elbow or knee,
#: at a shoulder or hip)
JOINTS = (
    (2500, 6, 8, 4, 3),
    (4500, 9, 12, 4, 3),
    (8000, 12, 16, 5, 3),
    (16000, 16, 22, 6, 4),
    (32000, 20, 28, 8, 5),
    (MOST_TRIANGLES, 26, 36, 12, 7),
)

#: An ear with less of it bare than this (hair over it) is left to the reducer.
EAR_BARE = 0.7

#: triangles up to -> (points round an eyeball, its rings in degrees from the
#: front). The back, which nothing sees, is closed flat.
EYEBALLS = (
    (2500, 6, (45, 90)),
    (4500, 8, (32, 64, 98)),
    (8000, 10, (26, 52, 78, 102)),
    (16000, 12, (20, 41, 62, 82, 102)),
    (32000, 16, (17, 34, 51, 68, 85, 102)),
    (MOST_TRIANGLES, 20, (13, 26, 39, 52, 65, 78, 91, 104)),
)


def _level(table, triangles: int, simpler: int = 0):
    index = next((i for i, row in enumerate(table) if triangles <= row[0]), len(table) - 1)
    return table[max(0, index - simpler)][1:]


# ---------------------------------------------------------------------------
# The surface as a graph
# ---------------------------------------------------------------------------

def _edges(faces):
    import numpy as np
    return np.unique(np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]),
                             axis=1), axis=0)


def _split(positions, faces):
    """Every triangle in four, on the same surface."""
    import numpy as np
    pairs = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    edges, number = np.unique(pairs, axis=0, return_inverse=True)
    ab, bc, ca = (number.ravel() + len(positions)).reshape(3, -1)
    a, b, c = faces.T
    return (np.concatenate([positions, positions[edges].mean(axis=1)]),
            np.concatenate([np.c_[a, ab, ca], np.c_[ab, b, bc], np.c_[ca, bc, c], np.c_[ab, bc, ca]]))


def _labels(count: int, faces):
    """The connected piece of every vertex."""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    pairs = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]]])
    return connected_components(coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])),
                                           shape=(count, count)), directed=False)[1]


def _graph(positions, faces, bridge: float = 0.012):
    """(edges of the surface as a sparse matrix of lengths, used vertices). Loose
    pieces are joined by their shortest links (up to ``bridge`` of the model's
    size): a hand that is a separate piece from its sleeve is still a hand."""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.spatial import cKDTree
    count = len(positions)
    edges = _edges(faces)
    length = np.linalg.norm(positions[edges[:, 0]] - positions[edges[:, 1]], axis=1)
    used = np.zeros(count, bool)
    used[faces] = True
    label = _labels(count, faces)
    index = np.flatnonzero(used)
    if len(np.unique(label[index])) > 1:
        size = float(np.ptp(positions[index], axis=0).max())
        near = min(24, len(index))
        gap, other = cKDTree(positions[index]).query(positions[index], k=near,
                                                     distance_upper_bound=bridge * size)
        start = np.repeat(index, near)
        found = np.isfinite(gap.ravel())
        end = index[np.where(found, other.ravel(), 0)]
        found &= label[start] != label[end]
        edges = np.concatenate([edges, np.c_[start[found], end[found]]])
        length = np.concatenate([length, 1.5 * gap.ravel()[found]])
    graph = coo_matrix((np.maximum(length, 1e-9), (edges[:, 0], edges[:, 1])),
                       shape=(count, count)).tocsr()
    return graph.maximum(graph.T), used


def _distance(graph, sources, limit: float = float("inf")):
    import numpy as np
    from scipy.sparse.csgraph import dijkstra
    return dijkstra(graph, directed=False, indices=np.atleast_1d(sources), min_only=True, limit=limit)


def _branches(graph, field, inside, least: float):
    """The branches of a limb: [(tip, field value where the branch first joins
    another one, its vertices above that)], for branches at least ``least``
    long. ``field`` grows towards the tips; the vertices are taken from the
    highest down, and where two growing groups meet, both end."""
    import numpy as np
    order = np.flatnonzero(inside)[np.argsort(-field[inside], kind="stable")]
    pointer, neighbour = graph.indptr, graph.indices
    parent, top, members, joined = {}, {}, {}, {}
    found = []

    def root(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for x in order.tolist():
        groups = {root(y) for y in neighbour[pointer[x]:pointer[x + 1]].tolist() if y in parent}
        parent[x] = x
        if not groups:
            top[x], members[x], joined[x] = x, [x], False
            continue
        groups = sorted(groups, key=lambda r: -field[top[r]])
        main = groups[0]
        long_ = [r for r in groups if joined[r] or field[top[r]] - field[x] >= least]
        if len(long_) > 1:
            for r in long_:
                if not joined[r]:
                    found.append((top[r], float(field[x]), np.array(members[r])))
                    joined[r] = True
        for r in groups[1:]:
            parent[r] = main
            members[main] += members.pop(r)
            joined[main] |= joined[r]
        parent[x] = main
        members[main].append(x)
    if len(order):
        last = root(int(order[-1]))
        if not joined[last]:
            found.append((top[last], float(field[order[-1]]), np.array(members[last])))
    return found


def _ends(positions, graph, used):
    """The ends of a body: the vertices furthest over the surface from the middle
    of the trunk, one per limb (hands, feet, the head, a ponytail)."""
    import numpy as np
    index = np.flatnonzero(used)
    height = float(np.ptp(positions[index, 1]))
    middle = np.median(positions[index], axis=0)
    start = index[np.argmin(np.linalg.norm(positions[index] - middle, axis=1))]
    reach = _distance(graph, start)
    reach[~np.isfinite(reach)] = -1.0
    return [int(tip) for tip, _, _ in _branches(graph, reach, used & (reach >= 0), 0.2 * height)]


# ---------------------------------------------------------------------------
# Sections, rings and the cut
# ---------------------------------------------------------------------------

def _sections(positions, faces, among, centre, axis):
    """The closed curves where the plane through ``centre`` square to ``axis``
    cuts the triangles ``among``: [(points in order, triangles)]."""
    import numpy as np
    side = (positions - centre) @ axis
    at = side[faces[among]]
    hit = among[(at.min(axis=1) < 0) & (at.max(axis=1) >= 0)]
    points, number, links = [], {}, {}

    def crossing(i, j):
        key = (min(i, j), max(i, j))
        if key not in number:
            t = side[key[0]] / (side[key[0]] - side[key[1]])
            number[key] = len(points)
            points.append(positions[key[0]] + t * (positions[key[1]] - positions[key[0]]))
        return number[key]

    for index in hit.tolist():
        a, b, c = faces[index].tolist()
        cut = [crossing(i, j) for i, j in ((a, b), (b, c), (c, a)) if (side[i] < 0) != (side[j] < 0)]
        if len(cut) == 2:
            links.setdefault(cut[0], []).append((cut[1], index))
            links.setdefault(cut[1], []).append((cut[0], index))
    points = np.array(points)
    curves, left = [], set(links)
    while left:
        start = min(left)
        path, used = [start], []
        left.discard(start)
        closed = False
        while True:
            onward = [(b, t) for b, t in links[path[-1]] if t not in used[-1:]
                      and (b in left or (b == start and len(path) > 2))]
            if not onward:
                break
            b, t = onward[0]
            used.append(t)
            if b == start:
                closed = True
                break
            path.append(b)
            left.discard(b)
        if closed and len(path) >= 3:
            curves.append((points[path], np.array(used)))
    return curves


def _nearest_section(positions, faces, among, centre, axis):
    import numpy as np
    curves = _sections(positions, faces, among, centre, axis)
    if not curves:
        return None
    return min(curves, key=lambda curve: float(np.linalg.norm(curve[0].mean(axis=0) - centre)))


def _shoelace(points) -> float:
    import numpy as np
    after = np.roll(points, -1, axis=0)
    return float(abs(np.sum(points[:, 0] * after[:, 1] - after[:, 0] * points[:, 1])) / 2)


def _round(curve, count: int, phase: float, middle, most: float = 1.35):
    """``count`` points on the closed 2D ``curve`` at even angles about
    ``middle``, moved out so that the polygon has the curve's area: a square
    drawn inside a round finger would be a thinner finger."""
    import numpy as np
    start = curve - middle
    side = np.roll(start, -1, axis=0) - start
    out = []
    for k in range(count):
        angle = phase + 2 * np.pi * k / count
        ray = np.array([np.cos(angle), np.sin(angle)])
        den = ray[0] * side[:, 1] - ray[1] * side[:, 0]
        with np.errstate(all="ignore"):
            reach = (start[:, 0] * side[:, 1] - start[:, 1] * side[:, 0]) / den
            along = (start[:, 0] * ray[1] - start[:, 1] * ray[0]) / den
        hit = np.isfinite(reach) & (reach > 0) & (along >= -1e-6) & (along <= 1 + 1e-6)
        out.append(ray * (reach[hit].max() if hit.any() else (_shoelace(curve) / np.pi) ** 0.5))
    out = np.array(out)
    return out * min((_shoelace(curve) / max(_shoelace(out), 1e-30)) ** 0.5, most) + middle


def _skin(rings, count: int, points):
    """Triangles between rings of ``count`` points each, split along the shorter
    diagonal."""
    import numpy as np
    out = []
    for i in range(rings - 1):
        for j in range(count):
            a, b = i * count + j, i * count + (j + 1) % count
            c, d = a + count, b + count
            if np.linalg.norm(points[a] - points[d]) <= np.linalg.norm(points[b] - points[c]):
                out += [(a, b, d), (a, d, c)]
            else:
                out += [(a, b, c), (b, d, c)]
    return out


def _outward(points, triangles):
    """``triangles`` with their fronts outside (the form is closed but for its
    first ring)."""
    import numpy as np
    triangles = np.array(triangles)
    a, b, c = (points[triangles[:, k]] - points.mean(axis=0) for k in range(3))
    return triangles[:, ::-1] if np.einsum("ij,ij->i", a, np.cross(b, c)).sum() < 0 else triangles


def tidy(faces):
    """Without the triangles that vertices moved together have flattened: those
    with a corner twice, and pairs lying back to back."""
    import numpy as np
    faces = faces[(faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 2] != faces[:, 0])]
    _, first, which, times = np.unique(np.sort(faces, axis=1), axis=0, return_index=True,
                                       return_inverse=True, return_counts=True)
    keep = times[which.ravel()] == 1
    keep[first[times % 2 == 1]] = True
    return faces[keep]


def _open_ring(faces, rings) -> bool:
    """Whether the only open edges at the ``rings``' vertices are the rings
    themselves, once round each: what is built there then closes the hole."""
    import numpy as np
    count = int(max(faces.max(), max(int(ring.max()) for ring in rings))) + 1
    at = np.zeros(count, bool)
    at[np.concatenate(rings)] = True
    pairs = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    pairs, uses = np.unique(pairs, axis=0, return_counts=True)
    odd = pairs[(uses != 2) & at[pairs].any(axis=1)]
    uses = uses[(uses != 2) & at[pairs].any(axis=1)]
    want = np.unique(np.sort(np.concatenate([np.c_[ring, np.roll(ring, -1)] for ring in rings]),
                             axis=1), axis=0)
    return bool((uses == 1).all()) and len(odd) == len(want) and bool((odd == want).all())


def _slice(positions, faces, centre, axis, section):
    """The triangles of a plane section split along it: (new points on the plane,
    the triangles that were not hit, those behind the plane, those beyond it).
    The new points are numbered on from the mesh's own."""
    import numpy as np
    count = len(positions)
    side = (positions - centre) @ axis
    hit = set(section[1].tolist())
    number, extra, low, high = {}, [], [], []

    def crossing(i, j):
        key = (min(i, j), max(i, j))
        if key not in number:
            t = side[key[0]] / (side[key[0]] - side[key[1]])
            number[key] = count + len(extra)
            extra.append(positions[key[0]] + t * (positions[key[1]] - positions[key[0]]))
        return number[key]

    for index in hit:
        face = faces[index].tolist()
        below = [side[v] < 0 for v in face]
        lone = below.index(True) if sum(below) == 1 else below.index(False)
        a, b, c = face[lone], face[(lone + 1) % 3], face[(lone + 2) % 3]
        m, n = crossing(a, b), crossing(a, c)
        near, far = (low, high) if sum(below) == 1 else (high, low)
        near.append((a, m, n))
        far += [(m, b, c), (m, c, n)]
    keep = np.ones(len(faces), bool)
    keep[list(hit)] = False
    return np.array(extra), faces[keep], np.array(low), np.array(high)


def _onto_ring(edge, ring):
    """Which point of ``ring`` every point of a hole's edge moves to, or None. Every
    point of the ring gets a point of the edge, or it would hang loose."""
    import numpy as np
    if len(edge) < len(ring):
        return None
    apart = np.linalg.norm(edge[:, None] - ring[None], axis=2)
    nearest = np.argmin(apart, axis=1)
    for k in np.flatnonzero(np.bincount(nearest, minlength=len(ring)) == 0):
        spare = np.bincount(nearest, minlength=len(ring))[nearest] > 1
        nearest[np.argmin(np.where(spare, apart[:, k], np.inf))] = k
    return nearest


def _cut_off(positions, faces, centre, axis, section, ring):
    """What lies beyond a plane section taken off the mesh, and the hole's edge
    moved onto the points of ``ring``: (positions, faces, the ring's vertices), or
    None when the section does not part the end from the rest."""
    import numpy as np
    count = len(positions)
    edge, rest, low, high = _slice(positions, faces, centre, axis, section)
    label = _labels(count, rest)
    beyond, behind = high[high < count], low[low < count]
    gone = np.isin(label, np.unique(label[beyond]))
    if not len(behind) or gone[behind].any() or gone[rest[:, 0]].mean() > 0.5:
        return None
    nearest = _onto_ring(edge, ring)
    if nearest is None:
        return None
    onto = np.r_[np.arange(count), count + nearest]
    out = tidy(onto[np.concatenate([rest[~gone[rest[:, 0]]], low])])
    return np.concatenate([positions, ring]), out, np.arange(count, count + len(ring))


def _cut_out(positions, faces, first, last):
    """The band of a limb between two plane sections taken out, the edges moved onto
    the rings: ``first`` and ``last`` are (centre, axis, section, ring), the axes both
    pointing from first to last. (positions, faces, both rings' vertices) or None."""
    import numpy as np
    count = len(positions)
    if set(first[2][1].tolist()) & set(last[2][1].tolist()):
        return None
    edge_a, rest, low_a, high_a = _slice(positions, faces, *first[:3])
    points = np.concatenate([positions, edge_a])
    # The far section again on what is left: the same curve, other triangle numbers.
    joined = np.concatenate([rest, low_a, high_a])
    near = np.flatnonzero(np.linalg.norm(points[joined].mean(axis=1) - last[0], axis=1)
                          < 2.2 * np.linalg.norm(last[3] - last[0], axis=1).max())
    section = _nearest_section(points, joined, near, *last[:2])
    if section is None or section[1].max() >= len(rest):
        return None
    middle = len(points)
    edge_b, _, low_b, high_b = _slice(points, joined, *last[:2], section)
    hit = np.zeros(len(joined), bool)
    hit[section[1]] = True
    rest = joined[:len(rest)][~hit[:len(rest)]]
    label = _labels(count, rest)

    def pieces(part):
        own = part[part < count]
        return set(label[own].tolist()) if len(own) else set()

    band = pieces(high_a) | pieces(low_b)
    if not band or band & (pieces(low_a) | pieces(high_b)):
        return None                                     # the sections do not part the band
    gone = np.isin(label[rest[:, 0]], list(band))
    if gone.mean() > 0.3:
        return None
    on_a, on_b = _onto_ring(edge_a, first[3]), _onto_ring(edge_b, last[3])
    if on_a is None or on_b is None:
        return None
    sides = len(first[3])
    onto = np.r_[np.arange(count), count + on_a, count + sides + on_b]
    if middle != count + len(edge_a):
        return None
    out = tidy(onto[np.concatenate([rest[~gone], low_a, high_b])])
    return (np.concatenate([positions, first[3], last[3]]), out,
            np.arange(count, count + sides), np.arange(count + sides, count + 2 * sides))


# ---------------------------------------------------------------------------
# Hands
# ---------------------------------------------------------------------------

class _Digit:
    """A finger: its centre line, from where it joins to its tip."""

    def __init__(self, positions, faces, field, tip, join, members, across):
        import numpy as np
        inside = np.zeros(len(positions), bool)
        inside[members] = True
        self.near = np.flatnonzero(inside[faces].any(axis=1))
        self.across = across
        self.line = None
        triangles = faces[self.near]
        edges = np.concatenate([triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]])
        edges = edges[inside[edges].any(axis=1)]
        middles = []
        for t in np.linspace(0.12, 0.9, 9):
            at = field - (join + t * (field[tip] - join))
            cut = edges[(at[edges[:, 0]] < 0) != (at[edges[:, 1]] < 0)]
            if len(cut) >= 3:
                w = at[cut[:, 0]] / (at[cut[:, 0]] - at[cut[:, 1]])
                middles.append((positions[cut[:, 0]] + w[:, None]
                                * (positions[cut[:, 1]] - positions[cut[:, 0]])).mean(axis=0))
        if len(middles) < 4:
            return
        middles = np.array(middles)
        ahead = middles[-1] - middles[-3]
        ahead /= max(float(np.linalg.norm(ahead)), 1e-12)
        end = positions[members[np.argmax(positions[members] @ ahead)]]
        line = np.r_[middles, [middles[-1] + max((end - middles[-1]) @ ahead, 1e-9) * ahead]]
        for _ in range(2):
            line[1:-1] = 0.25 * line[:-2] + 0.5 * line[1:-1] + 0.25 * line[2:]
        self.along = np.r_[0, np.cumsum(np.linalg.norm(np.diff(line, axis=0), axis=1))]
        self.length = float(self.along[-1])
        if self.length > 0:
            self.line = line

    def at(self, t: float):
        """(point on the centre line, direction towards the tip)"""
        import numpy as np

        def point(x):
            x = min(max(x, 0.0), self.length)
            return np.array([np.interp(x, self.along, self.line[:, k]) for k in range(3)])
        x, step = t * self.length, 0.12 * self.length
        ahead = point(x + step) - point(x - step)
        return point(x), ahead / max(float(np.linalg.norm(ahead)), 1e-12)

    def tube(self, positions, faces, sides: int, stations, start: float = 0.0):
        """(points, triangles, base plane) - rings along the digit and a cap; the
        first ``sides`` points are the ring at its root, ``start`` of the way out."""
        import numpy as np
        stations = [start + (1 - start) * t for t in stations]
        rings, base = [], None
        for t in stations:
            # The last ring is measured a little back and drawn in, so that the
            # tip is rounded off and not sawn off.
            last = t == stations[-1]
            centre, axis = self.at(min(t, 0.90) if last else t)
            section = _nearest_section(positions, faces, self.near, centre, axis)
            if section is None:
                if base is None:
                    return None
                continue
            x = self.across - (self.across @ axis) * axis
            x /= max(float(np.linalg.norm(x)), 1e-12)
            y = np.cross(axis, x)
            curve = np.c_[section[0] @ x, section[0] @ y]
            after = np.roll(curve, -1, axis=0)
            weight = np.linalg.norm(after - curve, axis=1)
            middle = ((curve + after) / 2 * weight[:, None]).sum(axis=0) / max(weight.sum(), 1e-30)
            ring = _round(curve, sides, np.pi / sides, middle)
            along = float(centre @ axis)
            if last:
                ring = middle + (ring - middle) * (BLUNT if sides <= 5 else 0.62)
                along += (t - min(t, 0.90)) * self.length
            rings.append(ring[:, :1] * x + ring[:, 1:] * y + along * axis)
            if base is None:
                base = (centre, axis)
        if len(rings) < 2:
            return None
        points = np.concatenate(rings)
        # Every ring starts at the same corner: no twist along the finger.
        triangles = _skin(len(rings), sides, points)
        top = [(len(rings) - 1) * sides + j for j in range(sides)]
        if sides <= 5:
            # Cut off flat: a point drawn from so few corners is a spike.
            triangles += [(top[0], top[j], top[j + 1]) for j in range(1, sides - 1)]
        else:
            points = np.r_[points, [self.line[-1]]]
            triangles += [(top[j], top[(j + 1) % sides], len(points) - 1) for j in range(sides)]
        return points, _outward(points, triangles), base


def _digits(positions, faces, graph, label, height: float, end: int, longest: float,
            least: float = 0.012):
    """The fingers round one end of a body."""
    import numpy as np
    near = _distance(graph, end, limit=0.286 * height)
    inside = np.isfinite(near)
    rim = np.flatnonzero(inside & (near > 0.26 * height))
    if not len(rim):
        return [], near
    field = _distance(graph, rim)
    field[~np.isfinite(field)] = -1.0
    branches = _branches(graph, field, inside & (field > 0), least * height)
    hand = np.isfinite(near) & (near < 0.11 * height)
    around = positions[hand] - positions[hand].mean(axis=0)
    across = np.linalg.svd(around, full_matrices=False)[2][2]
    # Of one piece with each other: a cuff's button and a ring's stone are not.
    branches = [b for b in branches if len(b[2]) < 0.8 * inside.sum()
                and field[b[0]] - b[1] < longest * height]
    if not branches:
        return [], near
    pieces = np.array([label[b[0]] for b in branches])
    main = np.bincount(pieces).argmax()
    digits = []
    for tip, join, members in branches:
        if label[tip] == main:
            digit = _Digit(positions, faces, field, tip, join, members, across)
            if digit.line is not None:
                digit.tip, digit.root = positions[tip], positions[members[np.argmin(field[members])]]
                digits.append(digit)
    return digits, near


# ---------------------------------------------------------------------------
# Joints
# ---------------------------------------------------------------------------

class _Limb:
    """An arm or a leg traced from its end inwards: its middle and its way at even
    steps along the skin, up to where it runs into the trunk."""

    def __init__(self, positions, faces, graph, end: int, height: float, arm: bool):
        import numpy as np
        self.positions, self.faces, self.height, self.arm = positions, faces, height, arm
        self.places, self.sizes = np.zeros((0, 3)), np.zeros(0)
        self.start, self.step = (0.12 if arm else 0.19), 0.01
        far = _distance(graph, end, limit=0.72 * height)
        edges = _edges(faces)
        edges = edges[np.isfinite(far[edges]).all(axis=1)]
        self.along = far[faces].mean(axis=1) / height
        most = 0.05 if arm else 0.085                    # thicker than that is not a limb
        places, sizes = [], []
        for x in np.arange(self.start - 0.02, 0.68, self.step):
            cut = edges[(far[edges[:, 0]] < x * height) != (far[edges[:, 1]] < x * height)]
            spots = positions[cut].mean(axis=1)
            if places:
                spots = spots[np.linalg.norm(spots - places[-1], axis=1) < 0.12 * height]
            if len(spots) < 4:
                break
            place, size = spots.mean(axis=0), 0.0
            if len(places) >= 2:
                way = _unit(place - places[-2])
                section = self.section(x, place, way)
                if section is not None:
                    place, area = _middle_and_area(section[0], way)
                    size = (area / np.pi) ** 0.5 / height
                if section is None or size > most:
                    break
            places.append(place)
            sizes.append(size)
        self.places, self.sizes = np.array(places[2:]).reshape(-1, 3), np.array(sizes[2:])
        self.top = self.start + self.step * (len(self.places) - 1)
        self.other = self.top                   # how far the other one of the pair was traced

    def section(self, x: float, centre, way):
        import numpy as np
        return _nearest_section(self.positions, self.faces, np.flatnonzero(
            np.abs(self.along - x) < 0.07), centre, way)

    def at(self, x: float):
        """(middle, way inwards) ``x`` of the height from the end."""
        import numpy as np

        def place(y):
            t = np.clip((y - self.start) / self.step, 0, len(self.places) - 1)
            return np.array([np.interp(t, np.arange(len(self.places)), self.places[:, k]) for k in range(3)])
        return place(x), _unit(place(x + 0.03) - place(x - 0.03))

    def joints(self):
        """[(which, how far from the end, half the length of its band)]: the elbow or
        knee, and the last whole ring before the trunk."""
        import numpy as np
        top = self.top
        # The shares are the true ones of 24 generated people of all ages and builds, whose
        # joints are known: elbows come within 0.02 of the height, knees within 0.06.
        low, share, least = (0.11, 0.54, 0.10) if self.arm else (0.17, 0.47, 0.16)
        if top - low < least:
            return []
        middle = low + share * (max(top, self.other) - low)
        if middle > top - 0.03:
            return []
        # A bent limb says itself where it bends.
        x = np.arange(low + 0.3 * (top - low), low + 0.75 * (top - low), self.step)
        x = x[(x > self.start + 0.03) & (x < top - 0.03)]
        if len(x):
            bend = [np.degrees(np.arccos(np.clip(self.at(y - 0.035)[1] @ self.at(y + 0.035)[1], -1, 1)))
                    for y in x]
            if max(bend) > 20:
                middle = float(x[int(np.argmax(bend))])

        def size(y):
            return float(np.interp((y - self.start) / self.step, np.arange(len(self.sizes)), self.sizes))
        out = [("elbow" if self.arm else "knee", middle, 1.3 * size(middle))]
        half = min(0.8 * size(top), 0.48 * (top - middle - out[0][2]))
        if half > 0.35 * size(top):
            out.append(("shoulder" if self.arm else "hip", top - half, half))
        return out

    def band(self, middle: float, half: float, sides: int, rings: int):
        """(points, triangles, (first plane), (last plane)): even rings round the limb,
        the first and the last of them first; None where the limb is not one tube."""
        import numpy as np
        laid, planes, before = [], [], None
        across = np.array([0.0, 0.0, 1.0])
        if abs(self.at(middle)[1] @ across) > 0.8:
            across = np.array([1.0, 0.0, 0.0])
        for x in middle + half * np.linspace(-1, 1, rings):
            centre, way = self.at(x)
            section = self.section(x, centre, way)
            if section is None:
                return None
            u = _unit(across - (across @ way) * way)
            v = np.cross(way, u)
            curve = np.c_[section[0] @ u, section[0] @ v]
            place, area = _middle_and_area(section[0], way)
            if before is not None and not 0.6 < area / before < 1.7:
                return None                              # a cuff, a strap, armour
            before = area
            ring = _round(curve, sides, np.pi / sides, np.array([place @ u, place @ v]))
            ring = ring[:, :1] * u + ring[:, 1:] * v + (centre @ way) * way
            if laid and (((ring - planes[-1][0]) @ planes[-1][1]).min() <= 0
                         or ((laid[-1] - centre) @ way).max() >= 0):
                return None                              # rings that cross at a sharp bend
            laid.append(ring)
            planes.append((centre, way, section, ring))
        points = np.concatenate(laid)
        triangles = _outward(points, _skin(rings, sides, points))
        # Both open ends first, as the cut has them.
        order = np.r_[np.arange(sides), np.arange(len(points) - sides, len(points)),
                      np.arange(sides, len(points) - sides)]
        number = np.empty(len(order), np.int64)
        number[order] = np.arange(len(order))
        return points[order], number[triangles], planes[0], planes[-1]


def _middle_and_area(curve, way):
    """The middle of a closed curve's length, and the area inside it."""
    import numpy as np
    after = np.roll(curve, -1, axis=0)
    weight = np.linalg.norm(after - curve, axis=1)
    middle = ((curve + after) / 2 * weight[:, None]).sum(axis=0) / max(float(weight.sum()), 1e-30)
    return middle, abs(float(np.cross(curve - middle, after - middle).sum(axis=0) @ way)) / 2


# ---------------------------------------------------------------------------
# The finished mesh, fitted to the sculpt
# ---------------------------------------------------------------------------

#: How often every point is moved to where the triangles round it lie closest to
#: the sculpt, and how many places on the sculpt that is measured at.
FIT_ROUNDS = 5
FIT_SAMPLES = (20, 30000, 150000)           # per triangle, at least, at most
#: No point ends further off the sculpt than this share of its height.
FIT_OFF = 0.0012
#: Past this many triangles it makes no difference worth the wait.
FIT_MOST = 9000
FIT_STIFF = 0.06                            # neighbours move alike
FIT_SLIDE = 0.04                            # along the surface, against across it


def _unit(vectors):
    import numpy as np
    return vectors / np.maximum(np.linalg.norm(vectors, axis=-1, keepdims=True), 1e-30)


def _normals(points, faces):
    import numpy as np
    corner = points[faces]
    return np.cross(corner[:, 1] - corner[:, 0], corner[:, 2] - corner[:, 0])


def _nearest_facing(at, facing, points, faces, reach: float, closest):
    """For each place with its normal: the nearest triangle that faces its way
    (-1 further than ``reach``), the corner weights of the nearest point, and how
    far it is."""
    import numpy as np
    from scipy.spatial import cKDTree
    corner = points[faces]
    normal = _unit(_normals(points, faces))
    grid = np.array([(i, j, 4 - i - j) for i in range(5) for j in range(5 - i)]) / 4
    grid = grid * 0.94 + 0.02
    spots = np.einsum("sk,fkc->fsc", grid, corner)
    # A normal counts as distance too, so that thin things keep their sides apart.
    scale = 2 * reach
    tree = cKDTree(np.c_[spots.reshape(-1, 3), np.repeat(normal, len(grid), axis=0) * scale])
    out, share, far = np.full(len(at), -1, np.int64), np.zeros((len(at), 3)), np.full(len(at), reach)
    for start in range(0, len(at), 40000):
        q, n = at[start:start + 40000], facing[start:start + 40000]
        _, found = tree.query(np.c_[q, n * scale], k=6, workers=-1)
        near = found // len(grid)
        a = corner[near, 0]
        ab, ac = corner[near, 1] - a, corner[near, 2] - a
        v, w = closest(a - q[:, None], ab, ac)
        gap = np.linalg.norm(a + v[..., None] * ab + w[..., None] * ac - q[:, None], axis=2)
        turned = np.einsum("nkc,nc->nk", normal[near], n)
        gap = np.where(np.isfinite(gap) & (turned > 0.35), gap, np.inf)
        best = gap.argmin(axis=1)
        row = np.arange(len(q))
        fine = gap[row, best] < reach
        out[start:start + len(q)] = np.where(fine, near[row, best], -1)
        far[start:start + len(q)] = np.minimum(gap[row, best], reach)
        v, w = v[row, best], w[row, best]
        share[start:start + len(q)] = np.nan_to_num(np.c_[1 - v - w, v, w])
    return out, share, far


def _keep_facing(points, step, faces, first) -> bool:
    """``step`` made shorter where it would turn a triangle far from the way it
    faced to begin with (``first``, its normal), or press it flat; whether any was."""
    import numpy as np
    big = np.linalg.norm(first, axis=1)
    for turn in range(16):
        made = _normals(points + step, faces)
        now = np.linalg.norm(made, axis=1)
        bad = ((made * first).sum(axis=1) < 0.5 * big * now) | (now < 0.3 * big)
        bad &= step[faces].any(axis=(1, 2))
        if not bad.any():
            return turn > 0
        step[np.unique(faces[bad])] *= 0.5 if turn < 8 else 0.0
    step[:] = 0.0
    return True


def fit(points, faces, sculpt_points, sculpt_faces, held, size: float, closest):
    """``points`` moved so that the triangles between them lie closest to the
    sculpt; the triangles stay as they are. A reducer leaves its points on the
    sculpt, and flat triangles between points on a round form all lie inside it.
    No point goes far off the sculpt for it, or the tip of an ear runs out past
    the ear.
    ``held`` (bool per point) stay; nothing is turned over."""
    import numpy as np
    from scipy.sparse import bmat, coo_matrix, diags, identity
    from scipy.sparse.linalg import splu
    from scipy.spatial import cKDTree
    points = np.array(points, np.float64)
    random = np.random.default_rng(0)
    area = np.linalg.norm(_normals(sculpt_points, sculpt_faces), axis=1)
    count = int(np.clip(FIT_SAMPLES[0] * len(faces), *FIT_SAMPLES[1:]))
    chance = area / area.sum()
    face = random.choice(len(sculpt_faces), count, p=chance)
    r = random.random((count, 2))
    r = np.where(r.sum(axis=1, keepdims=True) > 1, 1 - r, r)
    corner = sculpt_points[sculpt_faces[face]]
    at = corner[:, 0] + r[:, :1] * (corner[:, 1] - corner[:, 0]) + r[:, 1:] * (corner[:, 2] - corner[:, 0])
    facing = _unit(_normals(sculpt_points, sculpt_faces[face]))
    free = np.flatnonzero(~held)
    place = np.full(len(points), -1)
    place[free] = np.arange(len(free))
    edges = _edges(faces)
    links = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(len(points),) * 2)
    links = links + links.T
    even = (diags(np.asarray(links.sum(axis=1)).ravel()) - links).tocsr()[free][:, free]
    first = _normals(points, faces)
    reach = 0.02 * size
    found = _nearest_facing(at, facing, points, faces, reach, closest)
    # The sculpt's surface itself, for the points: how far each is off it.
    corner = sculpt_points[sculpt_faces]
    middles = cKDTree(corner.mean(axis=1))

    def surface(p):
        nearest = middles.query(p, k=min(16, len(corner)), workers=-1)[1].reshape(len(p), -1)
        a = corner[nearest, 0]
        ab, ac = corner[nearest, 1] - a, corner[nearest, 2] - a
        v, w = closest(a - p[:, None], ab, ac)
        spot = a + v[..., None] * ab + w[..., None] * ac
        gap = np.nan_to_num(np.linalg.norm(spot - p[:, None], axis=2), nan=np.inf)
        best = gap.argmin(axis=1)
        return spot[np.arange(len(p)), best], gap[np.arange(len(p)), best]
    allowed = np.maximum(surface(points[free])[1], FIT_OFF * size)
    for turn in range(FIT_ROUNDS):
        near, share, far = found
        got = near >= 0
        tri, w = faces[near[got]], share[got]
        q, n = at[got], facing[got]
        off = q - np.einsum("nk,nkc->nc", w, points[tri])
        rows = np.repeat(np.arange(len(q)), 3)
        hold = place[tri].ravel()
        mine = hold >= 0
        each = np.bincount(near[got], minlength=len(faces))[near[got]]
        weight = 1.0 / np.maximum(each, 4)                       # every triangle alike
        size_of = np.sqrt(np.linalg.norm(first, axis=1))
        size_of /= size_of.mean()
        weight = weight * size_of[near[got]]
        base = coo_matrix((w.ravel()[mine], (rows[mine], hold[mine])), shape=(len(q), len(free))).tocsr()
        # Across the surface in full, along it only a little: a matrix of 3 x 3 blocks.
        blocks = [[None] * 3 for _ in range(3)]
        right = []
        for i in range(3):
            for j in range(i, 3):
                m = weight * ((1 - FIT_SLIDE) * n[:, i] * n[:, j] + (FIT_SLIDE if i == j else 0.0))
                block = base.T @ diags(m) @ base
                blocks[i][j] = block
                if i != j:
                    blocks[j][i] = block
            pull = weight * ((1 - FIT_SLIDE) * n[:, i] * (n * off).sum(axis=1) + FIT_SLIDE * off[:, i])
            right.append(base.T @ pull)
        level = FIT_STIFF / (turn + 1)
        for i in range(3):
            blocks[i][i] = blocks[i][i] + level * even / 6 + 1e-3 * identity(len(free))
        move = splu(bmat(blocks).tocsc()).solve(np.concatenate(right)).reshape(3, -1).T
        most = 0.01 * size
        long_ = np.linalg.norm(move, axis=1, keepdims=True)
        move *= np.minimum(1.0, most / np.maximum(long_, 1e-30))
        step = np.zeros_like(points)
        aim = points[free] + move
        spot, gap = surface(aim)
        aim = spot + (aim - spot) * np.minimum(1.0, allowed / np.maximum(gap, 1e-30))[:, None]
        step[free] = aim - points[free]
        _keep_facing(points, step, faces, first)
        # Only where the places round a point come nearer for it.
        for _ in range(3):
            found = _nearest_facing(at, facing, points + step, faces, reach, closest)
            gain = found[2] ** 2 - far ** 2
            score = np.zeros(len(points))
            for index in (near, found[0]):
                on = index >= 0
                for k in range(3):
                    score += np.bincount(faces[index[on], k], gain[on], minlength=len(points))
            worse = (score > 0) & step.any(axis=1)
            if not worse.any():
                break
            step[worse] = 0.0
        else:
            found = _nearest_facing(at, facing, points + step, faces, reach, closest)
        shorter = _keep_facing(points, step, faces, first)
        points += step
        if shorter and turn + 1 < FIT_ROUNDS:
            found = _nearest_facing(at, facing, points, faces, reach, closest)
    return points


# ---------------------------------------------------------------------------
# Finding a face
# ---------------------------------------------------------------------------

#: The points the finder gives, in units of the distance between the eyes, from
#: the point between them, on the average face: first those of one side and the
#: middle, then the other side's. tools/train_face_finder.py has the same list.
FACE_POINTS = ("eye_in", "eye_out", "lid_up", "lid_low", "nasion", "nose_tip", "nose_base", "ala",
               "mouth", "corner", "lip_up", "lip_low", "chin", "jawtip", "jaw", "brow", "forehead",
               "cheek", "side")
FACE_MIDDLE = ("nasion", "nose_tip", "nose_base", "mouth", "lip_up", "lip_low", "chin", "jawtip",
               "forehead")
FACE_SIDES = tuple(name for name in FACE_POINTS if name not in FACE_MIDDLE)
FACE_PICTURE = 128          # texels across the picture the finder looks at ...
FACE_SPAN = 3.4             # ... which is this many eye distances wide ...
FACE_LOWER = 0.55           # ... and centred this many below the eyes
_finder = None
_layouts: dict = {}


def _load_finder():
    """The regression's numbers (engine/face_finder.npz): five steps, each a mean
    and a matrix in two factors, the larger as whole numbers of a scale."""
    global _finder
    if _finder is None:
        import numpy as np
        with np.load(Path(__file__).with_name("face_finder.npz"), allow_pickle=False) as data:
            read = {name: data[name] for name in data.files}
        _finder = {
            "mean": read["mean"].astype(np.float64), "average": read["average"].astype(np.float64),
            "picture": read["picture"].astype(np.float64), "reach": read["reach"].astype(np.float64),
            "steps": [(read[f"mean{k}"] / 127.0, read[f"left{k}"].astype(np.float64) * read[f"scale{k}"],
                       read[f"right{k}"].astype(np.float64), read[f"offset{k}"].astype(np.float64))
                      for k in range(5)],
        }
    return _finder


class _View:
    """A mesh looked at from the front (a yaw about the up axis): which triangle
    is seen where."""

    def __init__(self, positions, faces):
        import numpy as np
        self.positions, self.faces = positions, faces
        a, b, c = (positions[faces[:, k]] for k in range(3))
        normal = np.cross(b - a, c - a)
        smooth = np.zeros_like(positions)
        for k in range(3):
            np.add.at(smooth, faces[:, k], normal)
        smooth /= np.maximum(np.linalg.norm(smooth, axis=1), 1e-20)[:, None]
        normal = smooth[faces].mean(axis=1)
        self.normal = normal / np.maximum(np.linalg.norm(normal, axis=1), 1e-20)[:, None]

    @staticmethod
    def axes(yaw: float):
        """(right, towards the viewer)"""
        import numpy as np
        return (np.array([np.cos(yaw), 0.0, -np.sin(yaw)]), np.array([np.sin(yaw), 0.0, np.cos(yaw)]))

    def seen(self, yaw: float, centre, unit: float, wide: int, high: int):
        """The triangle in front at every texel (-1: none), row 0 at the top;
        ``unit`` is one texel's size."""
        import numpy as np
        right, front = self.axes(yaw)
        x = (self.positions @ right - centre[0]) / unit + wide / 2
        y = high / 2 - (self.positions[:, 1] - centre[1]) / unit
        z = self.positions @ front
        fx, fy, fz = x[self.faces], y[self.faces], z[self.faces]
        x0 = np.clip(np.floor(fx.min(axis=1)), 0, wide).astype(np.int64)
        x1 = np.clip(np.ceil(fx.max(axis=1)), 0, wide).astype(np.int64)
        y0 = np.clip(np.floor(fy.min(axis=1)), 0, high).astype(np.int64)
        y1 = np.clip(np.ceil(fy.max(axis=1)), 0, high).astype(np.int64)
        double = ((fx[:, 1] - fx[:, 0]) * (fy[:, 2] - fy[:, 0])
                  - (fx[:, 2] - fx[:, 0]) * (fy[:, 1] - fy[:, 0]))
        texels = np.maximum(x1 - x0, 0) * np.maximum(y1 - y0, 0)
        some = np.flatnonzero((texels > 0) & (np.abs(double) > 1e-12))
        image = np.full(wide * high, -1, np.int64)
        depth = np.full(wide * high, -np.inf)
        total = np.cumsum(texels[some])
        for block in np.split(some, np.searchsorted(total, np.arange(2_000_000, total[-1] if len(
                total) else 0, 2_000_000))):
            if not len(block):
                continue
            count = texels[block]
            tri = np.repeat(block, count)
            step = np.arange(len(tri)) - np.repeat(np.cumsum(count) - count, count)
            width = (x1 - x0)[tri]
            px, py = x0[tri] + step % width, y0[tri] + step // width
            ax, ay = px + 0.5 - fx[tri, 0], py + 0.5 - fy[tri, 0]
            u = (ax * (fy[tri, 2] - fy[tri, 0]) - (fx[tri, 2] - fx[tri, 0]) * ay) / double[tri]
            v = ((fx[tri, 1] - fx[tri, 0]) * ay - ax * (fy[tri, 1] - fy[tri, 0])) / double[tri]
            deep = fz[tri, 0] + u * (fz[tri, 1] - fz[tri, 0]) + v * (fz[tri, 2] - fz[tri, 0])
            place = py * wide + px
            ok = (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (deep > depth[place])
            tri, place, deep = tri[ok], place[ok], deep[ok]
            order = np.argsort(deep, kind="stable")          # the nearest is written last
            image[place[order]], depth[place[order]] = tri[order], deep[order]
        return image.reshape(high, wide)

    def slopes(self, yaw: float, centre, unit: float, wide: int, high: int):
        """(high, wide, 2): how far the surface leans to the right and up."""
        import numpy as np
        right, front = self.axes(yaw)
        seen = self.seen(yaw, centre, unit, wide, high)
        out = np.zeros((high, wide, 2))
        hit = seen >= 0
        normal = self.normal[seen[hit]]
        out[hit] = np.c_[normal @ right, normal[:, 1]] * ((normal @ front) > 0)[:, None]
        return out


def _shrink(picture, times: int):
    high, wide = picture.shape[0] // times, picture.shape[1] // times
    return picture[:high * times, :wide * times].reshape(high, times, wide, times, -1).mean(axis=(1, 3))


def _look(picture, points, number: int, reach: float):
    """What one step of the regression is shown: the whole picture small (step
    0), then 9 x 9 samples round each point, ``reach`` of the eye distance
    apart at their widest."""
    import numpy as np
    size = picture.shape[0]
    if number == 0:
        return _shrink(picture, size // 16).ravel()
    offset = np.arange(-4, 5) * reach * 1.6 / FACE_SPAN
    gx, gy = (g.ravel() for g in np.meshgrid(offset, offset))
    x = (points[:, :1] + gx) * size - 0.5
    y = (points[:, 1:] + gy) * size - 0.5
    x0 = np.clip(np.floor(x).astype(int), 0, size - 2)
    y0 = np.clip(np.floor(y).astype(int), 0, size - 2)
    fx, fy = np.clip(x - x0, 0, 1)[..., None], np.clip(y - y0, 0, 1)[..., None]
    return (picture[y0, x0] * (1 - fx) * (1 - fy) + picture[y0, x0 + 1] * fx * (1 - fy)
            + picture[y0 + 1, x0] * (1 - fx) * fy + picture[y0 + 1, x0 + 1] * fx * fy).ravel()


def _follow(view, yaw: float, centre, apart: float, rounds: int = 2):
    """The features from a first guess of where the eyes are and how far apart:
    (points across/up, middle of the eyes, their distance, how much it looks like
    a face, the same for its fine relief: likeness and strength) or None."""
    import numpy as np
    finder = _load_finder()
    size, count = FACE_PICTURE, len(FACE_POINTS)
    for _ in range(rounds):
        unit = FACE_SPAN * apart / size
        picture = _shrink(view.slopes(yaw, (centre[0], centre[1] - FACE_LOWER * apart), unit / 2,
                                      2 * size, 2 * size), 2)
        points = finder["mean"].copy()
        looked = None
        for number, (mean, left, right, shift) in enumerate(finder["steps"]):
            looked = _look(picture, points, number, finder["reach"][number])
            points = points + (((looked - mean) @ left) @ right + shift).reshape(points.shape)
        flat = np.c_[(points[:, 0] - 0.5) * FACE_SPAN * apart + centre[0],
                     (0.5 - points[:, 1]) * FACE_SPAN * apart + centre[1] - FACE_LOWER * apart]
        eyes = (flat[0] + flat[1]) / 2, (flat[count] + flat[count + 1]) / 2
        centre, new = (eyes[0] + eyes[1]) / 2, float(np.linalg.norm(eyes[0] - eyes[1]))
        if not np.isfinite(new) or not 0.5 < new / apart < 2:
            return None
        apart = new
    mean = finder["steps"][-1][0]
    alike = float(looked @ mean / max((looked @ looked) * (mean @ mean), 1e-20) ** 0.5)
    # The head's round shape alone gives a robot's blank plate 0.8: what is left
    # with it taken out - lids, nostrils, lips - and how strong it is, say more.
    fine = (looked.reshape(-1, 81, 2) - looked.reshape(-1, 81, 2).mean(axis=1, keepdims=True)).ravel()
    known = (mean.reshape(-1, 81, 2) - mean.reshape(-1, 81, 2).mean(axis=1, keepdims=True)).ravel()
    relief = (float(fine @ known / max((fine @ fine) * (known @ known), 1e-20) ** 0.5),
              float(fine @ known / (known @ known)))
    return flat, centre, apart, alike, relief


def _find_face(view):
    """(how sure, yaw, points, middle of the eyes, their distance) or None. The
    average face is looked for at twelve sizes from four sides; the best few
    places are followed up."""
    import numpy as np
    from scipy.signal import fftconvolve
    finder = _load_finder()
    pattern = finder["picture"] - finder["picture"].mean(axis=(0, 1))
    size = pattern.shape[0]
    strength = float((pattern ** 2).sum() ** 0.5)
    low, high = view.positions.min(axis=0), view.positions.max(axis=0)
    height = float(high[1] - low[1])
    if height <= 0:
        return None
    places = []
    for yaw in np.radians([0, 90, 180, 270]):
        across = view.positions @ view.axes(yaw)[0]
        middle = np.array([(across.min() + across.max()) / 2, (low[1] + high[1]) / 2])
        smallest = 0.09 * height
        unit = FACE_SPAN * smallest / size / 2
        margin = FACE_SPAN * 0.3 * height
        wide = int((np.ptp(across) + margin) / unit) + 1
        tall = int((height + margin) / unit) + 1
        if wide * tall > 6_000_000:
            continue
        picture = view.slopes(yaw, middle, unit, wide, tall)
        table = np.zeros((tall + 1, wide + 1, 2))
        table[1:, 1:] = picture.cumsum(axis=0).cumsum(axis=1)
        for apart in np.geomspace(smallest, 0.42 * height, 12):
            texel = FACE_SPAN * apart / size / unit              # this size's texel in the picture's
            columns = np.arange(int(wide / texel) + 1) * texel
            rows = np.arange(int(tall / texel) + 1) * texel
            if len(columns) <= size + 1 or len(rows) <= size + 1:
                continue
            r0 = np.minimum(rows.astype(int), tall - 1)
            c0 = np.minimum(columns.astype(int), wide - 1)
            fr, fc = (rows - r0)[:, None, None], (columns - c0)[None, :, None]
            at = ((table[r0][:, c0] * (1 - fr) + table[r0 + 1][:, c0] * fr) * (1 - fc)
                  + (table[r0][:, c0 + 1] * (1 - fr) + table[r0 + 1][:, c0 + 1] * fr) * fc)
            small = (at[1:, 1:] - at[:-1, 1:] - at[1:, :-1] + at[:-1, :-1]) / texel ** 2
            match = sum(fftconvolve(small[..., k], pattern[::-1, ::-1, k], "valid") for k in (0, 1))
            box = np.ones((size, size))
            sums = [fftconvolve(small[..., k], box, "valid") for k in (0, 1)]
            squares = sum(fftconvolve(small[..., k] ** 2, box, "valid") for k in (0, 1))
            spread = squares - sum(s ** 2 for s in sums) / size ** 2
            score = match / np.sqrt(np.maximum(spread, 1e-3 * size ** 2)) / strength
            for _ in range(2):
                y, x = np.unravel_index(int(np.argmax(score)), score.shape)
                places.append((float(score[y, x]), yaw, (
                    middle[0] + ((x + size / 2) * texel - wide / 2) * unit,
                    middle[1] + (tall / 2 - (y + size / 2) * texel) * unit + FACE_LOWER * apart), apart))
                score[max(0, y - 6):y + 7, max(0, x - 6):x + 7] = -1
    places.sort(key=lambda place: -place[0])
    best = None
    for _, yaw, centre, apart in places[:5]:
        found = _follow(view, yaw, np.array(centre), apart)
        if found is not None and (best is None or found[3] > best[0]):
            best = (found[3], yaw, *found[:3])
    if best is None:
        return None
    first = best
    for turn in np.radians([-12, -6, 6, 12]):        # more like one from a little to the side?
        found = _follow(view, first[1] + turn, first[3], first[4])
        if found is not None and found[3] > best[0] + 0.004:
            best = (found[3], first[1] + turn, *found[:3])
    return best


# ---------------------------------------------------------------------------
# The face's layout
# ---------------------------------------------------------------------------

def _average_face():
    """The finder's points on the average face: (name -> point, both sides)."""
    import numpy as np
    points = _load_finder()["average"]
    named = {name: points[k].copy() for k, name in enumerate(FACE_POINTS)}
    for name in FACE_MIDDLE:
        named[name][0] = 0.0
    other = np.array([named[name] * [-1, 1] for name in FACE_SIDES])
    return named, np.r_[np.array([named[name] for name in FACE_POINTS]), other]


def _double_area(a, b, c):
    """Twice the area of 2D triangles, negative where they turn clockwise."""
    return (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])


def _inside(points, polygon):
    """Whether each 2D point is inside the polygon."""
    import numpy as np
    after = np.roll(polygon, -1, axis=0)
    x, y = points[:, :1], points[:, 1:]
    level = (polygon[:, 1] > y) != (after[:, 1] > y)
    rise = np.where(after[:, 1] == polygon[:, 1], 1e-12, after[:, 1] - polygon[:, 1])
    return (level & (x < (after[:, 0] - polygon[:, 0]) * (y - polygon[:, 1]) / rise + polygon[:, 0])
            ).sum(axis=1) % 2 == 1


def _draw_half(kind: int):
    """Half a face, x >= 0, in units of the average face: (points, lines) - a line
    is (name, point numbers, closed) and must be edges of the mesh. Two kinds:
    1 is the plainest that still has an eye, a nose and a mouth."""
    import numpy as np
    at, _ = _average_face()
    fine = kind == 2
    points, lines = [], []

    def add(new, name="", closed=False):
        numbers = []
        for p in new:
            same = [k for k, q in enumerate(points) if np.hypot(q[0] - p[0], q[1] - p[1]) < 1e-3]
            if not same:
                points.append((float(p[0]), float(p[1])))
            numbers.append(same[0] if same else len(points) - 1)
        if name:
            lines.append((name, numbers, closed))

    # The eye: the lids' edge, and loops round it that a blink folds along.
    eye = (at["eye_in"] + at["eye_out"]) / 2
    half = (at["eye_out"][0] - at["eye_in"][0]) / 2
    up, down = at["lid_up"][1] - eye[1], eye[1] - at["lid_low"][1]
    angles = 2 * np.pi * np.arange(8 if fine else 6) / (8 if fine else 6)

    def lid(wide, tall, more=0.0):
        rise = np.sin(angles)
        return np.c_[eye[0] + half * wide * np.cos(angles),
                     eye[1] + np.where(rise > 0, (up * tall + more) * rise, (down * tall + more) * rise)]
    add(lid(1, 1.05), "lid", True)
    if fine:
        add([eye + [-half * .45, 0], eye + [half * .45, 0]], "pupil")
    add(lid(1.45, 1.0, .085), "socket", True)
    if fine:
        outer = lid(1.95, 1.0, .20)
        outer[:, 0] = np.maximum(outer[:, 0], .10)
        add(outer, "orbit", True)
    # The mouth: the line between the lips, the lips, and a loop round them.
    mouth, corner, upper, lower = at["mouth"], at["corner"], at["lip_up"], at["lip_low"]
    wide = corner[0]
    if fine:
        add([mouth, (wide * .35, mouth[1]), (wide * .7, mouth[1]), corner], "mouth")
        add([upper, (wide * .33, upper[1] + .012), (wide * .7, upper[1] - .05), corner], "upper lip")
        add([lower, (wide * .38, lower[1] + .01), (wide * .73, lower[1] + .09), corner], "lower lip")
    else:
        add([mouth, (wide * .55, mouth[1]), corner], "mouth")
        add([upper, (wide * .5, upper[1] - .005), corner], "upper lip")
        add([lower, (wide * .55, lower[1] + .04), corner], "lower lip")
    under, wing, tip, root = at["nose_base"], at["ala"], at["nose_tip"], at["nasion"]
    around = [under, (wing[0] * .86, under[1]), (wide * 1.42, corner[1] + .09),
              (wide * 1.42, corner[1] - .14), (wide * .8, lower[1] - .14), (0, lower[1] - .17)]
    if fine:
        around[-2:-2] = [(wide * 1.22, lower[1] - .07)]
        around.insert(2, (wide * 1.2, corner[1] + .26))
    add(around, "muzzle")
    # The nose: its bridge, its side, its wing.
    bridge = (root[1] + tip[1]) / 2
    add([root, (0, bridge + .03), tip, under], "bridge")
    add([(.095, root[1]), (.13, bridge + .02), (wing[0] * .72, tip[1] + .09), (wing[0] * .9, tip[1]),
         (wing[0] * .86, under[1])], "nose side")
    add([(wing[0] * .5, tip[1] - .035), (wing[0] * 1.34, tip[1] + .03), (wing[0], tip[1] + .17)])
    if fine:
        add([(0, root[1] * .25 + tip[1] * .75 + .03), (wing[0] * .45, tip[1] + .08), (.25, bridge + .03)])
    # Brow, cheek and chin.
    brow = at["brow"]
    add([(0, brow[1] + .03), (.2, brow[1] + .06), (brow[0], brow[1] + .15), (.78, brow[1] + .09)], "brow")
    add([(.70, -.48), (.95 if fine else .92, -.12), (.62, -.95), (0, at["chin"][1] + .02),
         (.25, at["chin"][1] + .08)])
    if fine:
        add([(.46, -.42), (.82, -.72), (.42, -1.52), (.62, -1.28), (0, .6), (.3, .62), (.62, .58),
             (.2, -1.6)])
    end = (0, at["jawtip"][1] - .04)
    if fine:
        rim = [(0, .95), (.2, .94), (.41, .89), (.62, .78), (.8, .62), (.94, .40), (1.03, .14),
               (1.07, -.12), (1.05, -.4), (1.0, -.66), (.94, -.92), (.85, -1.17), (.73, -1.4),
               (.57, -1.6), (.38, -1.76), (.19, -1.85), end]
    else:
        rim = [(0, .92), (.38, .88), (.74, .66), (.97, .30), (1.06, -.12), (1.0, -.62), (.88, -1.08),
               (.68, -1.47), (.38, -1.76), end]
    add(rim, "rim")
    return np.array(points), lines


def _with_lines(points, triangles, lines):
    """A triangulation with every pair in ``lines`` made an edge, by turning the
    edges that cross it."""
    import numpy as np
    triangles = [tuple(int(v) for v in t) for t in triangles]

    def turn(a, b, c):
        a, b, c = points[a], points[b], points[c]
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    done = set()
    for a, b in lines:
        for _ in range(80):
            users: dict = {}
            for index, t in enumerate(triangles):
                for k in range(3):
                    p, q = t[k], t[(k + 1) % 3]
                    users.setdefault((min(p, q), max(p, q)), []).append(index)
            if (min(a, b), max(a, b)) in users:
                break
            turned = False
            for edge, two in users.items():
                p, q = edge
                if len(two) != 2 or edge in done or {a, b} & {p, q}:
                    continue
                if turn(a, b, p) * turn(a, b, q) >= -1e-12 or turn(p, q, a) * turn(p, q, b) >= -1e-12:
                    continue
                c = next(v for v in triangles[two[0]] if v not in edge)
                d = next(v for v in triangles[two[1]] if v not in edge)
                if turn(c, d, p) * turn(c, d, q) < -1e-12:
                    for index, new in zip(two, ((c, d, q), (d, c, p))):
                        triangles[index] = new if turn(*new) > 0 else new[::-1]
                    turned = True
                    break
            if not turned:
                break
        done.add((min(a, b), max(a, b)))
    return np.array(triangles)


def _layout(kind: int, splits: int) -> dict:
    """The whole face's layout: points, faces, rim (closed), lids (two closed
    loops) with the loops round them (sockets), and the named lines, both sides together."""
    import numpy as np
    from scipy.spatial import Delaunay
    if (kind, splits) in _layouts:
        return _layouts[kind, splits]
    points, lines = _draw_half(kind)
    # A point that lies on a line's stretch becomes part of the line.
    whole = []
    for name, numbers, closed in lines:
        walk = numbers + numbers[:1] if closed else numbers
        out = []
        for a, b in zip(walk[:-1], walk[1:]):
            along = points[b] - points[a]
            t = (points - points[a]) @ along / (along @ along)
            off = np.abs((points[:, 0] - points[a, 0]) * along[1]
                         - (points[:, 1] - points[a, 1]) * along[0]) / np.linalg.norm(along)
            on = np.flatnonzero((t > 1e-6) & (t < 1 - 1e-6) & (off < 1e-6))
            out += [a, *on[np.argsort(t[on])].tolist()]
        whole.append((name, out if closed else out + [walk[-1]], closed))
    lines = whole
    rim = next(numbers for name, numbers, _ in lines if name == "rim")
    loose = np.setdiff1d(np.arange(len(points)), np.concatenate([line[1] for line in lines]))
    faces = np.zeros((0, 3), int)
    for turn in range(5):
        # The points on no line are evened out between their neighbours.
        if turn:
            pairs = _edges(faces)
            around = np.zeros((len(points), 2))
            times = np.zeros(len(points))
            for one, other in ((0, 1), (1, 0)):
                np.add.at(around, pairs[:, one], points[pairs[:, other]])
                np.add.at(times, pairs[:, one], 1)
            even = around / np.maximum(times, 1)[:, None]
            even[points[:, 0] == 0, 0] = 0.0
            points[loose] = 0.5 * points[loose] + 0.5 * even[loose]
        faces = Delaunay(points).simplices
        corner = points[faces]
        double = _double_area(corner[:, 0], corner[:, 1], corner[:, 2])
        faces = np.where((double < 0)[:, None], faces[:, ::-1], faces)[np.abs(double) > 1e-7]
        faces = faces[_inside(points[faces].mean(axis=1), points[rim])]
    pairs = [pair for _, numbers, closed in lines
             for pair in zip(numbers, numbers[1:] + (numbers[:1] if closed else []))]
    faces = _with_lines(points, faces, pairs)
    for _ in range(splits):
        # Each triangle in four; a line's new points follow the line's bend.
        bend = {}
        for name, numbers, closed in lines:
            count = len(numbers)
            for k in range(count if closed else count - 1):
                a, b = numbers[k], numbers[(k + 1) % count]

                def beyond(index, end, other):
                    if closed or 0 <= index < count:
                        return points[numbers[index % count]]
                    if points[end, 0] == 0:                  # over the middle: the mirror image
                        return points[other] * [-1, 1]
                    return 2 * points[end] - points[other]
                bend[min(a, b), max(a, b)] = (9 * (points[a] + points[b]) - beyond(k - 1, a, b)
                                              - beyond(k + 2, b, a)) / 16
        edges = _edges(faces)
        number = {(int(a), int(b)): len(points) + k for k, (a, b) in enumerate(edges)}
        new = np.array([bend.get((int(a), int(b)), (points[a] + points[b]) / 2) for a, b in edges])
        new[(points[edges, 0] == 0).all(axis=1), 0] = 0.0
        # A bend that would fold a triangle over is left straight.
        middles = (points[edges[:, 0]] + points[edges[:, 1]]) / 2
        place = np.array([[number[min(a, b), max(a, b)] - len(points) for a, b in (
            (t[0], t[1]), (t[1], t[2]), (t[2], t[0]))] for t in faces.tolist()])
        for _ in range(8):
            folded = np.zeros(len(faces), bool)
            ab, bc, ca = (new[place[:, k]] for k in range(3))
            whole = np.abs(_double_area(*(points[faces[:, k]] for k in range(3))))
            for three in ((points[faces[:, 0]], ab, ca), (ab, points[faces[:, 1]], bc),
                          (ca, bc, points[faces[:, 2]]), (ab, bc, ca)):
                folded |= _double_area(*three) < 0.05 * whole
            if not folded.any():
                break
            ease = np.unique(place[folded])
            new[ease] = (new[ease] + middles[ease]) / 2
        points = np.r_[points, new]

        def between(a, b):
            return number[min(a, b), max(a, b)]
        faces = np.array([t for a, b, c in faces.tolist() for t in (
            (a, between(a, b), between(c, a)), (between(a, b), b, between(b, c)),
            (between(c, a), between(b, c), c), (between(a, b), between(b, c), between(c, a)))])
        lines = [(name, [v for k in range(len(numbers)) for v in (
            [numbers[k]] + ([between(numbers[k], numbers[(k + 1) % len(numbers)])]
                            if closed or k + 1 < len(numbers) else []))], closed)
                 for name, numbers, closed in lines]
    used = np.unique(faces)
    renumber = np.full(len(points), -1)
    renumber[used] = np.arange(len(used))
    points, faces = points[used], renumber[faces]
    lines = {name: renumber[numbers] for name, numbers, _ in lines}
    # The other side.
    middle = points[:, 0] == 0
    mirror = np.arange(len(points))
    mirror[~middle] = len(points) + np.arange(int((~middle).sum()))
    both = np.r_[points, points[~middle] * [-1, 1]]
    rim = lines["rim"]
    made = {
        "points": both, "faces": np.r_[faces, mirror[faces][:, ::-1]],
        "rim": np.r_[rim, mirror[rim[::-1][1:-1]]],
        "lids": [lines["lid"], mirror[lines["lid"]]],
        "sockets": [lines["socket"], mirror[lines["socket"]]],
        "mouth": np.r_[mirror[lines["mouth"][::-1]], lines["mouth"][1:]],      # corner to corner
    }
    _layouts[kind, splits] = made
    return made


def _bend(source, target, points, smooth: float = 1e-3):
    """``points`` carried along by the smoothest bend that takes ``source`` to
    ``target`` (a thin plate)."""
    import numpy as np

    def kernel(a, b):
        square = ((a[:, None] - b[None]) ** 2).sum(axis=2)
        return 0.5 * square * np.log(np.maximum(square, 1e-30))
    count = len(source)
    system = np.zeros((count + 3, count + 3))
    system[:count, :count] = kernel(source, source) + smooth * np.eye(count)
    system[:count, count:] = np.c_[np.ones(count), source]
    system[count:, :count] = system[:count, count:].T
    weights = np.linalg.solve(system, np.r_[target, np.zeros((3, target.shape[1]))])
    return kernel(points, source) @ weights[:count] + np.c_[np.ones(len(points)), points] @ weights[count:]


def _even(points):
    """The finder's points with the two sides made each other's mirror image
    about the middle line (which may lean): a face's two halves then match."""
    import numpy as np
    points = points.copy()
    pairs = [(FACE_POINTS.index(name), len(FACE_POINTS) + k) for k, name in enumerate(FACE_SIDES)]
    middle = [FACE_POINTS.index(name) for name in FACE_MIDDLE]
    centres = np.r_[np.array([(points[a] + points[b]) / 2 for a, b in pairs]), points[middle]]
    level = centres[:, 1].mean()
    lean, across = np.polyfit(centres[:, 1] - level, centres[:, 0], 1)

    def line(y):
        return lean * (y - level) + across
    for a, b in pairs:
        reach = (abs(points[a, 0] - line(points[a, 1])) + abs(points[b, 0] - line(points[b, 1]))) / 2
        side = 1.0 if points[a, 0] >= points[b, 0] else -1.0
        for k, sign in ((a, side), (b, -side)):
            points[k, 0] = line(points[k, 1]) + sign * reach
    for k in middle:
        points[k, 0] = line(points[k, 1])
    return points


def _unfold(flat, faces, held, upright) -> None:
    """Flat triangles that were turned over, or squeezed to a line, opened again by
    moving their points as little as will do. ``held`` points stay; those of
    ``upright`` move up and down only."""
    import numpy as np
    free = np.ones(flat.shape)
    free[held] = 0.0
    free[upright, 0] = 0.0
    for _ in range(300):
        corner = flat[faces]
        area = _double_area(corner[:, 0], corner[:, 1], corner[:, 2])
        longest = ((corner - np.roll(corner, 1, axis=1)) ** 2).sum(axis=2).max(axis=1)
        bad = np.flatnonzero(area < 0.03 * longest)
        if not len(bad):
            return
        corner, points = corner[bad], faces[bad]
        across = np.roll(corner, -1, axis=1) - np.roll(corner, 1, axis=1)
        way = np.stack([across[..., 1], -across[..., 0]], axis=2) * free[points]
        need = (0.06 * longest[bad] - area[bad]) / np.maximum((way ** 2).sum(axis=(1, 2)), 1e-18)
        most = 0.1 * np.sqrt(longest[bad])[:, None, None]
        step = np.clip(way * need[:, None, None], -most, most)
        total, times = np.zeros_like(flat), np.zeros(len(flat))
        np.add.at(total, points, step)
        np.add.at(times, points, 1)
        flat += total / np.maximum(times, 1)[:, None]


def _upper_edge(shape):
    """The upper edge of a lid's loop as (places across, heights), in order."""
    import numpy as np
    across, height = shape
    upper = np.flatnonzero(height > -1e-6)
    upper = upper[np.argsort(across[upper])]
    return across[upper], np.maximum(height[upper], 1e-3)


class _Face:
    """A face that was found: the skin seen from the front, and the bend from the
    average face to it."""

    def __init__(self, view, found):
        import numpy as np
        self.sure, self.yaw, points, eyes, self.apart = found
        self.right, self.front = view.axes(self.yaw)
        self.up = np.array([0.0, 1.0, 0.0])
        self.target = _even(points)
        self.size = 768
        self.unit = 4.6 * self.apart / self.size
        self.centre = np.array([eyes[0], eyes[1] - 0.45 * self.apart])
        # The skin alone: hair, a hat, glasses and eyeballs are pieces of their own.
        seen = view.seen(self.yaw, self.centre, self.unit, self.size, self.size)
        ask = [FACE_POINTS.index(name) for name in ("nose_tip", "nose_base", "cheek", "chin")]
        ask.append(len(FACE_POINTS) + FACE_SIDES.index("cheek"))
        hit = self._texel(seen, self.target[ask])
        self.skin = None
        if (hit >= 0).sum() < 3:
            return
        label = _labels(len(view.positions), view.faces)
        main = np.bincount(label[view.faces[hit[hit >= 0], 0]]).argmax()
        self.skin = _View(view.positions, view.faces[label[view.faces[:, 0]] == main])
        self.seen = self.skin.seen(self.yaw, self.centre, self.unit, self.size, self.size)
        first = len(FACE_POINTS)
        self.eyes = [self.target[k:k + 2].mean(axis=0) for k in (0, first)]
        self.balls = [self._eyeball(view, label, main, eye) for eye in self.eyes]
        self.openings = self._openings(view, label, main)
        self.ears = [ear for ear in (_Ear(self, view, label, main, turn) for turn in (90, -90))
                     if ear.outline is not None]

    def _eyeball(self, view, label, main: int, eye):
        """(piece, centre, radius, its points) of the eyeball behind one eye: the
        one piece there that is round and of an eye's size; None when there is
        none, or several (an iris or a cornea of its own is left as it is)."""
        import numpy as np
        found = []
        place = np.c_[view.positions @ self.right, view.positions[:, 1]]
        near = np.linalg.norm(place - eye, axis=1) < 0.22 * self.apart
        for piece in np.unique(label[near & (label != main)]):
            points = view.positions[label == piece]
            if len(points) < 12 or float(np.ptp(points, axis=0).max()) > 0.8 * self.apart:
                continue
            # The sphere closest to its points.
            middle = points.mean(axis=0)
            q = points - middle
            answer = np.linalg.lstsq(np.c_[2 * q, np.ones(len(q))], (q ** 2).sum(axis=1), rcond=None)[0]
            centre = answer[:3]
            radius = float(max(answer[3] + centre @ centre, 0.0) ** 0.5)
            off = np.abs(np.linalg.norm(q - centre, axis=1) - radius)
            if 0.10 * self.apart < radius < 0.42 * self.apart and off.mean() < 0.08 * radius:
                found.append((int(piece), centre + middle, radius, points))
        return found[0] if len(found) == 1 else None

    def _openings(self, view, label, main: int):
        """The outline of each open eye, as heights of its upper and lower edge
        along the way from the inner corner to the outer: [(inner corner, outer
        corner, above, below)] or None for an eye that is closed or part of the
        skin. Traced whole on a picture of its own; two eyes that are nearly
        alike are given one shape, their mean."""
        import numpy as np
        from scipy import ndimage
        count, along = 512, np.linspace(0, 1, 33)
        unit = 1.0 * self.apart / count
        made = []
        for eye, ball, k in zip(self.eyes, self.balls, (0, len(FACE_POINTS))):
            keep = label[view.faces[:, 0]] == main
            if ball is not None:
                keep |= label[view.faces[:, 0]] == ball[0]
            sight = _View(view.positions, view.faces[keep])
            seen = sight.seen(self.yaw, eye, unit, count, count)
            if ball is not None:
                hole = (seen >= 0) & (label[sight.faces[seen, 0]] == ball[0])
            else:
                # What is seen through the lids is parted from them by a step in
                # depth, or by the end of the skin; an eye that is closed, or one
                # surface with its lids, has no such step all round.
                y, x = np.mgrid[:count, :count]
                flat = np.c_[eye[0] + (x.ravel() + 0.5 - count / 2) * unit,
                             eye[1] + (count / 2 - y.ravel() - 0.5) * unit]
                deep = self._behind(sight, seen.ravel(), flat).reshape(count, count)
                there = np.isfinite(deep)
                deep = np.where(there, deep, 0.0)
                step = (ndimage.maximum_filter(deep, 3) - ndimage.minimum_filter(deep, 3)
                        > 0.022 * self.apart)
                step |= ndimage.maximum_filter(there, 3) != ndimage.minimum_filter(there, 3)
                parts, _ = ndimage.label(~ndimage.binary_dilation(step, iterations=2))
                core = parts[count // 2 - 18:count // 2 + 18, count // 2 - 30:count // 2 + 30]
                if not (core > 0).any():
                    made.append(None)
                    continue
                hole = ndimage.binary_dilation(parts == np.bincount(core[core > 0]).argmax(), iterations=3)
            groups, number = ndimage.label(ndimage.binary_opening(hole, iterations=2))
            wide = abs(self.target[k, 0] - self.target[k + 1, 0])
            y, x = np.ogrid[:count, :count]
            middle = np.hypot((x - count / 2) * unit / (0.5 * wide), (y - count / 2) * unit / (0.3 * wide)) < 1
            if not number or not (groups[middle] > 0).any():
                made.append(None)
                continue
            best = np.bincount(groups[middle][groups[middle] > 0]).argmax()
            hole = ndimage.binary_fill_holes(groups == best)
            columns = np.flatnonzero(hole.any(axis=0))
            size = len(columns) * unit
            if not 0.5 * wide < size < 1.7 * wide or columns[0] == 0 or columns[-1] == count - 1 \
                    or hole.sum() * unit ** 2 < 0.10 * size ** 2:
                made.append(None)
                continue
            top = count / 2 - np.argmax(hole, axis=0)[columns]
            low = count / 2 - (count - np.argmax(hole[::-1], axis=0)[columns])
            top, low = (ndimage.uniform_filter1d(ndimage.median_filter(edge.astype(float), 9, mode="nearest"),
                                                 9, mode="nearest") for edge in (top, low))
            across = eye[0] + (columns + 0.5 - count / 2) * unit
            if self.target[k, 0] > self.target[k + 1, 0]:              # from the inner corner outwards
                across, top, low = across[::-1], top[::-1], low[::-1]
            at = np.linspace(0, 1, len(columns))
            top, low = (eye[1] + unit * np.interp(along, at, edge) for edge in (top, low))
            made.append([across[0], across[-1], top, low])
        if None not in made:
            # Heights from the line between the corners; the widths and the tilt too.
            shape = []
            for inner, outer, top, low in made:
                ends = (top[0] + low[0]) / 2, (top[-1] + low[-1]) / 2
                line = ends[0] + (ends[1] - ends[0]) * along
                shape.append((abs(outer - inner), ends[1] - ends[0], top - line, low - line, ends))
            one, two = shape
            tall = [float((s[2] - s[3]).mean()) for s in shape]
            if abs(one[0] - two[0]) < 0.25 * max(one[0], two[0]) and abs(tall[0] - tall[1]) < 0.35 * max(tall):
                wide, tilt, top, low = ((a + b) / 2 for a, b in zip(one[:4], two[:4]))
                level = [sum(s[4]) / 2 for s in shape]
                for k, (inner, outer, _, _) in enumerate(made):
                    middle, way = (inner + outer) / 2, 1.0 if outer > inner else -1.0
                    line = level[k] + tilt * (along - 0.5)
                    made[k] = [middle - way * wide / 2, middle + way * wide / 2, line + top, line + low]
        return made

    def _texel(self, seen, flat):
        import numpy as np
        x = np.clip((flat[:, 0] - self.centre[0]) / self.unit + self.size / 2, 0, self.size - 1)
        y = np.clip(self.size / 2 - (flat[:, 1] - self.centre[1]) / self.unit, 0, self.size - 1)
        return seen[y.astype(int), x.astype(int)]

    def _behind(self, view, hit, flat):
        """How far forward the triangles ``hit`` of a view are at the points
        ``flat`` (NaN: none)."""
        import numpy as np
        a, b, c = (view.positions[view.faces[hit, k]] for k in range(3))
        normal = np.cross(b - a, c - a)
        start = flat[:, :1] * self.right + flat[:, 1:] * self.up
        den = normal @ self.front
        deep = np.einsum("ij,ij->i", a - start, normal) / np.where(np.abs(den) < 1e-20, 1e-20, den)
        ends = np.stack([a @ self.front, b @ self.front, c @ self.front])
        return np.where(hit >= 0, np.clip(deep, ends.min(axis=0), ends.max(axis=0)), np.nan)

    def depth(self, flat):
        """How far forward the skin is behind each point of the view (NaN: no skin)."""
        return self._behind(self.skin, self._texel(self.seen, flat), flat)

    def _to_the_edge(self, flat, plan, lid, socket, opening) -> None:
        """The lid's points put on the edge of an open eye, each at its own share
        of the way from corner to corner, and the loop round it kept clear."""
        import numpy as np
        inner, outer, top, low = opening
        shape = np.abs(plan[lid, 0]), plan[lid, 1] - plan[lid, 1].mean()
        share = np.clip((shape[0] - shape[0].min()) / np.ptp(shape[0]), 0, 1)
        along = np.linspace(0, 1, len(top))
        edge = 0.012 * self.apart                       # on the skin, not on the brink
        height = np.where(shape[1] > 0, np.interp(share, along, top) + edge,
                          np.interp(share, along, low) - edge)
        corner = np.isin(np.arange(len(lid)), (share.argmin(), share.argmax()))
        height[corner] = np.interp(share, along, (top + low) / 2)[corner]
        before = flat[lid].mean(axis=0)
        way = np.where(corner, np.where(share < 0.5, -edge, edge), 0) * np.sign(outer - inner)
        flat[lid] = np.c_[inner + share * (outer - inner) + way, height]
        centre = flat[lid].mean(axis=0)
        flat[socket] += centre - before
        # What lies between the lids goes with them.
        within = np.flatnonzero(_inside(plan, plan[lid]))
        within = np.setdiff1d(within, lid)
        if len(within):
            wide, tall = np.abs(plan[within, 0]), plan[within, 1] - plan[lid, 1].mean()
            half = np.interp(wide, *_upper_edge(shape))
            t = np.clip((wide - shape[0].min()) / np.ptp(shape[0]), 0, 1)
            lift = np.clip(tall / np.maximum(half, 1e-9), -1, 1)
            above, below = np.interp(t, along, top), np.interp(t, along, low)
            flat[within] = np.c_[inner + t * (outer - inner),
                                 (above + below) / 2 + 0.9 * lift * (above - below) / 2]
        if len(socket) == len(lid):
            reach = np.linalg.norm(flat[lid] - centre, axis=1)
            ray = flat[socket] - centre
            long_ = np.maximum(np.linalg.norm(ray, axis=1), 1e-12)
            flat[socket] = centre + ray * (np.maximum(long_, np.maximum(
                1.22 * reach, reach + 0.05 * self.apart)) / long_)[:, None]

    def _round_ball(self, ball, sides: int, rings):
        """An eyeball as rings about the way the face looks: (points, faces)."""
        import numpy as np
        from scipy.spatial import cKDTree
        _, centre, radius, points = ball
        ray = points - centre
        long_ = np.linalg.norm(ray, axis=1)
        tree = cKDTree(ray / np.maximum(long_, 1e-12)[:, None])
        turn = 2 * np.pi * np.arange(sides) / sides + np.pi / sides
        out = [self.front]
        for angle in np.radians(rings):
            out += list(np.cos(angle) * self.front + np.sin(angle)
                        * (np.cos(turn)[:, None] * self.right + np.sin(turn)[:, None] * self.up))
        out = np.array(out)
        # As far out as the sculpt's ball in that direction (a cornea bulges), and
        # a little more: flat faces between points on a ball lie inside it.
        gap, near = tree.query(out, k=3)
        reach = np.where(gap[:, 0] < 0.25, long_[near].mean(axis=1), radius)
        step = np.radians(np.diff((0, *rings)).max()) / 2
        points = centre + out * (reach * (1 + 0.5 * (1 / np.cos(max(step, np.pi / sides)) - 1)))[:, None]
        faces = [(0, 1 + (j + 1) % sides, 1 + j) for j in range(sides)]
        faces += [tuple(1 + v for v in t) for t in _skin(len(rings), sides, points[1:])]
        last = 1 + (len(rings) - 1) * sides
        faces += [(last, last + j, last + j + 1) for j in range(1, sides - 1)]
        return points, _outward(points, faces)

    def _over_the_ball(self, flat, deep, faces, lid, socket, ball) -> None:
        """The skin round an eye brought forward where the ball would show
        through it."""
        import numpy as np
        view = _View(*ball)
        count = 256
        centre = flat[lid].mean(axis=0)
        unit = self.apart / count
        seen = view.seen(self.yaw, centre, unit, count, count)
        near = np.zeros(len(flat), bool)
        near[np.r_[lid, socket]] = True
        around = faces[near[faces].any(axis=1)]
        grid = np.array([(i, j, 6 - i - j) for i in range(7) for j in range(7 - i)]) / 6.0
        for _ in range(4):
            for face in around:
                at = grid @ flat[face]
                x = np.clip(((at[:, 0] - centre[0]) / unit + count / 2).astype(int), 0, count - 1)
                y = np.clip((count / 2 - (at[:, 1] - centre[1]) / unit).astype(int), 0, count - 1)
                short = self._behind(view, seen[y, x], at) + 0.006 * self.apart - grid @ deep[face]
                short = float(np.nanmax(np.r_[short, 0.0]))
                if short > 0:
                    deep[face] += min(short, 0.04 * self.apart)

    def _settle(self, flat, deep, faces, held):
        """The points' depths moved so that the triangles between them lie closest
        to the skin: points put exactly on a rounded form leave every triangle
        inside it, and the cheeks come out hollow. ``held`` points stay."""
        import numpy as np
        from scipy.sparse import coo_matrix, diags
        from scipy.sparse.linalg import spsolve
        grid = np.array([(i + 1 / 3, j + 1 / 3) for i in range(7) for j in range(7 - i)]) / 7
        grid = np.c_[grid, 1 - grid.sum(axis=1)]
        corner = flat[faces]
        side = corner[:, 1:] - corner[:, :1]
        area = np.abs(side[:, 0, 0] * side[:, 1, 1] - side[:, 0, 1] * side[:, 1, 0]) / 2
        found = self.depth(np.einsum("gk,fkc->fgc", grid, corner).reshape(-1, 2))
        guess = (deep[faces] @ grid.T).ravel()
        weight = np.repeat(area / len(grid), len(grid))
        # Not where the skin drops away: a nostril, a gap between the lips.
        weight = np.where(np.abs(np.nan_to_num(found, nan=1e30) - guess) < 0.12 * self.apart, weight, 0.0)
        rows = np.repeat(np.arange(len(found)), 3)
        columns = np.repeat(faces, len(grid), axis=0).ravel()
        share = coo_matrix((np.tile(grid, (len(faces), 1)).ravel(), (rows, columns)),
                           shape=(len(found), len(flat))).tocsr()
        pull = np.full(len(flat), 0.02 * float(area.mean()))
        pull[held] = 1e4 * float(area.sum())
        system = share.T @ diags(weight) @ share + diags(pull)
        moved = spsolve(system.tocsc(), share.T @ (weight * np.nan_to_num(found)) + pull * deep)
        limit = 0.08 * self.apart
        return deep + np.clip(moved - deep, -limit, limit)

    def _parted(self, flat, mouth):
        """The edges of the lips where they part along the line between them:
        (how far above, how far below each of the line's inner points; either
        may be negative), or None for a mouth that is closed."""
        import numpy as np
        line = flat[mouth[1:-1]]
        step = 0.01 * self.apart
        offsets = np.arange(-24, 25) * step
        deep = self.depth((line[:, None] + offsets[None, :, None] * [0, 1]).reshape(-1, 2))
        deep = deep.reshape(len(line), -1)
        with np.errstate(all="ignore"):
            lips = np.nanmax(deep, axis=1)[:, None]
            empty = np.isnan(deep) | (deep < lips - 0.14 * self.apart)
        above, below = np.zeros(len(line)), np.zeros(len(line))
        wide = np.zeros(len(line))
        for k, row in enumerate(empty):
            run = np.flatnonzero(np.diff(np.r_[False, row, False].astype(int)))
            if not len(run):
                continue
            start, end = run[::2], run[1::2]               # the widest gap that has lips on both sides
            inner = (start > 0) & (end < len(offsets))
            if inner.any():
                best = int(np.argmax(np.where(inner, end - start, 0)))
                below[k], above[k] = offsets[start[best] - 1], offsets[end[best]]
                wide[k] = above[k] - below[k] - step
        middle = len(line) // 4
        if float(np.median(wide[middle:len(line) - middle])) < 0.05 * self.apart:
            return None
        shut = wide == 0
        above[shut], below[shut] = 0.5 * step, -0.5 * step
        return above + 0.5 * step, -below + 0.5 * step

    def lay(self, kind: int, splits: int, size: float = 1.0, eyeball=(8, (32, 64, 98))):
        """The layout on this face: (points, faces, rim, eyeballs) or None where the
        skin does not reach far enough round (a tight hood, a mask). ``size`` draws
        the rim in; ``eyeball`` is how finely the balls are made, each given as
        (points, faces, centre, radius)."""
        import numpy as np
        layout = _layout(kind, splits)
        plan, faces, rim, lids = layout["points"], layout["faces"], layout["rim"], layout["lids"]
        source = _average_face()[1]
        middle = np.array([0.0, -0.35])
        # The rim is drawn in where the face turns away from the front, or ends.
        steps = np.linspace(0.78, 1.0, 23)
        spokes = middle + (plan[rim][:, None] - middle) * steps[None, :, None]
        flat = _bend(source, self.target, spokes.reshape(-1, 2))
        deep = self.depth(flat).reshape(len(rim), -1)
        flat = flat.reshape(len(rim), len(steps), 2)
        reach = np.ones(len(rim))
        for k in range(len(rim)):
            run = np.linalg.norm(np.diff(flat[k], axis=0), axis=1)
            with np.errstate(invalid="ignore"):
                steep = np.abs(np.diff(deep[k])) > 2.4 * run
            bad = np.isnan(deep[k]) | np.r_[False, steep]
            last = int(np.argmax(bad)) if bad.any() else len(steps)
            reach[k] = steps[last - 1] if last > 0 else 0.0
        reach = np.minimum(reach, (np.roll(reach, 1) + np.roll(reach, -1)) / 2 + 0.05)
        reach = np.minimum(reach, reach[(-np.arange(len(rim))) % len(rim)])
        if reach.min() < 0.7:
            return None
        reach *= size

        def angle(p):
            return np.arctan2(p[:, 1] - middle[1], p[:, 0] - middle[0])
        order = np.argsort(angle(plan[rim]))
        turns = angle(plan[rim])[order]
        turns = np.r_[turns - 2 * np.pi, turns, turns + 2 * np.pi]
        radius = np.linalg.norm(plan[rim] - middle, axis=1)[order]
        out = np.linalg.norm(plan - middle, axis=1) / np.interp(angle(plan), turns, np.tile(radius, 3))
        draw = np.interp(angle(plan), turns, np.tile(reach[order], 3))
        flat = _bend(source, self.target, middle + (plan - middle)
                     * (1 - (1 - draw) * np.clip(out, 0, 1) ** 3)[:, None])
        balls = [None if ball is None or opening is None else self._round_ball(ball, *eyeball)
                 for ball, opening in zip(self.balls, self.openings)]
        for lid, socket, opening in zip(lids, layout["sockets"], self.openings):
            if opening is not None:
                was = flat.copy()
                self._to_the_edge(flat, plan, lid, socket, opening)
                # The skin between and round the loops gives way evenly.
                moved = np.setdiff1d(np.flatnonzero((flat != was).any(axis=1)), rim)
                span = float(np.linalg.norm(plan[lid] - plan[lid].mean(axis=0), axis=1).max())
                free = np.linalg.norm(plan - plan[lid].mean(axis=0), axis=1) < 3.2 * span
                free[np.r_[moved, lid, socket, rim, layout["mouth"]]] = False
                free = np.flatnonzero(free)
                shift = flat - was
                pairs = _edges(faces)
                for _ in range(60 if len(free) else 0):
                    total, times = np.zeros_like(shift), np.zeros(len(shift))
                    for one, other in ((0, 1), (1, 0)):
                        np.add.at(total, pairs[:, one], shift[pairs[:, other]])
                        np.add.at(times, pairs[:, one], 1)
                    even = (total / np.maximum(times, 1)[:, None])[free]
                    even[plan[free, 0] == 0, 0] = 0.0             # the middle of the face stays there
                    shift[free] = even
                flat[free] = was[free] + shift[free]
        mouth = layout["mouth"]
        parted = self._parted(flat, mouth)
        lower = mouth
        if parted is not None:
            # An open mouth: the lips each get an edge of their own.
            inner = mouth[1:-1]
            level = np.interp(plan[faces].mean(axis=1)[:, 0], plan[mouth, 0], plan[mouth, 1])
            own = np.arange(len(plan))
            own[inner] = len(plan) + np.arange(len(inner))
            under = plan[faces].mean(axis=1)[:, 1] < level
            faces = np.where(under[:, None], own[faces], faces)
            plan = np.r_[plan, plan[inner]]
            flat = np.r_[flat, flat[inner] - parted[1][:, None] * [0, 1]]
            flat[inner] += parted[0][:, None] * [0, 1]
            lower = own[mouth]
        shown = np.ones(len(faces), bool)
        for lid, ball in zip(lids, balls):
            if ball is not None:
                shown &= ~_inside(plan[faces].mean(axis=1), plan[lid])
        _unfold(flat, faces[shown], np.unique(np.concatenate([rim, mouth, lower, *lids])),
                np.flatnonzero(plan[:, 0] == 0))
        deep = self.depth(flat)
        # Between the lips the surface runs back into the mouth: a crease is enough,
        # just behind the lips above and below each point.
        step = np.array([0.0, 0.07 * self.apart])
        with np.errstate(all="ignore"):
            beside = np.fmin(self.depth(flat[mouth] + step), self.depth(flat[mouth] - step))
        deep[mouth] = np.fmax(deep[mouth], beside - 0.04 * self.apart)
        if parted is not None:
            deep[mouth[1:-1]] = self.depth(flat[mouth[1:-1]] + [0, 0.02 * self.apart])
            deep[lower[1:-1]] = self.depth(flat[lower[1:-1]] - [0, 0.02 * self.apart])
        for lid, opening in zip(lids, self.openings):
            if opening is not None:                # the nearest skin outwards, never the socket
                out = flat[lid] - flat[lid].mean(axis=0)
                out /= np.maximum(np.linalg.norm(out, axis=1), 1e-12)[:, None]
                tried = np.array([self.depth(flat[lid] + out * more * self.apart)
                                  for more in (0.0, 0.006, 0.012, 0.018, 0.024, 0.03)])
                with np.errstate(all="ignore"):
                    skin = tried >= np.nanmax(tried, axis=0) - 0.04 * self.apart
                deep[lid] = tried[np.argmax(skin, axis=0), np.arange(len(lid))]
        within = [_inside(plan[faces].mean(axis=1), plan[lid]) for lid in lids]
        eyes = []
        for lid, mask, ball in zip(lids, within, balls):
            if ball is not None:
                eyes.append(None)                            # its own ball is what is seen
                continue
            inner = np.setdiff1d(np.unique(faces[mask]), lid)
            behind = deep[inner] if len(inner) else self.depth(flat[lid].mean(axis=0)[None])
            edge = float(np.nanmedian(deep[lid]))
            if np.isnan(behind).any() or float(np.median(behind)) < edge - 0.6 * self.apart:
                eyes.append(None)                            # a hole: the eyeball shows through
            else:
                eyes.append(min(0.0, float(np.median(behind)) - edge))
        # A point off the skin, or far from all its neighbours, takes their depth.
        edges = _edges(faces)
        around = [[] for _ in plan]
        for a, b in edges.tolist():
            around[a].append(b)
            around[b].append(a)
        with np.errstate(all="ignore"):
            beside = np.array([np.nanmedian(np.r_[deep[a], np.nan]) if np.isfinite(deep[a]).any()
                               else np.nan for a in around])
            wild = np.abs(deep - beside) > 0.45 * self.apart
        wild[rim] = False
        wild[mouth if parted is None else mouth[[0, -1]]] = False
        lost = np.isnan(deep) | wild
        if lost[rim].any():
            return None
        if lost.any():
            deep[lost] = deep[~lost].mean()
            for _ in range(200):
                deep[lost] = [deep[around[k]].mean() for k in np.flatnonzero(lost)]
        deep = self._settle(flat, deep, faces, np.unique(np.concatenate([rim, mouth, lower, *lids])))
        for lid, socket, mask, ball in zip(lids, layout["sockets"], within, balls):
            if ball is not None:
                self._over_the_ball(flat, deep, faces[~mask], lid, socket, ball)
        points = flat[:, :1] * self.right + flat[:, 1:] * self.up + deep[:, None] * self.front
        gone = np.zeros(len(faces), bool)
        extra = []
        for number, (lid, mask, floor) in enumerate(zip(lids, within, eyes)):
            if floor is not None and floor > -0.12 * self.apart:
                continue                                      # an eye that is part of the skin
            # An open eye: the lids turn inwards. A socket keeps its own floor
            # behind them; through a hole the eyeball shows, a piece of its own.
            gone |= mask
            lid = lid if number == 0 else lid[::-1]           # seen from the front, anticlockwise
            count, first = len(lid), len(points)
            centre = flat[lid].mean(axis=0)
            inside = centre + (flat[lid] - centre) * (0.94 if balls[number] is None else 0.97)
            behind = points[lid] @ self.front - 0.10 * self.apart
            if floor is not None:
                behind = np.maximum(behind, float(np.median(deep[lid])) + max(floor, -0.5 * self.apart))
                deeper = self.depth(centre + (flat[lid] - centre) * 0.80)
                behind = np.where(np.isfinite(deeper), np.minimum(deeper, points[lid] @ self.front), behind)
            if balls[number] is not None:
                # The lids end inside the ball: where the opening is wider than the
                # ball, one would look past it into the head.
                _, middle_, radius, _ = self.balls[number]
                axis = np.array([middle_ @ self.right, middle_ @ self.up])
                ray = inside - axis
                away = np.maximum(np.linalg.norm(ray, axis=1), 1e-12)
                kept = np.minimum(away, 0.8 * radius)
                inside = axis + ray * (kept / away)[:, None]
                ends = middle_ @ self.front + np.sqrt(np.maximum((0.82 * radius) ** 2 - kept ** 2, 0))
                behind = np.minimum(ends, points[lid] @ self.front - 0.02 * self.apart)
            points = np.r_[points, inside[:, :1] * self.right + inside[:, 1:] * self.up
                           + behind[:, None] * self.front]
            for j in range(count):
                after = (j + 1) % count
                extra += [(lid[j], lid[after], first + j), (lid[after], first + after, first + j)]
            if floor is not None:
                back = np.arange(len(points))
                back[lid] = first + np.arange(count)
                extra += back[faces[mask]].tolist()
        if parted is not None:
            # Behind the lips a pocket, so that nobody looks into the empty head;
            # teeth that are a piece of their own stand in front of its back.
            loop = np.r_[mouth[::-1], lower[1:-1]]             # anticlockwise from the front
            count, first = len(loop), len(points)
            points = np.r_[points, points[loop] - self.front * 0.32 * self.apart]
            for j in range(count):
                after = (j + 1) % count
                extra += [(loop[j], loop[after], first + j), (loop[after], first + after, first + j)]
            across = len(mouth)
            top = first + np.arange(across)[::-1]              # corner to corner, as the line runs
            low = np.r_[top[0], first + across + np.arange(across - 2), top[-1]]
            for j in range(across - 1):
                extra += [t for t in ((top[j], low[j], low[j + 1]), (top[j], low[j + 1], top[j + 1]))
                          if len(set(t)) == 3]
        faces = faces[~gone]
        if extra:
            faces = np.r_[faces, np.array(extra)]
        return points, faces, rim, [(*made, ball[1], ball[2]) for made, ball in zip(balls, self.balls)
                                    if made is not None]


class _Ear:
    """An ear: what stands out from the smooth side of the head, of an ear's size
    and near where one belongs. ``outline`` is None when there is none, or when
    hair covers most of it."""

    def __init__(self, face, view, label, main: int, turn: int):
        import numpy as np
        from scipy import ndimage
        self.outline, self.apart = None, face.apart
        apart, size = face.apart, 240
        yaw = face.yaw + np.radians(turn)
        self.right, self.front = view.axes(yaw)
        used = face.skin.positions[np.unique(face.skin.faces)]
        used = used[np.abs(used[:, 1] - face.centre[1]) < apart] @ self.right
        self.unit = unit = 3.4 * apart / size
        self.corner = np.array([(used.min() + used.max()) / 2 - size / 2 * unit,
                                face.centre[1] + 0.1 * apart + size / 2 * unit])
        centre = self.corner + np.array([1, -1]) * size / 2 * unit
        seen = face.skin.seen(yaw, centre, unit, size, size)
        hit = seen >= 0
        if hit.mean() < 0.2:
            return
        deep = np.where(hit, face.skin.positions[face.skin.faces[seen]].mean(axis=2) @ self.front, np.nan)
        deep = ndimage.median_filter(np.where(hit, deep, np.nanmin(deep)), 3)
        reach = int(0.36 * apart / unit)
        y, x = np.mgrid[-reach:reach + 1, -reach:reach + 1]
        head = ndimage.grey_opening(deep, footprint=x ** 2 + y ** 2 <= reach ** 2)
        piece, _ = ndimage.label(ndimage.binary_opening(hit & (deep - head > 0.055 * apart)))
        best = 0, 0
        for k, (rows, cols) in enumerate(ndimage.find_objects(piece), 1):
            tall, wide = (rows.stop - rows.start) * unit / apart, (cols.stop - cols.start) * unit / apart
            at = (size / 2 - (rows.start + rows.stop) / 2) * unit / apart + 0.1
            along = (cols.start + cols.stop) / 2 / size - 0.5
            if 0.45 < tall < 1.7 and 0.2 < wide < 1.1 and abs(at) < 0.8 and abs(along) < 0.27:
                best = max(best, (int((piece == k).sum()), k))
        if not best[0]:
            return
        ear = ndimage.binary_closing(np.pad(piece == best[1], 20), iterations=12)[20:-20, 20:-20]
        ear = ndimage.binary_fill_holes(ear)
        whole = view.seen(yaw, centre, unit, size, size)[ear]
        if (label[view.faces[whole, 0]] == main).mean() < EAR_BARE:
            return
        self.deep, self.head = deep, head
        self.soft = ndimage.gaussian_filter(deep, 0.05 * apart / unit)
        # Its outline about the middle, as a length for every five degrees.
        rows, cols = np.nonzero(ear)
        self.middle = self.corner + np.array([cols.mean() + 0.5, -rows.mean() - 0.5]) * unit
        self.angles = np.radians(np.arange(0, 360, 5))
        ray = np.c_[np.cos(self.angles), np.sin(self.angles)]
        steps = np.arange(1.0, 0.0, -0.01) * 1.5 * apart
        on = self._read(ear.astype(float), self.middle + steps[:, None, None] * ray) > 0.5
        if not on.any(axis=0).all():
            return
        self.outline = ndimage.gaussian_filter1d(steps[on.argmax(axis=0)], 1.5, mode="wrap")

    def _read(self, picture, at):
        """``picture`` at places across/up."""
        import numpy as np
        from scipy import ndimage
        col = (at[..., 0] - self.corner[0]) / self.unit - 0.5
        row = (self.corner[1] - at[..., 1]) / self.unit - 0.5
        return ndimage.map_coordinates(picture, np.stack([row, col]), order=1, mode="nearest")

    def lay(self, sides: int, inner, margin: float = 0.07):
        """(points, triangles) - a ring on the head round the ear, one where its back
        meets the head, the rim, rings into the bowl, and the bowl's floor. The first
        ``sides`` points are the ring on the head."""
        import numpy as np
        apart = self.apart
        far = np.r_[self.outline, self.outline[:1]]
        turn = np.r_[self.angles, 2 * np.pi]
        edge = far[:, None] * np.c_[np.cos(turn), np.sin(turn)]
        along = np.r_[0, np.cumsum(np.linalg.norm(np.diff(edge, axis=0), axis=1))]
        fine = np.linspace(0, 2 * np.pi, 361)[:-1]
        true = np.interp(fine, turn, far)
        best = None
        for start in np.arange(0, 1, 0.1):
            angle = np.sort(np.interp((np.arange(sides) + start) / sides * along[-1], along, turn))
            ray = np.c_[np.cos(angle), np.sin(angle)]
            length = np.interp(angle, turn, far)
            # Nearly as large as the ear, though drawn with straight sides; of the
            # ways round, the one that leaves the outline least.
            length = length * (_shoelace(edge[:-1]) / _shoelace(length[:, None] * ray)) ** 0.35
            a, b = length[:, None] * ray, np.roll(length[:, None] * ray, -1, axis=0)
            which = (np.searchsorted(angle, fine, side="right") - 1) % sides
            look = np.c_[np.cos(fine), np.sin(fine)]
            step = b[which] - a[which]
            drawn = ((a[which, 0] * step[:, 1] - a[which, 1] * step[:, 0])
                     / (look[:, 0] * step[:, 1] - look[:, 1] * step[:, 0]))
            off = float(np.abs(drawn - true).mean())
            if best is None or off < best[0]:
                best = off, ray, length
        _, ray, length = best

        def places(reach):
            return self.middle + reach[:, None] * ray

        rim = np.max([self._read(self.deep, places(share * length)) for share in (.80, .85, .90, .95)], axis=0)
        off = (rim - self._read(self.head, places(length))) / apart
        ground = length + margin * apart
        # Behind the ear the head goes on under it; in front the ear runs into the cheek.
        root = np.where(off > 0.1, length * (1 - np.clip(0.9 * off, 0, 0.3)), length + 0.4 * margin * apart)
        rings = [(ground, self._read(self.deep, places(ground))),
                 (root, np.where(off > 0.1, self._read(self.head, places(root)) + 0.02 * apart,
                                 self._read(self.deep, places(root)))),
                 (0.97 * length, rim)]
        rings += [(share * length, self._read(self.soft, places(share * length))) for share in inner]
        flat = np.concatenate([places(reach) for reach, _ in rings])
        depth = np.concatenate([d for _, d in rings])
        points = flat[:, :1] * self.right + depth[:, None] * self.front
        points[:, 1] += flat[:, 1]
        triangles = _skin(len(rings), sides, points)
        # The floor in strips across, not a fan from one corner.
        top, low, high = (len(rings) - 1) * sides, 0, sides - 1
        while high - low > 1:
            triangles.append((top + low, top + low + 1, top + high))
            low += 1
            if high - low > 1:
                triangles.append((top + low, top + high - 1, top + high))
                high -= 1
        triangles = np.array(triangles)
        # Seen from the side, the bowl faces the viewer.
        last = points[triangles[-1]]
        if np.cross(last[1] - last[0], last[2] - last[0]) @ self.front < 0:
            triangles = triangles[:, ::-1]
        return points, triangles


def _cut_face(positions, faces, points, layout_faces, rim, apart: float):
    """The face cut out of the mesh along the rim, and the hole's edge moved onto
    the rim's points: (positions, faces, the rim's vertices, triangles taken out)
    or None. The cut follows the mesh's own edges, the shortest way round that
    stays near the rim."""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components, dijkstra
    from scipy.spatial import cKDTree
    count, corners = len(positions), points[rim]
    total = len(corners)
    centre = corners.mean(axis=0)
    label = _labels(count, faces)
    every = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    edges, uses = np.unique(every, axis=0, return_counts=True)
    seam = np.zeros(count, bool)            # an open edge or three sheets on one: not to be cut along
    seam[edges[uses != 2]] = True
    close = np.linalg.norm(positions - centre, axis=1) < 1.5 * np.linalg.norm(
        corners - centre, axis=1).max()
    index = np.flatnonzero(close & ~seam)
    if len(index) < 4 * total:
        return None
    skin = np.bincount(label[index[cKDTree(positions[index]).query(corners)[1]]]).argmax()
    index = index[label[index] == skin]
    # Of that, what holds together without the seams: not the inside of a slit.
    whole = np.zeros(count, bool)
    whole[index] = True
    inside = edges[whole[edges].all(axis=1)]
    if len(inside):
        part = connected_components(coo_matrix((np.ones(len(inside)), (inside[:, 0], inside[:, 1])),
                                               shape=(count, count)), directed=False)[1]
        index = index[part[index] == np.bincount(part[index]).argmax()]
    if len(index) < 4 * total:
        return None
    gap, nearest = cKDTree(positions[index]).query(corners)
    stops = index[nearest]
    if gap.max() > 0.35 * apart or len(set(stops.tolist())) < total:
        return None
    usable = np.zeros(count, bool)
    usable[index] = True
    edges = edges[usable[edges].all(axis=1)]
    middle = positions[edges].mean(axis=1)
    length = np.linalg.norm(positions[edges[:, 0]] - positions[edges[:, 1]], axis=1)
    taken = np.zeros(count, bool)
    path, starts = [], []
    for k in range(total):
        a, b = corners[k], corners[(k + 1) % total]
        along = b - a
        t = np.clip((middle - a) @ along / max(along @ along, 1e-30), 0, 1)
        off = np.linalg.norm(middle - a - t[:, None] * along, axis=1)
        block = taken.copy()
        block[[stops[k], stops[(k + 1) % total]]] = False
        for wide in (1.2, 3.0):                 # round a slit in the way (a lash, a seam), if need be
            ok = (off < wide * np.linalg.norm(along)) & ~block[edges].any(axis=1)
            graph = coo_matrix((length[ok] * (1 + 6 * off[ok] / (0.1 * apart)) + 1e-12,
                                (edges[ok, 0], edges[ok, 1])), shape=(count, count)).tocsr()
            far, before = dijkstra(graph, directed=False, indices=int(stops[k]),
                                   return_predecessors=True)
            if np.isfinite(far[stops[(k + 1) % total]]):
                break
        else:
            return None
        walk = [int(stops[(k + 1) % total])]
        while walk[-1] != stops[k]:
            walk.append(int(before[walk[-1]]))
        walk.reverse()
        starts.append(len(path))
        path += walk[:-1]
        taken[walk] = True
    if len(set(path)) != len(path):
        return None
    pairs = np.sort(np.c_[path, path[1:] + path[:1]], axis=1).astype(np.int64)
    fence = pairs[:, 0] * count + pairs[:, 1]
    # The triangles joined across every edge but the path's.
    key = every[:, 0].astype(np.int64) * count + every[:, 1]
    owner = np.tile(np.arange(len(faces)), 3)
    order = np.argsort(key, kind="stable")
    key, owner = key[order], owner[order]
    joined = (key[1:] == key[:-1]) & ~np.isin(key[1:], fence)
    side = connected_components(coo_matrix((np.ones(int(joined.sum())), (
        owner[1:][joined], owner[:-1][joined])), shape=(len(faces),) * 2), directed=False)[1]
    mine = np.flatnonzero(label[faces[:, 0]] == skin)
    inner = np.setdiff1d(np.unique(layout_faces), rim)
    votes = side[mine[cKDTree(positions[faces[mine]].mean(axis=1)).query(points[inner])[1]]]
    chosen = np.bincount(votes).argmax()
    gone = side == chosen
    on = np.isin(key, fence)
    if (votes == chosen).mean() < 0.6 or gone.mean() > 0.6 or int(gone[owner[on]].sum()) * 2 != int(on.sum()):
        return None                                    # the path does not part the face from the head
    rest = faces[~gone]
    # Skin left behind the face with nothing to hold it (a mouth's lining) goes too.
    left = _labels(count, rest)
    body = left[path[0]]
    rest = rest[(label[rest[:, 0]] != skin) | (left[rest[:, 0]] == body)
                | (np.bincount(left[rest[:, 0]], minlength=left.max() + 1)[left[rest[:, 0]]]
                   > 0.25 * gone.sum())]
    onto = np.arange(count)
    for k in range(total):
        end = starts[k + 1] if k + 1 < total else len(path)
        for vertex in path[starts[k]:end]:
            here, there = corners[k], corners[(k + 1) % total]
            nearer = (np.linalg.norm(positions[vertex] - here) <= np.linalg.norm(positions[vertex] - there))
            onto[vertex] = count + (k if nearer or vertex == stops[k] else (k + 1) % total)
    rest = onto[rest]
    rest = tidy(rest)
    return np.concatenate([positions, corners]), rest, np.arange(count, count + total), int(gone.sum())


# ---------------------------------------------------------------------------
# All of it
# ---------------------------------------------------------------------------

class Parts:
    """The face, hands and limbs of one model, found once; reduce() makes the
    game mesh at a budget with them rebuilt."""

    def __init__(self, simplify, reduce_even: Callable, reduce_weighted: Callable,
                 complexity: Callable, closest: Callable,
                 positions, faces, triangles: int):
        import numpy as np
        self.simplify, self.reduce_even = simplify, reduce_even
        self.reduce_weighted, self.complexity = reduce_weighted, complexity
        self.closest = closest
        self.positions = np.asarray(positions, np.float64)
        self.faces = np.asarray(faces, np.int64)
        times, least, most = CUT_FROM
        points, tris = reduce_even(simplify, self.positions, self.faces,
                                   min(max(times * triangles, least), most))
        self.near, self.near_faces = np.asarray(points, np.float64), np.asarray(tris, np.int64)
        while 0 < len(self.near_faces) < least:
            # A light model's triangles are larger than the rings' sides: each is
            # split in four, on the same surface, so that a cut can follow a ring.
            self.near, self.near_faces = _split(self.near, self.near_faces)
        self.hands, self.face, self.limbs = [], None, []
        self.outside = None
        self.why = ""                          # why reduce() gave None
        used = np.unique(self.near_faces)
        self.height = float(np.ptp(self.near[used, 1])) if len(used) else 0.0
        if self.height <= 0:
            return
        body = self._limbs()
        self._find_the_face(body)

    def _outside(self):
        """The sculpt's triangles that can be seen from somewhere outside: not a
        mouth's or a socket's inside, nor a body under its clothes."""
        import numpy as np
        from scipy.spatial import cKDTree
        if self.outside is None:
            seen = np.zeros(len(self.near_faces), bool)
            used = self.near[np.unique(self.near_faces)]
            texels = 900
            for turned, yaws in ((False, range(0, 360, 30)), (True, (0, 180))):
                # From above and below: the model laid on its back.
                points = self.near[:, [0, 2, 1]] * [1, -1, 1] if turned else self.near
                middle = (used.min(axis=0) + used.max(axis=0)) / 2
                middle = middle[[0, 2, 1]] * [1, -1, 1] if turned else middle
                view = _View(points, self.near_faces)
                unit = 1.5 * float(np.ptp(used, axis=0).max()) / texels
                for yaw in np.radians(yaws):
                    hit = view.seen(yaw, (middle @ view.axes(yaw)[0], middle[1]), unit, texels, texels)
                    seen[hit[hit >= 0]] = True
            middles = self.near[self.near_faces].mean(axis=1)
            facing = _unit(_normals(self.near, self.near_faces))
            tree = cKDTree(np.c_[middles[seen], facing[seen] * 0.02 * self.height])
            gap = tree.query(np.c_[self.positions[self.faces].mean(axis=1),
                                   _unit(_normals(self.positions, self.faces)) * 0.02 * self.height],
                             workers=-1)[0]
            self.outside = np.flatnonzero(gap < 0.012 * self.height)
        return self.outside

    def _limbs(self) -> bool:
        """The hands; whether the model looks like a whole body."""
        graph, used = _graph(self.near, self.near_faces)
        label = _labels(len(self.near), self.near_faces)
        ends = _ends(self.near, graph, used)
        low = float(self.near[used, 1].min())
        height = self.height
        feet = sorted((e for e in ends if self.near[e, 1] - low < 0.1 * height),
                      key=lambda e: self.near[e, 1])[:2]
        for end in ends:
            if end in feet or self.near[end, 1] - low < 0.12 * height or len(self.hands) == 2:
                continue
            digits, _ = _digits(self.near, self.near_faces, graph, label, height, end, 0.12)
            if 3 <= len(digits) <= 6:
                self.hands.append(digits)
                self.limbs.append(_Limb(self.near, self.near_faces, graph, end, height, True))
        if len(self.hands) == 2 and len(feet) == 2:
            self.limbs += [_Limb(self.near, self.near_faces, graph, end, height, False) for end in feet]
        # Two arms are as long as each other, though one that rests against the chest
        # was not traced as far: their elbows are at the same place.
        for pair in ([limb for limb in self.limbs if limb.arm is arm] for arm in (True, False)):
            for limb in pair:
                limb.other = max(other.top for other in pair)
        return len(ends) >= 3

    def _find_the_face(self, body: bool) -> None:
        import numpy as np
        top = float(self.positions[np.unique(self.faces), 1].max())
        head = self.faces
        if body:
            head = head[self.positions[head].mean(axis=1)[:, 1] > top - 0.30 * self.height]
        if len(head) < 500:
            return
        used, local = np.unique(head, return_inverse=True)
        points, tris = self.reduce_even(self.simplify, self.positions[used], local.reshape(-1, 3), 80000)
        view = _View(np.asarray(points, np.float64), np.asarray(tris, np.int64))
        found = _find_face(view)
        if found is None or found[0] < FACE_CONFIDENCE:
            return
        face = _Face(view, found)
        if face.skin is None:
            return
        # Once more on the skin alone, without what is worn in front of it.
        again = _follow(face.skin, face.yaw, found[3], found[4])
        if again is None or min(again[4]) < FACE_RELIEF:
            return
        if again[3] > found[0]:
            better = _Face(view, (again[3], found[1], *again[:3]))
            face = better if better.skin is not None else face
        eyes = face.centre[1] + 0.45 * face.apart
        mouth, jaw = (eyes - face.target[FACE_POINTS.index(name), 1] for name in ("mouth", "jawtip"))
        if jaw > 0 and FACE_MOUTH[0] <= mouth / jaw <= FACE_MOUTH[1]:
            self.face = face

    def __bool__(self) -> bool:
        return bool(self.hands or self.face)

    def _forms(self, triangles: int, simpler: int):
        """The fingers at one size: [[(points, faces, how to cut), ...]], each with a
        few places to start from: where two fingers' roots run into each
        other, the next one a little further out is cut instead."""
        out = []
        sides, stations = _level(FINGERS, triangles, simpler)
        for hand in self.hands:
            for digit in hand:
                made = [digit.tube(self.near, self.near_faces, sides, stations, start)
                        for start in (0.0, 0.07, 0.14, 0.22)]
                made = [tube for tube in made if tube is not None]
                if made:
                    out.append(made)
        return out

    @staticmethod
    def _without_ball(points, faces, centre, radius: float):
        """The mesh less the piece that is the ball of this place and size, or
        None when no one piece is."""
        import numpy as np
        label = _labels(len(points), faces)
        away = np.linalg.norm(points - centre, axis=1)
        used = np.unique(faces)
        close = np.unique(label[used[away[used] < 1.3 * radius]])
        whole = [k for k in close if away[used[label[used] == k]].max() < 1.4 * radius
                 and np.ptp(points[used[label[used] == k]], axis=0).max() > radius]
        return faces[label[faces[:, 0]] != whole[0]] if len(whole) == 1 else None

    def reduce(self, triangles: int):
        """(positions, faces, {"face": triangles, "fingers": how many, ...}) at
        ``triangles``, or None when nothing could be rebuilt."""
        import numpy as np
        from scipy.spatial import cKDTree
        self.why = "no face or hands found"
        if not self:
            return None
        self.why = f"only between {LEAST_TRIANGLES:,} and {MOST_TRIANGLES:,} triangles"
        if not LEAST_TRIANGLES <= triangles <= MOST_TRIANGLES:
            return None
        if len(self.faces) < 2 * triangles:
            self.why = "the model has fewer than twice as many triangles already"
            return None
        for simpler in range(3):
            forms = self._forms(triangles, simpler)
            kind = _level(FACES, triangles, simpler) if self.face else None
            size = sum(len(made[0][1]) for made in forms) + (len(_layout(*kind)["faces"]) if kind else 0)
            if size <= MOST_SHARE * triangles:
                break
        else:
            self.why = "the parts would take too much of the budget"
            return None
        self.why = "none of the parts could be cut out cleanly"
        points, faces = self.near, self.near_faces
        loops = []                                      # the edges cut so far, each once round
        rings, made = [], {"face": 0, "eyes": 0, "ears": 0, "fingers": 0, "joints": 0, "triangles": 0}
        # The rim a little further in, then a simpler layout, where the skin cannot
        # be cut along the first (a lash's slit, a seam in the way).
        sizes = [] if kind is None else [kind] + [k for k in (_level(FACES, triangles, simpler + 1),)
                                                  if k != kind]
        for size, inset in ((k, i) for k in sizes for i in (1.0, 0.93, 0.86)):
            laid = self.face.lay(*size, inset, _level(EYEBALLS, triangles, simpler))
            cut = None if laid is None else _cut_face(points, faces, *laid[:3], self.face.apart)
            if cut is None or not _open_ring(cut[1], loops + [cut[2]]):
                continue
            points, faces, ring, _ = cut
            loops.append(ring)
            layout_points, layout_faces, rim, balls = laid
            order = np.r_[rim, np.setdiff1d(np.arange(len(layout_points)), rim)]
            number = np.empty(len(order), np.int64)
            number[order] = np.arange(len(order))
            rings.append((ring, layout_points[order], number[layout_faces]))
            made["face"] = len(layout_faces)
            for ball in balls:
                whole = self._without_ball(points, faces, *ball[2:])
                if whole is not None and len(faces) - len(whole) > len(ball[1]):
                    faces = whole
                    rings.append((np.zeros(0, np.int64), ball[0], ball[1]))
                    made["eyes"] += 1
            break
        for ear in self.face.ears if self.face and triangles <= EARS[-1][0] else ():
            for less, margin in ((0, .07), (0, .04), (1, .07), (0, .11)):
                form, form_faces = ear.lay(*_level(EARS, triangles, simpler + less), margin)
                count = _level(EARS, triangles, simpler + less)[0]
                cut = _cut_face(points, faces, form, form_faces, np.arange(count), self.face.apart)
                if cut is None or not _open_ring(cut[1], loops + [cut[2]]):
                    continue
                points, faces, ring, _ = cut
                loops.append(ring)
                rings.append((ring, form, form_faces))
                made["ears"] += 1
                break
        loose = set()                                   # what is fitted with the rest
        arm, leg, bend, end = _level(JOINTS, triangles, simpler)
        for which, middle, half, limb in ((*joint, limb) for limb in self.limbs for joint in limb.joints()):
            hinge = which in ("elbow", "knee")
            # The last ring before the trunk may run into it: a little further out, then.
            for less in ((0.0,) if hinge else (0.0, 0.01, 0.02, 0.03)):
                band = limb.band(middle - less, half, arm if limb.arm else leg, bend if hinge else end)
                if band is not None:
                    break
            if band is None:
                continue
            planes = []
            for centre, way, _, ring in band[2:]:
                reach = 2.2 * float(np.linalg.norm(ring - centre, axis=1).max())
                among = np.flatnonzero(np.linalg.norm(points[faces].mean(axis=1) - centre, axis=1) < reach)
                section = _nearest_section(points, faces, among, centre, way)
                planes.append(section and (centre, way, section, ring))
            cut = None if None in planes else _cut_out(points, faces, *planes)
            if cut is None or not _open_ring(cut[1], loops + [*cut[2:]]):
                continue
            points, faces = cut[:2]
            loops += cut[2:]
            loose.add(len(rings))
            rings.append((np.concatenate(cut[2:]), band[0], band[1]))
            made["joints"] += 1
        for choices in forms:
            for form, form_faces, (centre, axis) in choices:
                count = _first_ring(form, centre, axis)
                reach = 2.2 * float(np.linalg.norm(form[:count] - centre, axis=1).max())
                among = np.flatnonzero(np.linalg.norm(points[faces].mean(axis=1) - centre, axis=1)
                                       < reach + 0.01 * self.height)
                section = _nearest_section(points, faces, among, centre, axis)
                cut = None if section is None else _cut_off(points, faces, centre, axis, section,
                                                            form[:count])
                if cut is None or not _open_ring(cut[1], loops + [cut[2]]):
                    continue
                points, faces, ring = cut
                loops.append(ring)
                rings.append((ring, form, form_faces))
                made["fingers"] += 1
                break
        if not rings:
            return None
        self.why = "the rest did not meet the rebuilt parts"
        made["triangles"] = sum(len(part[2]) for part in rings)
        rest = triangles - made["triangles"]
        # The rest: brought near its budget evenly with every open edge kept, then
        # by weight with the rings' points held where they are.
        used, faces = np.unique(faces, return_inverse=True)
        faces = faces.reshape(-1, 3)
        held = points[np.concatenate([part[0] for part in rings])]
        points, faces = self.reduce_even(self.simplify, points[used], faces, max(3 * rest, 6000),
                                         preserve_border=True)
        points = np.array(points, np.float64)
        gap, at = cKDTree(points).query(held)
        if gap.max() > 1e-4 * self.height or len(set(at.tolist())) < len(held):
            return None
        points[at] = held                                  # the library works in single precision
        locked = np.zeros(len(points), bool)
        locked[at] = True
        weight = 1.0 + 16.0 * self.complexity(points, faces, 0.028 * self.height)
        points, faces = self.reduce_weighted(points, faces, rest, weight, locked)
        if len(faces) > 1.02 * rest + 2:
            self.why = f"the rest came out at {len(faces):,} triangles, not {rest:,}"
            return None
        # Together: a ring's points are the same vertices on both sides.
        tree = cKDTree(points)
        self.why = ""
        every, triangles_ = [points], [faces]
        total = len(points)
        still = [np.zeros(0, np.int64)]
        for part, (ring, form, form_faces) in enumerate(rings):
            count = len(ring)
            same = np.zeros(0, np.int64)                    # an eyeball meets nothing
            if count:
                gap, same = tree.query(form[:count])
                if gap.max() > 0:
                    return None
            number = np.r_[same, total + np.arange(len(form) - count)]
            if part not in loose:
                still.append(number[count:])
            every.append(form[count:])
            triangles_.append(number[form_faces])
            total += len(form) - count
        points, faces = np.concatenate(every), np.concatenate(triangles_)
        if triangles <= FIT_MOST:
            # What was laid over the sculpt already stays: a face's halves alike, a
            # finger's rings even.
            held = np.zeros(len(points), bool)
            held[np.concatenate(still)] = True
            pairs = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
            edges, uses = np.unique(pairs, axis=0, return_counts=True)
            held[edges[uses != 2]] = True                     # and every open edge
            points = fit(points, faces, self.positions, self.faces[self._outside()], held,
                         self.height, self.closest)
        return points, faces, made


def _first_ring(form, centre, axis) -> int:
    """How many of a form's first points lie in its base plane: its first ring."""
    import numpy as np
    off = np.abs((form - centre) @ axis) > 1e-6 * max(float(np.ptp(form, axis=0).max()), 1e-30)
    return int(np.argmax(off)) if off.any() else len(form)


def describe(made: Optional[dict]) -> str:
    """One line for the bake's notes."""
    if not made:
        return ""
    parts = []
    if made["face"]:
        parts.append(f"the face ({made['face']:,} triangles, loops round the eyes and mouth)")
    if made["eyes"]:
        parts.append("both eyeballs" if made["eyes"] == 2 else "one eyeball")
    if made["ears"]:
        parts.append("both ears" if made["ears"] == 2 else "one ear")
    if made["fingers"]:
        parts.append(f"{made['fingers']} fingers (rings along each)")
    if made["joints"]:
        parts.append(f"{made['joints']} of the elbows, knees, shoulders and hips (rings to bend at)")
    return ("rebuilt over the sculpt instead of reduced: " + ", ".join(parts)
            + f" - {made['triangles']:,} triangles in all")
