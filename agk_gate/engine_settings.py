"""What the engine will do with a file on import (23 Dec 2026).

Unity and Godot keep each file's import settings in a text file beside it
(``Rock_N.png.meta``, ``rock_normal.png.import``). A perfect texture imported the
wrong way still looks wrong, and nobody sees why: a normal map left on "Default"
is lit as if it were a colour, a roughness map read as sRGB is too rough.

Read here, never written. Each finding is ``import_settings`` in [severity]. The
kind of map comes from its name (``_Normal``, ``_ORM``, ``_BaseColor`` ...); a file
whose name says nothing is only checked for what any texture can get wrong.

:func:`godot_strict_finding` is a rule of its own, ``godot_strict``, off unless a
project asks. Godot imports every texture for 2D and puts a 3D one right the first
time the editor draws it (Detect 3D). A build made from the command line has no
window, so nothing is drawn and nothing is put right (tried in 4.2.2 and 4.8).

Unreal keeps these in the .uasset, which only the editor reads: its plug-in
(plugins/unreal/agk_validator.py) asks the same questions there.

And :func:`gltf_validator_findings`: Khronos' own validator, for a project that
ships glTF ([mesh] gltf_validator = true).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Optional

from agk_gate import texture_checks
from agk_gate.common import GATE_HOME, LOG

#: Unity's TextureImporterType numbers that matter here.
UNITY_DEFAULT, UNITY_NORMAL = 0, 1
#: Maps that hold numbers, not colours: read as linear data.
DATA_KINDS = {"roughness", "metallic", "occlusion", "height", "packed"}
#: A texture smaller than this costs little whatever its settings.
SMALL_EDGE = 256


def sidecar_paths(path: Path) -> tuple[Path, Path]:
    """Where Unity and Godot would keep this file's import settings."""
    return Path(f"{path}.meta"), Path(f"{path}.import")


def unity_settings(path: Path) -> Optional[dict]:
    """{setting: number} of a Unity .meta beside the file, or None.

    The file is YAML with one setting a line; the names are unique enough to read
    without a YAML library. A platform's own override (Android, iPhone) is left
    out: the default platform's value is the first of each name."""
    text = _text(sidecar_paths(path)[0])
    if text is None or "Importer:" not in text:
        return None
    found: dict = {}
    for name, value in re.findall(r"^\s*(\w+):\s*(-?\d+(?:\.\d+)?)\s*$", text, re.MULTILINE):
        found.setdefault(name, float(value) if "." in value else int(value))
    found["importer"] = re.search(r"^(\w+Importer):", text, re.MULTILINE).group(1) \
        if re.search(r"^(\w+Importer):", text, re.MULTILINE) else ""
    return found


def godot_settings(path: Path) -> Optional[dict]:
    """{setting: text} of a Godot .import beside the file, or None."""
    text = _text(sidecar_paths(path)[1])
    if text is None or "[params]" not in text:
        return None
    return {name: value.strip() for name, value in
            re.findall(r"^([\w/]+)=(.*)$", text.split("[params]", 1)[1], re.MULTILINE)}


def _text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
    except OSError:
        return None


def kind_of(path: Path) -> str:
    """The kind of map a texture's name claims, or ''."""
    from agk_gate.materials import kind_of_name
    if texture_checks.normal_name_convention(path)[0]:
        return "normal"
    if texture_checks.packed_layout(path):
        return "packed"
    return kind_of_name(path.name)


def green_is_flipped(path: Path) -> bool:
    """Does the engine turn this normal map's green over as it imports it?"""
    unity = unity_settings(path)
    if unity is not None:
        return unity.get("textureType") == UNITY_NORMAL and unity.get("flipGreenChannel") == 1
    godot = godot_settings(path)
    return godot is not None and godot.get("process/normal_map_invert_y") == "true"


def texture_findings(path: Path, width: int, height: int) -> list[str]:
    """What the import settings beside a texture get wrong, in words."""
    unity = unity_settings(path)
    if unity is not None and unity.get("importer") == "TextureImporter":
        return _unity_texture(unity, kind_of(path), max(width, height))
    godot = godot_settings(path)
    if godot is not None and "compress/mode" in godot:
        return _godot_texture(godot, kind_of(path), max(width, height))
    return []


