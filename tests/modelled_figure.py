"""A person modelled from round forms, for the tests that need one: a head with
a face, two hands of five fingers, two bare feet of five toes. No file, nobody's
work: a distance field of capsules and ellipsoids blended together, and the
surface where it is zero (marching tetrahedra). Metres, Y up, facing +Z."""
from __future__ import annotations


def _capsule(p, a, b, ra, rb):
    import numpy as np
    a, b = np.asarray(a, float), np.asarray(b, float)
    t = np.clip(((p - a) @ (b - a)) / max(float((b - a) @ (b - a)), 1e-12), 0, 1)
    return np.linalg.norm(p - a - t[..., None] * (b - a), axis=-1) - (ra + t * (rb - ra))


def _egg(p, centre, radii):
    import numpy as np
    q = (p - np.asarray(centre, float)) / np.asarray(radii, float)
    return (np.linalg.norm(q, axis=-1) - 1) * min(radii)


def _blend(a, b, soft):
    """The two forms joined with a fillet of ``soft``."""
    import numpy as np
    h = np.clip(0.5 + 0.5 * (b - a) / soft, 0, 1)
    return b + (a - b) * h - soft * h * (1 - h)


def _carve(a, b, soft):
    return -_blend(-a, b, soft)


def body_field(p):
    """Distance to the body without the head's features: trunk, limbs, hands, feet."""
    import numpy as np
    q = np.stack([np.abs(p[..., 0]), p[..., 1], p[..., 2]], axis=-1)          # both sides at once
    d = _capsule(q, (0, 1.02, 0), (0, 1.30, 0), .125, .135)
    d = _blend(d, _capsule(q, (0, 1.36, 0), (.17, 1.37, 0), .085, .062), .05)
    d = _blend(d, _capsule(q, (0, 1.38, 0), (0, 1.56, .01), .056, .052), .03)
    d = _blend(d, _capsule(q, (.18, 1.37, 0), (.44, 1.15, 0), .052, .036), .03)
    d = _blend(d, _capsule(q, (.44, 1.15, 0), (.655, .97, .01), .037, .024), .015)
    d = _blend(d, _capsule(q, (.09, .96, 0), (.12, .50, .01), .085, .052), .05)
    d = _blend(d, _capsule(q, (.12, .50, .01), (.13, .09, -.01), .052, .034), .02)
    # The hand: a palm along the arm's own line, four fingers and a thumb.
    along = np.array([.77, -.64, 0.0])
    across = np.array([0.0, 0.0, 1.0])
    wrist = np.array([.655, .97, .01])
    for k in range(4):
        side = across * (-.027 + .018 * k)
        d = _blend(d, _capsule(q, wrist + side * .5, wrist + along * .085 + side, .014, .0115), .012)
    for k, long_ in enumerate((.060, .074, .080, .070)):
        side = across * (-.030 + .020 * k)
        root = wrist + along * .088 + side
        d = _blend(d, _capsule(q, root, root + along * long_ + across * (-.006 + .004 * k), .0088, .0068), .004)
    thumb = wrist + along * .030 + across * .030
    d = _blend(d, _capsule(q, thumb, thumb + along * .045 + across * .040, .0115, .0085), .008)
    # The foot, with toes.
    d = _blend(d, _capsule(q, (.13, .035, -.045), (.14, .026, .085), .034, .024), .03)
    d = _blend(d, _capsule(q, (.108, .022, .085), (.176, .020, .075), .021, .019), .015)
    for x, z, size in ((.099, .150, .0115), (.123, .153, .0078), (.143, .147, .0074),
                       (.162, .137, .0070), (.180, .124, .0068)):
        d = _blend(d, _capsule(q, (x, .015, z - .055), (x, .012, z), size, size * .85), .003)
    return d


