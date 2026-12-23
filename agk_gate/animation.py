"""Animation clips and the bones they move (23 Dec 2026).

Reads the clips of a glTF, GLB or FBX: how long each is, how many keys a second it
was baked at, what it moves and whether anything moves at all. Engines import a bad
clip without a word: a take where nothing moves, a loop whose last pose does not
meet its first, two clips of one name of which only one arrives.

* ``animation`` (a note by default): clips that move nothing, have one key, hold
  values that are not numbers, share a name, or are named a loop and do not close.
* ``[animation]`` (off until written): longest and shortest clip, keys a second,
  how many clips, their names, and that a category must have one.
* ``rig`` (a note by default): two bones of one name, a bone scaled to nothing.
* ``[skeleton] template`` / ``required_bones``: the bones a rig must have.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from agk_gate.common import GLTF_SUFFIXES, np

#: FBX time: ticks in a second.
FBX_TICKS = 46_186_158_000
#: Moves less than this count as standing still: metres (or file units), degrees, scale.
STILL_MOVE, STILL_TURN, STILL_SCALE = 1e-4, 0.05, 1e-4
#: A loop's last pose may differ from its first by this many degrees.
LOOP_DEGREES = 5.0

#: The bones a rig of each kind has. Side bones are given once, with {side}.
TEMPLATES: dict[str, tuple[str, ...]] = {
    "ue5": ("root", "pelvis", "spine_01", "spine_02", "spine_03", "spine_04", "spine_05", "neck_01",
            "neck_02", "head", "clavicle_{side}", "upperarm_{side}", "lowerarm_{side}", "hand_{side}",
            "thigh_{side}", "calf_{side}", "foot_{side}", "ball_{side}"),
    "ue4": ("root", "pelvis", "spine_01", "spine_02", "spine_03", "neck_01", "head", "clavicle_{side}",
            "upperarm_{side}", "lowerarm_{side}", "hand_{side}", "thigh_{side}", "calf_{side}",
            "foot_{side}", "ball_{side}"),
    "mixamo": ("Hips", "Spine", "Spine1", "Spine2", "Neck", "Head", "{side}Shoulder", "{side}Arm",
               "{side}ForeArm", "{side}Hand", "{side}UpLeg", "{side}Leg", "{side}Foot", "{side}ToeBase"),
}
_SIDES = {"ue5": ("l", "r"), "ue4": ("l", "r"), "mixamo": ("Left", "Right")}


def template_bones(name: str) -> tuple[str, ...]:
    bones: list[str] = []
    for bone in TEMPLATES[name]:
        bones.extend([bone.format(side=side) for side in _SIDES[name]] if "{side}" in bone else [bone])
    return tuple(bones)


@dataclass
class Track:
    target: str                    # the bone or object it moves
    kind: str                      # "move" | "turn" | "scale" | "shape"
    times: object                  # seconds
    values: object                 # (keys, 3) or (keys, 4) for a glTF rotation; degrees for an FBX one


@dataclass
class Clip:
    name: str
    seconds: float = 0.0
    tracks: list = field(default_factory=list)
    unread: bool = False           # compressed: its values cannot be read here

    @property
    def rate(self) -> float:
        """Keys a second, from the track with the most of them (0 = too few to tell)."""
        longest = max((track.times for track in self.tracks), key=len, default=())
        if len(longest) < 4:
            return 0.0
        step = float(np.median(np.diff(np.asarray(longest, np.float64))))
        return 1.0 / step if step > 1e-6 else 0.0

    @property
    def moving(self) -> list:
        return [track for track in self.tracks if _moves(track)]


def _moves(track: Track) -> bool:
    values = np.asarray(track.values, np.float64)
    if len(values) < 2:
        return False
    if track.kind == "turn" and values.shape[1] == 4:
        return _angle(values, values[:1]).max() > STILL_TURN
    spread = float((values.max(axis=0) - values.min(axis=0)).max())
    return spread > {"move": STILL_MOVE, "turn": STILL_TURN, "scale": STILL_SCALE, "shape": 1e-4}[track.kind]


def _angle(a, b):
    """Degrees between glTF rotations (quaternions; q and -q are one turn)."""
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    dot = np.abs((a * b).sum(axis=1)) / np.maximum(np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1), 1e-12)
    return np.degrees(2 * np.arccos(np.clip(dot, 0, 1)))


# - reading - #

def clips_of(path: Path) -> list[Clip]:
    from agk_gate.readers import FBX_SUFFIXES
    suffix = Path(path).suffix.lower()
    if np is None:                                    # pragma: no cover
        return []
    if suffix in GLTF_SUFFIXES:
        return _gltf_clips(Path(path))
    if suffix in FBX_SUFFIXES:
        return _fbx_clips(Path(path))
    return []


def _gltf_clips(path: Path) -> list[Clip]:
    from agk_gate.readers import _accessor_numpy, gltf_undecodable_compression, read_gltf_document
    document = read_gltf_document(path)
    nodes = document.get("nodes") or []
    accessors = document.get("accessors") or []
    closed = bool(gltf_undecodable_compression(path))
    buffers: dict = {}
    clips = []
    for number, entry in enumerate(document.get("animations") or []):
        clip = Clip(str(entry.get("name") or f"animation {number + 1}"), unread=closed)
        samplers = entry.get("samplers") or []
        for channel in entry.get("channels") or []:
            target, index = channel.get("target") or {}, channel.get("sampler")
            if not isinstance(index, int) or not 0 <= index < len(samplers):
                continue
            sampler = samplers[index]
            node = target.get("node")
            name = (nodes[node].get("name") or f"node {node}") if isinstance(node, int) and node < len(nodes) \
                else "a property"
            kind = {"translation": "move", "rotation": "turn", "scale": "scale",
                    "weights": "shape"}.get(target.get("path"), "")
            bounds = accessors[sampler["input"]] if sampler.get("input", len(accessors)) < len(accessors) else {}
            clip.seconds = max(clip.seconds, float((bounds.get("max") or [0])[0]))
            if closed:
                continue
            times = _accessor_numpy(path, document, sampler["input"], buffers).reshape(-1).astype(np.float64)
            values = _accessor_numpy(path, document, sampler["output"], buffers).astype(np.float64)
            if len(times):
                clip.seconds = max(clip.seconds, float(np.nanmax(times)))
            if sampler.get("interpolation") == "CUBICSPLINE":
                values = values[1::3]                 # in-tangent, value, out-tangent
            if not kind:                              # KHR_animation_pointer: a material, a light
                kind = "shape"
            if kind == "shape" and len(times):
                values = values.reshape(len(times), -1)
            clip.tracks.append(Track(str(name), kind, times, values))
        clips.append(clip)
    return clips


def _fbx_clips(path: Path) -> list[Clip]:
    from agk_gate.readers import _fbx_id, _fbx_object_name, _fbx_tree
    top = _fbx_tree(path)
    objects, connections = top.get("Objects"), top.get("Connections")
    if objects is None or connections is None:
        return []
    kinds = {name: {} for name in ("AnimationStack", "AnimationLayer", "AnimationCurveNode",
                                   "AnimationCurve", "Model")}
    for node in objects.children:
        if node.name in kinds:
            kinds[node.name][_fbx_id(node)] = node
    stacks, layers, movers, curves = (kinds[name] for name in ("AnimationStack", "AnimationLayer",
                                                              "AnimationCurveNode", "AnimationCurve"))
    layer_of: dict = {}
    moves: dict = {}                     # curve node -> (model, property)
    axes: dict = {}                      # curve node -> {axis: curve}
    for link in connections.all("C"):
        if len(link.props) < 3:
            continue
        child, parent = link.props[1], link.props[2]
        what = str(link.props[3]) if len(link.props) > 3 else ""
        if child in layers and parent in stacks:
            layer_of[child] = parent
        elif child in movers and parent in layers:
            moves.setdefault(child, {})["layer"] = parent
        elif child in movers and parent in kinds["Model"]:
            moves.setdefault(child, {}).update(model=parent, what=what)
        elif child in movers:                         # a morph channel, a camera, a light
            moves.setdefault(child, {}).setdefault("what", what or "shape")
        elif child in curves and parent in movers:
            axes.setdefault(parent, {})[what] = curves[child]
    clips = {}
    for stack, node in stacks.items():
        clips[stack] = Clip(_fbx_object_name(node) or "clip")
        span = _fbx_span(node)
        if span:
            clips[stack].seconds = span
    for mover, facts in moves.items():
        clip = clips.get(layer_of.get(facts.get("layer")))
        if clip is None:
            continue
        kind = {"Lcl Translation": "move", "Lcl Rotation": "turn", "Lcl Scaling": "scale"}.get(
            facts.get("what", ""), "shape")
        target = _fbx_object_name(kinds["Model"][facts["model"]]) if "model" in facts else "a shape"
        read = []
        for curve in axes.get(mover, {}).values():
            times, values = curve.child("KeyTime"), curve.child("KeyValueFloat")
            if times is None or values is None or not times.props or not values.props:
                continue
            read.append((np.asarray(times.props[0], np.float64) / FBX_TICKS,
                         np.asarray(values.props[0], np.float64)))
        for times, values in read:
            size = min(len(times), len(values))
            clip.tracks.append(Track(str(target), kind, times[:size], values[:size].reshape(-1, 1)))
            if size and not clip.seconds:
                clip.seconds = max(clip.seconds, float(times[:size].max() - times[:size].min()))
    return list(clips.values())


def _fbx_span(stack) -> float:
    """Seconds between a stack's LocalStart and LocalStop, or 0."""
    table = stack.child("Properties70")
    found = {str(item.props[0]): item.props[-1] for item in (table.all("P") if table else []) if item.props}
    try:
        return max(0.0, (float(found["LocalStop"]) - float(found.get("LocalStart", 0))) / FBX_TICKS)
    except (KeyError, TypeError, ValueError):
        return 0.0


