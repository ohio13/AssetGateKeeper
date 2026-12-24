"""A small skinned .glb for the tests: a box a rig makes 0.5 x 2 x 0.5 metres.

The mesh is stored lying down in centimetres, 50 x 50 x 100, and its two bones hang
under a node scaled by 0.01 and turned upright, as exporters write a character. The
second bone is moved, so the box is only 2 m tall once the bones have been applied:
the file's own numbers say 100."""
from __future__ import annotations

import json
import struct


def posed_figure() -> bytes:
    corners = [(x, y, z) for z in (0.0, 100.0) for x in (-25.0, 25.0) for y in (-25.0, 25.0)]
    faces = [0, 2, 3, 0, 3, 1, 4, 5, 7, 4, 7, 6, 0, 1, 5, 0, 5, 4,
             2, 6, 7, 2, 7, 3, 0, 4, 6, 0, 6, 2, 1, 3, 7, 1, 7, 5]
    blob = b"".join(struct.pack("<3f", *corner) for corner in corners)
    blob += b"".join(struct.pack("<4B", 1 if z else 0, 0, 0, 0) for _x, _y, z in corners)
    blob += struct.pack("<4f", 1, 0, 0, 0) * 8
    unit = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
    lifted = unit[:14] + (-100.0, 1)                       # the second bone's bind pose: z = 100
    blob += struct.pack("<16f", *unit) + struct.pack("<16f", *lifted)
    blob += struct.pack(f"<{len(faces)}H", *faces)
    offsets, sizes = [0, 96, 128, 256, 384], [96, 32, 128, 128, len(faces) * 2]
    document = {
        "asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "Armature", "scale": [0.01] * 3, "rotation": [-0.7071067811865476, 0, 0, 0.7071067811865476],
                   "children": [1, 3]},
                  {"name": "hips", "children": [2]}, {"name": "head", "translation": [0, 0, 200.0]},
                  {"name": "Figure", "mesh": 0, "skin": 0}],
        "skins": [{"joints": [1, 2], "inverseBindMatrices": 3}],
        "meshes": [{"name": "Figure", "primitives": [{"attributes": {
            "POSITION": 0, "JOINTS_0": 1, "WEIGHTS_0": 2}, "indices": 4}]}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 8, "type": "VEC3",
             "min": [-25, -25, 0], "max": [25, 25, 100]},
            {"bufferView": 1, "componentType": 5121, "count": 8, "type": "VEC4"},
            {"bufferView": 2, "componentType": 5126, "count": 8, "type": "VEC4"},
            {"bufferView": 3, "componentType": 5126, "count": 2, "type": "MAT4"},
            {"bufferView": 4, "componentType": 5123, "count": len(faces), "type": "SCALAR"}],
        "bufferViews": [{"buffer": 0, "byteOffset": offset, "byteLength": size}
                        for offset, size in zip(offsets, sizes)],
        "buffers": [{"byteLength": len(blob)}]}
    text = json.dumps(document).encode()
    text += b" " * (-len(text) % 4)
    blob += b"\0" * (-len(blob) % 4)
    return (struct.pack("<4sII", b"glTF", 2, 28 + len(text) + len(blob))
            + struct.pack("<II", len(text), 0x4E4F534A) + text
            + struct.pack("<II", len(blob), 0x004E4942) + blob)