def _unity_texture(settings: dict, kind: str, edge: int) -> list[str]:
    found = []
    usage = settings.get("textureType")
    if kind == "normal" and usage == UNITY_DEFAULT:
        found.append("Unity imports this normal map as a Default texture: surfaces are lit wrongly; "
                     "set Texture Type to Normal map")
    elif kind and kind != "normal" and usage == UNITY_NORMAL:
        found.append("Unity imports this as a Normal map, but its name says it is another kind; set "
                     "Texture Type to Default")
    if usage == UNITY_DEFAULT:
        if kind in DATA_KINDS and settings.get("sRGBTexture") == 1:
            found.append("Unity reads this map as sRGB colour, but it holds data: its values come out too "
                         "dark; untick sRGB (Color Texture)")
        elif kind in ("base_colour", "emissive") and settings.get("sRGBTexture") == 0:
            found.append("Unity reads this colour map as linear data: it comes out washed out; tick sRGB "
                         "(Color Texture)")
    if settings.get("isReadable") == 1:
        found.append("Read/Write is on in Unity: a second copy stays in memory; untick it unless a script "
                     "reads the pixels")
    if edge >= SMALL_EDGE and usage in (UNITY_DEFAULT, UNITY_NORMAL):
        if settings.get("textureCompression") == 0:
            found.append("Unity keeps this texture uncompressed: 4 to 8 times the memory; set Compression "
                         "to Normal or High Quality")
        if kind and settings.get("enableMipMap") == 0:
            found.append("Unity makes no mip maps for it: it shimmers at a distance and is slower to draw; "
                         "tick Generate Mipmaps")
    return found


def _godot_texture(settings: dict, kind: str, edge: int) -> list[str]:
    found = []
    # Godot turns these on by itself the first time a material uses the texture
    # (detect_3d), unless that was switched off or already decided.
    detects = settings.get("detect_3d/compress_to", "1") != "0"
    if kind == "normal" and settings.get("compress/normal_map") == "2":
        found.append("Godot is told this is not a normal map (Compress > Normal Map: Disabled): it loses "
                     "detail and lights wrongly; set it to Enable")
    elif kind and kind != "normal" and settings.get("compress/normal_map") == "1":
        found.append("Godot imports this as a normal map, but its name says it is another kind; set "
                     "Compress > Normal Map to Detect")
    if kind and edge >= SMALL_EDGE and not detects:
        if settings.get("compress/mode") in ("0", "1", "3"):
            found.append("Godot keeps this 3D texture uncompressed in video memory, and Detect 3D is off; "
                         "set Compress > Mode to VRAM Compressed")
        if settings.get("mipmaps/generate") == "false":
            found.append("Godot makes no mip maps for it, and Detect 3D is off: it shimmers at a distance; "
                         "turn Mipmaps > Generate on")
    return found


# - Godot without its editor - #

#: What Godot's texture importer reads and writes a .import for (27 Dec 2026).
GODOT_IMAGES = frozenset({".png", ".jpg", ".jpeg", ".tga", ".bmp", ".webp"})
#: What it gives a texture nobody has set up, in 4.2 to 4.8.
_GODOT_DEFAULTS = {"compress/mode": "0", "compress/normal_map": "0", "mipmaps/generate": "false",
                   "detect_3d/compress_to": "1"}
#: Compress > Mode: smaller in video memory too (VRAM Compressed, Basis Universal).
_GODOT_COMPRESSED = ("2", "4")
#: Maps for 3D surfaces that kind_of() has no word for.
_SURFACE_WORDS = {"macro", "detail", "detailmask", "mask", "opacity",
                  "specular"}


def godot_project(path: Path) -> Optional[Path]:
    """The Godot project a file is imported in, or None: outside of one, or in a
    folder a .gdignore keeps Godot out of."""
    for folder in Path(path).parents:
        if (folder / ".gdignore").is_file():
            return None
        if (folder / "project.godot").is_file():
            return folder
    return None


def godot_dependencies(path: Path) -> list[Path]:
    """The files besides its .import that decide how Godot imports ``path``."""
    project = godot_project(path)
    if project is None:
        return []
    found = [project / "project.godot"]
    for folder in Path(path).parents:
        found.append(folder / ".gdignore")
        if folder == project:
            break
    return found


def godot_import_defaults(project: Path) -> dict:
    """What this project gives a new texture: Project Settings > Import Defaults
    (``[importer_defaults]`` in project.godot) over Godot's own."""
    settings = dict(_GODOT_DEFAULTS)
    section = re.search(r"^\[importer_defaults\]\s*$(.*?)(?=^\[\w+\]\s*$|\Z)",
                        _text(project / "project.godot") or "", re.MULTILINE | re.DOTALL)
    texture = section and re.search(r"^texture\s*=\s*\{(.*?)^\}", section.group(1), re.MULTILINE | re.DOTALL)
    if texture:
        settings.update((name, value.strip()) for name, value in
                        re.findall(r'^\s*"([\w/]+)"\s*:\s*(.*?),?\s*$', texture.group(1), re.MULTILINE))
    return settings


