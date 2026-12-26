"""Installs what is missing, builds the interface when it changed, and starts MarketLab. start.sh and start.bat run this.

    --demo     labelled sample data, no account needed
    --dev      also runs the interface with hot reload on http://localhost:5173
Anything else (--port 9000, --host ...) goes to the server.
"""

import os
import platform
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "frontend"
VENV = ROOT / ".venv"
WINDOWS = os.name == "nt"
PYTHON = VENV / ("Scripts/python.exe" if WINDOWS else "bin/python")
# Groww's SDK needs pandas 2, which has ready-made packages for these versions only. On a newer Python, pip would try to
# compile pandas for many minutes and usually fail.
SUPPORTED = ((3, 11), (3, 14))


def say(text: str) -> None:
    print(f"\n>> {text}", flush=True)


def stop(text: str) -> None:
    print(f"\n!! {text}", flush=True)
    sys.exit(1)


def supported(version: tuple) -> bool:
    return SUPPORTED[0] <= tuple(version[:2]) <= SUPPORTED[1]


def run(command: list, what: str, cwd: Path = ROOT) -> None:
    started = time.time()
    if subprocess.run([str(c) for c in command], cwd=cwd).returncode:
        stop(f"{what} failed. The lines above say why. Fix that and start again; finished steps are not repeated.")
    print(f"   Done in {time.time() - started:.0f} s", flush=True)


def newest(*paths: Path) -> float:
    files = (f for p in paths for f in (p.rglob("*") if p.is_dir() else [p]))
    return max((f.stat().st_mtime for f in files if f.is_file()), default=0)


def python_packages() -> None:
    say("Step 1 of 3: Python packages")
    if not supported(sys.version_info):
        stop(
            f"This is Python {platform.python_version()}. MarketLab needs Python 3.11, 3.12, 3.13 or 3.14 (64-bit). "
            "Install 3.13 from https://www.python.org/downloads/ next to it, then start again."
        )
    if struct.calcsize("P") != 8:
        stop("This is 32-bit Python. Install the 64-bit version from https://www.python.org/downloads/, then start again.")
    if WINDOWS and platform.machine().upper() == "ARM64" and "AMD64" not in sys.version:
        stop("pandas 2 has no package for ARM Python. Install the Windows x86-64 version of Python 3.13; it runs on ARM too.")
    if VENV.exists():
        probe = "import sys, pip; print(*sys.version_info[:2])"
        found = subprocess.run([str(PYTHON), "-c", probe], capture_output=True, text=True) if PYTHON.exists() else None
        if not found or found.returncode or not supported(tuple(map(int, found.stdout.split()))):
            print("   The .venv folder is unfinished or made by an unsupported Python. Making it again.", flush=True)
            shutil.rmtree(VENV)
    if not VENV.exists():
        print("   Creating .venv (up to a minute)", flush=True)
        run([sys.executable, "-m", "venv", VENV], "Creating .venv")
    wanted = ROOT / "backend" / "requirements.txt"
    marker = VENV / "installed.txt"
    if marker.exists() and marker.read_text(encoding="utf-8") == wanted.read_text(encoding="utf-8"):
        print("   Already installed", flush=True)
        return
    print("   Downloading about 100 MB. This takes a few minutes the first time.", flush=True)
    binary = "--only-binary=numpy,pandas,pydantic-core,aiohttp,pynacl,protobuf"  # never compile these
    run([PYTHON, "-m", "pip", "install", "--disable-pip-version-check", binary, "-r", wanted], "Installing the Python packages")
    marker.write_text(wanted.read_text(encoding="utf-8"), encoding="utf-8")


def interface(dev: bool) -> str:
    say("Step 2 of 3: Interface")
    npm, node = shutil.which("npm"), shutil.which("node")
    if not npm or not node:
        stop("Node.js was not found. Install the LTS version from https://nodejs.org/, open a new terminal, then start again.")
    version = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip()
    if int(version.lstrip("v").split(".")[0] or 0) < 20:
        stop(f"Node.js {version} is too old. Install version 20 or newer from https://nodejs.org/.")
    done = WEB / "node_modules" / ".package-lock.json"  # npm writes this last
    if not done.exists() or done.stat().st_mtime < (WEB / "package-lock.json").stat().st_mtime:
        print("   Installing its packages", flush=True)
        run([npm, "ci", "--no-audit", "--no-fund"], "Installing the interface's packages", WEB)
        done.touch()
    page = WEB / "dist" / "index.html"
    sources = [WEB / n for n in ("src", "vendor", "public", "index.html", "vite.config.ts", "package-lock.json")]
    if dev:
        print("   Hot reload: http://localhost:5173", flush=True)
    elif not page.exists() or page.stat().st_mtime < newest(*sources):
        print("   Building it (up to a minute)", flush=True)
        run([npm, "run", "build"], "Building the interface", WEB)
    else:
        print("   Already built", flush=True)
    return npm


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--dev"]
    dev = len(args) != len(sys.argv) - 1
    python_packages()
    npm = interface(dev)
    say("Step 3 of 3: Starting MarketLab")
    if "--demo" not in args and not (ROOT / ".env").exists():
        print("   There is no .env file, so MarketLab cannot sign in to Groww. Copy .env.example to .env, or add --demo.")
    sys.stdout.flush()
    env = {**os.environ, "PYTHONPATH": str(ROOT / "backend")}
    web = subprocess.Popen([npm, "run", "dev"], cwd=WEB) if dev else None
    try:
        return subprocess.run([str(PYTHON), "-m", "marketlab.main", *args], cwd=ROOT, env=env).returncode
    except KeyboardInterrupt:
        return 0
    finally:
        if web:
            web.terminate()


if __name__ == "__main__":
    sys.exit(main())