def is_animation_only(path: Path) -> bool:
    """A file with no triangles and clips that move something: an animation exported
    without its mesh, as Mixamo and most studios do. Not a broken export."""
    try:
        return any(clip.moving or clip.unread for clip in clips_of(path))
    except Exception:
        return False


def bones_of(path: Path) -> tuple[list[str], list[str]]:
    """(bone names, names of bones whose rest pose is scaled to nothing)."""
    from agk_gate.readers import FBX_SUFFIXES
    suffix = Path(path).suffix.lower()
    if suffix in GLTF_SUFFIXES:
        return _gltf_bones(Path(path))
    if suffix in FBX_SUFFIXES:
        return _fbx_bones(Path(path))
    return [], []


def _gltf_bones(path: Path) -> tuple[list[str], list[str]]:
    from agk_gate.readers import _gltf_local_matrix, read_gltf_document
    document = read_gltf_document(path)
    nodes = document.get("nodes") or []
    joints = {joint for skin in document.get("skins") or [] for joint in skin.get("joints") or []
              if isinstance(joint, int) and 0 <= joint < len(nodes)}
    if not joints:                       # an animation on its own: what it moves
        joints = {(channel.get("target") or {}).get("node") for clip in document.get("animations") or []
                  for channel in clip.get("channels") or []} - {None}
        joints = {joint for joint in joints if isinstance(joint, int) and 0 <= joint < len(nodes)}
    names, flat = [], []
    for joint in sorted(joints):
        name = str(nodes[joint].get("name") or f"node {joint}")
        names.append(name)
        if np.linalg.norm(_gltf_local_matrix(nodes[joint])[:3, :3], axis=0).min() < 1e-5:
            flat.append(name)
    return names, flat


