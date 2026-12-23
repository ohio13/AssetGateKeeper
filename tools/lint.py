#!/usr/bin/env python3
"""The lint CI runs, as a suite of tools/certify.py.

It reads every file as the oldest Python the tool supports would (pyproject.toml
[tool.ruff]), so syntax a newer Python accepts is caught on the machine that
wrote it, not first in CI.
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
completed = subprocess.run([sys.executable, "-m", "ruff", "check", "--output-format", "concise", "."],
                           cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
if "No module named ruff" in completed.stderr:
    print("  skip ruff is not installed (pip install ruff); CI runs it")
    print("FAILURES: none")
    raise SystemExit(0)
found = [line for line in completed.stdout.splitlines() if ": " in line and ".py:" in line]
for line in found or ([completed.stderr.strip()[-300:]] if completed.returncode else []):
    print(f"  FAIL {line}")
if completed.returncode == 0:
    print("  ok   every Python file passes the lint, read as the oldest supported Python")
print("FAILURES:", found if completed.returncode else "none")
raise SystemExit(completed.returncode)
