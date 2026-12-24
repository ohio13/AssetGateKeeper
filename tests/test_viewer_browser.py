"""Drive the Art Workstation viewer in a real browser (Chromium via Playwright).

The API suite (test_workstation.py) passed while the viewer showed the wrong
model, refused embedded glTF buffers and crashed on Geometry -> Textured: none
of that is visible without a browser. Every check here is a bug found by
driving the page on 2026-11-02.

Needs ``pip install playwright`` and ``python -m playwright install chromium``.
Without them the suite says so and exits 0 (CI installs both and runs it).
"""
import http.server
import io
import json
import math
import shutil
import socketserver
import struct
import sys
import threading
import urllib.request
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

ROOT = Path(__file__).resolve().parent.parent
for extra in (str(ROOT), str(ROOT / "server"), str(ROOT / "engine")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("SKIPPED: playwright is not installed (pip install playwright && "
          "python -m playwright install chromium)")
    raise SystemExit(0)

import art_workstation_server as aws  # noqa: E402
import lod_manager  # noqa: E402

WORK = Path("scratch") / "viewer_browser"
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True)
failures = []


def expect(label, condition, detail=""):
    print(("  ok   " if condition else "  FAIL ") + label + (f"  [{detail}]" if detail else ""))
    if not condition:
        failures.append(label)


# --- fixtures: every kind of asset the audit tripped over --------------------
CUBE = lod_manager.Mesh(
    [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)],
    [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
     (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)])


def sphere(rings=24, segments=48):
    import math
    points = [(0.0, 1.0, 0.0)]
    for ring in range(1, rings):
        phi = math.pi * ring / rings
        for segment in range(segments):
            theta = 2 * math.pi * segment / segments
            points.append((math.sin(phi) * math.cos(theta), math.cos(phi),
                           math.sin(phi) * math.sin(theta)))
    points.append((0.0, -1.0, 0.0))
    faces = []
    for segment in range(segments):
        faces.append((0, 1 + (segment + 1) % segments, 1 + segment))
    for ring in range(rings - 2):
        for segment in range(segments):
            a = 1 + ring * segments + segment
            b = 1 + ring * segments + (segment + 1) % segments
            faces += [(a, b, b + segments), (a, b + segments, a + segments)]
    last = len(points) - 1
    base = 1 + (rings - 2) * segments
    for segment in range(segments):
        faces.append((last, base + segment, base + (segment + 1) % segments))
    return lod_manager.Mesh(points, faces)


lod_manager.write_glb(WORK / "cube.glb", CUBE, "cube")
lod_manager.write_gltf(WORK / "embedded.gltf", sphere(), "embedded")   # data: URI buffer
lod_manager.write_obj(WORK / "ball.obj", sphere(), "ball")


def png(width, height):
    import zlib
    raw = b"".join(b"\x00" + b"\x80\x80\x80" * width for _ in range(height))
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


(WORK / "rock_Albedo.png").write_bytes(png(64, 64))
(WORK / "tool.exe").write_bytes(b"MZ")
(WORK / "second.glb").write_bytes((WORK / "cube.glb").read_bytes())
lod_manager.write_glb(WORK / "one_tri.glb",
                      lod_manager.Mesh([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2)]), "lod")
(WORK / "ball_LOD3.glb").write_bytes((WORK / "one_tri.glb").read_bytes())
FBX = ROOT / "tests" / "fixtures" / "fbx" / "cube_subd3.fbx"
(WORK / "scene.blend").write_bytes(b"BLENDER-v300" + b"\x00" * 64)
(WORK / "junk.glb").write_bytes(b"\x13\x37" * 300)

# A .gltf whose buffer is a separate rock.bin, as Blender exports it.
import base64  # noqa: E402
_doc = json.loads((WORK / "embedded.gltf").read_text())
_blob = base64.b64decode(_doc["buffers"][0]["uri"].split(",", 1)[1])
_doc["buffers"][0]["uri"] = "rock.bin"
(WORK / "rock.gltf").write_text(json.dumps(_doc))
(WORK / "rock.bin").write_bytes(_blob)
# The same geometry under another name: a .gltf uploaded without its .bin.
(WORK / "boulder.gltf").write_text(json.dumps(_doc))

# An .obj with its .mtl and texture.
_obj = (WORK / "ball.obj").read_text().replace("v ", "mtllib crate.mtl\nusemtl planks\nv ", 1)
(WORK / "crate.obj").write_text(_obj)
(WORK / "crate.mtl").write_text("newmtl planks\nKd 0.8 0.5 0.2\nmap_Kd planks_Albedo.png\n")
(WORK / "planks_Albedo.png").write_bytes(png(32, 32))
# Two crates sharing one texture, for the Windows drop order (alphabetical).
for _name in ("crate_b", "crate_c"):
    (WORK / f"{_name}.obj").write_text(
        (WORK / "ball.obj").read_text().replace("v ", f"mtllib {_name}.mtl\nusemtl planks\nv ", 1))
    (WORK / f"{_name}.mtl").write_text("newmtl planks\nKd 0.8 0.5 0.2\nmap_Kd shared_Albedo.png\n")
(WORK / "shared_Albedo.png").write_bytes(png(32, 32))

from PIL import Image  # noqa: E402
Image.new("RGB", (32, 32), (90, 120, 60)).save(WORK / "stone_Albedo.tga")

db = WORK / "ws.db"
data = WORK / "data"
aws.init_db(db)
ids = {}
ids["cube"] = aws.create_asset(db, data, "cube.glb", (WORK / "cube.glb").read_bytes())["id"]
ids["embedded"] = aws.create_asset(db, data, "embedded.gltf",
                                   (WORK / "embedded.gltf").read_bytes())["id"]
ids["ball"] = aws.create_asset(db, data, "ball.obj", (WORK / "ball.obj").read_bytes(),
                               provenance={"verdict": "FAILED", "problems": "too heavy",
                                           "source": "cli"})["id"]
ids["fbx"] = aws.create_asset(db, data, "cube_subd3.fbx", FBX.read_bytes())["id"]
ids["png"] = aws.create_asset(db, data, "rock_Albedo.png",
                              (WORK / "rock_Albedo.png").read_bytes())["id"]
aws.generate_lods(db, data, ids["ball"], [0.5, 0.25])
aws.generate_lods(db, data, ids["embedded"], [0.5])
aws.generate_lods(db, data, ids["fbx"], [0.5])
ids["blend"] = aws.create_asset(db, data, "scene.blend", (WORK / "scene.blend").read_bytes())["id"]
ids["junk"] = aws.create_asset(db, data, "junk.glb", (WORK / "junk.glb").read_bytes())["id"]
ids["tga"] = aws.create_asset(db, data, "stone_Albedo.tga",
                              (WORK / "stone_Albedo.tga").read_bytes())["id"]

server = aws.build_server("127.0.0.1", 0, db, data, quiet=True)
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{port}"


class Evil(http.server.SimpleHTTPRequestHandler):
    """Another site the reviewer happens to have open."""

    def do_GET(self):  # noqa: N802
        body = ("<!doctype html><script>"
                f"fetch('{BASE}/api/notes', {{method: 'POST', mode: 'no-cors',"
                " headers: {'Content-Type': 'text/plain'},"
                f" body: JSON.stringify({{asset_id: {ids['cube']}, category: 'Other',"
                " note_text: 'written by another website'})});"
                "</script>evil").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class QuietServer(socketserver.TCPServer):
    def handle_error(self, request, client_address):   # the browser hanging up is fine
        pass


evil = QuietServer(("127.0.0.1", 0), Evil)
threading.Thread(target=evil.serve_forever, daemon=True).start()


def notes_of(asset_id):
    with urllib.request.urlopen(f"{BASE}/api/assets/{asset_id}/notes") as response:
        return [note["note_text"] for note in json.loads(response.read())["notes"]]