def _fbx_bones(path: Path) -> tuple[list[str], list[str]]:
    from agk_gate.readers import _fbx_class, _fbx_object_name, _fbx_tree
    objects = _fbx_tree(path).get("Objects")
    names, flat = [], []
    for node in objects.children if objects is not None else ():
        if node.name != "Model" or _fbx_class(node) not in ("LimbNode", "Root", "Limb"):
            continue
        # A scene can hold "ns:Hips": an engine drops the namespace.
        name = str(_fbx_object_name(node)).rsplit(":", 1)[-1]
        names.append(name)
        table = node.child("Properties70")
        for item in (table.all("P") if table else []):
            if item.props and str(item.props[0]) == "Lcl Scaling":
                try:
                    if min(abs(float(value)) for value in item.props[-3:]) < 1e-5:
                        flat.append(name)
                except (TypeError, ValueError):
                    pass
    return names, flat


# - judging - #

def animation_findings(path: Path, budget) -> tuple[list[tuple[str, str]], list[Clip]]:
    """[(rule, sentence)] about the file's clips, and the clips."""
    clips = clips_of(path)
    found: list[tuple[str, str]] = []
    full = [clip for clip in clips if clip.tracks or clip.unread]
    # Mixamo and some exporters leave an empty take beside the real one.
    empty = [clip for clip in clips if not clip.tracks and not clip.unread]
    if empty and full:
        found.append(("animation", f"{_clips(empty)} {'is' if len(empty) == 1 else 'are'} empty beside the "
                      f"real clip{'s' if len(full) > 1 else ''}: an engine imports it as a clip of nothing; "
                      "delete the take before export"))
    for name, count in Counter(clip.name for clip in clips).items():
        if count > 1:
            found.append(("animation", f"{count} clips are called '{name}': only one arrives in most "
                          "engines; give each a name of its own"))
    still, bad, open_loops = [], [], []
    for clip in full:
        if clip.unread:
            continue
        if any(not np.isfinite(np.asarray(track.values, np.float64)).all()
               or not np.isfinite(np.asarray(track.times, np.float64)).all() for track in clip.tracks):
            bad.append(clip)
            continue
        if not clip.moving:
            # A T-pose or a one-frame pose is kept on purpose.
            if clip.seconds > 0.2 and "pose" not in clip.name.lower():
                still.append(clip)
            continue
        if "loop" in clip.name.lower():
            gap = _loop_gap(clip)
            if gap:
                open_loops.append((clip, *gap))
    if bad:
        found.append(("animation", f"{_clips(bad)} holds values that are not numbers: the bones vanish or "
                      "fly off; bake it again"))
    if still:
        found.append(("animation", f"nothing moves in {_clips(still)}: the wrong take, or a rig exported "
                      "without its animation"))
    for clip, bone, degrees in open_loops:
        found.append(("animation", f"'{clip.name}' is named a loop, but '{bone}' ends {degrees:.0f} degrees "
                      "from where it starts: it jumps each time round; make the last key match the first"))
    if budget.animation_checked:
        found.extend(("animation_limits", text) for text in _limits(full, budget))
    return found, clips