def godot_strict_finding(path: Path, width: int, height: int) -> str:
    """What a Godot build with no editor window leaves wrong with a 3D texture, or ''.

    Only what the open editor would have put right. A texture whose Detect 3D is off
    was set up by somebody: ``import_settings`` has its say about that one."""
    path = Path(path)
    kind = kind_of(path)
    if max(width, height) < SMALL_EDGE or not (kind or _last_word(path) in _SURFACE_WORDS):
        return ""
    sidecar = sidecar_paths(path)[1]
    if sidecar.is_file():
        settings = godot_settings(path)
        if settings is None or "compress/mode" not in settings:
            return ""                      # kept as a file, or imported as something else
        start = "a Godot build from the command line leaves this texture"
    else:
        project = godot_project(path) if path.suffix.lower() in GODOT_IMAGES else None
        if project is None:
            return ""
        settings = godot_import_defaults(project)
        start = f"no Godot import settings yet ({sidecar.name}): a build from the command line makes this texture"
    detects = settings.get("detect_3d/compress_to", "1") != "0"
    compressed = settings.get("compress/mode") in _GODOT_COMPRESSED
    wrong, mend = [], []
    if detects and not compressed:
        wrong.append("uncompressed in video memory")
        mend.append("Compress > Mode to VRAM Compressed")
    if detects and settings.get("mipmaps/generate") == "false":
        wrong.append("without mip maps")
        mend.append("Mipmaps > Generate to On")
    if kind == "normal" and settings.get("compress/normal_map", "0") == "0" and (detects or compressed):
        wrong.append("not packed as a normal map")
        mend.append("Compress > Normal Map to Enable")
    if not wrong:
        return ""
    return (f"{start} {_listed(wrong)}: Detect 3D only works while the editor draws it; set {_listed(mend)}, "
            f"and keep the .import file in version control")


def _last_word(path: Path) -> str:
    words = re.split(r"[_\-. ]+", re.sub(r"[_\-. ]\d+k?$", "", path.stem, flags=re.IGNORECASE))
    return words[-1].lower() if len(words) > 1 else ""


def _listed(items: list) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def mesh_findings(path: Path) -> list[str]:
    unity = unity_settings(path)
    if unity is not None and unity.get("importer") == "ModelImporter" and unity.get("isReadable") == 1:
        return ["Read/Write is on for this model in Unity: a second copy of the mesh stays in memory; "
                "untick it unless a script changes the mesh"]
    return []


# - Khronos' glTF validator - #

ENV_VALIDATOR = "AGK_GLTF_VALIDATOR"
#: Said about most files with a normal map: every engine works out its own tangents.
_VALIDATOR_QUIET = {"MESH_PRIMITIVE_GENERATED_TANGENT_SPACE"}
#: Run through Node when the npm package is installed instead of the program.
_NODE_SCRIPT = """
const fs = require('fs'), path = require('path');
const file = process.argv[process.argv.length - 1], home = path.dirname(file);
require('gltf-validator').validateBytes(new Uint8Array(fs.readFileSync(file)), {
  uri: path.basename(file), maxIssues: 200,
  externalResourceFunction: (uri) => new Promise((resolve, reject) =>
    fs.readFile(path.resolve(home, decodeURIComponent(uri)), (error, data) =>
      error ? reject(error.toString()) : resolve(new Uint8Array(data))))
}).then((report) => console.log(JSON.stringify(report)), (error) => { console.error(error); process.exit(3); });
"""


@lru_cache(maxsize=1)
def gltf_validator_command() -> Optional[tuple]:
    """(command before the file name, extra environment), or None when it is not installed."""
    named = os.environ.get(ENV_VALIDATOR) or shutil.which("gltf_validator")
    if named:
        return (named, "-o"), {}
    node = shutil.which("node")
    if not node:
        return None
    places = [str(GATE_HOME / "node_modules")]
    npm = shutil.which("npm")
    if npm:
        try:
            asked = subprocess.run([npm, "root", "-g"], capture_output=True, text=True, timeout=20)
            places.append(asked.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    places.extend(item for item in os.environ.get("NODE_PATH", "").split(os.pathsep) if item)
    if any((Path(place) / "gltf-validator").is_dir() for place in places if place):
        return (node, "-e", _NODE_SCRIPT, "--"), {"NODE_PATH": os.pathsep.join(places)}
    return None


def gltf_validator_findings(path: Path) -> tuple[list[str], list[str], str]:
    """(errors, warnings, why it did not run) from Khronos' glTF validator."""
    command = gltf_validator_command()
    if command is None:
        return [], [], ("Khronos' glTF validator is not installed: npm install -g gltf-validator, or put "
                        f"gltf_validator on the PATH ({ENV_VALIDATOR} names it)")
    before, extra = command
    try:
        done = subprocess.run([*before, str(Path(path).resolve())], capture_output=True, timeout=120,
                              env=dict(os.environ, **extra))
        report = json.loads(done.stdout.decode("utf-8", errors="replace"))
        messages = report["issues"]["messages"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        LOG.debug("gltf validator: %s", exc)
        return [], [], f"Khronos' glTF validator could not check it ({type(exc).__name__})"
    grouped: dict = {}
    for message in messages:
        if message.get("severity") in (0, 1) and message.get("code") not in _VALIDATOR_QUIET:
            grouped.setdefault((message["severity"], message.get("code", "")), []).append(message)
    lines: tuple[list, list] = ([], [])
    for (severity, code), same in sorted(grouped.items()):
        where = same[0].get("pointer") or ""
        more = f", and {len(same) - 1} more like it" if len(same) > 1 else ""
        lines[severity].append(f"glTF validator: {same[0].get('message', code)}"
                               + (f" ({where}{more})" if where else more))
    return lines[0], lines[1], ""