def head_field(p, face: bool = True, speaking: bool = False, sockets: bool = False):
    """Distance to the head; ``face`` off leaves a blank egg of the same shape,
    ``speaking`` opens the mouth, ``sockets`` leaves the eyeballs out."""
    import numpy as np
    q = np.stack([np.abs(p[..., 0]), p[..., 1], p[..., 2]], axis=-1)
    d = _egg(q, (0, 1.70, -.005), (.076, .105, .096))
    d = _blend(d, _egg(q, (0, 1.625, .030), (.054, .062, .060)), .045)
    if not face:
        return d
    # Eyes 62 mm apart at 1.69 m, under a brow; the mouth's line at 1.6155 m.
    d = _blend(d, _capsule(q, (.014, 1.710, .086), (.050, 1.709, .066), .005, .004), .014)
    d = _carve(d, _egg(q, (.031, 1.691, .098), (.019, .012, .020)), .010)
    if sockets:
        d = _carve(d, _egg(q, (.031, 1.690, .068), (.0165, .0085, .0300)), .002)
    else:
        d = np.minimum(d, _egg(q, (.031, 1.690, .068), (.0165, .0125, .0150)))
    d = _blend(d, _capsule(q, (0, 1.700, .083), (0, 1.656, .105), .0060, .0080), .012)
    d = _blend(d, _egg(q, (.010, 1.652, .096), (.0065, .0055, .008)), .005)
    d = _blend(d, _egg(q, (.040, 1.660, .060), (.020, .018, .020)), .02)
    d = _blend(d, _egg(q, (0, 1.616, .080), (.030, .020, .022)), .02)
    d = _blend(d, _capsule(q, (0, 1.6235, .1035), (.022, 1.6170, .0925), .0075, .0040), .002)
    d = _blend(d, _capsule(q, (0, 1.6070, .1025), (.021, 1.6135, .0925), .0100, .0045), .002)
    d = _carve(d, _capsule(q, (0, 1.597, .114), (.012, 1.598, .110), .0050, .0040), .006)
    d = _carve(d, _capsule(q, (0, 1.6155, .1145), (.026, 1.6150, .1000), .0024, .0014), .002)
    if speaking:
        d = _carve(d, _egg(q, (0, 1.6150, .100), (.019, .0060, .028)), .002)
    d = _blend(d, _egg(q, (0, 1.582, .076), (.018, .014, .013)), .022)
    d = _blend(d, _egg(q, (.078, 1.68, -.005), (.008, .030, .018)), .006)
    return d