def _loop_gap(clip: Clip) -> Optional[tuple[str, float]]:
    """(bone, degrees) of the turn that closes worst, if any is over LOOP_DEGREES."""
    worst: Optional[tuple[str, float]] = None
    for track in clip.tracks:
        values = np.asarray(track.values, np.float64)
        if track.kind != "turn" or len(values) < 3:
            continue
        if values.shape[1] == 4:
            gap = float(_angle(values[-1:], values[:1])[0])
        else:
            gap = abs(float(values[-1, 0] - values[0, 0])) % 360.0       # a full turn closes
            gap = min(gap, 360.0 - gap)
        if gap > LOOP_DEGREES and (worst is None or gap > worst[1]):
            worst = (track.target, gap)
    return worst


def _limits(clips: list[Clip], budget) -> list[str]:
    said = []
    if budget.anim_max_clips and len(clips) > budget.anim_max_clips:
        said.append(f"{len(clips)} clips exceed the {budget.anim_max_clips} clip limit: export one "
                    "animation a file")
    long = [clip for clip in clips if budget.anim_max_seconds and clip.seconds > budget.anim_max_seconds]
    if long:
        worst = max(long, key=lambda clip: clip.seconds)
        said.append(f"{_clips(long)} over the {budget.anim_max_seconds:g} second limit (longest "
                    f"{worst.seconds:.1f} s): trim the frame range before export")
    short = [clip for clip in clips if budget.anim_min_seconds and clip.seconds < budget.anim_min_seconds]
    if short:
        said.append(f"{_clips(short)} under the {budget.anim_min_seconds:g} second minimum (shortest "
                    f"{min(clip.seconds for clip in short):.2f} s): the frame range was cut")
    if budget.anim_fps:
        off = [(clip, clip.rate) for clip in clips if clip.rate and abs(clip.rate - budget.anim_fps) > 0.5
               # Keys thinned out to every 2nd, 3rd ... frame are still on the project's frames.
               and abs(budget.anim_fps / clip.rate - round(budget.anim_fps / clip.rate)) > 0.02]
        if off:
            clip, rate = off[0]
            more = f", and {len(off) - 1} more" if len(off) > 1 else ""
            said.append(f"'{clip.name}'{more} has {rate:.0f} keys a second; this project animates at "
                        f"{budget.anim_fps:g}: it is resampled on import, and fast moves blur or stutter")
    if budget.anim_name_prefixes:
        wrong = [clip for clip in clips
                 if not clip.name.rsplit("|", 1)[-1].lower().startswith(
                     tuple(prefix.lower() for prefix in budget.anim_name_prefixes))]
        if wrong:
            said.append(f"{_clips(wrong)} does not start with {' or '.join(budget.anim_name_prefixes)}")
    return said