with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page_errors, console_errors = [], []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)

    def status():
        return page.locator("#status").inner_text()

    def readout():
        return page.locator("#readout").inner_text().replace("\n", " ")

    def hint_visible():
        return page.locator("#viewport-hint").is_visible()

    def until(condition, timeout=15000):
        """Wait for a page condition instead of a fixed time (CI runners vary).
        On timeout carry on: the expect() that follows reports what it saw."""
        try:
            page.wait_for_function(condition, timeout=timeout)
        except Exception:
            pass

    LOD_SHOWN = ("(level) => { const s = document.getElementById('status').textContent;"
                 " return s.startsWith('error') || (s.includes(level) && !s.startsWith('loading')); }")

    def pick(asset_id):
        # Wait for *this* asset: the status bar names it once it has settled.
        # The list is redrawn when the library refreshes: an asset found a
        # moment before a redraw is gone when the click arrives (the job timed
        # out here once in CI, 11 Nov 2026), so wait for it and try once more.
        card = f'#asset-list .asset[data-id="{asset_id}"]'
        for attempt in (0, 1):
            try:
                page.wait_for_selector(card, state="attached", timeout=20000)
                name = page.locator(f"{card} .name").inner_text(timeout=5000)
                name = name.replace("FAILED", "").replace("PASSED", "").strip()
                page.locator(card).click(timeout=5000)
                break
            except Exception:
                if attempt:
                    raise
                page.wait_for_timeout(500)
        page.wait_for_function(
            "(name) => { const s = document.getElementById('status').textContent;"
            " return s.includes(name) && !s.startsWith('loading'); }",
            arg=name, timeout=15000)

    page.goto(f"{BASE}/viewer?live=0")
    page.wait_for_selector("#asset-list .asset:not([hidden])")

    print("1. every previewable format loads")
    pick(ids["cube"])
    expect("a .glb loads", status() == "cube.glb" and not hint_visible(), status())
    expect("its readout is its own (12 tris)", "12 tris" in readout(), readout())
    pick(ids["embedded"])
    expect("a .gltf with an embedded data: buffer loads (CSP refused it)",
           status() == "embedded.gltf" and not hint_visible(), status())
    page.locator("#lod-buttons button[data-level='LOD1']").click()
    until(f"() => ({LOD_SHOWN})('LOD1')")
    expect("a .gltf LOD loads", not status().startswith("error"), status())
    pick(ids["ball"])
    page.locator("#lod-buttons button[data-level='LOD1']").click()
    until(f"() => ({LOD_SHOWN})('LOD1')")
    expect("an .obj LOD loads (was parsed as glTF)", not status().startswith("error")
           and "LOD1" in readout(), (status(), readout()))

    print("2. FBX: a converted .glb, and it says so")
    pick(ids["cube"])
    pick(ids["fbx"])
    warning = page.locator("#preview-warning")
    expect("an FBX is drawn (through its converted preview)", not hint_visible()
           and status() == "cube_subd3.fbx", status())
    expect("the conversion warning is on screen", warning.is_visible()
           and ".glb converted from this FBX" in warning.inner_text(), warning.inner_text()[:80])
    expect("its numbers are the gate's, from the FBX (768 tris)", "768 tris" in readout(), readout())
    page.locator("#lod-buttons button[data-level='LOD1']").click()
    until(f"() => ({LOD_SHOWN})('LOD1')")
    expect("an FBX LOD loads and keeps the warning", warning.is_visible()
           and not status().startswith("error") and "LOD1" in readout(), (status(), readout()))
    pick(ids["cube"])
    expect("the warning goes away for a real .glb", not warning.is_visible())

    print("3. an asset that cannot be drawn never shows the previous one")
    pick(ids["blend"])
    expect("a .blend shows the no-preview panel", hint_visible()
           and "no 3D preview" in page.locator("#hint-title").inner_text(),
           page.locator("#hint-title").inner_text())
    expect("the readout no longer shows the cube's 12 tris", "12 tris" not in readout(), readout())
    expect("the header names the .blend", "scene.blend" in status(), status())
    expect("the cube's material sliders are gone",
           "no 3d model" in page.locator("#materials").inner_text().lower(),
           page.locator("#materials").inner_text())
    expect("a note can be added to an unmeasured asset", page.locator("#note-submit").is_enabled())
    page.fill("#note-text", "needs a re-export")
    page.locator("#note-submit").click()
    for _ in range(50):                    # wait for it, not a fixed time (slow CI runners)
        if "needs a re-export" in notes_of(ids["blend"]):
            break
        page.wait_for_timeout(100)
    expect("... and it is saved", "needs a re-export" in notes_of(ids["blend"]), notes_of(ids["blend"]))
    pick(ids["junk"])
    expect("a corrupt .glb is called broken, not unverified",
           "is broken" in page.locator("#hint-title").inner_text()
           and "broken" in page.locator(f'#asset-list .asset[data-id="{ids["junk"]}"]').inner_text(),
           page.locator("#hint-title").inner_text())
    page.click("button.filter[data-filter='attention']")
    expect("... and it needs attention",
           page.locator(f'#asset-list .asset[data-id="{ids["junk"]}"]').is_visible())
    page.click("button.filter[data-filter='all']")

    print("4. textures are shown")
    # 14 Nov 2026: a texture uploaded on its own is under the Textures tab, not in the main list.
    texture_row = page.locator(f'#asset-list .asset[data-id="{ids["png"]}"]')
    expect("a texture is not in the main list ...", not texture_row.is_visible())
    page.click("button.filter[data-filter='textures']")
    expect("... it is under the Textures tab, which counts them",
           texture_row.is_visible() and "Textures" in page.locator("#filter-textures").inner_text()
           and any(ch.isdigit() for ch in page.locator("#filter-textures").inner_text())
           and not page.locator('#asset-list .asset:not([data-kind="texture"])').first.is_visible(),
           page.locator("#filter-textures").inner_text())
    pick(ids["png"])
    image = page.locator("#texture-img")
    page.wait_for_function("() => document.getElementById('texture-img').naturalWidth > 0", timeout=10000)
    expect("a PNG is drawn as an image", page.locator("#texture-view").is_visible()
           and image.evaluate("img => img.naturalWidth") == 64)
    expect("with its size", "64x64" in page.locator("#texture-caption").inner_text()
           and "64x64" in readout(), page.locator("#texture-caption").inner_text())
    expect("its library card shows its size, not '0 tris'",
           "0 tris" not in page.locator(f'#asset-list .asset[data-id="{ids["png"]}"]').inner_text())
    pick(ids["tga"])
    page.wait_for_function("() => document.getElementById('texture-img').naturalWidth === 32",
                           timeout=10000)
    expect("a TGA is converted to PNG for preview, and says so",
           "converted to PNG" in page.locator("#texture-caption").inner_text(),
           page.locator("#texture-caption").inner_text())

    print("4b. the texture previewer: tiled, channels, a lit sphere with its set (15 Dec 2026)")
    import io as _pio
    from PIL import Image as _PImage

    def _png(colour, size=(64, 64)):
        buffer = _pio.BytesIO()
        _PImage.new("RGB", size, colour).save(buffer, format="PNG")
        return buffer.getvalue()
    set_ids = {name: aws.create_asset(db, data, f"T_Slab_{name}.png", _png(colour))["id"]
               for name, colour in (("BaseColor", (150, 120, 90)), ("Normal_DX", (128, 128, 255)),
                                    ("ORM", (255, 180, 0)))}
    page.reload()
    page.wait_for_selector(f'#asset-list .asset[data-id="{set_ids["BaseColor"]}"]', state="attached",
                           timeout=15000)
    if page.locator("button.filter[data-filter='textures']").get_attribute("class").find("active") < 0:
        page.click("button.filter[data-filter='textures']")
    pick(set_ids["BaseColor"])
    page.wait_for_function("() => document.getElementById('texture-img').naturalWidth > 0", timeout=10000)
    expect("a texture says how many more maps of its set are in the library",
           "2 more maps of this set" in page.locator("#texture-caption").inner_text(),
           page.locator("#texture-caption").inner_text())
    page.click("[data-texture-mode=tiled]")
    expect("Tiled repeats it 3 x 3",
           page.locator("#texture-tiled").is_visible() and not page.locator("#texture-img").is_visible()
           and "33.333%" in page.locator("#texture-tiled").evaluate("el => el.style.backgroundSize"))
    pick(set_ids["ORM"])
    page.wait_for_function("() => document.getElementById('texture-img').naturalWidth > 0", timeout=10000)
    expect("another texture opens as an image again", page.locator("#texture-img").is_visible())
    page.click("[data-texture-mode=channels]")
    _channels = page.locator("#texture-channels")
    page.wait_for_function("() => document.getElementById('texture-channels').naturalWidth > 0", timeout=10000)
    _probe = _channels.evaluate("""img => {
        const canvas = document.createElement('canvas');
        canvas.width = img.naturalWidth; canvas.height = img.naturalHeight;
        const c = canvas.getContext('2d');
        c.drawImage(img, 0, 0);
        const w = (canvas.width - 8) / 2, label = Math.max(13, Math.round(w / 18)) + 10;
        const at = (x, y) => Array.from(c.getImageData(x, y, 1, 1).data).slice(0, 3);
        return {red: at(10, label + 10), green: at(w + 8 + 10, label + 10),
                blue: at(10, (canvas.height - 8) / 2 + label + 8 + 10), width: canvas.width};
    }""")
    expect("Channels shows red, green and blue apart, as grey (an ORM: 255, 180, 0)",
           _channels.is_visible() and _probe["red"] == [255, 255, 255]
           and _probe["green"] == [180, 180, 180] and _probe["blue"] == [0, 0, 0], _probe)
    page.click("[data-texture-mode=sphere]")
    page.wait_for_selector("#sphere-bar:not([hidden])", timeout=15000)
    _maps = page.locator("#sphere-maps").inner_text()
    expect("Sphere puts the set on a lit sphere: the ORM, its base colour, its DirectX normal map",
           "T_Slab_ORM.png (occlusion, roughness, metallic)" in _maps
           and "T_Slab_BaseColor.png (base colour)" in _maps
           and "T_Slab_Normal_DX.png (normal, DirectX)" in _maps
           and not page.locator("#texture-view").is_visible(), _maps)
    page.wait_for_timeout(800)
    _shot = _PImage.open(_pio.BytesIO(page.locator("#canvas-host > canvas").screenshot())).convert("RGB")
    _lit = list(_shot.getpixel((_shot.width // 2, _shot.height // 2)))
    expect("... and it is drawn (the middle of the view is not the background)",
           _lit != [13, 16, 22], _lit)
    page.click("[data-sphere-repeat='4']")
    expect("... tiled 4 times round, keeping the texture square",
           page.evaluate("() => document.querySelector('[data-sphere-repeat=\\'4\\']').classList.contains('active')"))
    page.click("#sphere-back")
    expect("Back to image shows the flat image again",
           page.locator("#texture-img").is_visible() and page.locator("#sphere-bar").is_hidden())
    page.click("[data-texture-mode=sphere]")
    page.wait_for_selector("#sphere-bar:not([hidden])", timeout=15000)
    page.click("button.filter[data-filter='all']")
    pick(ids["cube"])
    expect("picking a model clears the sphere", page.locator("#sphere-bar").is_hidden())
    page.click("button.filter[data-filter='all']")
    pick(ids["cube"])
    expect("the texture view is cleared for a mesh", not page.locator("#texture-view").is_visible())

    print("5. materials")
    pick(ids["cube"])
    page.click("#mode-geometry")
    page.click("#mode-textured")
    page.click("#mode-geometry")
    page.click("#mode-textured")
    expect("Geometry -> Textured does not throw", not page_errors, page_errors[:1])

    print("6. verdicts")
    page.goto(f"{BASE}/viewer?live=0&asset={ids['ball']}")
    page.wait_for_function(
        "() => !document.getElementById('status').textContent.startsWith('loading')"
        " && document.getElementById('status').textContent !== 'loading…'", timeout=15000)
    page.wait_for_timeout(500)
    verdict = page.locator("#verdict-panel").inner_text()
    expect("a deep link shows the asset's verdict (was 'No asset selected')",
           "FAILED" in verdict and "too heavy" in verdict, verdict.replace("\n", " | "))
    page.click("button.filter[data-filter='attention']")
    visible = page.locator("#asset-list .asset:visible").count()
    expect("an upper-case FAILED counts as needing attention",
           page.locator(f'#asset-list .asset[data-id="{ids["ball"]}"]').is_visible()
           and visible == 2, visible)            # ball.obj (FAILED) + junk.glb (broken)
    page.click("button.filter[data-filter='all']")

    print("7. uploads")
    page.set_input_files("#upload", str(WORK / "tool.exe"))
    page.wait_for_function("() => !document.getElementById('status').textContent.startsWith('uploading')",
                           timeout=15000)
    expect("a refused file is reported, not left on 'uploading'",
           "refused" in status() and "tool.exe" in status(), status())
    page.set_input_files("#upload", [str(WORK / "second.glb"), str(WORK / "rock_Albedo.png")])
    page.wait_for_function("() => !document.getElementById('status').textContent.startsWith('uploading')",
                           timeout=15000)
    page.wait_for_timeout(500)
    names = page.locator("#asset-list").text_content()  # hidden rows too: textures have their own tab
    expect("several files upload in one go; the unchanged one is not duplicated (W1)",
           "second.glb" in names and names.count("rock_Albedo.png") == 1, status())
    page.set_input_files("#upload", str(WORK / "rock_Albedo.png"))
    page.wait_for_function("() => !document.getElementById('status').textContent.startsWith('uploading')",
                           timeout=15000)
    expect("re-uploading the same file says it is unchanged", "unchanged" in status(), status())

    print("7b. a different file with a name already in the library (audit 2026-11-02)")
    (WORK / "dup").mkdir(exist_ok=True)
    (WORK / "dup" / "second.glb").write_bytes((WORK / "one_tri.glb").read_bytes())
    page.set_input_files("#upload", str(WORK / "dup" / "second.glb"))
    page.wait_for_selector("#version-choice:not([hidden])", timeout=10000)
    expect("the viewer asks: next version, or a separate asset?",
           "already in the library" in page.locator("#version-choice").inner_text())
    page.click("#vc-new")
    page.wait_for_function("() => !document.getElementById('status').textContent.startsWith('uploading')",
                           timeout=15000)
    page.wait_for_timeout(500)
    expect("Separate asset keeps both in the library",
           page.locator("#asset-list").inner_text().count("second.glb") == 2,
           page.locator("#asset-list").inner_text()[:300])
    (WORK / "dup" / "second.glb").write_bytes((WORK / "ball_LOD3.glb").read_bytes()[:-4] + b"    ")
    page.set_input_files("#upload", str(WORK / "dup" / "second.glb"))
    page.wait_for_selector("#version-choice:not([hidden])", timeout=10000)
    page.click("#vc-version")
    page.wait_for_function("() => !document.getElementById('status').textContent.startsWith('uploading')",
                           timeout=15000)
    page.wait_for_timeout(500)
    expect("New version makes it the next version of the newest same-named asset",
           "v2" in status() or "version" in status(), status())

    print("8. collision")
    pick(ids["cube"])
    page.select_option("#collision-kind", "hull")
    page.click("#collision-derive")
    for _ in range(100):                   # until the server has the hull (not a fixed time)
        with urllib.request.urlopen(f"{BASE}/api/assets/{ids['cube']}/collision.obj") as response:
            hull_obj = response.read().decode()
        if sum(line.startswith("f ") for line in hull_obj.splitlines()) == 12:
            break
        page.wait_for_timeout(100)
    expect("a hull rebuilt from the mesh exports (was 413)",
           sum(line.startswith("f ") for line in hull_obj.splitlines()) == 12,
           sum(line.startswith("f ") for line in hull_obj.splitlines()))

    print("8b. files an asset references travel with it")
    def upload(paths):
        page.set_input_files("#upload", [str(path) for path in paths])
        page.wait_for_function(
            "() => { const s = document.getElementById('status').textContent;"
            " return !s.startsWith('uploading') && !s.startsWith('adding') && !s.startsWith('loading'); }",
            timeout=20000)
        page.wait_for_timeout(600)

    upload([WORK / "rock.bin", WORK / "rock.gltf"])
    expect("a .gltf dropped with its .bin loads (was 'could not read mesh: rock.bin')",
           not hint_visible() and "1 file added alongside" in status(), status())
    expect("the .bin is not a second asset", "rock.bin" not in page.locator("#asset-list").inner_text())
    upload([WORK / "boulder.gltf"])
    expect("a .gltf alone says what it is waiting for",
           "waiting for its files" in page.locator("#hint-title").inner_text()
           and "rock.bin" in page.locator("#hint-body").inner_text(),
           page.locator("#hint-title").inner_text())
    upload([WORK / "rock.bin"])
    expect("dropping the .bin onto it completes it", not hint_visible()
           and "added alongside" in status(), status())
    upload([WORK / "crate.obj", WORK / "crate.mtl", WORK / "planks_Albedo.png"])
    expect("an .obj with its .mtl and texture uses its material",
           "planks" in page.locator("#materials").inner_text(), page.locator("#materials").inner_text())
    expect("... and the texture is not a separate asset",
           "planks_Albedo.png" not in page.locator("#asset-list").inner_text())
    # The developer's 4 Nov test: Windows hands a drop over alphabetically, .mtl before
    # .obj, and the .mtl and texture became assets of their own.
    upload([WORK / "crate_b.mtl", WORK / "crate_b.obj", WORK / "crate_c.mtl",
            WORK / "crate_c.obj", WORK / "shared_Albedo.png"])
    _library = page.locator("#asset-list").inner_text()
    expect("dropped in Windows order (.mtl first), the .mtl files are not assets of their own",
           "crate_b.mtl" not in _library and "crate_c.mtl" not in _library, _library)
    expect("... nor is the texture the two crates share",
           "shared_Albedo.png" not in _library, _library)
    with urllib.request.urlopen(f"{BASE}/api/assets") as response:
        _rows = json.loads(response.read())
    _rows = _rows.get("assets", _rows) if isinstance(_rows, dict) else _rows
    _crates = {row["filename"]: row["id"] for row in _rows if row["filename"] in ("crate_b.obj", "crate_c.obj")}
    _waiting = {}
    for _name, _id in _crates.items():
        with urllib.request.urlopen(f"{BASE}/api/assets/{_id}") as response:
            _waiting[_name] = json.loads(response.read()).get("missing")
    expect("... and BOTH crates got their .mtl and the shared texture (nothing missing)",
           len(_crates) == 2 and all(value == [] for value in _waiting.values()), _waiting)

    print("8c. LODs: generate, upload, warnings, delete")
    page.goto(f"{BASE}/viewer?live=0")
    page.wait_for_selector("#asset-list .asset")
    verdict_box = page.locator("#verdict-panel").bounding_box()
    covering = page.evaluate(
        "([x, y]) => { const el = document.elementFromPoint(x, y);"
        " return !!(el && el.closest('#verdict-panel')); }",
        [verdict_box["x"] + 20, verdict_box["y"] + 10]) if verdict_box else False
    expect("the gate verdict panel is on screen (another panel drew over it)", covering, verdict_box)
    pick(ids["cube"])
    page.select_option("#lod-preset", "0.5,0.25,0.125")
    page.click("#lod-generate")
    page.wait_for_function("() => /generated|error/.test(document.getElementById('lod-progress').textContent)",
                           timeout=30000)
    progress_text = page.locator("#lod-progress").inner_text()
    expect("Generate LODs runs from the viewer", "3 LODs generated" in progress_text, progress_text)
    expect("... and says the 12-triangle box's LODs save nothing",
           "save nothing" in progress_text
           and page.locator("#lod-buttons button.warned").count() == 3
           and "same triangle count as the source" in page.locator("#lod-list").inner_text(),
           page.locator("#lod-list").inner_text()[:160])
    pick(ids["ball"])
    page.select_option("#lod-upload-level", "LOD4")
    page.set_input_files("#lod-upload", str(WORK / "one_tri.glb"))
    page.wait_for_function("() => /is now LOD4|error/.test(document.getElementById('lod-progress').textContent)",
                           timeout=15000)
    expect("Upload your own LOD stores it as a level",
           "is now LOD4" in page.locator("#lod-progress").inner_text()
           and "uploaded" in page.locator("#lod-list .lod-row[data-level='LOD4']").inner_text(),
           page.locator("#lod-progress").inner_text())
    count_before = page.locator("#asset-list .asset").count()
    page.set_input_files("#upload", str(WORK / "ball_LOD3.glb"))
    page.wait_for_function("() => /LOD added|refused/.test(document.getElementById('status').textContent)",
                           timeout=15000)
    expect("a file named ball_LOD3 becomes LOD3 of ball.obj, not a new asset",
           "LOD3 of ball.obj" in status() and page.locator("#asset-list .asset").count() == count_before,
           status())
    page.locator("#lod-buttons button[data-level='LOD4']").click()
    until(f"() => ({LOD_SHOWN})('LOD4')")
    expect("viewing an uploaded LOD says so", "your LOD (uploaded)" in readout(), readout())
    page.locator("#lod-list .lod-row[data-level='LOD4'] .del").click()
    # Wait for the result, not a fixed time: 800 ms was too short on a busy CI runner.
    try:
        page.wait_for_function(
            "() => !document.querySelector(\"#lod-list .lod-row[data-level='LOD4']\")"
            " && document.getElementById('readout').textContent.trim().startsWith('source')",
            timeout=15000)
    except Exception:  # noqa: BLE001 - the expect below reports what was on screen
        pass
    expect("deleting the LOD on screen goes back to the source",
           page.locator("#lod-list .lod-row[data-level='LOD4']").count() == 0
           and readout().startswith("source"), readout())
    report_href = page.locator("#asset-report").get_attribute("href") or ""
    expect("the inspector links the printable report",
           page.locator("#asset-report").is_visible() and report_href.endswith(f"/api/assets/{ids['ball']}/report"),
           report_href)
    report = page.request.get(BASE + report_href)
    expect("... and it opens", report.status == 200 and "ball.obj" in report.text(), str(report.status))
    page.click("#asset-delete")
    expect("Delete asset asks for a second click", "Click again" in page.locator("#asset-delete").inner_text()
           and page.locator(f'#asset-list .asset[data-id="{ids["ball"]}"]').count() == 1)
    page.click("#asset-delete")
    page.wait_for_function("(id) => !document.querySelector(`#asset-list .asset[data-id='${id}']`)",
                           arg=ids["ball"], timeout=10000)
    expect("... and the second click deletes it",
           page.locator(f'#asset-list .asset[data-id="{ids["ball"]}"]').count() == 0 and hint_visible(),
           status())

    print("8d. Check for fixes: a verified copy, the original kept")
    _npot = io.BytesIO()
    Image.new("RGB", (100, 60), (110, 100, 90)).save(_npot, format="PNG")
    ids["npot"] = aws.create_asset(db, data, "bark.png", _npot.getvalue())["id"]
    page.goto(f"{BASE}/viewer?live=0&asset={ids['npot']}")
    page.wait_for_function("() => document.getElementById('status').textContent === 'bark.png'",
                           timeout=15000)
    expect("a .png offers Check for fixes", page.locator("#asset-heal").is_visible())
    stored_before = len(aws.list_assets(db))
    page.click("#asset-heal")
    page.wait_for_selector("#heal-result:not([hidden])", timeout=10000)
    heal_text = page.locator("#heal-result").inner_text()
    expect("... which lists what the healer would change, and the budget",
           "renamed bark.png -> bark_Albedo.png" in heal_text and "resized 100x60 -> 128x64" in heal_text
           and "default budget" in heal_text and "next version of this asset" in heal_text
           and "this version is not changed" in heal_text, heal_text)
    expect("... and offers to make the copy",
           page.locator("#asset-heal").inner_text() == "Make fixed copy")
    expect("checking stored nothing", len(aws.list_assets(db)) == stored_before)
    page.click("#asset-heal")
    page.wait_for_function("() => document.getElementById('status').textContent"
                           ".startsWith('fixed copy of bark.png')", timeout=15000)
    verdict_text = page.locator("#verdict-body").inner_text()
    expect("the fixed copy is selected, and says where it came from",
           f"Fixed copy of #{ids['npot']}" in verdict_text and "PASSED" in verdict_text
           and "bark_Albedo.png" in status(), verdict_text)
    expect("... and has nothing left to fix", "Check for fixes" in page.locator("#asset-heal").inner_text())
    expect("the fixed copy is v2 of the same asset, and v1 is kept (W1)",
           page.locator("#version-list .version-row").count() == 2
           and "healed" in page.locator("#version-list").inner_text()
           and "v2 vs v1" in page.locator("#version-list").inner_text(),
           page.locator("#version-list").inner_text())
    page.locator("#verdict-body a[data-asset]").click()
    page.wait_for_function("() => document.getElementById('status').textContent === 'bark.png'",
                           timeout=15000)
    expect("the link goes back to the original", "bark.png" == status())
    # 17 Nov 2026: the panel runs the gate here too, so its notes show.
    _gif = io.BytesIO()
    _gframes = [Image.new("RGB", (64, 64), (index * 60, 80, 80)) for index in range(3)]
    _gframes[0].save(_gif, format="GIF", save_all=True, append_images=_gframes[1:])
    ids["gif"] = aws.create_asset(db, data, "T_Fire_BaseColor.gif", _gif.getvalue())["id"]
    page.goto(f"{BASE}/viewer?live=0&asset={ids['gif']}")
    page.wait_for_function("() => document.querySelector('#verdict-check .verdict-notes')",
                           timeout=20000)
    _check_text = page.locator("#verdict-body").inner_text()
    expect("the gate verdict panel checks the file here and shows its notes (an animated GIF)",
           "CHECKED HERE" in _check_text.upper() and "Notes" in _check_text
           and "animated (3 frames)" in _check_text and "PASSED" in _check_text, _check_text)
    expect("... in the warning colour, apart from failures",
           page.locator("#verdict-check .verdict-notes li").count() == 1
           and page.locator("#verdict-check .verdict-problems li").count() == 0)
    # 17 Nov 2026: a note is a small ticket - Open, Fixed, Accepted.
    _ticket = aws.add_note(db, ids["gif"], "Texture", "flames loop with a pop",
                           author="Dana Director")
    page.goto(f"{BASE}/viewer?live=0&asset={ids['gif']}")
    page.wait_for_selector(f".note[data-note-id='{_ticket['id']}'] .note-state")
    expect("a new note shows as Open, with Mark fixed and Accept",
           page.locator(f".note[data-note-id='{_ticket['id']}'] .note-state").inner_text() == "Open"
           and page.locator(f".note[data-note-id='{_ticket['id']}'] [data-note-action='fixed']").count() == 1)
    page.fill("#note-author", "Andy Artist")
    page.once("dialog", lambda dialog: dialog.accept("smoothed the loop"))
    page.click(f".note[data-note-id='{_ticket['id']}'] [data-note-action='fixed']")
    page.wait_for_function(
        f"() => (document.querySelector(\".note[data-note-id='{_ticket['id']}'] .note-state\") || {{}})"
        ".textContent === 'Fixed'", timeout=10000)
    _card = page.locator(f".note[data-note-id='{_ticket['id']}']").inner_text()
    expect("... Mark fixed asks what changed, and the card says who fixed it and how",
           "Fixed" in _card and "marked fixed by Andy Artist" in _card and "smoothed the loop" in _card,
           _card)
    page.click(f".note[data-note-id='{_ticket['id']}'] [data-note-action='accepted']")
    page.wait_for_function(
        f"() => (document.querySelector(\".note[data-note-id='{_ticket['id']}'] .note-state\") || {{}})"
        ".textContent === 'Accepted'", timeout=10000)
    expect("... then Accept closes it, and only Reopen is left",
           page.locator(f".note[data-note-id='{_ticket['id']}'] [data-note-action]").count() == 1
           and page.locator(f".note[data-note-id='{_ticket['id']}'] [data-note-action='reopened']").count() == 1)
    pick(ids["cube"])
    expect("a .glb does not offer it (the healer cannot fix glTF)",
           not page.locator("#asset-heal").is_visible())

    print("8e. versions, compare, sign-off and the depot path (W1, W2, W8)")
    _ball = (WORK / "ball.obj").read_bytes()
    ids["vase1"] = aws.create_asset(db, data, "vase.obj", _ball,
                                    source={"path": "//depot/Art/vase.obj", "changelist": "501"})["id"]
    ids["vase2"] = aws.create_asset(db, data, "vase.obj", _ball + b"\nf 1 2 3\n",
                                    source={"path": "//depot/Art/vase.obj", "changelist": "502"})["id"]
    page.goto(f"{BASE}/viewer?live=0&asset={ids['vase2']}")
    page.wait_for_function("() => document.getElementById('status').textContent === 'vase.obj'",
                           timeout=15000)
    versions_text = page.locator("#version-list").inner_text()
    expect("the inspector lists both versions and what changed",
           page.locator("#version-list .version-row").count() == 2 and "v2 vs v1" in versions_text
           and "triangles +1" in versions_text, versions_text)
    expect("the library card says v2", "v2" in page.locator(
        f'#asset-list .asset[data-id="{ids["vase2"]}"]').inner_text())
    expect("the depot path and changelist are shown, with a copy button",
           page.locator("#source-text").get_attribute("data-raw") == "//depot/Art/vase.obj @502"
           and page.locator("#source-copy").is_visible(), page.locator("#source-text").get_attribute("data-raw"))
    page.wait_for_selector("#version-changes .changes-head", timeout=15000)
    changes_text = page.locator("#version-changes").inner_text()
    expect("... and, read from the two files, what the artist changed",
           "Since v1: changed: shape" in changes_text
           and "triangles 2,208 to 2,209 (+1)" in changes_text, changes_text)
    if "--shots" in sys.argv:
        page.locator("#version-list").screenshot(path=str(WORK / "changes.png"))
    page.click("#compare-overlay")
    page.wait_for_function("() => document.getElementById('status').textContent.includes('wireframe over')",
                           timeout=15000)
    expect("Overlay previous draws v1 over v2", "active" in (page.locator("#compare-overlay").get_attribute("class") or ""),
           status())
    page.click("#compare-side")
    page.wait_for_function("() => document.getElementById('status').textContent.includes('beside')",
                           timeout=15000)
    expect("Side by side switches to v1 beside v2",
           "active" in (page.locator("#compare-side").get_attribute("class") or "")
           and "active" not in (page.locator("#compare-overlay").get_attribute("class") or ""), status())
    page.click("#compare-side")
    page.wait_for_timeout(300)
    expect("a second click turns the compare off",
           "active" not in (page.locator("#compare-side").get_attribute("class") or ""))
    page.fill("#review-name", "Alex")
    page.fill("#review-note", "seam on the **left**")
    page.click("#review-changes")
    page.wait_for_function("() => document.getElementById('status').textContent.includes('Changes requested')",
                           timeout=15000)
    page.click("#review-approve")
    page.wait_for_function("() => document.getElementById('status').textContent.includes('Approved')",
                           timeout=15000)
    review_text = page.locator("#review-status").inner_text()
    expect("signing off shows who, and that the name was typed, not signed in",
           "Approved" in review_text and "Alex" in review_text and "not signed in" in review_text, review_text)
    expect("the history keeps the earlier decision",
           "Changes requested" in page.locator("#review-history").inner_text())
    page.click("button.filter[data-filter='approved']")
    page.wait_for_timeout(300)
    expect("the Approved filter shows it",
           page.locator(f'#asset-list .asset[data-id="{ids["vase2"]}"]').is_visible())
    page.click("button.filter[data-filter='to-review']")
    page.wait_for_timeout(300)
    expect("... and To review does not",
           not page.locator(f'#asset-list .asset[data-id="{ids["vase2"]}"]').is_visible())
    page.click("button.filter[data-filter='all']")
    page.locator("#version-list .version-row").nth(1).click()
    page.wait_for_function("(id) => document.querySelector('#version-list .version-row.current')"
                           " && document.querySelector('#version-list .version-row.current').dataset.id == id",
                           arg=str(ids["vase1"]), timeout=15000)
    expect("clicking v1 opens v1, with its own changelist",
           page.locator("#source-text").get_attribute("data-raw") == "//depot/Art/vase.obj @501")

    print("8f. inspection views (W4)")
    (WORK / "plane.obj").write_text("v -0.5 0 -0.5\nv 0.5 0 -0.5\nv 0.5 0 0.5\nv -0.5 0 0.5\n"
                                    "vt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\nvn 0 1 0\n"
                                    "f 1/1/1 2/2/1 3/3/1\nf 1/1/1 3/3/1 4/4/1\n")
    ids["plane"] = aws.create_asset(db, data, "plane.obj", (WORK / "plane.obj").read_bytes())["id"]
    page.goto(f"{BASE}/viewer?live=0&asset={ids['plane']}")
    page.wait_for_function("() => document.getElementById('status').textContent === 'plane.obj'",
                           timeout=15000)
    expect("a single version with no depot path shows no compare buttons and no empty Copy",
           not page.locator("#compare-overlay").is_visible() and not page.locator("#source-copy").is_visible())
    page.click("#mode-uv")
    expect("UV check draws the numbered checker and says how to read it",
           "UV checker" in readout() and "active" in (page.locator("#mode-uv").get_attribute("class") or ""),
           readout())
    page.click("#mode-texel")
    expect("Texel shows the density in px/m, the gate's maths (1 m plane, 1024 texture = 1,024)",
           "median 1,024 px/m (assuming a 1024 texture)" in readout(), readout())
    expect("... and the Materials panel still lists the asset's own material",
           "texel density" not in page.locator("#materials").inner_text()
           and "UV checker" not in page.locator("#materials").inner_text(),
           page.locator("#materials").inner_text())
    page.click("#mode-textured")
    expect("Textured goes back", "UV checker" not in readout() and "texel" not in readout())
    page.click("#scale")
    expect("Scale gives the size in metres beside a 1.8 m person",
           "size 1.00 x 0.00 x 1.00 m (person: 1.8 m)" in readout(), readout())
    page.click("#normals")
    expect("Normals toggles on", "active" in (page.locator("#normals").get_attribute("class") or ""))
    pick(ids["cube"])
    page.click("#mode-uv")
    expect("a mesh without UVs is shown pink, and the readout says so", "pink = no UVs" in readout())
    page.click("#mode-textured")
    page.click("#normals")
    page.click("#scale")

    print("8g. a textured FBX preview (W7)")
    _fx = Path(__file__).resolve().parent / "fixtures" / "fbx"
    # 23 Dec 2026: a character whose skeleton sits under a scaled node (Mixamo, most
    # FBX exports) was measured before its bones were placed, and opened zoomed in.
    from posed_figure import posed_figure      # beside this file
    ids["figure"] = aws.create_asset(db, data, "SK_Figure.glb", posed_figure())["id"]
    page.goto(f"{BASE}/viewer?asset={ids['figure']}")
    page.wait_for_function("() => /tris/.test(document.getElementById('readout').textContent)")
    page.wait_for_timeout(800)
    if "active" not in (page.get_attribute("#scale", "class") or ""):
        page.click("#scale")
    page.wait_for_timeout(300)
    expect("a skinned model's size is what its bones make it",
           "size 0.50 x 2.00 x 0.50 m" in readout().replace("\u00d7", "x"), readout())
    page.click("#scale")
    low, high = aws.mesh_bounds(Path(data) / aws.get_asset(db, ids["figure"])["file_path"])
    expect("... and the collision box is made for that size",
           [round(b - a, 3) for a, b in zip(low, high)] == [0.5, 2.0, 0.5], (low, high))

    ids["texfbx"] = aws.create_asset(db, data, "tex_relative.fbx", (_fx / "tex_relative.fbx").read_bytes())["id"]
    aws.add_sidecar(db, data, ids["texfbx"], "tex_relative_wood_Albedo.png",
                    (_fx / "tex_relative_wood_Albedo.png").read_bytes())
    texture_hits = []
    page.on("response", lambda response: texture_hits.append(response.status)
            if response.url.endswith("/files/tex_relative_wood_Albedo.png") else None)
    page.goto(f"{BASE}/viewer?live=0&asset={ids['texfbx']}")
    page.wait_for_function("() => document.getElementById('status').textContent === 'tex_relative.fbx'",
                           timeout=15000)
    page.wait_for_timeout(500)
    expect("the FBX preview loads its texture from the asset's files", 200 in texture_hits, texture_hits)
    expect("... and the banner still says it is a converted preview, now with textures",
           "base-colour textures" in page.locator("#preview-warning").inner_text())

    print("8h. notes pinned to the model (W5)")
    ids["pinned"] = aws.create_asset(db, data, "pinned_cube.glb", (WORK / "cube.glb").read_bytes())["id"]
    page.goto(f"{BASE}/viewer?live=0&asset={ids['pinned']}")
    page.wait_for_function("() => document.getElementById('status').textContent === 'pinned_cube.glb'",
                           timeout=15000)
    page.wait_for_timeout(800)              # let the framing damping settle

    def canvas_box():
        return page.locator("#canvas-host canvas").bounding_box()

    def marker_tip(selector=".pin-marker:not(.draft)"):
        box = page.locator(selector).first.bounding_box()
        return (box["x"] + box["width"] / 2, box["y"] + box["height"]) if box else None

    _box = canvas_box()
    _click = (_box["x"] + _box["width"] / 2, _box["y"] + _box["height"] / 2)
    expect("Pin to model is ready once the model is on screen", page.locator("#note-pin").is_enabled())
    page.click("#note-pin")
    page.mouse.click(*_click)
    expect("a click on the model places a draft pin there",
           page.locator(".pin-marker.draft").count() == 1
           and "pinned here" in page.locator("#note-pin-state").inner_text(),
           page.locator("#note-pin-state").inner_text())
    page.fill("#note-text", "seam on this face")
    page.click("#note-submit")
    page.wait_for_selector(".pin-marker:not(.draft)", timeout=10000)
    with urllib.request.urlopen(f"{BASE}/api/assets/{ids['pinned']}/notes") as _response:
        _pinned = json.loads(_response.read())["notes"][0]
    expect("the note is stored with its point, camera and a screenshot",
           _pinned["pin"] and _pinned["pin"]["number"] == 1 and _pinned["screenshot"]
           and len(_pinned["pin"]["camera"]["position"]) == 3, _pinned)
    with urllib.request.urlopen(f"{BASE}{_pinned['screenshot']}") as _response:
        _shot_bytes = _response.read()
        _shot_type = _response.headers.get("Content-Type", "")
    import io as _io
    from PIL import Image as _Image
    _shot_image = _Image.open(_io.BytesIO(_shot_bytes))
    _small = _shot_image.convert("L").resize((32, 32))
    expect("... the screenshot is a JPEG of the view, at most 800 px wide, not a blank frame",
           _shot_type.startswith("image/jpeg") and _shot_image.width <= 800
           and len(set((getattr(_small, "get_flattened_data", None) or _small.getdata)())) > 4,
           (_shot_type, _shot_image.size))
    _tip = marker_tip()
    expect("the numbered pin sits where the model was clicked",
           _tip and abs(_tip[0] - _click[0]) < 4 and abs(_tip[1] - _click[1]) < 4, (_tip, _click))
    expect("the note shows its number and the view's picture",
           "#1" in page.locator("#note-list .note").first.inner_text()
           and page.locator("#note-list .note .shot").count() == 1)
    page.mouse.move(_click[0] - 200, _click[1] - 120)
    page.mouse.down()
    page.mouse.move(_click[0] + 60, _click[1] - 40, steps=8)
    page.mouse.up()
    page.wait_for_timeout(900)
    _moved = marker_tip()
    expect("orbiting away moves the pin with the model",
           _moved is None or abs(_moved[0] - _click[0]) > 15 or abs(_moved[1] - _click[1]) > 15,
           (_moved, _click))
    page.locator("#note-list .note [data-view]").first.click()
    page.wait_for_timeout(1200)
    _back = marker_tip()
    expect("view flies the camera back to the pinned view",
           _back and abs(_back[0] - _click[0]) < 4 and abs(_back[1] - _click[1]) < 4, (_back, _click))
    _elsewhere = browser.new_page(viewport={"width": 1440, "height": 900})
    _elsewhere.goto(f"{BASE}/viewer?live=0&asset={ids['pinned']}&note={_pinned['id']}")
    _elsewhere.wait_for_selector(".pin-marker", timeout=15000)
    _elsewhere.wait_for_timeout(1500)
    _box2 = _elsewhere.locator(".pin-marker").first.bounding_box()
    _tip2 = (_box2["x"] + _box2["width"] / 2, _box2["y"] + _box2["height"])
    expect("a ?note= link opens the same view, with the same pin, in another browser",
           abs(_tip2[0] - _click[0]) < 4 and abs(_tip2[1] - _click[1]) < 4
           and "active" in (_elsewhere.locator("#note-list .note").first.get_attribute("class") or ""),
           (_tip2, _click))
    _elsewhere.close()
    page.click("#note-pin")
    page.mouse.click(_box["x"] + 5, _box["y"] + 5)
    expect("a click beside the model places nothing and says so",
           page.locator(".pin-marker.draft").count() == 0
           and "missed" in page.locator("#note-pin-state").inner_text())
    page.click("#note-pin")

    print("8i. shippable LODs (W6)")
    import math as _math
    import numpy as _np
    import trimesh as _trimesh
    _verts, _uvs, _faces = [], [], []
    for _i in range(25):
        for _j in range(49):
            _t, _p = _math.pi * _i / 24, 2 * _math.pi * _j / 48
            _verts.append((_math.sin(_t) * _math.cos(_p), _math.cos(_t), _math.sin(_t) * _math.sin(_p)))
            _uvs.append((_j / 48, 1 - _i / 24))
    for _i in range(24):
        for _j in range(48):
            _a, _c = _i * 49 + _j, (_i + 1) * 49 + _j
            if _i:
                _faces.append([_a, _c, _a + 1])
            if _i != 23:
                _faces.append([_a + 1, _c, _c + 1])
    _material = _trimesh.visual.material.PBRMaterial(
        name="Checker", baseColorTexture=Image.new("RGB", (256, 256), (200, 80, 40)))
    _globe = _trimesh.Scene(_trimesh.Trimesh(
        _np.array(_verts), _np.array(_faces), vertex_normals=_np.array(_verts),
        visual=_trimesh.visual.TextureVisuals(uv=_np.array(_uvs), material=_material),
        process=False)).export(file_type="glb")
    ids["globe"] = aws.create_asset(db, data, "globe.glb", _globe)["id"]
    page.goto(f"{BASE}/viewer?live=0&asset={ids['globe']}")
    page.wait_for_function("() => document.getElementById('status').textContent === 'globe.glb'",
                           timeout=15000)
    page.check("#lod-shippable")
    page.click("#lod-generate")
    page.wait_for_function("() => /generated|error/.test(document.getElementById('lod-progress').textContent)",
                           timeout=60000)
    _rows = page.locator("#lod-list .lod-row").all_inner_texts()
    expect("Shippable generates levels marked shippable, with their surface error",
           len(_rows) == 3 and all("shippable" in row and "mm" in row for row in _rows), _rows)
    expect("... each with a download link", page.locator("#lod-list a.get").count() == 3
           and page.locator("#lod-list a.get").first.get_attribute("href").endswith("/lods/LOD1/file"))
    page.locator('#lod-buttons [data-level="LOD2"]').click()
    page.wait_for_function("() => document.getElementById('status').textContent.includes('LOD2')",
                           timeout=15000)
    page.wait_for_timeout(300)
    expect("viewing a shippable LOD keeps its material and texture (not the grey preview)",
           "Checker" in page.locator("#materials").inner_text()
           and "no materials" not in page.locator("#materials").inner_text(),
           page.locator("#materials").inner_text()[:200])
    page.uncheck("#lod-shippable")

    print("8j. long LOD jobs: a bar, the time left, Cancel (10 Nov 2026)")
    # A long Shippable job showed one unchanging line and could not be stopped.
    _gv = _trimesh.creation.uv_sphere(count=[200, 400])
    ids["bigglobe"] = aws.create_asset(db, data, "bigglobe.glb",
                                       _trimesh.Scene(_gv).export(file_type="glb"))["id"]
    page.goto(f"{BASE}/viewer?live=0&asset={ids['bigglobe']}")
    page.wait_for_function("() => document.getElementById('status').textContent === 'bigglobe.glb'",
                           timeout=30000)
    page.select_option("#lod-preset", "0.25,0.1,0.03")
    page.check("#lod-shippable")
    page.click("#lod-generate")
    page.wait_for_function("() => /\\d+% - about .* left/.test(document.getElementById('lod-progress').textContent)",
                           timeout=60000)
    expect("a long Shippable job shows a moving bar, a percentage and the time left",
           page.locator("#lod-job-row").is_visible()
           and float(page.locator("#lod-bar").get_attribute("value") or 0) > 0,
           page.locator("#lod-progress").inner_text())
    page.click("#lod-cancel")
    page.wait_for_function("() => /cancelled/.test(document.getElementById('lod-progress').textContent)",
                           timeout=30000)
    expect("Cancel stops it, says nothing was changed, and Generate is back",
           not page.locator("#lod-job-row").is_visible()
           and page.locator("#lod-generate").is_enabled()
           and page.locator("#lod-list .lod-row").count() == 0,
           [page.locator("#lod-job-row").is_visible(), page.locator("#lod-generate").is_enabled(),
            page.locator("#lod-list").inner_text()[:200]])
    page.uncheck("#lod-shippable")
    page.select_option("#lod-preset", "0.5,0.25,0.125")

    print("8k. bake settings: the Expansion Pak (12 Nov 2026)")
    # The controls are driven directly: they work the same whether or not the
    # asset on screen can be baked.
    def bake_set(selector, value):
        page.evaluate("""([selector, value]) => {
            const element = document.querySelector(selector);
            if (element.type === "checkbox") element.checked = value; else element.value = value;
            element.dispatchEvent(new Event("change"));
        }""", [selector, value])

    def bake_state():
        return page.evaluate("""() => ({
            pak: getComputedStyle(document.getElementById("bake-pak-label")).display !== "none",
            row: getComputedStyle(document.getElementById("bake-pak-row")).display !== "none",
            tris: document.getElementById("bake-triangles").value,
            head: document.getElementById("bake-head").value,
            layout: document.getElementById("bake-face-layout").value,
            paint: document.getElementById("bake-paint").checked,
            pakTris: Array.from(document.querySelectorAll("#bake-triangles .pak-only"))
                          .filter((o) => !o.hidden && !o.disabled).length })""")
    caution = page.evaluate("document.getElementById('bake-caution').textContent")
    expect("the bake panel says plainly that a bake is a starting point for an artist to repair",
           "starting point, not a finished asset" in caution and "repair" in caution, caution)
    bake_set("#bake-preset", "")
    expect("no Expansion Pak box for a modern game asset, and its eyes stay geometry",
           not bake_state()["pak"] and not bake_state()["row"] and not bake_state()["paint"],
           bake_state())
    bake_set("#bake-preset", "n64")
    expect("N64 style shows the Expansion Pak box, its choices still closed",
           bake_state()["pak"] and not bake_state()["row"] and bake_state()["pakTris"] == 0
           and bake_state()["tris"] == "1200" and bake_state()["paint"], bake_state())
    bake_set("#bake-pak", True)
    expect("ticked: 3,000 tris, the head 60%, the face layouts and 3,000-4,000 tris open",
           bake_state()["row"] and bake_state()["tris"] == "3000" and bake_state()["head"] == "0.6"
           and bake_state()["layout"] == "eyes-mirror" and bake_state()["pakTris"] == 2,
           bake_state())
    bake_set("#bake-pak", False)
    expect("unticked: back to 1,200 and the Pak's choices closed",
           not bake_state()["row"] and bake_state()["tris"] == "1200" and bake_state()["pakTris"] == 0,
           bake_state())
    bake_set("#bake-preset", "")

    print("8b. a big model: a lighter preview first, a progress bar, then full detail (10 Nov 2026)")
    if aws.light_preview.available():
        _saved = (aws.light_preview.LIGHT_TRIANGLES, aws.light_preview.LIGHT_TARGET)
        aws.light_preview.LIGHT_TRIANGLES, aws.light_preview.LIGHT_TARGET = 20000, 3000
        _rows, _segs = 120, 240
        _v, _g, _f = [], [], []
        for _i in range(_rows + 1):
            for _j in range(_segs):
                _t, _q = math.pi * _i / _rows, 2 * math.pi * _j / _segs
                _v.append(f"v {math.sin(_t) * math.cos(_q):.5f} {math.cos(_t):.5f} "
                          f"{math.sin(_t) * math.sin(_q):.5f}")
                _g.append("ffff0000" if math.cos(_t) > 0 else "ff0000ff")
        for _i in range(_rows):
            for _j in range(_segs):
                _a, _b = _i * _segs + _j, _i * _segs + (_j + 1) % _segs
                _f += [f"f {_a + 1} {_a + _segs + 1} {_b + 1}",
                       f"f {_b + 1} {_a + _segs + 1} {_b + _segs + 1}"]
        _mrgb = ["#MRGB " + "".join(_g[k:k + 64]) for k in range(0, len(_g), 64)]
        _big = ("\n".join(_v + _mrgb + _f) + "\n").encode()
        ids["big"] = aws.create_asset(db, data, "SM_Big_HP.obj", _big)["id"]
        aws.light_preview.LIGHT_TRIANGLES, aws.light_preview.LIGHT_TARGET = _saved
        page.goto(f"{BASE}/viewer?live=0&asset={ids['big']}")
        page.wait_for_function("() => document.getElementById('status').textContent === 'SM_Big_HP.obj'",
                               timeout=30000)
        _banner = page.locator("#preview-warning")
        expect("a big model opens as a lighter preview, and says so",
               _banner.is_visible() and _banner.get_attribute("data-kind") == "light"
               and "of 57,600 triangles" in _banner.inner_text(), _banner.inner_text())
        expect("... with a Show full detail button, and the progress box gone",
               page.locator("#full-detail").is_visible()
               and not page.locator("#load-progress").is_visible())
        expect("... while the numbers on the right are the full model's",
               "57,600" in page.locator("body").inner_text())
        page.click("#full-detail")
        page.wait_for_function("() => document.getElementById('status').textContent === 'SM_Big_HP.obj'"
                               " && document.getElementById('full-detail').hidden", timeout=30000)
        expect("Show full detail loads the whole model, with a download bar on the way",
               _banner.get_attribute("data-kind") == "converted"
               and "Polypaint" in _banner.inner_text()
               and page.locator("#load-progress").get_attribute("data-shown") == "download"
               and not page.locator("#load-progress").is_visible(), _banner.inner_text()[:120])
        page.locator('#lod-buttons [data-level="source"]').click()
        page.wait_for_timeout(500)
        expect("... and Source stays at full detail once asked for",
               page.locator("#full-detail").is_hidden(), "")
        # 14 Nov 2026: the same choice in the toolbar, and a way back.
        _toggle = page.locator("#detail-toggle")
        expect("the toolbar offers the way back to the lighter preview",
               _toggle.is_visible() and "lighter" in _toggle.inner_text().lower(), _toggle.inner_text())
        _toggle.click()
        page.wait_for_function("() => document.getElementById('preview-warning').dataset.kind === 'light'",
                               timeout=30000)
        expect("... which shows it again, and offers the full model once more",
               "full detail" in _toggle.inner_text().lower() and page.locator("#full-detail").is_visible(),
               _toggle.inner_text())
        # The side panels are resized by dragging their edges.
        _before = page.evaluate("() => document.querySelector('.inspector').getBoundingClientRect().width")
        _edge = page.locator("#split-right").bounding_box()
        page.mouse.move(_edge["x"] + 3, _edge["y"] + 200)
        page.mouse.down()
        page.mouse.move(_edge["x"] - 117, _edge["y"] + 200, steps=4)
        page.mouse.up()
        _after = page.evaluate("() => document.querySelector('.inspector').getBoundingClientRect().width")
        _kept = page.evaluate("() => JSON.parse(localStorage.getItem('agk.viewer.panels') || '{}')['--side']")
        expect("dragging the right panel's edge widens it, and the width is kept for next time",
               110 <= _after - _before <= 130 and abs(_kept - _after) <= 2, (_before, _after, _kept))
        page.locator("#split-right").dblclick()
        expect("... and a double-click puts it back",
               abs(page.evaluate("() => document.querySelector('.inspector').getBoundingClientRect().width")
                   - _before) <= 2, "")
    else:
        print("  skip: pip install fast-simplification")

    print("9. deleted while open")
    page.goto(f"{BASE}/viewer?asset={ids['embedded']}")
    page.wait_for_function("() => document.getElementById('status').textContent === 'embedded.gltf'",
                           timeout=15000)
    request = urllib.request.Request(f"{BASE}/api/assets/{ids['embedded']}", method="DELETE")
    urllib.request.urlopen(request).read()
    until("() => document.getElementById('viewport-hint').offsetParent !== null"
          " && document.getElementById('collision-info').textContent.includes('No asset selected')")
    expect("deleting the open asset clears the screen",
           hint_visible() and "No asset selected" in page.locator("#collision-info").inner_text()
           and page.locator("#lod-buttons button").count() == 0,
           page.locator("#collision-info").inner_text())

    print("9b. open to the network, and on a phone")
    open_server = aws.build_server("0.0.0.0", 0, db, data, quiet=True)
    open_port = open_server.server_address[1]
    threading.Thread(target=open_server.serve_forever, daemon=True).start()
    request = urllib.request.Request(
        f"http://127.0.0.1:{open_port}/api/assets?filename=claimed.glb&verdict=passed&source=ci",
        data=(WORK / "cube.glb").read_bytes(), method="POST")
    claimed = json.loads(urllib.request.urlopen(request).read())
    page.goto(f"http://127.0.0.1:{open_port}/viewer?live=0&asset={claimed['id']}")
    page.wait_for_function("() => document.getElementById('status').textContent === 'claimed.glb'",
                           timeout=15000)
    expect("an open, tokenless workstation says so on every page",
           page.locator("#exposure-warning").is_visible(), page.locator("#exposure-warning").inner_text()[:80])
    expect("a verdict that arrived while it was open is marked unauthenticated",
           "Not authenticated" in page.locator("#verdict-panel").inner_text(),
           page.locator("#verdict-panel").inner_text().replace("\n", " | "))
    open_server.shutdown()
    open_server.server_close()
    page.goto(f"{BASE}/viewer?live=0&asset={ids['cube']}")
    page.wait_for_function("() => document.getElementById('status').textContent === 'cube.glb'",
                           timeout=15000)
    expect("a loopback workstation shows no exposure warning", not page.locator("#exposure-warning").is_visible())
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(600)
    canvas = page.locator("#canvas-host").bounding_box()
    expect("on a phone the 3D view is on screen and usable (it disappeared)",
           canvas is not None and canvas["width"] >= 360 and canvas["height"] >= 300
           and canvas["y"] + canvas["height"] <= 844,
           canvas)
    scroll_width = page.evaluate("() => document.documentElement.scrollWidth")
    expect("... with no sideways scrolling", scroll_width <= 390, scroll_width)
    page.set_viewport_size({"width": 1440, "height": 900})

    print("9c. named reviewers (W3)")
    acc_db, acc_data = WORK / "accounts.db", WORK / "accounts_data"
    acc_db.unlink(missing_ok=True)
    aws.init_db(acc_db)
    aws.add_account(acc_db, "lead1", "lead", "lead-password-1", display_name="Lena Lead")
    acc_asset = aws.create_asset(acc_db, acc_data, "crate.obj", (WORK / "ball.obj").read_bytes())
    acc_server = aws.build_server("127.0.0.1", 0, acc_db, acc_data, quiet=True)
    threading.Thread(target=acc_server.serve_forever, daemon=True).start()
    ACC = f"http://127.0.0.1:{acc_server.server_address[1]}"
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{ACC}/viewer?live=0")
    page.wait_for_selector("#signin:not([hidden])", timeout=10000)
    expect("with accounts on, the page asks to sign in and shows no library",
           page.locator("#asset-list .asset").count() == 0 and "sign in" in status())
    page.fill("#signin-user", "lead1")
    page.fill("#signin-password", "not-the-password")
    page.click("#signin button[type=submit]")
    page.wait_for_function("() => document.getElementById('signin-message').textContent.length > 0",
                           timeout=10000)
    expect("a wrong password says so on the form",
           "wrong username or password" in page.locator("#signin-message").inner_text())
    page.fill("#signin-password", "lead-password-1")
    page.click("#signin button[type=submit]")
    page.wait_for_selector("#asset-list .asset", timeout=15000)
    expect("signed in: the account and role are shown, the typed-name fields are gone",
           "Lena Lead" in page.locator("#account").inner_text() and "lead" in page.locator("#account").inner_text()
           and not page.locator("#note-author").is_visible(), page.locator("#account").inner_text())
    page.locator(f'#asset-list .asset[data-id="{acc_asset["id"]}"]').click()
    page.wait_for_function("() => document.getElementById('status').textContent === 'crate.obj'", timeout=15000)
    expect("a lead sees the sign-off buttons without a name field",
           page.locator("#review-approve").is_visible() and not page.locator("#review-name").is_visible())
    page.click("#review-approve")
    page.wait_for_function("() => document.getElementById('status').textContent.includes('Approved')",
                           timeout=15000)
    expect("the sign-off carries the account's name, verified",
           "Lena Lead" in page.locator("#review-status").inner_text()
           and "not signed in" not in page.locator("#review-status").inner_text(),
           page.locator("#review-status").inner_text())
    page.click("#signout")
    page.wait_for_selector("#signin:not([hidden])", timeout=10000)
    expect("Sign out returns to the sign-in form", page.locator("#asset-list .asset").count() == 0)
    acc_server.shutdown()
    acc_server.server_close()

    print("11. a first start: Just me on this PC, then the wizard (10 Nov 2026)")
    import asset_health_server as ahs  # noqa: PLC0415 - only this section needs it
    first_db = WORK / "first_run.db"
    ahs.init_db(first_db)
    game = (WORK / "MyGame").resolve()
    (game / "Textures").mkdir(parents=True)
    _Image.new("RGB", (64, 64), (90, 90, 90)).save(game / "Textures" / "T_Crate_Albedo.png")
    _Image.new("RGB", (1000, 1000), (90, 90, 90)).save(game / "Textures" / "T_Bad_Albedo.png")
    (game / "Textures" / "reference.heic").write_bytes(b"\x00\x00\x00\x18ftypheic")
    install_rules = WORK / "install_rules.toml"
    install_rules.write_text("", encoding="utf-8")
    first = ahs.build_server("127.0.0.1", 0, first_db, quiet=True, rules_path=str(install_rules),
                             rules_root=str(install_rules.parent), allow_roots=(str(game),))
    threading.Thread(target=first.serve_forever, daemon=True).start()
    first_base = f"http://127.0.0.1:{first.server_address[1]}"
    admin = browser.new_page()
    admin.goto(f"{first_base}/admin")
    expect("a first start offers Just me on this PC",
           admin.locator("#solo").is_visible() and "Just me on this PC" in admin.content())
    admin.click("#solo")
    admin.wait_for_selector("#wizard:not([hidden])", timeout=15000)
    expect("... which opens the page in solo mode, with the setup wizard on top",
           "Solo mode" in admin.locator("#who").inner_text()
           and admin.locator("#accounts-on").is_visible()
           and not admin.locator("#logout").is_visible(), admin.locator("#who").inner_text())
    admin.select_option("#wiz-allowed", str(game))
    admin.check('input[name="wiz-engine"][value="unity"]')
    expect("picking an engine says how names will be checked",
           "_MaskMap" in admin.locator("#wiz-engine-help").inner_text())
    admin.select_option("#wiz-target", "n64")
    admin.click("#wiz-go")
    admin.wait_for_function("() => document.getElementById('scan-status').textContent === 'complete'",
                            timeout=60000)
    written = (game / "rules.toml").read_text(encoding="utf-8")
    expect("the wizard writes the project's rules.toml: Unity naming, the N64 budget",
           'preset = ["unity"]' in written and "max_edge = 64" in written, written[:400])
    log = admin.locator("#scan-log").inner_text()
    expect("... then checks the project itself, saying what was skipped",
           "T_Bad_Albedo.png" in log and "save it as PNG or JPEG" in log
           and "1 passed, 1 failed, 1 skipped" in log, log[-400:])
    expect("... and the wizard is gone", admin.locator("#wizard").is_hidden())
    admin.reload()
    admin.wait_for_function("() => document.getElementById('project-path').value !== ''", timeout=15000)
    expect("it does not come back once a project is set", admin.locator("#wizard").is_hidden())

    print("11b. a category's size, and the keys the page does not show (15 Dec 2026)")
    with open(game / "rules.toml", "a", encoding="utf-8") as handle:
        handle.write("\n[tags.doors]\nmax_triangles = 900\nsize = [1.8, 3.0]\n"
                     "\n[tags.doors.lod]\nmin_levels = 1\n")
    admin.reload()
    admin.wait_for_selector("#tags input[data-kind=size-max]", timeout=15000)
    expect("the Categories table shows a category's size range",
           admin.locator("#tags input[data-kind=size-min]").first.input_value() == "1.8"
           and admin.locator("#tags input[data-kind=size-max]").first.input_value() == "3")
    admin.fill("#tags input[data-kind=size-max] >> nth=0", "2.5")
    admin.click("#save")
    # Not "is 'saved' on the page": it always is. The page says so once the server has.
    admin.wait_for_function("() => document.getElementById('dirty').textContent === "
                            "'all changes saved' && !document.getElementById('save').disabled",
                            timeout=15000)
    _saved = ahs.agk.parse_rules(game / "rules.toml")
    _doors = (_saved.get("tags") or {}).get("doors") or {}
    expect("Save writes the new size and keeps [tags.doors.lod] (it used to keep only the polygons)",
           _doors.get("size") == [1.8, 2.5] and (_doors.get("lod") or {}).get("min_levels") == 1
           and _doors.get("max_triangles") == 900, _doors)

    print("11c. what each rule does: fail, note or off (23 Dec 2026)")
    def _level(rule):
        return admin.locator(f'#severity-rows select[data-rule="{rule}"]')
    def _save():
        admin.click("#save")
        admin.wait_for_function("() => document.getElementById('dirty').textContent === "
                                "'all changes saved' && !document.getElementById('save').disabled",
                                timeout=15000)
        return ahs.agk.parse_rules(game / "rules.toml")
    expect("the panel lists every rule but the two its own panel sets",
           admin.locator("#severity-rows select").count() == len(ahs.agk.RULE_SEVERITY) - 2,
           admin.locator("#severity-rows select").count())
    expect("it shows what the file says: names note, the N64 needs power of two, triangles fail",
           _level("naming").input_value() == "warn" and _level("power_of_two").input_value() == "fail"
           and _level("triangles").input_value() == "fail" and _level("holes").input_value() == "off",
           [_level(rule).input_value() for rule in ("naming", "power_of_two", "triangles", "holes")])
    expect("saving a page nobody changed adds no rule that only repeats the gate's own",
           set(_save().get("severity") or {}) <= {"power_of_two"},
           ahs.agk.parse_rules(game / "rules.toml").get("severity"))
    _level("naming").select_option("fail")
    _level("holes").select_option("warn")
    _level("references").select_option("off")
    _level("degenerate").select_option("warn")
    if "--shots" in sys.argv:
        admin.locator("#severity-panel").screenshot(path=str(WORK / "severity.png"))
    _saved = _save()
    _written = _saved.get("severity") or {}
    expect("... and the changed ones are written; an off the older switch says is said there",
           (_written.get("naming"), _written.get("holes"), _written.get("degenerate"))
           == ("fail", "warn", "warn") and "references" not in _written
           and _saved["mesh"]["check_references"] is False, _saved)
    admin.reload()
    admin.wait_for_function("() => document.querySelectorAll('#severity-rows select').length > 0"
                            " && document.getElementById('project-path').value !== ''", timeout=15000)
    expect("... and read back the same",
           [_level(rule).input_value() for rule in ("naming", "holes", "references", "degenerate")]
           == ["fail", "warn", "off", "warn"],
           [_level(rule).input_value() for rule in ("naming", "holes", "references", "degenerate")])
    print("11d. several platforms in one run (23 Dec 2026)")
    admin.check('#targets input[value="ps5"]')
    admin.check('#targets input[value="switch2"]')
    if "--shots" in sys.argv:
        admin.locator("#targets-box").screenshot(path=str(WORK / "targets.png"))
    expect("the platforms ticked are written as targets", _save().get("targets") == ["ps5", "switch2"])
    admin.reload()
    admin.wait_for_function("() => document.querySelectorAll('#targets input:checked').length === 2",
                            timeout=15000)
    admin.uncheck('#targets input[value="ps5"]')
    admin.uncheck('#targets input[value="switch2"]')
    expect("... and none ticked leaves the line out", "targets" not in _save())
    admin.select_option("#preset", "pc")
    expect("a platform preset sets the size and base-colour rules it is about",
           _level("power_of_two").input_value() in ("warn", "off")
           and _level("base_colour").input_value() == "warn",
           [_level("power_of_two").input_value(), _level("base_colour").input_value()])
    admin.close()
    first.shutdown()
    first.server_close()

    print("10. another website")
    other = browser.new_page()
    other.goto(f"http://127.0.0.1:{evil.server_address[1]}/")
    other.wait_for_timeout(1500)
    expect("a page on another origin cannot write a note",
           "written by another website" not in notes_of(ids["cube"]), notes_of(ids["cube"]))

    blocked = [line for line in console_errors if "Content Security Policy" in line
               or "Fetch API cannot load" in line]
    expect("no load was blocked by the page's security policy", not blocked, blocked[:1])
    expect("no uncaught page errors", not page_errors, page_errors[:2])
    browser.close()

server.shutdown()
server.server_close()
evil.shutdown()
evil.server_close()
print()
print("FAILURES:", failures if failures else "none")
raise SystemExit(1 if failures else 0)