def surface(field, low, high, cell):
    """(points, triangles) where ``field`` is zero, inside a box."""
    import numpy as np
    # Coarse blocks first: only those the surface can pass through are looked at
    # finely (the field grows by at most the distance moved, near enough).
    many = 6
    blocks = [int(np.ceil((h - l) / (cell * many))) for l, h in zip(low, high)]
    where = np.stack(np.meshgrid(*[np.arange(n) for n in blocks], indexing="ij"), -1).reshape(-1, 3)
    middle = np.asarray(low) + (where + 0.5) * cell * many
    where = where[np.abs(field(middle)) < 1.1 * cell * many]
    counts = np.array(blocks) * many + 1
    offset = np.stack(np.meshgrid(*[np.arange(many + 1)] * 3, indexing="ij"), -1).reshape(-1, 3)
    place = (where[:, None] * many + offset).reshape(-1, 3)
    keys, number = np.unique(place @ [counts[1] * counts[2], counts[2], 1], return_inverse=True)
    grid_at = np.stack([keys // (counts[1] * counts[2]), keys // counts[2] % counts[1],
                        keys % counts[2]], axis=1)
    flat = np.concatenate([field(np.asarray(low) + part * cell)
                           for part in np.array_split(grid_at, len(grid_at) // 200000 + 1)])
    number = number.reshape(len(where), many + 1, many + 1, many + 1)
    corner = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (0, 0, 1), (1, 0, 1), (0, 1, 1), (1, 1, 1)]
    ids = np.stack([number[:, x:many + x, y:many + y, z:many + z].ravel()
                    for x, y, z in corner], axis=1)
    ids = ids[(flat[ids].min(axis=1) < 0) & (flat[ids].max(axis=1) >= 0)]
    tets = np.concatenate([ids[:, list(t)] for t in (
        (0, 1, 3, 7), (0, 3, 2, 7), (0, 2, 6, 7), (0, 6, 4, 7), (0, 4, 5, 7), (0, 5, 1, 7))])
    inside = flat[tets] < 0
    pairs = []
    for mask in range(1, 15):
        rows = tets[(inside * [1, 2, 4, 8]).sum(axis=1) == mask]
        within = [k for k in range(4) if mask >> k & 1]
        without = [k for k in range(4) if not mask >> k & 1]
        if len(within) == 1 or len(without) == 1:
            lone, others = (within[0], without) if len(within) == 1 else (without[0], within)
            shapes = [[(lone, others[0]), (lone, others[1]), (lone, others[2])]]
        else:
            a, b = within
            c, e = without
            shapes = [[(a, c), (a, e), (b, e)], [(a, c), (b, e), (b, c)]]
        pairs += [np.stack([rows[:, list(edge)] for edge in shape], axis=1) for shape in shapes]
    pairs = np.sort(np.concatenate(pairs), axis=2)
    keys, faces = np.unique(pairs.reshape(-1, 2), axis=0, return_inverse=True)
    faces = faces.reshape(-1, 3)
    grid = grid_at[keys] * cell + np.asarray(low)
    a, b = flat[keys[:, 0]], flat[keys[:, 1]]
    points = grid[:, 0] + (a / (a - b))[:, None] * (grid[:, 1] - grid[:, 0])
    # Fronts outwards: the field grows along each triangle's normal.
    three = points[faces]
    normal = np.cross(three[:, 1] - three[:, 0], three[:, 2] - three[:, 0])
    middle = three.mean(axis=1)
    step = 0.2 * cell * normal / np.maximum(np.linalg.norm(normal, axis=1), 1e-30)[:, None]
    back = field(middle + step) < field(middle - step)
    faces[back] = faces[back][:, ::-1]
    return points, faces


def figure(cell: float = 0.0035, face: bool = True, speaking: bool = False):
    """The whole person: (points, triangles), one closed surface."""
    import numpy as np
    return surface(lambda p: _blend(body_field(p), head_field(p, face, speaking), .02),
                   np.array([-.86, -.03, -.16]), np.array([.86, 1.83, .22]), cell)


def head(cell: float = 0.0015, speaking: bool = False, sockets: bool = False):
    """The head alone, cut off at the neck by a flat end."""
    import numpy as np
    return surface(lambda p: np.maximum(head_field(p, True, speaking, sockets), 1.56 - p[..., 1]),
                   np.array([-.1, 1.55, -.12]), np.array([.1, 1.82, .13]), cell)


def head_with_ears(cell: float = 0.0015):
    """The head with ears that stand out: 64 mm tall, 20 mm off the head, a bowl
    in each and room behind them."""
    import numpy as np

    def field(p):
        q = np.stack([np.abs(p[..., 0]), p[..., 1], p[..., 2]], axis=-1)
        d = _blend(head_field(p), _egg(q, (.079, 1.682, -.004), (.010, .022, .008)), .004)
        d = np.minimum(d, _egg(q, (.089, 1.682, -.014), (.0065, .032, .020)))
        d = _carve(d, _egg(q, (.099, 1.684, -.012), (.0085, .020, .011)), .002)
        return np.maximum(d, 1.56 - p[..., 1])
    return surface(field, np.array([-.115, 1.55, -.12]), np.array([.115, 1.82, .13]), cell)


def head_with_eyeballs(cell: float = 0.0015):
    """The head with hollow sockets and two eyeballs that are pieces of their own:
    (points, triangles, how many of the triangles are the head's)."""
    import numpy as np
    points, triangles = head(cell, sockets=True)
    count = len(triangles)
    for side in (-1, 1):
        middle = np.array([side * .031, 1.690, .0665])
        ball, faces = surface(lambda p: np.linalg.norm(p - middle, axis=-1) - .0118,
                              middle - .015, middle + .015, cell)
        triangles = np.concatenate([triangles, faces + len(points)])
        points = np.concatenate([points, ball])
    return points, triangles, count