def _clips(clips: list[Clip]) -> str:
    shown = ", ".join(f"'{clip.name}'" for clip in clips[:3])
    return shown + (f" and {len(clips) - 3} more" if len(clips) > 3 else "")


def rig_findings(path: Path, budget) -> list[tuple[str, str]]:
    """[(rule, sentence)] about bone names, bones scaled away and required bones."""
    names, flat = bones_of(path)
    if not names:
        return []
    found: list[tuple[str, str]] = []
    twice = [name for name, count in Counter(names).items() if count > 1]
    if twice:
        shown = ", ".join(f"'{name}'" for name in twice[:3]) + (f" and {len(twice) - 3} more"
                                                                if len(twice) > 3 else "")
        found.append(("rig", f"more than one bone is called {shown}: engines find a bone by its name, so "
                      "animation and sockets land on the wrong one"))
    if flat:
        found.append(("rig", f"bone '{flat[0]}'" + (f" and {len(flat) - 1} more are" if len(flat) > 1 else " is")
                      + " scaled to nothing in the rest pose: what is weighted to it collapses to a point"))
    wanted = budget.required_bones
    if wanted:
        have = {name.lower() for name in names} | {name.rsplit(":", 1)[-1].lower() for name in names} \
            | {name.lower().replace("mixamorig", "", 1).lstrip("_:") for name in names}
        missing = [bone for bone in wanted if bone.lower() not in have]
        if missing:
            shown = ", ".join(missing[:5]) + (f" and {len(missing) - 5} more" if len(missing) > 5 else "")
            found.append(("skeleton", f"{len(missing)} of the {len(wanted)} bones the rig must have "
                          f"{'is' if len(missing) == 1 else 'are'} missing: {shown}; its animations will "
                          "not play on this one"))
    return found

