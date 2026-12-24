#!/usr/bin/env python3
"""Upgrade the last published release to this checkout, with real data in it.

    python tests/upgrade.py                    from the newest release on PyPI
                                               older than this checkout
    python tests/upgrade.py --from 0.1.0a1     from this one
    python tests/upgrade.py --keep DIR         leave the environment there

Needs the network (PyPI), so it is a CI job of its own and not part of
tools/certify.py. In one environment:

1. install the old release; write rules with it; check a project; send the
   verdicts to its dashboard; review a model in its Art Workstation;
2. install this checkout over it, keep every file, start it again;
3. everything is still there and can be worked on: verdicts, models, textures,
   notes, sign-offs; the old rules.toml still loads; and every verdict that
   changed is one the release notes announce.

A machine is rarely upgraded together with the others, so an old gate also
reports to the new dashboard here, and the new gate to the old one.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import venv
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
failures: list[str] = []


def expect(label: str, condition: bool, detail: object = "") -> None:
    print(("  ok   " if condition else "  FAIL ") + label
          + (f"  [{str(detail)[:600]}]" if detail and not condition else ""), flush=True)
    if not condition:
        failures.append(label)


# --- a small project ----------------------------------------------------------

def png(width: int, height: int, colour=(128, 120, 90)) -> bytes:
    row = b"\0" + bytes(colour) * width

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


def sphere(rings: int, segments: int, mtl: str = "", bump: float = 0.0) -> bytes:
    lines = [f"mtllib {mtl}", "usemtl rock"] if mtl else []
    for i in range(rings + 1):
        a = math.pi * i / rings
        for j in range(segments + 1):
            b = 2 * math.pi * j / segments
            r = 1 + bump * math.sin(5 * a) * math.cos(4 * b)
            lines.append(f"v {r * math.sin(a) * math.cos(b):.6f} {r * math.cos(a):.6f} "
                         f"{-r * math.sin(a) * math.sin(b):.6f}")
            lines.append(f"vt {j / segments:.6f} {1 - i / rings:.6f}")
    for i in range(rings):
        for j in range(segments):
            p, q = i * (segments + 1) + j + 1, (i + 1) * (segments + 1) + j + 1
            if i:
                lines.append(f"f {p}/{p} {q}/{q} {p + 1}/{p + 1}")
            if i < rings - 1:
                lines.append(f"f {p + 1}/{p + 1} {q}/{q} {q + 1}/{q + 1}")
    return ("\n".join(lines) + "\n").encode()


MTL = b"newmtl rock\nKd 1 1 1\nmap_Kd T_Rock_BaseColor.png\n"


def make_project(folder: Path) -> None:
    folder.mkdir(parents=True)
    (folder / "SM_Rock.obj").write_bytes(sphere(12, 16, "SM_Rock.mtl"))
    (folder / "SM_Rock.mtl").write_bytes(MTL)
    (folder / "T_Rock_BaseColor.png").write_bytes(png(256, 256))
    (folder / "SM_Heavy.obj").write_bytes(sphere(200, 160))
    (folder / "T_Odd_BaseColor.png").write_bytes(png(300, 200))
    (folder / "bad name.png").write_bytes(png(64, 64))
    (folder / "T_Huge_BaseColor.png").write_bytes(png(8192, 64))
    (folder / "SM_Broken.obj").write_bytes(b"v 0 0 zero\nf 1 2 3\n")


def checkout_version() -> str:
    text = (ROOT / "agk_gate" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__\s*=\s*"([^"]+)"', text).group(1)


# --- the environment ----------------------------------------------------------

class Env:
    def __init__(self, base: Path) -> None:
        self.base = base
        self.bin = base / "venv" / ("Scripts" if WINDOWS else "bin")
        self.home = base / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.vars = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home),
                     "LOCALAPPDATA": str(self.home), "PYTHONIOENCODING": "utf-8"}
        for name in ("XDG_DATA_HOME", "PYTHONPATH", "AUTH_TOKEN", "ASSETGATEKEEPER_HOME"):
            self.vars.pop(name, None)

    def run(self, name: str, *args: object, ok: bool = True, timeout: int = 900):
        command = [str(self.bin / name), *map(str, args)]
        result = subprocess.run(command, cwd=self.base, env=self.vars, text=True,
                                encoding="utf-8", errors="replace", capture_output=True,
                                timeout=timeout)
        if ok and result.returncode:
            print(result.stdout[-3000:], result.stderr[-3000:])
            raise SystemExit(f"{name} {args[:3]} exited {result.returncode}")
        return result

    def pip(self, *args: object) -> None:
        self.run("python", "-m", "pip", "install", "-q", "--disable-pip-version-check", *args)

    def version(self) -> str:
        return self.run("asset-gatekeeper", "--version").stdout.split()[-1]

    def up(self) -> tuple[str, str]:
        out = self.run("agk-serve", "up").stdout
        # This tool's own record of where it listens, never a guess at a port.
        record = next(Path(line.split(None, 1)[1].strip()) for line in out.splitlines()
                      if line.strip().startswith("record"))
        urls = {}
        for line in out.splitlines():
            words = line.split()
            if len(words) == 2 and words[0] in ("dashboard", "workstation"):
                urls[words[0]] = words[1].rsplit("/", 1)[0]
        expect("... the servers say where they are", len(urls) == 2 and record.exists(), out)
        return urls["dashboard"], urls["workstation"]

    def down(self) -> None:
        self.run("agk-serve", "down", ok=False)

    def check(self, project: Path, *extra: object) -> dict[str, dict]:
        result = self.run("asset-gatekeeper", project, "--once", "--json", "--no-cache",
                          "--recursive", *extra, ok=False)
        found = {}
        for line in result.stdout.splitlines():
            if line.startswith("{"):
                row = json.loads(line)
                if "file" in row:
                    found[Path(row["file"]).name] = row
        expect("... the gate gives a verdict for each of the project's 7 assets",
               len(found) == 7, result.stdout + result.stderr)
        return found


def call(url: str, method: str = "GET", body: object = None):
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/octet-stream"
                           if isinstance(body, bytes) else "application/json")
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw, status = response.read(), response.status
    except urllib.error.HTTPError as exc:
        raw, status = exc.read(), exc.code
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


def status_of(row: dict) -> str:
    return str(row.get("status") or row.get("verdict") or "").upper()


def words_of(row: dict) -> str:
    return "; ".join(str(p) for p in (row.get("problems") or []))


def arrived(before: dict, after: dict) -> int:
    """How many verdicts a dashboard took in between two summaries."""
    return after["totals"]["total"] - before["totals"]["total"]


# --- the test -----------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--from", dest="old", default="", help="release to upgrade from")
    parser.add_argument("--keep", default="", help="work here and leave it")
    options = parser.parse_args()
    base = Path(options.keep or tempfile.mkdtemp(prefix="agk-upgrade-")).resolve()
    if options.keep and base.exists() and any(base.iterdir()):
        parser.error(f"{base} is not empty")
    base.mkdir(parents=True, exist_ok=True)
    env = Env(base)
    venv.create(base / "venv", with_pip=True)
    project, ruled = base / "project", base / "ruled"
    try:
        print("1. the published release")
        # Between a release and the next version number the checkout is as new as
        # what is published: "0.1.0a2 -> 0.1.0a2" is no upgrade (24 Dec 2026).
        env.pip("asset-gatekeeper[full]"
                + (f"=={options.old}" if options.old else f"<{checkout_version()}"))
        old_version = env.version()
        print(f"  (from {old_version})")
        make_project(project)
        shutil.copytree(project, ruled)
        env.run("asset-gatekeeper", ruled, "--init", "--yes")
        rules = (ruled / "rules.toml").read_text(encoding="utf-8")
        expect("--init of the old release writes a rules.toml", "[mesh]" in rules)
        before, before_ruled = env.check(project), env.check(ruled)
        health, station = env.up()
        env.run("asset-gatekeeper", project, "--once", "--recursive", "--telemetry-url",
                health + "/api/telemetry", ok=False)
        _, summary_before = call(health + "/api/summary")

        status, model = call(station + "/api/assets?filename=SM_Rock.obj&uploader=Ana", "POST",
                             (project / "SM_Rock.obj").read_bytes())
        expect("a model goes into the old Workstation", status == 201, model)
        for name in ("SM_Rock.mtl", "T_Rock_BaseColor.png"):
            call(f"{station}/api/assets/{model['id']}/files?filename={name}", "POST",
                 (project / name).read_bytes())
        status, note = call(station + "/api/notes", "POST", {
            "asset_id": model["id"], "category": "Geometry", "note_text": "pole at the top",
            "author": "Ben"})
        expect("... with a note", status == 201, note)
        status, review = call(f"{station}/api/assets/{model['id']}/review", "POST",
                              {"status": "approved", "reviewer": "Ben", "note": "good"})
        expect("... and a sign-off", status == 201, review)
        env.down()

        print("2. this checkout over it")
        # A copy: building in the checkout would leave build/ behind in it.
        source = base / "source"
        shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns(
            ".git", "scratch", "dist", "build", "*.egg-info", "__pycache__", "workstation_data",
            ".agk", ".venv", "node_modules"))
        env.pip(f"{source}[full]")
        new_version = env.version()
        expect(f"the version goes up ({old_version} -> {new_version})",
               new_version != old_version, new_version)
        health, station = env.up()

        print("3. nothing is lost")
        _, summary_after = call(health + "/api/summary")
        expect("the dashboard's totals are what they were",
               summary_before["totals"]["total"] == 7
               and summary_after["totals"] == summary_before["totals"],
               (summary_before["totals"], summary_after["totals"]))
        status, page = call(health + "/dashboard")
        expect("the dashboard opens and lists an old failure",
               status == 200 and b"SM_Heavy.obj" in page, status)
        status, page = call(health + "/asset?" + urllib.parse.urlencode({"name": "SM_Heavy.obj"}))
        expect("the new asset page answers for a file only the old release checked",
               status == 200 and b"SM_Heavy.obj" in page and b"FAILED" in page.upper(), status)
        status, kept = call(f"{station}/api/assets/{model['id']}")
        expect("the model is there, with its note and its two files",
               status == 200 and [n["note_text"] for n in kept["notes"]] == ["pole at the top"]
               and {"SM_Rock.mtl", "T_Rock_BaseColor.png"} <= set(kept["files"])
               and not kept["missing"], kept)
        expect("... still approved", "approved" in json.dumps(kept).lower(), kept)
        note = kept["notes"][0]
        expect("... and the old note counts as open", note.get("status") == "open", note)
        status, note = call(f"{station}/api/notes/{note['id']}/status", "POST",
                            {"action": "fixed", "who": "Ana"})
        expect("... an artist can mark it fixed", status == 200, note)

        print("4. and it can be worked on")
        status, second = call(station + "/api/assets?" + urllib.parse.urlencode({
            "filename": "SM_Rock.obj", "uploader": "Ana", "version_of": model["id"]}), "POST",
            sphere(12, 16, "SM_Rock.mtl", bump=0.05))
        expect("a second version of a model from the old release", status == 201, second)
        status, changes = call(f"{station}/api/assets/{second.get('id')}/changes")
        expect("... is compared with it", status == 200 and "shape" in json.dumps(changes).lower(),
               changes)
        after, after_ruled = env.check(project), env.check(ruled)
        # Files new to the dashboard: of those it knows it keeps only what changed, so
        # two releases that judge alike would have nothing to show.
        shutil.copytree(project, base / "fresh")
        env.run("asset-gatekeeper", base / "fresh", "--once", "--recursive",
                "--telemetry-url", health + "/api/telemetry", ok=False)
        _, summary_new = call(health + "/api/summary")
        expect("the new gate's seven verdicts reach the upgraded dashboard",
               arrived(summary_after, summary_new) == 7, (summary_after, summary_new))

        print("5. verdicts that changed are the ones the notes announce")
        for where, old, new in (("no rules.toml", before, after),
                                ("the old release's rules.toml", before_ruled, after_ruled)):
            for name in sorted(old):
                was, now = status_of(old[name]), status_of(new.get(name, {}))
                if was == now:
                    print(f"  ok   {where}: {name} still {now}")
                    continue
                # Only names, sizes and base colour became notes.
                said = words_of(old[name])
                softened = all(any(word in p for word in ("name", "power of two", "power-of-two",
                                                          "PBR", "base colour"))
                               for p in said.split("; ") if p)
                expect(f"{where}: {name} {was} -> {now}, only for what became a note",
                       now == "PASSED" and softened, said or words_of(new.get(name, {})))
        env.down()

        print("6. machines upgraded one at a time")
        old_env = Env(base / "other")
        venv.create(base / "other" / "venv", with_pip=True)
        old_env.pip(f"asset-gatekeeper[full]=={old_version}")
        health, _ = env.up()
        _, first = call(health + "/api/summary")
        shutil.copytree(project, base / "elsewhere")
        old_env.run("asset-gatekeeper", base / "elsewhere", "--once", "--recursive",
                    "--telemetry-url", health + "/api/telemetry", ok=False)
        _, then = call(health + "/api/summary")
        expect("an old gate reports its seven to the new dashboard", arrived(first, then) == 7,
               (first, then))
        env.down()
        health, _ = old_env.up()
        _, first = call(health + "/api/summary")
        env.run("asset-gatekeeper", project, "--once", "--recursive", "--no-cache",
                "--telemetry-url", health + "/api/telemetry", ok=False)
        _, then = call(health + "/api/summary")
        expect("the new gate reports its seven to an old dashboard", arrived(first, then) == 7,
               (first, then))
        old_env.down()
    finally:
        env.down()
        if not options.keep:
            shutil.rmtree(base, ignore_errors=True)
    print(f"\n{'UPGRADE FAILED: ' + str(len(failures)) if failures else 'the upgrade works'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
